"""只读指标端点：Prometheus 文本格式、连接池统计与活跃 SSE 流计数的增减/回落。"""
import asyncio

import pytest

pytestmark = pytest.mark.integration

from app.core.config import settings
from app.infra.database import engine
from app.main import app
from tests.conftest import TEST_USER_ID, FakeStreamAgent, parse_sse

REQUIRED_METRICS = (
    "db_pool_checked_out_connections",
    "db_pool_size",
    "db_pool_overflow",
    "active_sse_streams",
)


class _ControlledStreamAgent(FakeStreamAgent):
    """可控慢速 FakeStreamAgent：首个事件后阻塞，直到 release 才继续或抛错。"""

    def __init__(self, *, chunks=("慢速回复。",), error=None, **kwargs):
        super().__init__(chunks=chunks, **kwargs)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.error = error

    def astream_events(self, _input, config, **kwargs):
        self.calls.append({"input": _input, "config": config, **kwargs})
        agent = self

        async def _events():
            yield {"method": "values", "params": {"namespace": [], "data": {}}}
            agent.started.set()
            # 先吐出首段消息让 HTTP 端真正开始收到 SSE，再阻塞以保持流打开
            if agent.chunks:
                yield {"method": "messages", "params": {"data": [{"delta": {"text": agent.chunks[0]}}]}}
            await agent.release.wait()
            if agent.error is not None:
                raise agent.error
            for text in agent.chunks[1:]:
                yield {"method": "messages", "params": {"data": [{"delta": {"text": text}}]}}
            if agent.workflow:
                snapshot = {"active_workflow": agent.workflow}
                if agent.trace_actions is not None:
                    snapshot["trace_actions"] = agent.trace_actions
                yield {"method": "values", "params": {"namespace": [], "data": snapshot}}

        class _Stream:
            def __await__(self):
                async def _resolve():
                    return _events()
                return _resolve().__await__()

        return _Stream()


async def _metrics_text(client) -> str:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    return response.text


def _gauge_value(body: str, name: str) -> float:
    for line in body.splitlines():
        if line.startswith(f"{name} "):
            return float(line.split()[1])
    raise AssertionError(f"指标 {name} 不存在于 /metrics 输出")


async def _wait_for_active(client, expected: float) -> None:
    """等待活跃流计数稳定到达期望值，避免依赖固定 sleep。"""
    for _ in range(50):
        body = await _metrics_text(client)
        if _gauge_value(body, "active_sse_streams") == expected:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"active_sse_streams 未到达 {expected}")


async def _collect_stream(response_cm):
    async with response_cm as response:
        assert response.status_code == 200
        return await parse_sse(response)


def _start_stream(client, chat_thread):
    return asyncio.create_task(_collect_stream(client.stream(
        "POST",
        "/api/v1/chat",
        json={"thread_id": str(chat_thread.id), "message": "你好"},
        headers={"x-user-id": str(TEST_USER_ID)},
    )))


async def test_metrics_endpoint_exposes_pool_and_sse_metrics(client):
    """GET /metrics 返回 Prometheus 文本格式，包含必需指标且不泄露敏感信息。"""
    body = await _metrics_text(client)

    for name in REQUIRED_METRICS:
        assert f"{name} " in body, f"缺少指标 {name}"

    assert _gauge_value(body, "db_pool_checked_out_connections") == engine.pool.checkedout()
    assert _gauge_value(body, "db_pool_size") == engine.pool.size()
    assert _gauge_value(body, "db_pool_overflow") == engine.pool.overflow()
    assert _gauge_value(body, "active_sse_streams") == 0

    # 只读端点不暴露密钥、连接串与用户数据
    for secret in (
        settings.db.url,
        settings.db.password,
        settings.llm.api_key,
        settings.llm.dashscope_api_key,
        settings.rag.mineru_token,
        str(TEST_USER_ID),
    ):
        if secret:
            assert secret not in body


