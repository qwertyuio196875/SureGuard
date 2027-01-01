"""工单04：转人工真实工单。

接缝仍是 conftest 的事务回滚（db_session）+ 真实图（只顶掉意图路由）：
- 建单行为走 human_handoff 路径，节点写入的行在同事务内可查，
  受理编号回传与库中 ticket_no 一致性在图状态与表行两边对证；
- 登录上下文缺失时不建单；
- 收尾另开连接断言 handoff_tickets 无残留（节点内 commit 被外层事务降级为
  SAVEPOINT，回滚约定对写入同样成立）。
"""
import re

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text

from app.agents.intent_router import router as intent_router
from app.agents.orchestrator import init_insurance_agent
from app.agents.schemas import RouteResult
from app.infra.database import engine
from tests.conftest import TEST_USER_ID
from tests.factories import create_user
from tests.test_claims_query import _ask

pytestmark = pytest.mark.integration

HANDOFF_THREAD_ID = "pytest-handoff-thread"
_REQUEST = "我在小程序提交的理赔材料连续被打回两次，实在弄不明白，帮我转人工处理吧！"


async def _handoff_graph(monkeypatch):
    """真实图，只顶掉意图路由固定走转人工（不碰模型网络）"""
    monkeypatch.setattr(
        intent_router,
        "route",
        lambda query, context: RouteResult(intent="human_handoff", reason="pytest 固定路由到转人工"),
    )
    return await init_insurance_agent(InMemorySaver())


async def test_handoff_creates_ticket_row_and_returns_number(db_session, session_factory, monkeypatch):
    """命中转人工：工单落库（用户/会话/摘要/状态/时间齐全），回复含与库中一致的受理编号，轨迹记录建单动作。"""
    await create_user(db_session, id=TEST_USER_ID)

    graph = await _handoff_graph(monkeypatch)
    result = await _ask(graph, HANDOFF_THREAD_ID, _REQUEST, session_factory)

    reply = result["messages"][-1].text
    match = re.search(r"HT-\d{8}-[0-9A-F]{8}", reply)
    assert match, f"回复未含受理编号：{reply}"
    ticket_no = match.group()
    assert "待受理" in reply

    rows = (await db_session.execute(
        text(
            "SELECT ticket_no, user_id, thread_id, summary, status, created_at "
            "FROM handoff_tickets WHERE user_id = :uid"
        ),
        {"uid": TEST_USER_ID},
    )).all()
    assert len(rows) == 1
    row = rows[0]
    # 回复回传的编号与库中 ticket_no 一致
    assert row.ticket_no == ticket_no
    # 身份只来自注入的登录上下文，与会话、诉求一起入库
    assert row.user_id == TEST_USER_ID
    assert row.thread_id == HANDOFF_THREAD_ID
    assert row.summary in _REQUEST and "理赔材料" in row.summary
    assert row.status == "pending"
    assert row.created_at is not None

    assert result["trace_actions"] == [f"创建人工工单（{ticket_no}）"]

    # 同事务证明：节点若绕开注入的会话工厂自开全局连接写入，
    # 另一条连接就能看到行——这里必须看不到
    async with engine.connect() as probe:
        count = (await probe.execute(
            text("SELECT count(*) FROM handoff_tickets WHERE user_id = :uid"),
            {"uid": TEST_USER_ID},
        )).scalar()
    assert count == 0


async def test_handoff_without_login_context_creates_no_ticket(db_session, monkeypatch):
    """登录上下文缺失：引导重新登录，不建单、不写建单动作。"""
    await create_user(db_session, id=TEST_USER_ID)

    graph = await _handoff_graph(monkeypatch)
    result = await graph.ainvoke(
        {"messages": [HumanMessage(_REQUEST)]},
        config={"configurable": {"thread_id": HANDOFF_THREAD_ID}},
    )

    reply = result["messages"][-1].text
    assert "请重新登录" in reply
    assert "HT-" not in reply
    count = (await db_session.execute(
        text("SELECT count(*) FROM handoff_tickets WHERE user_id = :uid"),
        {"uid": TEST_USER_ID},
    )).scalar()
    assert count == 0


async def test_handoff_rollback_leaves_no_residue():
    """收尾断言：工单测试造的用户与工单行随 fixture 事务全部回滚。"""
    async with engine.connect() as probe:
        tickets_left = (await probe.execute(
            text("SELECT count(*) FROM handoff_tickets WHERE user_id >= :lo"),
            {"lo": TEST_USER_ID},
        )).scalar()
        users_left = (await probe.execute(
            text("SELECT count(*) FROM users WHERE id >= :lo"),
            {"lo": TEST_USER_ID},
        )).scalar()
    assert tickets_left == 0
    assert users_left == 0
