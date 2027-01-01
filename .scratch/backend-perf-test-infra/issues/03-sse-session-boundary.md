# 03: 流式对话不持有数据库连接与节点短事务

**What to build:** 改造 SSE 对话链路，使请求在开始推流前完成会话线程归属校验并释放数据库连接；Agent 节点需要访问数据库时各自在短事务内完成并显式提交；同时保持所有对话外部行为不变，并用并发回归测试证明慢流不再耗尽连接池。

**Blocked by:** 02（压测脚本与优化前基线采集）

**Status:** resolved

- [x] 对话请求校验会话线程归属后立即释放数据库连接，SSE 流生成期间不再持有请求级数据库会话；流进行中即使并发流数量达到或超过连接池基础容量，其他请求仍能取得连接，不出现连接池等待超时。
- [x] 会话工厂以可注入方式提供给对话服务与 Agent 运行期上下文；生产环境每次使用全局异步会话工厂开启短会话，测试环境可注入绑定在测试事务上的会话工厂，使节点短事务仍随测试回滚。
- [x] 理赔查询节点在短会话中只读查询本人理赔记录；转人工节点在短事务内创建工单并显式提交，失败时回滚、记录日志并返回用户友好的失败提示；不再存在依赖共享会话的隐式提交。
- [x] 现有 SSE 事件序列、消息内容、执行轨迹与错误提示保持不变；前端无需改动；非流式接口继续使用原有会话方式，Checkpointer 保持不变。
- [x] 关联测试同步更新：依赖“服务与节点共用同一个会话对象”的内部断言改为外部行为断言；覆盖慢流并发无连接池超时、流期间连接可用、越权拒绝、理赔隔离与排序、工单成功落库、失败无残留、流结束后活跃流指标回落。
- [x] 02 的 SSE 并发脚本在改造后能够全部完成且不出现连接池超时，脚本与功能测试均通过。

## Answer

### 改了什么 / 为什么

优化前 `/api/v1/chat` 经由 `Depends(get_session)` 持有请求级 `AsyncSession` 直到 SSE 生成器结束；该会话又被 `AgentContext.session` 传给 LangGraph 节点，导致每条慢流至少长期占用一个数据库连接，16 并发 + 2 连接池时 14 条因等待连接超时失败。改造把数据库的占用收敛到「推流前的归属校验」与「节点内部的短会话」两处：

- `agent-service/app/modules/chat/router.py`：`get_chat_service` 改为注入 `Depends(get_session_factory)`，构造 `ChatService(session_factory, agent)`，不再请求级持有 `AsyncSession`。
- `agent-service/app/modules/chat/service.py`：`chat_stream` 在 `async with self.session_factory() as session:` 内调用 `ChatThreadRepository(session).required_owner(user_id, request.thread_id)` 做归属校验，离开 `async with` 立即归还连接；`AgentContext` 改传 `session_factory`；`active_sse_streams` 与 SSE 事件序列、错误分支完全保留。
- `agent-service/app/infra/database.py`：新增 FastAPI 依赖 `get_session_factory()` 返回全局 `AsyncSessionFactory`；`get_session` 与其他行为未变，非流式接口继续沿用原会话方式。
- `agent-service/app/agents/schemas.py`：`AgentContext.session: AsyncSession` → `session_factory: async_sessionmaker[AsyncSession]`（沿用现有 `context_schema` 注入通道，与现有代码最贴合，不引入新机制）。
- `agent-service/app/agents/orchestrator.py`：`claim_node` 用 `async with ctx.session_factory() as session:` 只读查询本人理赔；`human_handoff_node` 用 `async with ctx.session_factory() as session, session.begin():` 建单并显式提交，异常由上下文自动回滚、保留原有 `logger.exception` 与用户友好提示及执行轨迹，不再依赖共享会话隐式提交。Checkpointer 未动。

### 关键接缝设计

