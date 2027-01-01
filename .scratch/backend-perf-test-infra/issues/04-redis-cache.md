# 04: Redis 缓存：产品目录与会话列表

**What to build:** 为产品目录列表和当前用户的会话线程列表接入 Redis Cache-Aside，按统一 key 规范设置 TTL 抖动与空结果短缓存，在会话创建、重命名、删除提交后删除缓存，并在 Redis 不可用时自动回源数据库；缓存命中、失效与故障计数接入指标端点。

**Blocked by:** 02（压测脚本与优化前基线采集）

**Status:** resolved

- [x] 本地编排新增 Redis 服务，连接地址、超时、TTL 与抖动比例通过环境配置提供，不把凭据写入代码；未配置或不可用时服务仍可启动并走数据库回源。
- [x] 仅产品目录列表与当前用户会话列表接入缓存；候选产品、理赔、历史消息等接口不缓存；所有现有接口响应结构与前端调用不变。
- [x] 缓存 key 使用 `product:catalog:all`、`product:catalog:{category}`、`chat_thread:list:{user_id}` 形式；初始 TTL 为产品目录 300 秒、会话列表 60 秒、空结果 30 秒，并在实际时长上叠加 0–20% 随机抖动；每个 key 均设置 TTL。
- [x] 读请求命中缓存时返回与直接查库一致的响应；未命中时查库、写缓存并返回；不存在的分类或空会话列表同样写入短 TTL 的缓存，防止反复穿透数据库。
- [x] 会话线程创建、重命名、删除在数据库事务提交成功后删除该用户的会话列表缓存，下一次列表请求立即看到最新结果；删缓存失败只记录告警日志并使写请求正常成功，旧数据最多保留到 TTL 到期。
- [x] Redis 连接失败、命令超时或不可达时请求通过数据库正常返回，记录告警日志并累计回源错误计数；Redis 恢复后缓存重新生效。
- [x] 指标端点新增缓存命中、未命中、失效删除与回源错误计数；测试覆盖命中与响应一致、TTL 设置与抖动生效、空结果缓存、用户隔离、写后失效、写库失败不产生脏缓存、Redis 故障回源与恢复，以及缓存范围外接口不产生缓存 key。

## Answer

### 实现概要

在 `app/infra/redis.py` 建立按需创建的 `redis.asyncio.Redis` 客户端（短连接/读写超时，默认 0.5s），封装 `cache_get_or_load`（Cache-Aside）与 `cache_delete`。缓存内容用 `TypeAdapter(list[ProductResponse])` / `TypeAdapter(list[ChatThreadResponse])` 的 `dump_json` / `validate_json` 存取纯数据，避免 ORM detached 与懒加载问题；时间字段（带时区 ISO）往返后与直查 DB 完全一致。仅 `GET /api/v1/products` 与 `GET /api/v1/chat-threads` 接入，`candidates`、`/{id}/messages`、理赔等接口未动。应用 lifespan 退出时 `close_redis()` 优雅关闭连接。

### Key、TTL 与抖动

| Key | 初始 TTL | 空结果 TTL |
| --- | --- | --- |
| `product:catalog:all` | `REDIS_TTL_PRODUCT=300` | `REDIS_TTL_EMPTY=30` |
| `product:catalog:{category}` | `REDIS_TTL_PRODUCT=300` | `REDIS_TTL_EMPTY=30` |
| `chat_thread:list:{user_id}` | `REDIS_TTL_THREAD=60` | `REDIS_TTL_EMPTY=30` |

每次写入前对基础 TTL 叠加 `int(base * (1 + random.uniform(0, REDIS_TTL_JITTER)))`（默认 `0.2`，测试打桩 `random` 验证 0–20% 区间与配置生效），通过单条 `SET key value EX ttl` 原子写入，不存在无 TTL 窗口。空列表或空分类结果走 30s 短 TTL，第二次请求直接命中缓存不再回源。

### 写后失效、故障与指标语义

- 会话 `add` / `rename` / `remove` 均在 `async with self.session.begin()` 成功退出之后调用 `cache_delete(f"chat_thread:list:{user_id}")`，仅失效该用户 key；写库抛异常回滚时不执行删除，旧缓存保留。产品目录暂无写接口，已在 `app/modules/product/router.py` 加中文注释提醒未来写接口同步删除 `product:catalog:*` 对应 key。
- Redis 未配置（`REDIS_ENABLED=false`）、不可达或超时时，读接口直接回源 DB 正常返回，写接口正常提交；捕获 `redis.RedisError` / `OSError` / `asyncio.TimeoutError`，记 WARN 并累加回源错误计数；不吞其他编程异常。删缓存失败同样只记 WARN 且写请求仍成功，旧值最多存活至 TTL 到期。Redis 恢复后缓存重新生效。
- `/metrics` 保留工单 01 的 4 个 Gauge，新增 4 个 Counter（prometheus_client 0.27 的实际样本名带 `_total` 后缀）：
  - `cache_hits_total`：缓存命中次数
  - `cache_misses_total`：缓存未命中（需要回源）次数
  - `cache_invalidations_total`：写后成功删除缓存 key 的次数（失败不计入，改计入 `cache_fallback_errors_total`）
  - `cache_fallback_errors_total`：Redis 读/写/删缓存异常而回源或降级的总次数

