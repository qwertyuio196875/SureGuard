"""SSE 探针采样错误计数与依赖覆盖的离线单元测试。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from app.infra.database import get_session_factory
from scripts.sse_concurrency import (
    SSEProbeConfig,
    _install_overrides,
    _MetricsSampler,
    _restore_overrides,
)

pytestmark = pytest.mark.unit


async def test_metrics_sampler_counts_errors_without_crashing(monkeypatch, caplog):
    """采样端 httpx 异常只累计计数并告警，不中断并发探针。"""

    class FailingClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, _url):
            raise httpx.ConnectError("metrics-down")

    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
    stop_event = asyncio.Event()
    sampler = _MetricsSampler(transport=None, interval_seconds=0.001, stop_event=stop_event)
    with caplog.at_level("WARNING"):
        task = asyncio.create_task(sampler.run())
        await asyncio.sleep(0.02)
        stop_event.set()
        await asyncio.wait_for(task, timeout=1.0)
    assert sampler.errors >= 1
    assert sampler.samples == 0
    assert "采样失败" in caplog.text


def test_install_overrides_covers_actual_get_session_factory():
    """探针必须覆盖路由实际依赖的 get_session_factory，外部小池引擎才生效。"""
    app = SimpleNamespace(state=SimpleNamespace(), dependency_overrides={})
    factory = MagicMock()
    config = SSEProbeConfig(concurrency=1)
    assert config.concurrency == 1

    previous = _install_overrides(app, factory, None)
    assert app.dependency_overrides[get_session_factory]() is factory
    _restore_overrides(app, None, previous)
    assert get_session_factory not in app.dependency_overrides
