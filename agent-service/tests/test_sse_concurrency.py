"""SSE 并发核心函数的快速离线可重复验证（默认测试范围，秒级完成）。"""
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.integration

from app.core.config import settings
from app.infra.database import get_session, get_session_factory
from app.main import app
from scripts.sse_concurrency import run_sse_concurrency


async def _make_small_pool(pool_size: int, pool_timeout: float):
    """独立于 conftest 全局引擎的小连接池，验证真实 SQLAlchemy 排队/超时语义。"""
    engine = create_async_engine(
        settings.db.url,
        pool_size=pool_size,
        max_overflow=0,
        pool_timeout=pool_timeout,
        pool_pre_ping=True,
    )
    return engine, async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


async def _probe(engine, factory, concurrency: int, delay: float, chunk_count: int):
    previous_override = app.dependency_overrides.get(get_session_factory)
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        return await run_sse_concurrency(
            app=app,
            get_session_dependency=get_session,
            session_factory=factory,
            engine=engine,
            concurrency=concurrency,
            chunk_delay_seconds=delay,
            chunk_count=chunk_count,
            request_timeout_seconds=5.0,
            max_overflow=0,
            pool_timeout_seconds=0.2,
        )
    finally:
        app.dependency_overrides.pop(get_session_factory, None)
        if previous_override is not None:
            app.dependency_overrides[get_session_factory] = previous_override
        await engine.dispose()


async def test_sse_probe_all_completes_when_concurrency_within_pool():
    engine, factory = await _make_small_pool(pool_size=2, pool_timeout=1.0)
    result = await _probe(engine, factory, concurrency=2, delay=0.02, chunk_count=2)

    assert result.completed == 2
    assert result.failed == 0
    assert result.pool_timeout_failures == 0
    assert result.engine_pool_size == 2


async def test_sse_probe_completes_when_stream_releases_connection():
    """1 连接小池 6 条并发慢流：归属校验后释放连接，全部完成且无池超时。"""
    engine, factory = await _make_small_pool(pool_size=1, pool_timeout=0.2)
    result = await _probe(engine, factory, concurrency=6, delay=0.05, chunk_count=3)

    assert result.completed == 6, result.error_types
    assert result.failed == 0, result.error_types
    assert result.pool_timeout_failures == 0, result.error_types
    assert result.peak_db_pool_checked_out_connections <= 1
    assert result.peak_active_sse_streams >= 2
