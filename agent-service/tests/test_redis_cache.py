"""Redis 缓存：产品目录与会话列表的 Cache-Aside、TTL 抖动、写后失效与故障回源。

默认使用 Testcontainers 启动真实 redis:7-alpine（随机端口），也可用 TEST_REDIS_URL
直连外部 Redis。所有测试通过公共 HTTP 接口与真实 Redis 状态断言行为。
"""
import re
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.infra import metrics as metrics_infra
from app.infra.database import engine
from app.infra.redis import thread_list_key
from app.main import app
from app.modules.chat_thread.models import ChatThread
from tests.conftest import TEST_USER_ID, FakeStreamAgent

pytestmark = pytest.mark.integration


def _counter_value(name: str) -> float:
    # prometheus_client 0.27 给 Counter 样本加 _total 后缀；无样本时语义上为 0
    for line in metrics_infra.render_metrics().decode().splitlines():
        if line.startswith(f"{name}_total ") or line.startswith(f"{name} "):
            return float(line.split()[1])
    return 0.0


class _QueryCounter:
    def __init__(self, table: str):
        self.table = table
        self.count = 0

    def before_cursor_execute(self, conn, cursor, statement, parameters, context, executemany):
        if re.search(rf"\bFROM\s+{self.table}\b", statement, re.IGNORECASE):
            self.count += 1


class _FakeCheckpointer:
    async def adelete_thread(self, thread_id):
        return None


async def _aget_state(config):
    return SimpleNamespace(values={"messages": []})


@pytest.fixture
def allow_nested_begin(monkeypatch):
    """conftest 外层事务未提交，测试内令 session.begin() 复用外层事务以验证写后失效。"""
    from contextlib import asynccontextmanager
    from sqlalchemy.ext.asyncio import AsyncSession

    @asynccontextmanager
    async def _reuse_outer_transaction(self, nested=False):
        yield self
        await self.flush()

    monkeypatch.setattr(AsyncSession, "begin", _reuse_outer_transaction)


@pytest.fixture
def agent_with_checkpointer():
    """conftest 的 FakeStreamAgent 缺少 checkpointer/aget_state，写删与历史消息用例补桩。"""
    previous = app.state.agent
    app.state.agent = SimpleNamespace(
        checkpointer=_FakeCheckpointer(),
        aget_state=_aget_state,
    )
    try:
        yield
    finally:
        app.state.agent = previous


@pytest.fixture(autouse=True)
async def redis_env(monkeypatch, redis_url):
    """每个用例使用干净的 Redis 连接与默认 TTL 配置，结束后关闭客户端。"""
    from app.infra import redis as redis_infra

    original_url = settings.redis.url
    original_enabled = settings.redis.enabled
    original_jitter = settings.redis.ttl_jitter
    monkeypatch.setattr(settings.redis, "url", redis_url)
    monkeypatch.setattr(settings.redis, "enabled", True)
    monkeypatch.setattr(settings.redis, "ttl_jitter", 0.2)
    await redis_infra.close_redis()
    yield
    await redis_infra.close_redis()


