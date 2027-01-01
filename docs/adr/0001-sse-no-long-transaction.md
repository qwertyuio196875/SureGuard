# 0001: SSE 对话请求不持有数据库事务

- **状态**：已采纳（2027-01-01，工单 03 实施并验证）
- **相关术语**：[会话边界](../../GLOSSARY.md#会话边界-session-boundary)、[会话工厂](../../GLOSSARY.md#会话工厂-session-factory)、[会话线程](../../GLOSSARY.md#会话线程-chat-thread)、[状态快照](../../GLOSSARY.md#状态快照-checkpoint)

## 背景

优化前 `POST /api/v1/chat` 通过 `Depends(get_session)` 取得请求级 `AsyncSession`，该会话直接注入 `AgentContext.session` 并传给 LangGraph 各节点，同时 Checkpointer 也复用该连接。SSE 响应在异步生成器中持续推流，期间这条数据库连接/事务一直被占用；在连接池上限较小（如 `pool_size=2, max_overflow=0`）时，16 条并发长流只有 2 条能拿到连接，其余 14 条等待连接池超时失败，实测完成 2 / 失败 14 / 池超时 14 / 峰值活跃流 2（`benchmarks/results/before/sse_concurrency.json`）。

## 决策

1. 对话路由不再依赖请求级 `AsyncSession`：`agent-service/app/modules/chat/router.py` 的 `get_chat_service` 改为注入 `Depends(get_session_factory)` 构造 `ChatService(session_factory, agent)`。
2. `agent-service/app/modules/chat/service.py` 的 `chat_stream` 在推流前以 `async with self.session_factory() as session:` 开启短会话，调用 `ChatThreadRepository(session).required_owner(user_id, request.thread_id)` 完成[会话边界](#会话边界)内的归属校验，离开 `async with` 立即归还连接；随后构造携带 `session_factory` 而非 `session` 的 `AgentContext`，SSE 生成器本身不持有数据库会话或事务，并用 `active_sse_streams` 仪表统计活跃流。
3. 节点按需自开短会话：`claim_node` 在 `async with ctx.session_factory() as session:` 内只读查询；`human_handoff_node` 在 `async with ctx.session_factory() as session, session.begin():` 内显式提交，失败时 `logger.exception` 并返回友好提示，不把异常透传到流中。
4. `agent-service/app/infra/database.py` 保留 `get_session_factory()` 返回全局 `AsyncSessionFactory`；`get_session` 标记废弃但保留为兼容接口，其他非流式接口继续使用请求级会话依赖，不在本次范围。Checkpointer 仍使用 `agent-service/app/infra/checkpointer.py` 的独立连接池。

## 原因（含备选方案权衡）

- **选用会话工厂 + 节点短会话**：连接只在真正读写数据库时占用，物理 streams 数与 DB 连接数解耦；同时工厂可注入，测试用 `tests/conftest.py` 的 `session_factory` fixture（带 `join_transaction_mode="create_savepoint"`）让节点短事务加入外层测试事务，既跑真实代码路径又保证测试结束回滚、数据零污染。
- **备选 A：扩大连接池**：治标不治本，并发流数继续受池大小限制，且长事务会随流时长累积占用，资源成本随并发线性增长。
- **备选 B：整个流保持一个连接但关闭事务（autocommit）**：仍占用连接，无法解决池耗尽，且节点间的读写缺乏清晰事务边界。
- **备选 C：为每个节点新建独立引擎/连接**：绕过池管理，连接数不可控，且破坏测试的回滚接缝。

## 后果

- **收益**：相同的 16 并发 / 池 `2+0` / 池超时 2.0s / chunk 0.25s×8 参数下，优化后完成 16、失败 0、池超时 0、`/metrics` 峰值检出连接 2、峰值溢出 0、峰值活跃流 16，耗时约 2.229s（`benchmarks/results/after/sse_concurrency.json`；`after_cache_off` 同）。缓存开/关对 SSE 场景无影响。
- **代价**：`AgentContext.session` 改为 `session_factory` 属于测试接缝的破坏性变更，直接构造旧上下文字段的测试需迁移（工单 03 已迁移全部相关用例）；节点内多次短会话不再共享同一个 ORM 身份映射，跨节点的延迟加载不能在会话间复用。
- **风险**：节点内显式 `session.begin()` 的事务边界需靠测试与评审守住，避免重新出现长事务；`/metrics` 的 `active_sse_streams` 为进程内仪表，多 worker 部署需按实例聚合。

## 实施调整与现状核实

- 工单 03 实施中用 `join_transaction_mode="create_savepoint"` 让节点的 `commit()` 在测试中变为 SAVEPOINT，保留外层回滚语义；新增 `agent-service/tests/test_sse_short_session.py` 专门验证 SSE 期间不占用请求级会话，配合 `test_sse_concurrency.py`、`test_sse_concurrency_perf.py`（-m perf）覆盖并发行为。
- 保留 `get_session` 兼容接口但标为废弃；外部调用方若有直接构造 `AgentContext(session=...)` 的代码需迁移，本次仓库内已全部迁移。
- 现状核实：`agent-service/app/modules/chat/router.py`、`service.py`、`agent-service/app/agents/orchestrator.py` 与 `benchmarks/results/after/sse_concurrency.json` 与上述决策一致。
