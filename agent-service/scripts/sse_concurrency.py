"""SSE 长流与数据库连接池并发复现脚本。

独立运行时在导入任何 app 模块之前设置 DB_POOL_*，使全局异步引擎与 /metrics
都指向同一个小连接池；再以 ASGITransport 并发发起 N 条 /api/v1/chat 请求，
配合可延迟输出分片的慢速 FakeStreamAgent，复现优化前长流占满连接池。

既可命令行直接运行，也可在测试用例中调用 run_sse_concurrency，注入独立的小池引擎。
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable

import httpx

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR.parent) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR.parent))

from app.core.logging import get_logger  # noqa: E402
from scripts.benchmark_utils import parse_metrics  # noqa: E402

logger = get_logger(__name__)
DEFAULT_USER_ID = 910_000_002


class RequestTimeoutError(Exception):
    """请求级超时（区别于数据库连接池获取超时）。"""


@dataclass
class SSEProbeConfig:
    """SSE 长流并发探针的池/流参数组，避免长参数列表。"""

    concurrency: int = 16
    user_id: int = DEFAULT_USER_ID
    chunk_delay_seconds: float = 0.25
    chunk_count: int = 8
    request_timeout_seconds: float = 8.0
    metrics_interval_seconds: float = 0.01
    max_overflow: int | None = None
    pool_timeout_seconds: float | None = None


@dataclass
class SSEProbeResult:
    concurrency: int
    pool_size: int
    max_overflow: int
    pool_timeout_seconds: float
    chunk_delay_seconds: float
    chunk_count: int
    request_timeout_seconds: float
    completed: int
    failed: int
    pool_timeout_failures: int
    request_timeout_failures: int
    other_failures: int
    error_types: dict[str, int] = field(default_factory=dict)
    peak_db_pool_checked_out_connections: float = 0.0
    peak_db_pool_overflow: float = 0.0
    peak_active_sse_streams: float = 0.0
    engine_pool_size: int = 0
    metrics_samples: int = 0
    metrics_sample_errors: int = 0
    elapsed_seconds: float = 0.0

    @property
    def timeout_failures(self) -> int:
        return self.pool_timeout_failures + self.request_timeout_failures

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["timeout_failures"] = self.timeout_failures
        return data


class SlowFakeStreamAgent:
    """按固定延迟逐片输出 messages 事件的假 Agent，不调用真实模型。"""

    def __init__(self, delay_seconds: float = 0.25, chunks: int = 8):
        self.delay_seconds = delay_seconds
        self.chunks = chunks

    def astream_events(self, _input, config, **kwargs):
        return _SlowFakeRunStream(self.delay_seconds, self.chunks)


class _SlowFakeRunStream:
    def __init__(self, delay_seconds: float, chunks: int):
        self.delay_seconds = delay_seconds
        self.chunks = chunks

    def __await__(self):
        async def _resolve():
            return self
        return _resolve().__await__()

    async def __aiter__(self):
        yield {"method": "values", "params": {"namespace": [], "data": {}}}
        for index in range(self.chunks):
            await asyncio.sleep(self.delay_seconds)
            yield {
                "method": "messages",
                "params": {"data": [{"delta": {"text": f"chunk-{index}"}}]},
            }


def _leaf_exceptions(exc: BaseException) -> list[BaseException]:
    """展开 ExceptionGroup（Starlette/anyio 会把依赖异常包在 TaskGroup 内）。"""
    children = getattr(exc, "exceptions", None)
    if children:
        result: list[BaseException] = []
        for child in children:
            result.extend(_leaf_exceptions(child))
        return result
    return [exc]


def _classify_error(exc: BaseException) -> str:
    """按异常文本特征区分连接池获取超时、请求级超时与其他错误。"""
    if isinstance(exc, RequestTimeoutError):
        return "request_timeout"
    leaves = _leaf_exceptions(exc)
    for leaf in leaves:
        if isinstance(leaf, RequestTimeoutError):
            return "request_timeout"
    text = " | ".join(f"{type(leaf).__name__}: {leaf}" for leaf in leaves).lower()
    if any(token in text for token in ("queue pool limit", "connection timed out", "pool_timeout")):
        return "pool_timeout"
    if any(isinstance(leaf, TimeoutError) for leaf in leaves) or "timeout" in text:
        return "pool_timeout"
    return "other"


def _has_done_event(body: str) -> bool:
    """SSE 响应是否完整收到 done 结束事件。"""
    for line in body.splitlines():
        if line.strip() == "event: done":
            return True
    return False


async def _seed_threads(session_factory: Callable[[], Any], user_id: int, count: int) -> list[str]:
    from app.modules.chat_thread.models import ChatThread

    thread_ids: list[str] = []
    async with session_factory() as session:
        for _ in range(count):
            thread = ChatThread(user_id=user_id, title="[bench-sse] 长流并发会话")
            session.add(thread)
            await session.flush()
            thread_ids.append(str(thread.id))
        await session.commit()
    return thread_ids


async def _cleanup_threads(session_factory: Callable[[], Any], thread_ids: list[str]) -> None:
    from sqlalchemy import delete
    from app.modules.chat_thread.models import ChatThread

    if not thread_ids:
        return
    async with session_factory() as session:
        await session.execute(delete(ChatThread).where(ChatThread.id.in_(thread_ids)))
        await session.commit()


@dataclass
class _MetricsSampler:
    """后台定时采样 /metrics 的连接池与活跃流峰值，显式统计采样失败。"""

    transport: Any
    interval_seconds: float
    stop_event: asyncio.Event
    peaks: dict[str, float] = field(
        default_factory=lambda: {
            "db_pool_checked_out_connections": 0.0,
            "db_pool_overflow": 0.0,
            "active_sse_streams": 0.0,
        }
    )
    samples: int = 0
    errors: int = 0

    async def run(self) -> None:
        async with httpx.AsyncClient(
            transport=self.transport, base_url="http://testserver"
        ) as metrics_client:
            while not self.stop_event.is_set():
                try:
                    response = await metrics_client.get("/metrics")
                    values = parse_metrics(response.text)
                    for key in self.peaks:
                        if key in values:
                            self.peaks[key] = max(self.peaks[key], values[key])
                    self.samples += 1
                except (httpx.HTTPError, OSError, TimeoutError) as exc:
                    self.errors += 1
                    logger.warning("SSE 并发 /metrics 采样失败（累计 %d 次）: %s", self.errors, exc)
                await asyncio.sleep(self.interval_seconds)


async def _one_stream(
    client: httpx.AsyncClient, thread_id: str, user_id: int, timeout_seconds: float
) -> tuple[bool, str | None, str | None]:
    """发起一条慢速 SSE 流；返回 (是否完整, 错误分类, 叶子异常类型名)。"""
    try:
        try:
            response = await asyncio.wait_for(
                client.post(
                    "/api/v1/chat",
                    json={"thread_id": thread_id, "message": "压测慢流"},
                    headers={"x-user-id": str(user_id)},
                ),
                timeout=timeout_seconds,
            )
        except TimeoutError as exc:
            raise RequestTimeoutError("请求级超时") from exc
        if response.status_code != 200 or not _has_done_event(response.text):
            return False, "incomplete_sse", None
        return True, None, None
    except Exception as exc:
        return False, _classify_error(exc), type(_leaf_exceptions(exc)[-1]).__name__


def _install_overrides(
    app: Any, session_factory: Callable[[], Any], get_session_dependency: Any
) -> dict[Any, Any]:
    """同时覆盖路由实际依赖的 get_session_factory 与兼容旧入口的 dependency。"""
    from app.infra.database import get_session_factory

    async def override_get_session():
        async with session_factory() as session:
            yield session

    dependencies = [dep for dep in (get_session_dependency, get_session_factory) if dep is not None]
    previous = {dep: app.dependency_overrides.get(dep) for dep in dependencies}
    if get_session_dependency is not None:
        app.dependency_overrides[get_session_dependency] = override_get_session
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    return previous


def _restore_overrides(app: Any, previous_agent: Any, previous: dict[Any, Any]) -> None:
    for dep, old in previous.items():
        if old is None:
            app.dependency_overrides.pop(dep, None)
        else:
            app.dependency_overrides[dep] = old
    if previous_agent is None:
        if hasattr(app.state, "agent"):
            del app.state.agent
    else:
        app.state.agent = previous_agent


@dataclass
class _ProbeStats:
    """单次探针运行时的时间、池容量与超时快照。"""

    started: float
    pool_size: int
    max_overflow: int
    pool_timeout_seconds: float


def _build_result(
    config: SSEProbeConfig,
    stats: _ProbeStats,
    sampler: _MetricsSampler,
    outcomes: list[tuple[bool, str | None, str | None]],
) -> SSEProbeResult:
    """汇总流结果与采样峰值，保留原有错误分类与完成/失败统计口径。"""
    error_counter: Counter[str] = Counter()
    type_counter: Counter[str] = Counter()
    for _ok, kind, type_name in outcomes:
        if kind:
            error_counter[kind] += 1
        if type_name:
            type_counter[type_name] += 1
    completed = sum(1 for ok, _, _ in outcomes if ok)
    return SSEProbeResult(
        concurrency=config.concurrency,
        pool_size=stats.pool_size,
        max_overflow=stats.max_overflow,
        pool_timeout_seconds=stats.pool_timeout_seconds,
        chunk_delay_seconds=config.chunk_delay_seconds,
        chunk_count=config.chunk_count,
        request_timeout_seconds=config.request_timeout_seconds,
        completed=completed,
        failed=config.concurrency - completed,
        pool_timeout_failures=error_counter["pool_timeout"],
        request_timeout_failures=error_counter["request_timeout"],
        other_failures=error_counter["other"] + error_counter["incomplete_sse"],
        error_types=dict(type_counter),
        peak_db_pool_checked_out_connections=sampler.peaks["db_pool_checked_out_connections"],
        peak_db_pool_overflow=sampler.peaks["db_pool_overflow"],
        peak_active_sse_streams=sampler.peaks["active_sse_streams"],
        engine_pool_size=stats.pool_size,
        metrics_samples=sampler.samples,
        metrics_sample_errors=sampler.errors,
        elapsed_seconds=round(time.monotonic() - stats.started, 3),
    )


async def run_sse_concurrency(
    *,
    app: Any,
    config: SSEProbeConfig,
    session_factory: Callable[[], Any],
    engine: Any,
    get_session_dependency: Any = None,
) -> SSEProbeResult:
    """并发发起 N 条慢速 SSE 流，并后台采样 /metrics 的连接池与活跃流峰值。"""
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    previous_agent = getattr(app.state, "agent", None)
    previous = _install_overrides(app, session_factory, get_session_dependency)
    app.state.agent = SlowFakeStreamAgent(config.chunk_delay_seconds, config.chunk_count)
    sampler = _MetricsSampler(transport, config.metrics_interval_seconds, asyncio.Event())
    stats = _ProbeStats(
        started=time.monotonic(),
        pool_size=getattr(getattr(engine, "pool", None), "size", lambda: 0)(),
        max_overflow=(
            int(os.environ.get("DB_MAX_OVERFLOW", "0"))
            if config.max_overflow is None else config.max_overflow
        ),
        pool_timeout_seconds=(
            float(os.environ.get("DB_POOL_TIMEOUT", "2"))
            if config.pool_timeout_seconds is None else config.pool_timeout_seconds
        ),
    )
    thread_ids: list[str] = []
    try:
        thread_ids = await _seed_threads(session_factory, config.user_id, config.concurrency)
        sample_task = asyncio.create_task(sampler.run())
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            outcomes = await asyncio.gather(*(
                _one_stream(client, tid, config.user_id, config.request_timeout_seconds)
                for tid in thread_ids
            ))
        sampler.stop_event.set()
        await sample_task
    finally:
        sampler.stop_event.set()
        _restore_overrides(app, previous_agent, previous)
        await _cleanup_threads(session_factory, thread_ids)
    return _build_result(config, stats, sampler, outcomes)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SSE 长流并发连接池复现脚本")
    parser.add_argument("--tag", default="before", help="结果目录名，写入 benchmarks/results/<tag>/")
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--pool-size", type=int, default=2)
    parser.add_argument("--max-overflow", type=int, default=0)
    parser.add_argument("--pool-timeout", type=float, default=2.0)
    parser.add_argument("--chunk-delay", type=float, default=0.25)
    parser.add_argument("--chunks", type=int, default=8)
    parser.add_argument("--request-timeout", type=float, default=8.0)
    parser.add_argument("--user-id", type=int, default=DEFAULT_USER_ID)
    parser.add_argument("--result", type=Path, default=None, help="显式指定结果 JSON 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    # 必须先于 app.infra.database 导入设置，保证全局 engine 与 /metrics 使用小池
    os.environ["DB_POOL_SIZE"] = str(args.pool_size)
    os.environ["DB_MAX_OVERFLOW"] = str(args.max_overflow)
    os.environ["DB_POOL_TIMEOUT"] = str(args.pool_timeout)

    from app.infra.database import AsyncSessionFactory, engine, get_session
    from app.main import app

    config = SSEProbeConfig(
        concurrency=args.concurrency,
        user_id=args.user_id,
        chunk_delay_seconds=args.chunk_delay,
        chunk_count=args.chunks,
        request_timeout_seconds=args.request_timeout,
        max_overflow=args.max_overflow,
        pool_timeout_seconds=args.pool_timeout,
    )
    result = asyncio.run(
        run_sse_concurrency(
            app=app,
            config=config,
            get_session_dependency=get_session,
            session_factory=AsyncSessionFactory,
            engine=engine,
        )
    )
    result_path = args.result or (
        _SCRIPTS_DIR.parents[1] / "benchmarks" / "results" / args.tag / "sse_concurrency.json"
    )
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"[SSE 并发] 并发={result.concurrency} 池={result.pool_size}+{result.max_overflow} "
        f"超时={result.pool_timeout_seconds}s | 完成={result.completed} 失败={result.failed} "
        f"池超时={result.pool_timeout_failures} 请求超时={result.request_timeout_failures} "
        f"其他={result.other_failures} | /metrics 峰值检出连接="
        f"{result.peak_db_pool_checked_out_connections:g} 溢出={result.peak_db_pool_overflow:g} "
        f"活跃流={result.peak_active_sse_streams:g} | 错误类型={result.error_types} "
        f"| 结果={result_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
