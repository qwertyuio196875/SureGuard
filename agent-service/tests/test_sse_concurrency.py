"""SSE 并发核心函数的快速离线可重复验证（默认测试范围，秒级完成）。"""
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.infra.database import get_session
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


async def test_sse_probe_all_completes_when_concurrency_within_pool():
    engine, factory = await _make_small_pool(pool_size=2, pool_timeout=1.0)
    try:
        result = await run_sse_concurrency(
            app=app,
            get_session_dependency=get_session,
            session_factory=factory,
            engine=engine,
            concurrency=2,
            chunk_delay_seconds=0.02,
            chunk_count=2,
            request_timeout_seconds=5.0,
            max_overflow=0,
            pool_timeout_seconds=1.0,
        )
    finally:
        await engine.dispose()

    assert result.completed == 2
    assert result.failed == 0
    assert result.pool_timeout_failures == 0
    assert result.engine_pool_size == 2


async def test_sse_probe_reports_pool_timeout_when_concurrency_exceeds_pool():
    engine, factory = await _make_small_pool(pool_size=1, pool_timeout=0.2)
    try:
        result = await run_sse_concurrency(
            app=app,
            get_session_dependency=get_session,
            session_factory=factory,
            engine=engine,
            concurrency=6,
            chunk_delay_seconds=0.15,
            chunk_count=4,
            request_timeout_seconds=4.0,
            max_overflow=0,
            pool_timeout_seconds=0.2,
        )
    finally:
        await engine.dispose()

    assert result.completed + result.failed == 6
    assert result.pool_timeout_failures > 0, result.error_types
    assert result.failed > 0
