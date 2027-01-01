"""合成数据规模下的 EXPLAIN 索引命中断言（spec L168）。

数据在 db_session 外层事务内批量生成，随测试回滚；不关闭顺序扫描、
不写库外表，按真实规划器计划断言目标索引被使用。
"""
import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration

_EXPLAIN_USER_ID = 970_000_001
_EXPLAIN_PRODUCT_ID_BASE = 970_000_000
_CLAIM_USERS = 100
_CLAIM_PER_USER = 200
_CLAIM_ROWS = _CLAIM_USERS * _CLAIM_PER_USER
_PRODUCT_ROWS = 4_000


async def _explain(db_session, sql: str, params: dict | None = None) -> str:
    plan = await db_session.execute(text(f"EXPLAIN {sql}"), params or {})
    return "\n".join(row[0] for row in plan.all())


async def test_explain_uses_covering_indexes_on_synthetic_scale(db_session):
    """理赔按用户+时间排序与在售候选产品查询均命中 0002 迁移新增的索引。"""
    # 100 个用户各 200 笔理赔，物理按用户分组且时间单调递减：目标用户约 1%，
    # 排序与索引一致，真实规划器应直接走索引而非位图扫描后排序
    await db_session.execute(text(
        "INSERT INTO users (id, username, email, password_hash) "
        "SELECT :uid + g - 1, 'explain-u-' || g, 'explain-u-' || g || '@test.local', 'pytest-only' "
        "FROM generate_series(1, :n) g"
    ), {"uid": _EXPLAIN_USER_ID, "n": _CLAIM_USERS})
    await db_session.execute(text(
        "INSERT INTO claims (id, user_id, claim_number, claim_type, status, submitted_at) "
        "SELECT gen_random_uuid(), :uid + ((g - 1) / :per_user), 'EXPL-CLM-' || g, 'medical', 'submitted', "
        "now() - (g * interval '1 minute') "
        "FROM generate_series(1, :rows) g"
    ), {"uid": _EXPLAIN_USER_ID, "per_user": _CLAIM_PER_USER, "rows": _CLAIM_ROWS})

    # 4 个险种各 1000 条在售产品，起保费分散在 10~509 之间
    await db_session.execute(text(
        "INSERT INTO products (id, name, clause_name, category, insurer, image_url, description, "
        "min_premium, status) "
        "SELECT :base + g, 'explain-p-' || g, 'explain-c-' || g, "
        "(ARRAY['medical', 'critical_illness', 'accident', 'life'])[1 + (g % 4)], "
        "'explain-insurer', '', '', (g % 500) + 10.00, 'active' "
        "FROM generate_series(1, :rows) g"
    ), {"base": _EXPLAIN_PRODUCT_ID_BASE, "rows": _PRODUCT_ROWS})

    await db_session.execute(text("ANALYZE claims"))
    await db_session.execute(text("ANALYZE products"))

    claim_plan = await _explain(
        db_session,
        "SELECT id, claim_number, submitted_at FROM claims "
        "WHERE user_id = :uid ORDER BY submitted_at DESC, id ASC",
        {"uid": _EXPLAIN_USER_ID},
    )
    assert "idx_claims_user_submitted" in claim_plan, claim_plan
    assert "Seq Scan on claims" not in claim_plan, claim_plan

    product_plan = await _explain(
        db_session,
        "SELECT id, min_premium FROM products "
        "WHERE status = 'active' AND category IN ('medical', 'life') "
        "AND min_premium < 200.00 "
        "ORDER BY min_premium ASC NULLS LAST, id ASC LIMIT 5",
    )
    assert "idx_products_active_candidates" in product_plan, product_plan
    assert "Seq Scan on products" not in product_plan, product_plan
