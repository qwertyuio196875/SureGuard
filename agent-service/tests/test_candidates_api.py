"""候选产品 HTTP 接口参数矩阵与单 SQL 断言（spec L165）。"""
import pytest
from sqlalchemy import event

from app.infra.database import engine
from tests.test_candidates_query import (
    _MATRIX,
    _reference_find_candidates,
    _seed_products,
)
from tests.test_redis_cache import _QueryCounter

pytestmark = pytest.mark.integration


async def test_candidates_http_matrix_matches_repository_with_single_sql(client, db_session):
    """HTTP 参数矩阵结果与 Repository 参考实现一致，每次请求 products 只查 1 条 SQL。"""
    await _seed_products(db_session)

    for categories, premium_min, limit_per_category in _MATRIX:
        params = {"categories": categories, "limit_per_category": limit_per_category}
        if premium_min is not None:
            params["premium_min"] = str(premium_min)

        counter = _QueryCounter("products")
        sync_bind = engine.sync_engine
        event.listen(sync_bind, "before_cursor_execute", counter.before_cursor_execute)
        try:
            response = await client.get("/api/v1/products/candidates", params=params)
        finally:
            event.remove(sync_bind, "before_cursor_execute", counter.before_cursor_execute)

        expected = await _reference_find_candidates(
            db_session, categories, premium_min, limit_per_category
        )
        if not categories:
            # Query(min_length=1) 在 HTTP 边界拒绝空险种列表
            assert response.status_code == 422
            continue
        assert response.status_code == 200, response.text
        assert [p["id"] for p in response.json()] == [p.id for p in expected], (
            f"HTTP 参数不一致: {params}"
        )
        assert counter.count == 1, f"候选产品查询应为单 SQL，实际 {counter.count} 条: {params}"
