"""聊天 SSE 端点的测试接缝。

后续切片（trace / 理赔查询 / 转人工）都复用这里的三个 fixture：
- db_session：外层事务 + 结束回滚，测试写入不落库；
- client：走真实路由/依赖注入的 ASGI HTTP 客户端，模型层被 FakeStreamAgent 顶掉；
- chat_thread：事务内的测试会话数据，满足路由的归属校验。

注意：不运行 app 的 lifespan（不 init_checkpointer、不 init_insurance_agent），
启动接缝只依赖 Postgres 可连，模型调用全部走 mock。
"""
import os

# app-service/.env 里 DB_HOST=192.168.150.101 不可达；pydantic-settings 中
# 进程环境变量优先于 env_file，且 engine 在 app.infra.database 导入时就创建，
# 必须在导入任何 app 模块之前覆盖。不动 .env。
os.environ["DB_HOST"] = "localhost"

import json  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

# app/rag/__init__.py 在导入时就建 Milvus 连接，而 app.main 的导入链
# （agents.tools -> app.rag.models）会触发它——真实服务部署环境有 Milvus，
# 测试接缝没有也不需要 RAG：用桩模块顶掉 app.rag 包本体，
# __path__ 指回真实目录，子模块（如 app.rag.models 的 ParentChunk）照常真实导入。
_rag_stub = types.ModuleType("app.rag")
_rag_stub.__path__ = [str(Path(__file__).resolve().parents[1] / "app" / "rag")]
_rag_stub.retriever = None  # 仅被 tools 的函数体内引用，冒烟不触发；切片可按需替换 fake
_rag_stub.close_rag = lambda: None  # 仅 lifespan 关闭时引用，接缝不跑 lifespan
sys.modules["app.rag"] = _rag_stub

from app.infra.database import engine, get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.modules.chat_thread.models import ChatThread  # noqa: E402

# 测试专用 user_id，避开 users 表真实主键，防止与手工数据撞号
TEST_USER_ID = 900_000_001


class FakeStreamAgent:
    """顶替编译后的 LangGraph 图（app.state.agent）。

    调用约定与真实 Pregel.astream_events(version="v3") 一致：
    普通方法返回一个既可 await 又可 async 迭代的对象，
    事件形状与 ChatService 消费的 messages 事件相同
    （method / params.data，data 元素带 delta.text），
    因此 service 层代码一行不用改，也不碰真实模型和网络。

    workflow 非空时按真实图的事件顺序补发顶层 values 快照
    （首个在路由前、无 active_workflow；末个带本轮路由结果），
    供执行轨迹切片断言；默认 None 与工单 01 冒烟行为完全一致。
    """

    def __init__(self, chunks=("你好，", "这是 fake agent 的回复。"), workflow=None,
                 trace_actions=None):
        self.chunks = chunks
        self.workflow = workflow
        # 工单03：模拟节点写入图状态的执行动作，None 时事件形状与工单02完全一致
        self.trace_actions = trace_actions
        # 记录每次调用的入参，供后续切片断言 input/config
        self.calls: list[dict] = []

    def astream_events(self, _input, config, **kwargs):
        self.calls.append({"input": _input, "config": config, **kwargs})
        events = [
            # 真实流的首个 values 事件是输入状态快照，路由结果尚未产生
            {"method": "values", "params": {"namespace": [], "data": {}}},
        ]
        events += [
            {"method": "messages", "params": {"data": [{"delta": {"text": text}}]}}
            for text in self.chunks
        ]
        if self.workflow:
            snapshot = {"active_workflow": self.workflow}
            if self.trace_actions is not None:
                snapshot["trace_actions"] = self.trace_actions
            events.append({
                "method": "values",
                "params": {"namespace": [], "data": snapshot},
            })
        return _FakeRunStream(events)


class _FakeRunStream:
    """模拟 AsyncGraphRunStream：await 得到自身，再作为异步事件源被迭代。"""

    def __init__(self, events):
        self._events = events

    def __await__(self):
        async def _resolve():
            return self
        return _resolve().__await__()

    def __aiter__(self) -> AsyncIterator[dict]:
        async def _gen() -> AsyncIterator[dict]:
            for event in self._events:
                yield event
        return _gen()


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """整条测试包在一个未提交的外层事务里，结束时无条件回滚。

    session 绑定到已 begin 的 connection：被测代码即使调用
    session.commit() 也只释放 SAVEPOINT，外层回滚后不留任何数据。
    """
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            expire_on_commit=False,
            autoflush=False,
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest_asyncio.fixture
async def chat_thread(db_session: AsyncSession) -> ChatThread:
    """事务内创建一条属于 TEST_USER_ID 的会话，满足路由归属校验。"""
    thread = ChatThread(user_id=TEST_USER_ID, title="[pytest] 接缝冒烟会话")
    db_session.add(thread)
    await db_session.flush()  # 拿到主键，但不提交
    return thread


@pytest_asyncio.fixture
async def fake_agent() -> FakeStreamAgent:
    """暴露 fake agent，供断言调用入参（如后续切片的 config/trace 字段）。"""
    return FakeStreamAgent()


@pytest_asyncio.fixture
async def client(
    db_session: AsyncSession,
    chat_thread: ChatThread,
    fake_agent: FakeStreamAgent,
) -> AsyncIterator[AsyncClient]:
    """驱动 SSE 端点的 HTTP 客户端。

    - get_session 依赖被替换为事务内的同一个 session，
      读己方写入（chat_thread）在同事务内直接可见；
    - app.state.agent 被替换为 fake_agent，lifespan 不执行。
    """
    async def override_get_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.state.agent = fake_agent
    app.dependency_overrides[get_session] = override_get_session
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        if hasattr(app.state, "agent"):
            del app.state.agent


async def parse_sse(response) -> list[dict]:
    """把 SSE 响应体逐行解析成 {event, data} 列表。

    FastAPI 的 ServerSentEvent 会把 data 做 JSON 序列化
    （纯字符串也会带引号，如 "END"），这里统一解码回 Python 值，
    非 JSON 内容按原样返回。
    """
    events: list[dict] = []
    current: dict[str, object] = {}
    async for line in response.aiter_lines():
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith("event:"):
            current["event"] = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            raw = line.removeprefix("data:").strip()
            try:
                current["data"] = json.loads(raw)
            except json.JSONDecodeError:
                current["data"] = raw
    if current:
        events.append(current)
    return events
