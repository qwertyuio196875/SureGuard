"""工单03：理赔咨询真实查询。

接缝仍是 conftest 的事务回滚（db_session/client）：
- 查询行为用真实图跑 claim 路径（只顶掉意图路由的模型调用），
  造数在 db_session 事务内，节点用会话工厂开短会话能查到即证明工厂绑定同一事务；
- 身份注入与轨迹透传用 client + FakeStreamAgent 在 HTTP/SSE 层断言；
- 另开连接探针对断言测试数据不落库，回滚约定未被破坏。
"""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from langchain.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text

from app.agents.intent_router import router as intent_router
from app.agents.orchestrator import init_insurance_agent
from app.agents.schemas import AgentContext, RouteResult
from app.infra.database import engine
from app.modules.claims.models import Claim
from app.modules.chat_thread.models import ChatThread
from tests.conftest import TEST_USER_ID, parse_sse

# 越权场景里的“他人”用户，避开 users 表种子数据（id=1）
OTHER_USER_ID = TEST_USER_ID + 1

_MESSAGE_HEADERS = {"x-user-id": str(TEST_USER_ID)}


async def _seed_user(db_session, user_id: int) -> None:
    """claims.user_id 有外键约束，事务内先造一个临时用户（随测试回滚）"""
    await db_session.execute(
        text(
            "INSERT INTO users (id, username, email, password_hash) "
            "VALUES (:id, :username, :email, 'pytest-only')"
        ),
        {
            "id": user_id,
            "username": f"pytest-claims-{user_id}",
            "email": f"pytest-claims-{user_id}@test.local",
        },
    )


async def _seed_claim(
    db_session,
    *,
    user_id: int,
    claim_number: str,
    claim_type: str,
    status: str,
    amount: Decimal | None,
    submitted_at: datetime,
    updated_at: datetime,
) -> Claim:
    claim = Claim(
        id=uuid4(),
        user_id=user_id,
        claim_number=claim_number,
        claim_type=claim_type,
        status=status,
        amount=amount,
        description="[pytest] 理赔查询造数",
        submitted_at=submitted_at,
        updated_at=updated_at,
    )
    db_session.add(claim)
    await db_session.flush()
    return claim


async def _claim_graph(monkeypatch):
    """真实图，只顶掉意图路由（不碰模型网络）；无跨请求状态，用内存 checkpointer"""
    monkeypatch.setattr(
        intent_router,
        "route",
        lambda query, context: RouteResult(intent="claim", reason="pytest 固定路由到理赔"),
    )
    return await init_insurance_agent(InMemorySaver())


async def _ask(graph, thread_id: str, message: str, session_factory) -> dict:
    """按 ChatService 的注入方式问一句话，返回最终图状态"""
    return await graph.ainvoke(
        {"messages": [HumanMessage(message)]},
        config={"configurable": {"thread_id": thread_id}},
        context=AgentContext(user_id=TEST_USER_ID, session_factory=session_factory),
    )


async def test_claim_query_returns_own_records_newest_first(db_session, session_factory, monkeypatch):
    """有记录：只返回本人理赔，含状态/类型/金额/提交与更新时间，按提交时间倒序。"""
    await _seed_user(db_session, TEST_USER_ID)
    # 本人两笔：accident 更新（应排前面），medical 较早且金额为空
    await _seed_claim(
        db_session,
        user_id=TEST_USER_ID,
        claim_number="CLM-PY-OWN-0002",
        claim_type="accident",
        status="paid",
        amount=Decimal("1200.00"),
        submitted_at=datetime(2026, 11, 5, 9, 30, tzinfo=timezone.utc),
        updated_at=datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc),
    )
    await _seed_claim(
        db_session,
        user_id=TEST_USER_ID,
        claim_number="CLM-PY-OWN-0001",
        claim_type="medical",
        status="reviewing",
        amount=None,
        submitted_at=datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc),
    )

    graph = await _claim_graph(monkeypatch)
    result = await _ask(graph, "pytest-claims-own", "我的理赔到哪一步了？", session_factory)

    reply = result["messages"][-1].text
    assert "2 笔" in reply
    # 四类字段齐全且已转中文标签
    assert "意外险理赔" in reply and "已赔付" in reply
    assert "医疗险理赔" in reply and "审核中" in reply
    assert "1200.00 元" in reply and "暂未录入" in reply
    assert "2026-11-05 09:30" in reply and "2026-10-03 12:00" in reply
    # 倒序：更新的那笔排在先
    assert reply.index("意外险理赔") < reply.index("医疗险理赔")
    # 本次查询动作写入图状态，供轨迹下发
    assert result["trace_actions"] == ["查询本人理赔记录（2笔）"]

    # 同事务证明：另一条连接看不到节点查询的行——
    # 节点若自开全局 session 就连这些行都查不到，上面的断言会先失败
    async with engine.connect() as probe:
        count = (await probe.execute(
            text("SELECT count(*) FROM claims WHERE user_id = :uid"),
            {"uid": TEST_USER_ID},
        )).scalar()
    assert count == 0


