"""冒烟测试：验证 SSE 接缝可断言完整事件序列，且模型被 mock、DB 写入回滚。"""
import pytest
from sqlalchemy import select

pytestmark = pytest.mark.integration

from app.infra.database import engine
from app.modules.chat_thread.models import ChatThread
from tests.conftest import TEST_USER_ID, parse_sse


async def test_chat_sse_message_and_done(client, chat_thread, fake_agent):
    """POST /api/v1/chat 应产出 message 事件流并以 done 收尾，内容来自 fake agent。"""
    payload = {"thread_id": str(chat_thread.id), "message": "你好"}

    async with client.stream(
        "POST",
        "/api/v1/chat",
        json=payload,
        headers={"x-user-id": str(TEST_USER_ID)},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = await parse_sse(response)

    event_names = [e.get("event") for e in events]
    # 至少一条 message，且 done 是最后一个事件
    assert "message" in event_names
    assert event_names[-1] == "done"
    assert events[-1].get("data") == "END"

    # message 内容等于 fake agent 的 chunks，证明没走真实模型
    text = "".join(e["data"] for e in events if e.get("event") == "message")
    assert text == "".join(fake_agent.chunks)

    # fake agent 收到的入参与 service 组装的一致
    assert len(fake_agent.calls) == 1
    call = fake_agent.calls[0]
    assert call["config"]["configurable"]["thread_id"] == chat_thread.id
    assert call["version"] == "v3"

    # 隔离性：另开一条连接看不到事务内写入的会话行
    async with engine.connect() as probe:
        rows = (await probe.scalars(
            select(ChatThread).where(ChatThread.user_id == TEST_USER_ID)
        )).all()
    assert rows == []


async def test_rollback_leaves_no_residue():
    """前一条测试的 fixture 事务已回滚，测试用户在任何地方都不留数据。"""
    async with engine.connect() as probe:
        rows = (await probe.scalars(
            select(ChatThread).where(ChatThread.user_id == TEST_USER_ID)
        )).all()
    assert rows == []
