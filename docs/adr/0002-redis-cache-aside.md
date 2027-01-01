# 0002: 热点读采用 Redis Cache-Aside 与写后删缓存

- **状态**：已采纳（2027-01-01，工单 04 实施并验证）
- **相关术语**：[缓存 key 规范](../../GLOSSARY.md#缓存-key-规范-cache-key-convention)、[Cache-Aside](../../GLOSSARY.md#cache-aside旁路缓存)、[产品目录](../../GLOSSARY.md#产品目录-product-catalog)、[会话线程](../../GLOSSARY.md#会话线程-chat-thread)

## 背景

产品目录与用户会话列表是读写混合场景中的高频读接口，重复查询数据库带来不必要的序列化与 IO。需要引入一层进程外缓存以缩短被缓存接口的响应延迟，同时满足：所有 key 必须有 TTL 防永久泄漏、空结果不能反复打穿数据库、缓存故障不能影响业务可用性、写后不返回旧值、用户之间不串数据。

## 决策

1. 在 `agent-service/app/infra/redis.py` 实现 `redis.asyncio.Redis` 客户端（连接与读写超时默认 0.5s）、`cache_get_or_load(key, adapter, loader, *, ttl, empty_ttl=None)`（Cache-Aside 读取）与 `cache_delete(key)`（写后删精确 key）；应用 lifespan 结束时调用 `close_redis()`。
2. Key 遵循 `业务:实体:标识`，无额外命名空间前缀，全部带 TTL：

   | Key | 初始 TTL | 空结果 TTL |
   | --- | ---: | ---: |
   | `product:catalog:all`、`product:catalog:{category}` | `REDIS_TTL_PRODUCT=300`s | `REDIS_TTL_EMPTY=30`s |
   | `chat_thread:list:{user_id}` | `REDIS_TTL_THREAD=60`s | `REDIS_TTL_EMPTY=30`s |

   实际写入 TTL 为 `int(base * (1 + random.uniform(0, REDIS_TTL_JITTER)))`，默认 `ttl_jitter=0.2`（0–20% 抖动）；空列表/空结果用更短的 30s 防穿透，写缓存用 `SET key value EX ttl` 原子写入。配置见 `agent-service/app/core/config.py:81-91` 的 `RedisSettings`。
3. 缓存范围限定为 `GET /api/v1/products` 与 `GET /api/v1/chat-threads`；`GET /api/v1/products/candidates`（候选产品工具）与 `GET /api/v1/chat-threads/{id}/messages`（历史消息）**不缓存**。响应通过 `TypeAdapter(list[ProductResponse])` / `TypeAdapter(list[ChatThreadResponse])` 的 `dump_json` / `validate_json` 序列化，避免 ORM detached 实例与字段口径漂移；Pydantic 模型的时间字段按 ISO 格式保持与直连 DB 一致。
4. 写后删：`ChatThreadService` 的 `add` / `rename` / `remove` 在 `async with self.session.begin()` 数据库提交成功之后调用 `cache_delete(f"chat_thread:list:{user_id}")`，避免数据库回滚产生脏缓存，也不在事务未决时先删缓存。产品目录当前没有写接口，因此在 `agent-service/app/modules/product/router.py` 以注释约束未来新增写接口时同步删除 `product:catalog:*` 对应 key。
5. 降级与可观测：`REDIS_ENABLED=false` 或未配置 Redis 时直接回源；捕获 `RedisError` / `OSError` / `asyncio.TimeoutError`，只记 WARN 与计数器并回源（`cache_fallback_errors_total`），删除失败同样不阻断已成功的数据库写入。`agent-service/app/infra/metrics.py` 暴露 4 个 Prometheus Counter：`cache_hits_total`、`cache_misses_total`、`cache_invalidations_total`（仅成功删除）、`cache_fallback_errors_total`。

## 原因（含备选方案权衡）

- **选用 Cache-Aside**：读多写少且缓存失效逻辑简单，应用侧可控；写后删精确 key 避免并发读把旧值重新填回缓存（若先删缓存再写库，并发读可能把旧值重新写入）。
- **备选 A：Read/Write Through 由仓储层统一代理**：改动侵入所有读写路径，且当前仅两个读接口是热点，收益不抵复杂度。
- **备选 B：缓存 ORM 对象或完整 HTTP 响应**：前者受 SQLAlchemy 会话生命周期与懒加载影响，后者耦合路由与状态码，难以保证用户隔离 key 的正确性；Pydantic DTO JSON 在契约上更稳定。
- **备选 C：全接口缓存**：`/products/candidates` 依赖参数矩阵与窗口函数、`/{id}/messages` 依赖 Checkpointer 状态，缓存正确性与失效成本高，且核心收益来自 SQL 改写与索引而非 Redis。

## 后果

- **收益**（口径 B，同一优化后代码仅切换 `REDIS_ENABLED`，`benchmarks/comparison-report.md` 第 3 节）：30 用户 / spawn 10 / 45s 下 RPS 125.84→126.34、整体 p50 6→5ms、p95 12→12ms、p99 19→16ms、错误率均为 0.00%；窗口命中 3259 / 未命中 569（命中率 85.14%）、失效删除 957、回源错误 0。收益集中在被缓存接口：`GET /api/v1/products` p50/p95 6/11→3/7ms，`GET /api/v1/products?category=...` 5/11→3/6ms，`GET /api/v1/chat-threads` 5/11→4/9ms。
- **代价**：引入 Redis 依赖（`redis>=8.2.1`）与额外运维组件；TTL 内存在短暂旧值窗口（会话列表靠写后删消除，产品目录只读因此无此问题）；需维护序列化契约与 4 个指标。
- **风险与如实记录**：整体 p95 基本持平，因为压测包含未缓存的候选产品与写接口；PG `xact_commit` 增量在 Locust 窗口内为 1277→1320（+3.37%，未下降），该指标同时含 SELECT 自动提交与写事务，不能用来证明 Redis 减少了 DB 事务数。产品写后失效路径未实测（只读）；`/metrics` 计数器为进程内，多 worker 需按实例聚合。

## 实施调整与现状核实

- 工单 04 实施中确认产品目录只读，故把「写后删」约束落实为代码注释 + 未来写接口 checklist，而非制造假写接口；Redis 依赖从 pypi.org 解析以与 `uv.lock` 中 source 一致。
- 测试侧补充 `agent-service/tests/test_redis_cache.py`（11 个用例，用 `redis:7-alpine` Testcontainers 或 `TEST_REDIS_URL`），覆盖命中一致性、空结果短 TTL、TTL 抖动、用户隔离、写后删、写库失败不产生脏缓存、Redis 故障回源与恢复、缓存范围外接口无 key。
- 现状核实：`agent-service/app/infra/redis.py`、`app/core/config.py`、`app/modules/product/router.py`、`app/modules/chat_thread/router.py` 与 `service.py` 均与上述决策一致；`deploy/docker-compose.yml` 提供带 healthcheck 的 `redis` 服务。