- 生产：`Depends(get_session_factory)` → `ChatService.session_factory` → `AgentContext.session_factory`，各处按需 `async with ... as session` 开短会话，推流期间零请求级连接。
- 测试：`tests/conftest.py` **仅下半部分**新增 `session_factory` fixture，用 `async_sessionmaker(bind=db_session.bind, expire_on_commit=False, autoflush=False, join_transaction_mode="create_savepoint")`，把节点短事务的 `commit` 降级为 SAVEPOINT，随测试外层事务回滚；`client` fixture 的 `app.dependency_overrides` 同时覆盖 `get_session_factory`；`FakeStreamAgent` 新增 `chunk_delay` 慢速模式（顶部容器/DB 初始化 1-87 行未改）。
- 外部行为不变：SSE 事件名、消息内容、`additional_info` 轨迹、越权与节点失败的友好提示、前端调用均未改。

### 修改文件

- 生产：`agent-service/app/infra/database.py`、`agent-service/app/modules/chat/router.py`、`agent-service/app/modules/chat/service.py`、`agent-service/app/agents/schemas.py`、`agent-service/app/agents/orchestrator.py`
- 测试：`agent-service/tests/conftest.py`（仅下半部分）、`agent-service/tests/test_claims_query.py`、`agent-service/tests/test_handoff_ticket.py`、`agent-service/tests/test_sse_concurrency.py`、`agent-service/tests/test_sse_concurrency_perf.py`、新增 `agent-service/tests/test_sse_short_session.py`
- 结果：`benchmarks/results/after_03/sse_concurrency.json`、`benchmarks/results/sse_after_03.json`（未触碰 `benchmarks/results/before/`）
- 工单：本文件

### 验证命令与真实结果

工作目录 `E:\sureguard-worktrees\03-sse-session\agent-service`：

1. 全量默认测试：`.\.venv\Scripts\python.exe -m pytest -q tests --tb=short --show-capture=no` → **33 passed, 1 deselected**（基线 29 passed；新增 4 个短会话回归测试；末尾 testcontainers atexit 的 `ValueError: I/O operation on closed file` 为既有噪音）。
2. perf 标记：`.\.venv\Scripts\python.exe -m pytest -q -m perf tests --tb=short --show-capture=no` → **1 passed, 33 deselected**。
3. 03 专属 SSE 并发脚本（02 的脚本，独立 uvicorn + 隔离 postgres:16）：
   `.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after_03 --skip-locust --app-port 58102 --db-port 55433 --container-name sureguard-bench-pg-03 --sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2.0 --sse-chunk-delay 0.25 --sse-chunks 8`
   输出：`[SSE 并发] 并发=16 池=2+0 超时=2.0s | 完成=16 失败=0 池超时=0 请求超时=0 其他=0 | /metrics 峰值检出连接=2 溢出=0 活跃流=16 | 错误类型={} | 结果=...\benchmarks\results\after_03\sse_concurrency.json`，耗时 2.22s（优化前同参数：完成 2、失败 14、池超时 14）。
4. 合并检查：`git merge feat/perf-optimization` → `Already up to date.`（tip `a0896a2`），合并后复跑全量测试仍为 **33 passed, 1 deselected**。

新增测试覆盖：慢流 16/6 并发下小池无连接超时与峰值检出不超过池容量、慢流进行中其他请求与独立连接立刻可用、越权/不存在 thread 立即拒绝且不推流、理赔隔离与排序、工单成功落库、节点失败回滚无残留（独立连接与事务内短会话双重确认）、流结束后 `active_sse_streams` 回落。

### 遗留风险

- `AgentContext` 从 `session` 改为 `session_factory` 属于运行期上下文的内部契约变更；若有工单 03 范围外代码直接构造 `AgentContext(session=...)` 需同步（当前仓库已全量检索并迁移，测试全绿）。
- 测试接缝依赖 SQLAlchemy `join_transaction_mode="create_savepoint"` 将节点显式提交降级为 SAVEPOINT；仅用于测试，生产使用默认 `AsyncSessionFactory`。


### Review 修复补充

- `scripts/sse_concurrency.py` 现已正确覆盖路由实际依赖的 `get_session_factory`（`app.infra.database`），外部传入自定义 engine/session_factory 时真正生效；新增 `SSEProbeConfig` 收敛参数、采样异常具体捕获并计数、不再有 `except Exception: pass`。
- `app/modules/chat/service.py` 的 `chat_stream()` 与 `app/agents/orchestrator.py` 的 `claim_node()` 做纯提取重构至 ≤50 行，控制流、事务/会话边界与 SSE 事件顺序不变；`test_sse_short_session.py`、`test_sse_concurrency.py` 全绿。