@pytest.fixture
async def redis_client(redis_env, redis_url):
    import redis.asyncio as aioredis

    client = aioredis.from_url(redis_url, decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.fixture
def count_queries():
    active: list[_QueryCounter] = []

    def start(table: str) -> _QueryCounter:
        counter = _QueryCounter(table)
        event.listen(engine.sync_engine, "before_cursor_execute", counter.before_cursor_execute)
        active.append(counter)
        return counter

    yield start
    for counter in active:
        event.remove(engine.sync_engine, "before_cursor_execute", counter.before_cursor_execute)


@pytest.fixture
async def committed_env(redis_client, _db_runtime):
    """真实 commit/rollback 边界：独立连接池 + 唯一 user_id，测试后清理该用户数据。"""
    from app.infra.database import get_session, get_session_factory
    from tests.test_sse_concurrency import _make_small_pool

    pool_engine, factory = await _make_small_pool(pool_size=5, pool_timeout=5.0)
    user_id = 960_000_000 + uuid.uuid4().int % 10_000_000
    headers = {"x-user-id": str(user_id)}
    key = thread_list_key(user_id)
    async with factory() as session, session.begin():
        session.add(ChatThread(user_id=user_id, title="[pytest] 真实事务初始会话"))

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.state.agent = FakeStreamAgent()
    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as ac:
            yield SimpleNamespace(client=ac, user_id=user_id, headers=headers, key=key, factory=factory)
    finally:
        app.dependency_overrides.clear()
        async with factory() as session, session.begin():
            await session.execute(delete(ChatThread).where(ChatThread.user_id == user_id))
        await redis_client.delete(key)
        await pool_engine.dispose()


async def test_real_commit_invalidates_cache_and_persists(committed_env, redis_client):
    """真实事务提交成功后才删缓存，独立会话可查到新数据。"""
    env = committed_env
    first = await env.client.get("/api/v1/chat-threads", headers=env.headers)
    assert first.status_code == 200
    assert await redis_client.exists(env.key) == 1

    created = await env.client.post(
        "/api/v1/chat-threads", json={"title": "真实提交会话"}, headers=env.headers
    )
    assert created.status_code == 200
    assert await redis_client.exists(env.key) == 0
    async with env.factory() as session:
        rows = (await session.execute(
            select(ChatThread).where(ChatThread.user_id == env.user_id)
        )).scalars().all()
    assert len(rows) == 2
    refreshed = await env.client.get("/api/v1/chat-threads", headers=env.headers)
    assert len(refreshed.json()) == 2
    assert await redis_client.exists(env.key) == 1


async def test_real_rollback_keeps_existing_cache(committed_env, redis_client, monkeypatch):
    """真实事务回滚时不删旧缓存、不落库脏数据。"""
    from sqlalchemy.exc import IntegrityError

    env = committed_env
    first = await env.client.get("/api/v1/chat-threads", headers=env.headers)
    assert await redis_client.exists(env.key) == 1
    invalidations_before = _counter_value("cache_invalidations")

    async def _boom(self, *args, **kwargs):
        raise IntegrityError("模拟约束冲突", {}, Exception())

    monkeypatch.setattr(AsyncSession, "flush", _boom)
    with pytest.raises(IntegrityError, match="模拟约束冲突"):
        await env.client.patch(
            f"/api/v1/chat-threads/{first.json()[0]['id']}",
            json={"title": "不应生效"},
            headers=env.headers,
        )
    assert await redis_client.exists(env.key) == 1
    assert _counter_value("cache_invalidations") == invalidations_before
    async with env.factory() as session:
        row = (await session.execute(
            select(ChatThread).where(ChatThread.user_id == env.user_id)
        )).scalar_one()
    assert row.title == "[pytest] 真实事务初始会话"
    assert (await env.client.get("/api/v1/chat-threads", headers=env.headers)).json() == first.json()


async def test_real_commit_succeeds_when_cache_delete_fails(committed_env, redis_client, monkeypatch, caplog):
    """删缓存失败只告警且计数，真实写事务已提交落库。"""
    import redis.asyncio as aioredis

    env = committed_env
    assert (await env.client.get("/api/v1/chat-threads", headers=env.headers)).status_code == 200
    errors_before = _counter_value("cache_fallback_errors")
    invalidations_before = _counter_value("cache_invalidations")

    async def _boom(self, *args, **kwargs):
        raise aioredis.RedisError("simulated redis delete failure")

    monkeypatch.setattr(aioredis.Redis, "delete", _boom)
    with caplog.at_level("WARNING"):
        response = await env.client.post(
            "/api/v1/chat-threads", json={"title": "删缓存失败仍落库"}, headers=env.headers
        )
    assert response.status_code == 200
    assert any(r.levelname == "WARNING" for r in caplog.records)
    assert _counter_value("cache_fallback_errors") == errors_before + 1
    assert _counter_value("cache_invalidations") == invalidations_before
    async with env.factory() as session:
        rows = (await session.execute(
            select(ChatThread).where(ChatThread.user_id == env.user_id)
        )).scalars().all()
    assert len(rows) == 2
    monkeypatch.undo()  # 恢复 delete，避免 fixture 清理缓存时仍命中故障注入


async def test_product_catalog_hit_matches_db_and_sets_key(client, redis_client, count_queries):
    """产品目录命中缓存时响应与查库完全一致，且不再访问数据库。"""
    counter = count_queries("products")
    first = await client.get("/api/v1/products")
    assert first.status_code == 200
    assert counter.count == 1
    assert await redis_client.exists("product:catalog:all") == 1

    second = await client.get("/api/v1/products")
    assert second.status_code == 200
    assert second.json() == first.json()
    assert counter.count == 1

    cat_counter = count_queries("products")
    c1 = await client.get("/api/v1/products", params={"category": "medical"})
    c2 = await client.get("/api/v1/products", params={"category": "medical"})
    assert c1.status_code == 200
    assert c2.json() == c1.json()
    assert await redis_client.exists("product:catalog:medical") == 1
    assert cat_counter.count == 1
    assert c1.json() == [p for p in first.json() if p["category"] == "medical"]


async def test_product_catalog_ttl_jitter_and_config(client, redis_client, monkeypatch):
    """TTL 按 300s 基础值叠加 0–20% 抖动，并受 REDIS_TTL_JITTER 配置控制。"""
    from app.infra import redis as redis_infra

    monkeypatch.setattr(redis_infra, "random", SimpleNamespace(uniform=lambda a, b: a))
    await client.get("/api/v1/products")
    assert 299 <= await redis_client.ttl("product:catalog:all") <= 300
    await redis_client.flushdb()

    monkeypatch.setattr(redis_infra, "random", SimpleNamespace(uniform=lambda a, b: b))
    await client.get("/api/v1/products")
    assert 359 <= await redis_client.ttl("product:catalog:all") <= 360
    await redis_client.flushdb()

    monkeypatch.setattr(settings.redis, "ttl_jitter", 0.1)
    await client.get("/api/v1/products")
    assert 329 <= await redis_client.ttl("product:catalog:all") <= 330


async def test_empty_results_use_short_ttl_and_avoid_db_penetration(client, redis_client, count_queries):
    """不存在分类与空会话列表使用 30s 短缓存，第二次请求不再查库。"""
    counter = count_queries("products")
    for _ in range(2):
        response = await client.get("/api/v1/products", params={"category": "not-exist-category"})
        assert response.status_code == 200
        assert response.json() == []
    assert counter.count == 1
    assert 29 <= await redis_client.ttl("product:catalog:not-exist-category") <= 36

    empty_user = TEST_USER_ID + 777
    thread_counter = count_queries("chat_threads")
    for _ in range(2):
        response = await client.get(
            "/api/v1/chat-threads", headers={"x-user-id": str(empty_user)}
        )
        assert response.status_code == 200
        assert response.json() == []
    assert thread_counter.count == 1
    assert 29 <= await redis_client.ttl(f"chat_thread:list:{empty_user}") <= 36


async def test_chat_thread_list_cached_isolated_and_timezone_preserved(
    client, redis_client, chat_thread, count_queries
):
    """会话列表按用户隔离、60s TTL 抖动，时间字段时区在往返后保持不变。"""
    counter = count_queries("chat_threads")
    headers_a = {"x-user-id": str(TEST_USER_ID)}
    r1 = await client.get("/api/v1/chat-threads", headers=headers_a)
    r2 = await client.get("/api/v1/chat-threads", headers=headers_a)
    assert r1.status_code == 200
    assert len(r1.json()) == 1
    assert r2.json() == r1.json()
    assert counter.count == 1
    for item in r1.json():
        assert datetime.fromisoformat(item["created_at"]).tzinfo is not None
        assert datetime.fromisoformat(item["updated_at"]).tzinfo is not None
    assert 59 <= await redis_client.ttl(f"chat_thread:list:{TEST_USER_ID}") <= 72

    other_user = TEST_USER_ID + 1
    other_counter = count_queries("chat_threads")
    ro = await client.get("/api/v1/chat-threads", headers={"x-user-id": str(other_user)})
    assert ro.status_code == 200
    assert ro.json() == []
    assert other_counter.count == 1
    assert await redis_client.exists(f"chat_thread:list:{TEST_USER_ID}") == 1


async def test_thread_writes_invalidate_only_own_user_cache(
    client, redis_client, chat_thread, agent_with_checkpointer, allow_nested_begin
):
    """新增/重命名/删除提交后删本用户 key，不影响其他用户缓存。"""
    headers_a = {"x-user-id": str(TEST_USER_ID)}
    headers_b = {"x-user-id": str(TEST_USER_ID + 1)}
    key_a = f"chat_thread:list:{TEST_USER_ID}"
    key_b = f"chat_thread:list:{TEST_USER_ID + 1}"
    assert (await client.get("/api/v1/chat-threads", headers=headers_a)).status_code == 200
    assert (await client.get("/api/v1/chat-threads", headers=headers_b)).status_code == 200
    assert await redis_client.exists(key_a) == 1
    assert await redis_client.exists(key_b) == 1
    invalidations_before = _counter_value("cache_invalidations")

    created = await client.post("/api/v1/chat-threads", json={"title": "新会话"}, headers=headers_a)
    assert created.status_code == 200
    assert await redis_client.exists(key_a) == 0
    assert await redis_client.exists(key_b) == 1
    listed = await client.get("/api/v1/chat-threads", headers=headers_a)
    assert len(listed.json()) == 2
    assert await redis_client.exists(key_a) == 1

    patched = await client.patch(
        f"/api/v1/chat-threads/{chat_thread.id}", json={"title": "改名了"}, headers=headers_a
    )
    assert patched.status_code == 200
    assert await redis_client.exists(key_a) == 0
    listed = await client.get("/api/v1/chat-threads", headers=headers_a)
    assert any(t["title"] == "改名了" for t in listed.json())

    deleted = await client.delete(f"/api/v1/chat-threads/{chat_thread.id}", headers=headers_a)
    assert deleted.status_code == 204
    assert await redis_client.exists(key_a) == 0
    listed = await client.get("/api/v1/chat-threads", headers=headers_a)
    assert len(listed.json()) == 1
    assert await redis_client.exists(key_b) == 1
    assert _counter_value("cache_invalidations") == invalidations_before + 3


async def test_db_write_failure_keeps_existing_cache(
    client, redis_client, chat_thread, monkeypatch, allow_nested_begin
):
    """数据库写入失败/回滚时不删缓存、不产生脏缓存。"""
    from app.modules.chat_thread.repository import ChatThreadRepository

    headers = {"x-user-id": str(TEST_USER_ID)}
    key = f"chat_thread:list:{TEST_USER_ID}"
    first = await client.get("/api/v1/chat-threads", headers=headers)
    assert first.status_code == 200
    assert await redis_client.exists(key) == 1
    invalidations_before = _counter_value("cache_invalidations")
    errors_before = _counter_value("cache_fallback_errors")

    async def _boom(self, user_id, id):
        raise RuntimeError("模拟数据库写入失败")

    monkeypatch.setattr(ChatThreadRepository, "required_owner", _boom)
    with pytest.raises(RuntimeError, match="模拟数据库写入失败"):
        await client.patch(
            f"/api/v1/chat-threads/{chat_thread.id}", json={"title": "不应生效"}, headers=headers
        )

    assert await redis_client.exists(key) == 1
    assert (await client.get("/api/v1/chat-threads", headers=headers)).json() == first.json()
    assert _counter_value("cache_invalidations") == invalidations_before
    assert _counter_value("cache_fallback_errors") == errors_before


async def test_redis_failure_falls_back_to_db_and_recovers(
    committed_env, redis_client, caplog, monkeypatch, redis_url
):
    """Redis 不可达时读接口回源数据库并记 WARN/错误计数，恢复后缓存重新生效。"""
    from app.infra import redis as redis_infra

    env = committed_env
    errors_before = _counter_value("cache_fallback_errors")
    monkeypatch.setattr(settings.redis, "url", "redis://127.0.0.1:1/0")
    await redis_infra.close_redis()

    with caplog.at_level("WARNING"):
        products = await env.client.get("/api/v1/products")
        threads = await env.client.get("/api/v1/chat-threads", headers=env.headers)
    assert products.status_code == 200 and len(products.json()) >= 1
    assert threads.status_code == 200 and len(threads.json()) == 1
    assert any(r.levelname == "WARNING" for r in caplog.records)
    assert _counter_value("cache_fallback_errors") > errors_before

    monkeypatch.setattr(settings.redis, "url", redis_url)
    await redis_infra.close_redis()
    await redis_client.flushdb()
    assert (await env.client.get("/api/v1/products")).json() == products.json()
    assert await redis_client.exists("product:catalog:all") == 1
    hits_before = _counter_value("cache_hits")
    assert (await env.client.get("/api/v1/products")).json() == products.json()
    assert _counter_value("cache_hits") == hits_before + 1


async def test_out_of_scope_endpoints_create_no_cache_keys(
    client, redis_client, chat_thread, agent_with_checkpointer
):
    """候选产品与历史消息接口不产生任何缓存 key。"""
    candidates = await client.get("/api/v1/products/candidates", params={"categories": ["medical"]})
    history = await client.get(
        f"/api/v1/chat-threads/{chat_thread.id}/messages",
        headers={"x-user-id": str(TEST_USER_ID)},
    )
    assert candidates.status_code == 200
    assert history.status_code == 200
    assert await redis_client.keys("*") == []


async def test_metrics_endpoint_exposes_cache_counters(
    client, redis_client, monkeypatch, allow_nested_begin, redis_url
):
    """GET /metrics 暴露 4 个缓存计数并随缓存动作变化。"""
    from app.infra import redis as redis_infra

    misses_before = _counter_value("cache_misses")
    hits_before = _counter_value("cache_hits")
    invalidations_before = _counter_value("cache_invalidations")
    errors_before = _counter_value("cache_fallback_errors")
    await client.get("/api/v1/products")
    assert _counter_value("cache_misses") == misses_before + 1
    await client.get("/api/v1/products")
    assert _counter_value("cache_hits") == hits_before + 1

    monkeypatch.setattr(settings.redis, "url", "redis://127.0.0.1:1/0")
    await redis_infra.close_redis()
    assert (await client.get("/api/v1/products")).status_code == 200
    assert _counter_value("cache_fallback_errors") == errors_before + 1

    monkeypatch.setattr(settings.redis, "url", redis_url)
    await redis_infra.close_redis()
    await redis_client.flushdb()
    await client.get("/api/v1/products")
    assert (await client.post(
        "/api/v1/chat-threads", json={"title": "失效计数"},
        headers={"x-user-id": str(TEST_USER_ID)},
    )).status_code == 200
    assert _counter_value("cache_invalidations") == invalidations_before + 1

    response = await client.get("/metrics")
    assert response.status_code == 200
    for name in ("cache_hits", "cache_misses", "cache_invalidations", "cache_fallback_errors"):
        assert f"# TYPE {name}_total counter" in response.text


@pytest.mark.parametrize("raw", ["{not-json", '{"unexpected": true}'])
async def test_corrupted_cache_falls_back_to_db_and_refreshes(
    client, redis_client, chat_thread, raw
):
    """缓存损坏或结构过期时接口仍 200，回源数据库并覆盖刷新坏 key。"""
    from app.infra.redis import product_catalog_key, thread_list_key

    key = product_catalog_key(None)
    await redis_client.set(key, raw)
    response = await client.get("/api/v1/products")
    assert response.status_code == 200
    assert len(response.json()) >= 1
    assert await redis_client.get(key) != raw
    assert (await client.get("/api/v1/products")).json() == response.json()

    thread_key = thread_list_key(TEST_USER_ID)
    await redis_client.set(thread_key, raw)
    threads = await client.get(
        "/api/v1/chat-threads", headers={"x-user-id": str(TEST_USER_ID)}
    )
    assert threads.status_code == 200
    assert len(threads.json()) == 1
    assert (await redis_client.get(thread_key)) != raw


def test_cache_key_builders_match_http_keys():
    """集中管理的 key 构造函数与接口/失效侧使用的字符串一致。"""
    from app.infra.redis import product_catalog_key, thread_list_key

    assert product_catalog_key(None) == "product:catalog:all"
    assert product_catalog_key("medical") == "product:catalog:medical"
    assert thread_list_key(TEST_USER_ID) == f"chat_thread:list:{TEST_USER_ID}"


async def test_redis_disabled_serves_from_db(client, chat_thread, monkeypatch):
    """禁用 Redis 时服务仍正常返回数据库数据。"""
    from app.infra import redis as redis_infra

    monkeypatch.setattr(settings.redis, "enabled", False)
    await redis_infra.close_redis()
    assert redis_infra.get_redis() is None
    products = await client.get("/api/v1/products")
    threads = await client.get("/api/v1/chat-threads", headers={"x-user-id": str(TEST_USER_ID)})
    assert products.status_code == 200 and len(products.json()) >= 1
    assert threads.status_code == 200 and len(threads.json()) == 1