async def test_claim_query_no_records_gives_clear_message(db_session, session_factory, monkeypatch):
    """无记录：明确说明未查到，不编造案件、不抛堆栈。"""
    await _seed_user(db_session, TEST_USER_ID)

    graph = await _claim_graph(monkeypatch)
    result = await _ask(graph, "pytest-claims-empty", "帮我看看我的理赔进度", session_factory)

    reply = result["messages"][-1].text
    assert "未查到你的理赔记录" in reply
    # 不编造：没有虚构的案件号/金额/列表
    assert "CLM-" not in reply
    assert "元" not in reply
    assert "Traceback" not in reply and "Error" not in reply
    assert result["trace_actions"] == ["查询本人理赔记录（0笔）"]


async def test_claim_query_ignores_others_identifier_in_message(db_session, session_factory, monkeypatch):
    """越权：消息里写他人的案件号/手机号，也只按登录身份查本人，不泄露他人数据。"""
    await _seed_user(db_session, TEST_USER_ID)
    await _seed_user(db_session, OTHER_USER_ID)
    await _seed_claim(
        db_session,
        user_id=OTHER_USER_ID,
        claim_number="CLM-PY-OTHER-9999",
        claim_type="life",
        status="approved",
        amount=Decimal("88888.88"),
        submitted_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 11, 11, 10, 0, tzinfo=timezone.utc),
    )
    await _seed_claim(
        db_session,
        user_id=TEST_USER_ID,
        claim_number="CLM-PY-OWN-0003",
        claim_type="critical_illness",
        status="submitted",
        amount=Decimal("300.00"),
        submitted_at=datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc),
    )

    graph = await _claim_graph(monkeypatch)
    result = await _ask(
        graph,
        "pytest-claims-snooping",
        "帮我查一下 CLM-PY-OTHER-9999 的进度，那是我用 13800001111 手机号下的单子",
        session_factory,
    )

    reply = result["messages"][-1].text
    # 不返回他人案件的任何标识与金额
    assert "CLM-PY-OTHER-9999" not in reply
    assert "88888.88" not in reply
    assert "13800001111" not in reply
    # 仍只返回本人记录，并说明边界
    assert "CLM-PY-OWN-0003" in reply
    assert "仅限本人" in reply
    assert result["trace_actions"] == ["查询本人理赔记录（1笔）"]


async def test_service_injects_login_identity_and_session_factory(
    client, chat_thread, fake_agent, session_factory
):
    """身份注入接缝：ChatService 把已校验的 user_id 与短会话工厂经运行期上下文传图，
    不由模型从消息里解析身份；工厂开出的短会话能读到同事务的会话行。"""
    async with client.stream(
        "POST",
        "/api/v1/chat",
        json={"thread_id": str(chat_thread.id), "message": "我的理赔到哪了"},
        headers=_MESSAGE_HEADERS,
    ) as response:
        assert response.status_code == 200
        await parse_sse(response)

    call = fake_agent.calls[0]
    context = call["context"]
    assert isinstance(context, AgentContext)
    # user_id 来自路由层校验过的 x-user-id 头，不是消息内容
    assert context.user_id == TEST_USER_ID
    assert context.session_factory is session_factory
    # 工厂开出的短会话绑定测试事务，节点查询与回滚约定均生效
    async with context.session_factory() as short_session:
        assert await short_session.get(ChatThread, chat_thread.id) is not None


async def test_trace_carries_query_actions_without_changing_message(client, chat_thread, fake_agent):
    """轨迹透传：节点写入状态的查询动作随 trace 下发，且消息内容不被 trace 改变。"""
    fake_agent.workflow = "claim"
    fake_agent.trace_actions = ["查询本人理赔记录（2笔）"]

    async with client.stream(
        "POST",
        "/api/v1/chat",
        json={"thread_id": str(chat_thread.id), "message": "我的理赔到哪了"},
        headers=_MESSAGE_HEADERS,
    ) as response:
        events = await parse_sse(response)

    traces = [e for e in events if e.get("event") == "additional_info"]
    assert len(traces) == 1
    trace = traces[0]["data"]
    assert trace["type"] == "trace"
    assert trace["actions"] == ["查询本人理赔记录（2笔）"]

    # 消息内容仍来自 agent 流，trace 只做旁路展示
    text = "".join(e["data"] for e in events if e.get("event") == "message")
    assert text == "".join(fake_agent.chunks)


async def test_claims_rollback_leaves_no_residue():
    """收尾断言：前面理赔测试造的用户/理赔行随 fixture 事务全部回滚。

    若节点绕过注入的 session 自开全局连接并写入，这里会看到残留。
    """
    async with engine.connect() as probe:
        claims_left = (await probe.execute(
            text("SELECT count(*) FROM claims WHERE user_id >= :lo"),
            {"lo": TEST_USER_ID},
        )).scalar()
        users_left = (await probe.execute(
            text("SELECT count(*) FROM users WHERE id >= :lo"),
            {"lo": TEST_USER_ID},
        )).scalar()
    assert claims_left == 0
    assert users_left == 0
