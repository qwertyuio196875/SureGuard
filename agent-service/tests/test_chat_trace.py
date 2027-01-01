"""执行轨迹：断言每轮回复随流下发 trace 的 additional_info，内容与顺序正确。

唯一接缝仍是 POST /api/v1/chat：意图/工作流由 FakeStreamAgent 的顶层
values 事件模拟 route 节点产出的 active_workflow，覆盖各意图路径。
"""
import pytest

pytestmark = pytest.mark.integration

from tests.conftest import TEST_USER_ID, parse_sse


async def _stream(client, chat_thread, message="这个理赔应该怎么申请"):
    async with client.stream(
        "POST",
        "/api/v1/chat",
        json={"thread_id": str(chat_thread.id), "message": message},
        headers={"x-user-id": str(TEST_USER_ID)},
    ) as response:
        assert response.status_code == 200
        return await parse_sse(response)


@pytest.mark.parametrize(
    "workflow",
    ["claim", "chitchat", "recommendation_plan", "human_handoff", "fallback"],
)
async def test_trace_event_content_and_order(client, chat_thread, fake_agent, workflow):
    """trace 在全部 message 之后、done 之前，携带本轮意图与工作流。"""
    fake_agent.workflow = workflow

    events = await _stream(client, chat_thread)

    names = [e.get("event") for e in events]
    # 每轮恰好一条 trace 的 additional_info
    assert names.count("additional_info") == 1
    trace_index = names.index("additional_info")
    message_indices = [i for i, name in enumerate(names) if name == "message"]
    assert message_indices, "fake agent 的回复应以 message 事件下发"
    assert trace_index > max(message_indices), "trace 应位于消息流之后"
    assert names[-1] == "done", "done 仍是收尾事件"
    assert trace_index < len(names) - 1

    trace = events[trace_index]["data"]
    assert trace["type"] == "trace"
    assert trace["intent"] == workflow
    assert trace["workflow"] == workflow

    # 轨迹不改变消息内容：各意图路径的回复仍是 fake agent 的 chunks
    text = "".join(e["data"] for e in events if e.get("event") == "message")
    assert text == "".join(fake_agent.chunks)


async def test_no_trace_when_route_result_missing(client, chat_thread, fake_agent):
    """流里拿不到路由结果时不伪造轨迹，事件序列退化为 message→done，不报错。"""
    events = await _stream(client, chat_thread)

    names = [e.get("event") for e in events]
    assert "additional_info" not in names
    assert names[-1] == "done"
