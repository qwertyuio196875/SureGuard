"""Redis 缓存：短超时连接、TTL 抖动与 Cache-Aside 读写失效。"""
import asyncio
from collections.abc import Awaitable, Callable
import random
from typing import TypeVar

import redis.asyncio as aioredis
from pydantic import TypeAdapter, ValidationError
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.logging import get_logger
from app.infra.metrics import (
    cache_fallback_errors,
    cache_hits,
    cache_invalidations,
    cache_misses,
)

logger = get_logger(__name__)
# 网络/超时类异常均归入缓存故障回源，不吞业务与编程错误
_CACHE_ERRORS = (RedisError, OSError, asyncio.TimeoutError)
T = TypeVar("T")
_client: aioredis.Redis | None = None


def product_catalog_key(category: str | None) -> str:
    """产品目录缓存 key，读写两端共用。"""
    return "product:catalog:all" if category is None else f"product:catalog:{category}"


def thread_list_key(user_id: int) -> str:
    """用户会话列表缓存 key，读写两端共用。"""
    return f"chat_thread:list:{user_id}"


def get_redis() -> aioredis.Redis | None:
    """未启用 Redis 时返回 None；连接按需创建并在 lifespan 结束时关闭。"""
    global _client
    if not settings.redis.enabled:
        return None
    if _client is None:
        _client = aioredis.from_url(
            settings.redis.url,
            password=settings.redis.password,
            socket_connect_timeout=settings.redis.connect_timeout,
            socket_timeout=settings.redis.timeout,
            decode_responses=True,
        )
    return _client


async def close_redis() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        await client.aclose()


def _ttl_with_jitter(base: int) -> int:
    return int(base * (1 + random.uniform(0, settings.redis.ttl_jitter)))


async def _decode_hit(
    client: aioredis.Redis, key: str, adapter: TypeAdapter[T], raw: str
) -> T | None:
    """校验缓存命中值；内容损坏或结构过期时清理坏 key 并视为未命中。"""
    cache_hits.inc()
    try:
        return adapter.validate_json(raw)
    except (ValidationError, ValueError):
        # 不打印 payload 防止敏感信息进入日志；回源后覆盖刷新该 key
        cache_misses.inc()
        logger.warning("redis=%s 缓存反序列化失败，回源数据库并刷新缓存", key)
        try:
            await client.delete(key)
        except _CACHE_ERRORS as exc:
            cache_fallback_errors.inc()
            logger.warning("redis=%s 删除损坏缓存失败: %s", key, exc)
        return None


async def cache_get_or_load(
    key: str,
    adapter: TypeAdapter[T],
    loader: Callable[[], Awaitable[T]],
    *,
    ttl: int,
    empty_ttl: int | None = None,
) -> T:
    """先读缓存；未命中或内容损坏则加载数据并用 SET EX 原子写入（空结果使用短 TTL）。"""
    client = get_redis()
    if client is None:
        return await loader()
    try:
        raw = await client.get(key)
    except _CACHE_ERRORS as exc:
        cache_fallback_errors.inc()
        logger.warning("redis=%s 读取失败，回源数据库: %s", key, exc)
        return await loader()
    if raw is not None:
        cached = await _decode_hit(client, key, adapter, raw)
        if cached is not None:
            return cached
    else:
        cache_misses.inc()
    result = await loader()
    entry_ttl = ttl if result or empty_ttl is None else empty_ttl
    try:
        await client.set(key, adapter.dump_json(result), ex=_ttl_with_jitter(entry_ttl))
    except _CACHE_ERRORS as exc:
        cache_fallback_errors.inc()
        logger.warning("redis=%s 写入失败，回源结果照常返回: %s", key, exc)
    return result


async def cache_delete(key: str) -> None:
    """写库成功后失效缓存；删除失败只告警，旧值最多存活到 TTL 到期。"""
    client = get_redis()
    if client is None:
        return
    try:
        await client.delete(key)
        cache_invalidations.inc()
    except _CACHE_ERRORS as exc:
        cache_fallback_errors.inc()
        logger.warning("redis=%s 删除缓存失败，旧值最多存活至 TTL 到期: %s", key, exc)
