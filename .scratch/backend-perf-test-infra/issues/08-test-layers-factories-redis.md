# 08: 测试分层、数据工厂与 Testcontainers Redis

**What to build:** 在优化模块完成后整理测试体系：按 unit、integration、perf 标记分层并默认排除 perf；把重复造数逻辑收敛为可复用的测试数据工厂；把 Testcontainers 从仅 PostgreSQL 扩展为 PostgreSQL + Redis，数据库通过迁移初始化，同时保持既有行为覆盖不丢失。

**Blocked by:** 07（优化前后基准报告与最终基线结果）

**Status:** resolved

- [x] pytest 配置提供 `unit`、`integration`、`perf` 三类标记；PR 默认运行排除 perf 的功能测试集合，单独命令可按标记运行任一层；所有既有与新增测试完成合适标记。
- [x] 提供可复用的数据工厂或 fixture，用于创建用户、产品、会话线程、理赔记录与转人工工单；造数遵循约束并随测试事务回滚，现有测试中重复的造数代码迁移到工厂。
- [x] 测试容器同时提供 PostgreSQL 16 与 Redis；PostgreSQL 通过 Alembic 迁移初始化；没有 Docker 时允许分别用环境变量指定外部 PostgreSQL 与 Redis 地址。
- [x] 现有 17 个集成用例与优化模块新增测试的行为覆盖全部保留并通过；测试仍可离线重复运行，不访问真实模型与外网。
- [x] CI 中功能测试可以正常启动迁移后的 PostgreSQL 与 Redis 容器并通过，不依赖手动预置数据库或缓存。

## Answer

### 改动清单
- `agent-service/tests/conftest.py`：保留 `_rag_stub` 与 PG16 Alembic 初始化顺序；新增 `_start_redis_container()`（优先 `TEST_REDIS_URL`，否则 Testcontainers `redis:7-alpine`，`atexit` + `_stop_container` 屏蔽 urllib3 DEBUG 日志）、模块常量 `REDIS_TEST_URL`、session 级 `redis_url` fixture、`factories` fixture；`chat_thread` fixture 改用工厂。
- `agent-service/tests/factories.py`（新增）：`create_user / create_product / create_chat_thread / create_claim / create_handoff_ticket`，全部仅使用 `db_session` 并 `flush` 不 `commit`；唯一字段用递增计数 + 短 uuid 后缀，外键 `user_id` 缺省自动建父用户，状态/枚举取合法值。
- `agent-service/tests/test_factories.py`（新增，integration）：验证默认值满足约束、关键字覆盖与父用户自动创建、同事务可见而其他连接不可见、跨用例回滚无残留。
- 造数迁移：`agent-service/tests/test_candidates_query.py`、`agent-service/tests/test_claims_query.py`、`agent-service/tests/test_handoff_ticket.py`（以及 conftest 的 `chat_thread`）；`test_sse_short_session.py` 的独立小池提交造数与 `test_synthetic_data.py` 的批量脚本造数按原有隔离设计保留。所有原业务断言、边界场景与覆盖强度均未删减。
- `agent-service/tests/test_redis_cache.py`：删除本地容器启动逻辑，改复用 conftest 的 `redis_url`。
- 标记分层：全部既有与新增测试补齐 `pytestmark = pytest.mark.unit|integration`（perf 用例 `tests/test_sse_concurrency_perf.py` 的 `@pytest.mark.perf` 保留）；`pyproject.toml` 的 `addopts = "-m 'not perf'"` 与 markers 未改。
- `agent-service/tests/test_candidates_api.py`（新增，integration，spec L165）：通过 `/api/v1/products/candidates` HTTP 接口跑与 Repository oracle 一致的参数矩阵（含 `categories=[]` → 422），并用 `_QueryCounter` 断言每个请求 `products` 表固定 1 条 SELECT。
- `agent-service/tests/test_explain_indexes.py`（新增，integration，spec L168）：在测试事务内用 `generate_series` 生成 100 用户 × 200 理赔（共 20,000 行）与 4,000 条在售产品，执行 `ANALYZE` 后对理赔按用户+时间排序和候选产品查询跑 `EXPLAIN`，按真实规划器计划断言命中 `idx_claims_user_submitted` 与 `idx_products_active_candidates` 且无 `Seq Scan`；未关闭任何扫描方式，数据随事务回滚。
- `.github/workflows/ci.yml`：更新 job 名称与注释说明 PG16 + Redis 容器自举，运行命令仍为 `uv run pytest -q tests`（默认排除 perf）。

### 覆盖保留与实测数量
命令统一在 `E:\sureguard-worktrees\08-test-layers\agent-service` 使用 `E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest` 执行：
- 默认 `pytest -q tests`：**62 passed, 1 deselected**（基线 56 + 工厂 4 + L165 1 + L168 1）。
- `pytest -q -m unit tests`：**9 passed, 54 deselected**。
- `pytest -q -m integration tests`：**53 passed, 10 deselected**（9 unit + 1 perf 被排除）。
- `pytest -q --collect-only -m perf tests`：**1/63 tests collected, 62 deselected**。

### 验证与限制
- `docker ps` 确认无本次残留 Testcontainers 容器；`git status --short` 无 `.env` 或临时文件；`git merge --no-ff feat/perf-optimization` 执行结果为 `Already up to date`（本分支已基于 `e1262f5` 最新集成分支）。
- 本地默认 `pytest -q tests` 已通过并自举 PG16 + Redis 容器；**未推送，远端 CI 未执行**。
- 提交哈希：`49128dd`（标记与 conftest Redis 收口）、`17c6a97`（工厂与造数迁移）、`ba93958`（L165/L168 集成测试）、关单文档提交见本分支最新提交；此前领单提交 `c3e579f`。

### Review 修复补充

- `tests/conftest.py` 的 PG/Redis 容器启动与迁移已改为惰性 session fixture：`pytest -m unit -q` 现 35 passed，**在 `DOCKER_HOST=tcp://127.0.0.1:9`（Docker 不可达）下同样 35 passed**，不再依赖 Docker；集成测试首次请求 `db_session`/`client`/`redis_url` 时才启动容器并通过 `AsyncSessionFactory.configure(bind=...)` 重绑。
- `pytest -q -m integration tests` 现 58 passed；`pytest -q tests` 现 93 passed, 1 deselected；覆盖率 ≥73% 门禁通过。README 中「`-m unit` 仍需 Docker」的过时表述已更新。