async def test_active_sse_streams_rises_and_falls_on_normal_end(client, chat_thread, monkeypatch):
    """慢速 SSE 流进行中计数上升，正常结束后回落且事件序列不变。"""
    agent = _ControlledStreamAgent(workflow="chitchat")
    monkeypatch.setattr(app.state, "agent", agent, raising=False)
    baseline = _gauge_value(await _metrics_text(client), "active_sse_streams")

    stream_task = _start_stream(client, chat_thread)
    try:
        await agent.started.wait()
        await _wait_for_active(client, baseline + 1)

        # 流进行中查看指标后放行，验证可并发读取
        agent.release.set()
        events = await stream_task

        names = [e.get("event") for e in events]
        assert "message" in names
        assert names.count("additional_info") == 1
        assert names[-1] == "done"
        assert events[-1].get("data") == "END"
        assert "".join(e["data"] for e in events if e.get("event") == "message") == "".join(agent.chunks)

        assert _gauge_value(await _metrics_text(client), "active_sse_streams") == baseline
    finally:
        agent.release.set()
        stream_task.cancel()


async def _collect_stream(response_cm):
    async with response_cm as response:
        assert response.status_code == 200
        return await parse_sse(response)


async def test_active_sse_streams_falls_on_stream_error(client, chat_thread, monkeypatch):
    """Agent 流中途抛异常时计数仍能回落，不泄漏。"""
    agent = _ControlledStreamAgent(error=RuntimeError("fake agent 中断"))
    monkeypatch.setattr(app.state, "agent", agent, raising=False)
    baseline = _gauge_value(await _metrics_text(client), "active_sse_streams")

    stream_task = _start_stream(client, chat_thread)
    try:
        await agent.started.wait()
        await _wait_for_active(client, baseline + 1)

        agent.release.set()
        # FastAPI SSE 通过 anyio TaskGroup 推送，异常被包装为 ExceptionGroup
        with pytest.raises(BaseExceptionGroup) as exc_info:
            await stream_task
        assert any(isinstance(e, RuntimeError) and "fake agent 中断" in str(e)
                   for e in exc_info.value.exceptions)

        assert _gauge_value(await _metrics_text(client), "active_sse_streams") == baseline
    finally:
        agent.release.set()
        stream_task.cancel()


async def test_active_sse_streams_falls_on_early_close(client, chat_thread, monkeypatch):
    """客户端提前断开流（ASGI 任务被取消）后计数回落，不泄漏。"""
    agent = _ControlledStreamAgent(chunks=("a", "b", "c"))
    monkeypatch.setattr(app.state, "agent", agent, raising=False)
    baseline = _gauge_value(await _metrics_text(client), "active_sse_streams")

    # ASGITransport 会缓冲整条响应，故用取消在途请求任务模拟客户端断开
    stream_task = _start_stream(client, chat_thread)
    try:
        await agent.started.wait()
        await _wait_for_active(client, baseline + 1)

        stream_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stream_task

        await _wait_for_active(client, baseline)
    finally:
        agent.release.set()
        stream_task.cancel()


async def test_active_sse_streams_unchanged_on_owner_check_failure(client, chat_thread):
    """会话归属校验失败时未开始推流，指标不应变化或泄漏。"""
    baseline = _gauge_value(await _metrics_text(client), "active_sse_streams")
    # SSE 生成器在 anyio TaskGroup 内执行，归属异常被包装为 ExceptionGroup（现有行为）
    with pytest.raises(BaseExceptionGroup) as exc_info:
        await client.post(
            "/api/v1/chat",
            json={"thread_id": str(chat_thread.id), "message": "你好"},
            headers={"x-user-id": str(TEST_USER_ID + 1)},
        )
    assert any(type(e).__name__ == "ChatThreadNotFound" for e in exc_info.value.exceptions)
    assert _gauge_value(await _metrics_text(client), "active_sse_streams") == baseline
