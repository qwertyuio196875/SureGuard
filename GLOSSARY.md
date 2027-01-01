# 术语表（GLOSSARY）

本文件是仓库内业务概念与工程术语的单一参照，供 README、ADR、代码评审与新人上手共同使用。文中代码路径均相对仓库根目录；如与代码现状冲突，以代码为准并同步更新本表。

## 业务术语

### 会话线程（Chat Thread）

用户与智能顾问之间的一段连续对话，对应 PostgreSQL 表 `chat_threads` 与模型 `agent-service/app/modules/chat_thread/models.py` 的 `ChatThread`。主键为 UUID，`user_id` 标识归属，另有 `title` 与时间戳；增删改为 `GET / POST / PATCH / DELETE /api/v1/chat-threads`，消息正文不由本表保存，而随[状态快照](#状态快照-checkpoint)持久化。对话请求通过 `x-user-id` 请求头与 `ChatThreadRepository.required_owner` 做归属校验，用户只能访问自己的会话线程。会话线程标识同时作为 LangGraph 的 `thread_id`，与 `handoff_tickets.thread_id` 取值一致（`handoff_tickets` 不建外键）。

### 候选产品（Candidate Products）

保险顾问节点用于推荐的结构化产品集合，由 `GET /api/v1/products/candidates` 提供，实现见 `agent-service/app/modules/product/repository.py:36-83` 的 `ProductRepository.find_candidates`。按 `categories` 列表筛选 `status='active'` 的产品，在每个险种分区内按 `min_premium ASC NULLS LAST, id ASC` 排序，用 `row_number()` 窗口函数每类最多取 `limit_per_category`（默认 5），可选的 `premium_min` 以严格小于过滤 `min_premium`；返回顺序遵循请求中 `categories` 的首次出现顺序。该接口为固定 1 条 SQL，区别于按 `category` 过滤的全量[产品目录](#产品目录-product-catalog) `GET /api/v1/products`，且**未接入缓存**。

### 理赔记录（Claim）

用户的理赔案件，对应 `claims` 表与 `agent-service/app/modules/claims/models.py` 的 `Claim`（`claim_number`、`claim_type`、`amount`、`description`、`status`、`submitted_at` 等）。按 `user_id` 强隔离查询，按 `submitted_at DESC, id ASC` 排序，仅返回当前请求用户本人数据；业务时间用 `submitted_at`，无 `created_at`。支撑该排序的索引为 `0002_query_indexes` 新增的 `idx_claims_user_submitted`（替换旧 `idx_claims_user`）。

### 转人工工单（Handoff Ticket）

当意图路由判定需要人工介入时落库的工单，对应 `handoff_tickets` 表与 `agent-service/app/modules/handoff/models.py` 的 `HandoffTicket`。含唯一受理编号 `ticket_no`（`HT-<YYYYMMDD>-<8位hex>`）、`user_id`、`thread_id`、`summary` 与状态 `status`（默认 `pending`，预留 `processing / closed`）。创建在短数据库事务内完成，异常时回滚并向用户返回友好提示；工单状态流转与坐席端查询不在当前范围。

### 状态快照（Checkpoint）

LangGraph 在某轮对话节点执行后保存的图状态快照，由 `AsyncPostgresSaver`（`agent-service/app/infra/checkpointer.py:24-35` 的 `init_checkpointer`）写入 PostgreSQL 的 `checkpoints*` 系列表。它保存多轮对话消息与工作流状态，与只保存元数据的[会话线程](#会话线程-chat-thread)不同；删除会话线程时由 `ChatThreadService.remove` 调用 `checkpointer.adelete_thread` 一并清理。Checkpointer 使用独立连接池，由 `init_checkpointer` 建表并管理，**不属于 Alembic 迁移管理范围**。

### 产品目录（Product Catalog）

`GET /api/v1/products` 返回的产品列表，可按 `category` 过滤，是[缓存 key 规范](#缓存-key-规范)中 `product:catalog:all` / `product:catalog:{category}` 的数据来源。当前产品目录只读，无写接口。

## 工程术语

### 会话边界（Session Boundary）

一次数据库会话（`AsyncSession`）从开启到关闭的生命周期范围，也是连接占用的范围。本方案将对话请求的边界收窄为：[会话工厂](#会话工厂-session-factory)在 SSE 推流前开启短会话，完成[会话线程](#会话线程-chat-thread)归属校验后立即离开 `async with` 并归还连接；SSE 生成器与 `AgentContext` 不持有该会话。流式期间仅当 Agent 节点确实需要读写数据库时，才通过 `async with ctx.session_factory() as session` 开启新的短会话（如 `claim_node` 只读查询、`human_handoff_node` 显式事务提交），用完即释放。因此 **SSE 对话请求不持有数据库事务**，也不存在跨整个流持有一条连接的情况；`active_sse_streams` 仪表单独统计活跃流数。

### 会话工厂（Session Factory）

可注入的 `async_sessionmaker[AsyncSession]` 实例，生产实现为 `agent-service/app/infra/database.py` 中的全局 `AsyncSessionFactory`，经 FastAPI 依赖 `get_session_factory()` 提供给 `ChatService` 并写入 `AgentContext.session_factory`（见 `agent-service/app/modules/chat/router.py:14-35`、`agent-service/app/modules/chat/service.py:21-95`、`agent-service/app/agents/schemas.py`）。测试通过 `tests/conftest.py` 的 `session_factory` fixture 覆盖该依赖，使节点短会话加入外层测试事务并随测试回滚，从而兼顾真实代码路径与数据零污染。**语境区分**：本术语专指数据库会话工厂；`agent-service/tests/factories.py` 中的 `create_user` / `create_product` / `create_chat_thread` / `create_claim` / `create_handoff_ticket` 是「测试数据工厂」，用于构造测试记录，二者不是同一概念。

### 缓存 key 规范（Cache Key Convention）

遵循 `业务:实体:标识` 的统一命名，无额外命名空间前缀，全部经 `agent-service/app/infra/redis.py` 的 `cache_get_or_load` / `cache_delete` 操作。当前共 3 类：

| Key | 业务含义 | 初始 TTL | 空结果 TTL |
| --- | --- | ---: | ---: |
| `product:catalog:all` | 全部产品目录 | `REDIS_TTL_PRODUCT=300`s | `REDIS_TTL_EMPTY=30`s |
| `product:catalog:{category}` | 指定险种产品目录 | `REDIS_TTL_PRODUCT=300`s | `REDIS_TTL_EMPTY=30`s |
| `chat_thread:list:{user_id}` | 指定用户的会话线程列表 | `REDIS_TTL_THREAD=60`s | `REDIS_TTL_EMPTY=30`s |

实际写入 TTL 会叠加 `0–REDIS_TTL_JITTER`（默认 0.2，即 0–20%）随机抖动以防集中失效，空结果使用更短的 `ttl_empty` 防缓存穿透。配置项见 `agent-service/app/core/config.py:81-91` 的 `RedisSettings`。`/api/v1/products/candidates` 与 `/api/v1/chat-threads/{id}/messages` **不在缓存范围内**。详见 [ADR 0002](docs/adr/0002-redis-cache-aside.md)。

### Cache-Aside（旁路缓存）

读路径先查 Redis，命中即返回；未命中回源数据库，将结果序列化后以 `SET key value EX ttl` 原子写回缓存再返回；写路径在数据库事务提交成功后删除对应精确 key。Redis 未启用（`REDIS_ENABLED=false`）或读/写/删抛 `RedisError` / `OSError` / `asyncio.TimeoutError` 时，只记 WARN 与 `cache_fallback_errors_total` 并回源数据库，不阻断业务；缓存响应通过 `TypeAdapter.dump_json` / `validate_json` 序列化，与 ORM 实例解耦。产品目录当前无写接口，因此未来新增写接口时必须同步删除 `product:catalog:*` 对应 key；会话线程新增/重命名/删除后删 `chat_thread:list:{user_id}`。

### Alembic Baseline（基线迁移）

`agent-service/alembic/versions/0001_baseline.py` 的 revision `0001_baseline`，按 01→02→03 顺序直接执行 `deploy/postgres/init/` 下三个 SQL 文件（表结构、约束、演示数据与索引的唯一事实源，不复制 SQL）。`deploy/docker-compose.yml` 与测试/压测脚本均已移除 `/docker-entrypoint-initdb.d` 挂载，统一执行 `alembic upgrade head`；已按旧 init SQL 建表但无 `alembic_version` 的旧库需先 `alembic stamp 0001_baseline` 再 `upgrade head`。索引变更由 `0002_query_indexes` 增量管理。详见 [ADR 0003](docs/adr/0003-alembic-query-indexes.md)。

### 性能基线比较（Performance Baseline Comparison）

以 `benchmarks/perf-baseline.json`（源自优化后实测 `benchmarks/results/after/locust_summary.json`）为基准，用 `agent-service/scripts/compare_perf.py` 对新一轮结果逐端点比较 `error_rate` 与 p50/p95/p99；延迟上限 `max(基线 × 1.7, 基线 + 4.0ms)`，错误率上限 `基线 + 0.01`（0–1 比率，即 1 个百分点），RPS 仅作参考。通过退出码 `0`、回归超限 `1`、输入缺失/损坏 `2`。作为手动与定时（UTC 每日 03:17）任务运行，不阻塞 PR。详见 [ADR 0004](docs/adr/0004-baseline-perf-regression.md)。

## 相关文档

- [README.md](README.md)：本地部署、Redis、Alembic、测试分层与性能基准章节
- [docs/adr/0001-sse-no-long-transaction.md](docs/adr/0001-sse-no-long-transaction.md)：SSE 对话请求不持有数据库事务
- [docs/adr/0002-redis-cache-aside.md](docs/adr/0002-redis-cache-aside.md)：热点读 Redis Cache-Aside 与写后删缓存
- [docs/adr/0003-alembic-query-indexes.md](docs/adr/0003-alembic-query-indexes.md)：查询索引变更由 Alembic 版本化管理
- [docs/adr/0004-baseline-perf-regression.md](docs/adr/0004-baseline-perf-regression.md)：性能回归采用基线比较且不阻塞 PR
