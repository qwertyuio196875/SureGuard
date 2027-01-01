"""工单 03：SSE 推流期间不持有请求级数据库会话的外部行为验证。"""
import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.integration
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.intent_router import router as intent_router
from app.agents.schemas import RouteResult
from app.infra.database import engine, get_session, get_session_factory
from app.infra.metrics import active_sse_streams
from app.main import app
from app.modules.chat_thread.models import ChatThread
from app.modules.handoff.models import HandoffTicket
from tests.conftest import TEST_USER_ID, FakeStreamAgent, parse_sse
from scripts.sse_concurrency import parse_metrics, run_sse_concurrency
from tests.test_sse_concurrency import _make_small_pool


async def test_slow_sse_streams_release_connections_under_small_pool():
    """1 连接小池下 6 条慢流全部完成，不出现连接池超时，活跃流回落为 0。"""
    engine, factory = await _make_small_pool(pool_size=1, pool_timeout=0.1)
    previous_override = app.dependency_overrides.get(get_session_factory)
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        result = await run_sse_concurrency(
            app=app,
            get_session_dependency=get_session,
            session_factory=factory,
            engine=engine,
            concurrency=6,
            chunk_delay_seconds=0.03,
            chunk_count=3,
            request_timeout_seconds=5.0,
            max_overflow=0,
            pool_timeout_seconds=0.1,
        )
        assert result.completed == 6, result.error_types
        assert result.failed == 0, result.error_types
        assert result.pool_timeout_failures == 0, result.error_types
        assert result.peak_db_pool_checked_out_connections <= 1
        assert result.peak_active_sse_streams >= 2

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as metrics_client:
            values = parse_metrics((await metrics_client.get("/metrics")).text)
        assert values["active_sse_streams"] == 0
        assert values["db_pool_checked_out_connections"] == 0
    finally:
        app.dependency_overrides.pop(get_session_factory, None)
        if previous_override is not None:
            app.dependency_overrides[get_session_factory] = previous_override
        await engine.dispose()


async def test_other_request_gets_connection_while_sse_stream_open(client):
    """慢流进行中，小池仍能立即提供连接给独立查询与其他接口。"""
    engine, factory = await _make_small_pool(pool_size=1, pool_timeout=0.2)
    slow_agent = FakeStreamAgent(
        chunks=("慢", "速", "推", "流"), chunk_delay=0.05
    )
    previous_override = app.dependency_overrides.get(get_session_factory)
    previous_agent = app.state.agent
    thread_id = str(uuid.uuid4())
    # 归属校验用短会话读库，因此需要一条已提交的会话
    async with factory() as session, session.begin():
        session.add(ChatThread(id=thread_id, user_id=TEST_USER_ID, title="[pytest] 长流连接测试"))

    app.dependency_overrides[get_session_factory] = lambda: factory
    app.state.agent = slow_agent
    try:
        stream_task = asyncio.create_task(
            client.post(
                "/api/v1/chat",
                json={"thread_id": thread_id, "message": "慢流"},
                headers={"x-user-id": str(TEST_USER_ID)},
            )
        )
        # 等首段事件产出，确保已进入推流阶段
        await asyncio.sleep(0.08)
        assert active_sse_streams._value.get() >= 1

        async with factory() as probe_session:
            await probe_session.execute(text("SELECT 1"))
        products_response = await client.get("/api/v1/products")
        assert products_response.status_code == 200
        assert engine.pool.checkedout() <= 1  # 仅可能是上面 probe 尚未释放的连接

        response = await asyncio.wait_for(stream_task, timeout=5.0)
        assert response.status_code == 200
        assert [e["event"] for e in await parse_sse(response)].count("done") == 1
        assert active_sse_streams._value.get() == 0
        assert engine.pool.checkedout() == 0
    finally:
        app.dependency_overrides.pop(get_session_factory, None)
        if previous_override is not None:
            app.dependency_overrides[get_session_factory] = previous_override
        app.state.agent = previous_agent
        async with factory() as session, session.begin():
            await session.execute(delete(ChatThread).where(ChatThread.id == thread_id))
        await engine.dispose()


async def test_ownership_rejection_does_not_start_stream(client, fake_agent, chat_thread):
    """他人会话与不存在的会话都立即拒绝，不推流、不增加活跃流。"""
    for target_thread_id, user_id in (
        (str(chat_thread.id), TEST_USER_ID + 1),
        (str(uuid.uuid4()), TEST_USER_ID),
    ):
        with pytest.raises(BaseExceptionGroup) as exc_info:
            await client.post(
                "/api/v1/chat",
                json={"thread_id": target_thread_id, "message": "越权"},
                headers={"x-user-id": str(user_id)},
            )
        assert any(type(e).__name__ == "ChatThreadNotFound" for e in exc_info.value.exceptions)
    assert fake_agent.calls == []
    assert active_sse_streams._value.get() == 0


async def test_handoff_failure_rolls_back_without_residue(
    client,
    monkeypatch,
    chat_thread: ChatThread,
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
):
    """建单写库异常时短事务回滚，独立连接与事务内都无残留，回复友好提示。"""
    from app.agents.orchestrator import init_insurance_agent

    monkeypatch.setattr(
        intent_router,
        "route",
        lambda query, context: RouteResult(intent="human_handoff", reason="pytest 固定路由"),
    )
    original_agent = app.state.agent
    app.state.agent = await init_insurance_agent(InMemorySaver())

    def _fail_handoff_insert(conn, cursor, statement, parameters, context, executemany):
        if "INSERT INTO HANDOFF_TICKETS" in statement.upper():
            raise RuntimeError("模拟建单写库故障")

    event.listen(db_session.bind.sync_engine, "before_cursor_execute", _fail_handoff_insert)
    try:
        response = await client.post(
            "/api/v1/chat",
            json={"thread_id": str(chat_thread.id), "message": "转人工"},
            headers={"x-user-id": str(TEST_USER_ID)},
        )
        assert response.status_code == 200
        events = await parse_sse(response)
        reply = "".join(
            e["data"] for e in events
            if e["event"] == "message" and isinstance(e["data"], str)
        )
        trace = next(e["data"]["actions"] for e in events if e["event"] == "additional_info")
        assert reply == "人工工单创建暂时不可用，请稍后再试或重新进入会话。"
        assert trace == ["创建人工工单（失败）"]

        # 外层事务仍可用，且三条路径查库均无残留
        assert (await db_session.execute(select(HandoffTicket))).scalars().all() == []
        async with session_factory() as short_session:
            assert (await short_session.execute(select(HandoffTicket))).scalars().all() == []
        async with engine.connect() as independent:
            rows = (await independent.execute(select(HandoffTicket))).scalars().all()
            assert rows == []
    finally:
        event.remove(db_session.bind.sync_engine, "before_cursor_execute", _fail_handoff_insert)
        app.state.agent = original_agent