### 配置与文件清单

`app/core/config.py` 新增 `RedisSettings`（`REDIS_ENABLED`、`REDIS_URL`、`REDIS_PASSWORD`、`REDIS_CONNECT_TIMEOUT`、`REDIS_TIMEOUT`、`REDIS_TTL_PRODUCT`、`REDIS_TTL_THREAD`、`REDIS_TTL_EMPTY`、`REDIS_TTL_JITTER`）；`deploy/docker-compose.yml` 仅新增带 healthcheck 的 `redis:7-alpine` 服务（未动 postgres 卷）；`agent-service/pyproject.toml` 与 `agent-service/uv.lock` 仅新增 `redis>=8.2.1`（11 行锁差异，保留其余包原有镜像源，不改默认 index URL）。

改动文件：
- `agent-service/app/infra/redis.py`（新建）
- `agent-service/app/infra/metrics.py`（仅追加 4 Counter）
- `agent-service/app/core/config.py`（仅新增 RedisSettings）
- `agent-service/app/main.py`（仅 lifespan finally 关闭 Redis）
- `agent-service/app/modules/product/router.py`
- `agent-service/app/modules/chat_thread/router.py`、`agent-service/app/modules/chat_thread/service.py`
- `deploy/docker-compose.yml`（仓库根）
- `agent-service/pyproject.toml`、`agent-service/uv.lock`
- `agent-service/tests/test_redis_cache.py`（新建，11 个用例）

### 测试与验证

命令（在 `agent-service` 下执行，代理 `127.0.0.1:7890`）：
- `uv lock --check --index https://pypi.org/simple/` → Resolved 150 packages
- `uv sync --frozen --index https://pypi.org/simple/` → Checked 143 packages
- `.venv\Scripts\python.exe -m pytest -q tests` → **44 passed, 1 deselected**（含 11 个真实 Redis Testcontainers 缓存用例；合并工单 03 后全量复测通过）

Redis 测试方式：`tests/test_redis_cache.py` 通过 `testcontainers.community.redis.RedisContainer("redis:7-alpine")` 启动随机端口真实容器，支持 `TEST_REDIS_URL` 直连外部 Redis；每用例前 `flushdb` 隔离，`atexit` 停止容器，异步 client 每次关闭。资源不可用场景用 `redis://127.0.0.1:1/0` 触发真实连接超时。

### 风险

- 测试侧 `tests/conftest.py` 的外层事务未提交，写后失效用例用 `allow_nested_begin` 让 `session.begin()` 复用外层事务并在退出时 flush，以验证缓存语义；真实生产事务提交边界由 `service.py` 中 `cache_delete` 位于 `async with self.session.begin()` 之后保证，未使用独立已提交 DB 连接做端到端测试。（**Review 修复补充**：该限制已消除，见文末「Review 修复补充」的真实 commit/rollback 集成用例。）
- `redis` 包解析走 pypi.org（清华源在本机 403），`uv.lock` 中仅 `redis` 条目的 `source` 为 pypi.org，其余包仍为清华源；两者哈希一致，已通过 `uv lock --check` 与 `uv sync --frozen`。

### Review 修复补充

- 缓存命中反序列化失败（`pydantic.ValidationError`）现记 `cache_fallback_errors`、WARN 日志（不打印 payload）、删除坏 key 并回源覆盖写回，不再返回 500；`product_catalog_key` / `thread_list_key` 统一读写两端 key，缓存读取下沉到 `ProductService` / `ChatThreadService`。
- 原「未使用独立已提交 DB 连接做端到端测试」的限制已消除：`tests/test_redis_cache.py` 新增真实 commit/rollback 集成用例（`committed_env`），覆盖写库提交后删缓存、删缓存失败仅告警而数据已落库、写库失败回滚保留旧缓存。
- 直接 DB 请求量已由 `postgres:16` + `pg_stat_statements` 补测：同参数 30 用户/45s 下开缓存相对关缓存业务 SELECT 调用数 5607→2332（-3275，-58.41%），全部 SQL 调用数 29787→13404（-55.00%），证据见 `benchmarks/db-request-reduction-summary.json`。
