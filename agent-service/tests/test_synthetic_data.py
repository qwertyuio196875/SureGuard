"""合成数据小规模生成与清理测试（在 db_session 外层事务内回滚，不污染种子数据）。"""
import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration

from scripts.generate_synthetic_data import (
    CATEGORIES,
    CLAIM_STATUSES,
    PRODUCT_NAME_PREFIX,
    SYNTH_ID_START,
    cleanup_synthetic_data,
    generate_synthetic_data,
)


async def _count(db_session, table: str) -> int:
    return (await db_session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()


async def test_generate_and_cleanup_synthetic_data(db_session):
    base_products = await _count(db_session, "products")
    base_users = await _count(db_session, "users")
    base_claims = await _count(db_session, "claims")

    inserted = await generate_synthetic_data(
        db_session.bind, users=20, products=200, claims=1000, seed=0, batch_size=50
    )
    assert inserted == {"users": 20, "products": 200, "claims": 1000}
    assert await _count(db_session, "users") == base_users + 20
    assert await _count(db_session, "products") == base_products + 200
    assert await _count(db_session, "claims") == base_claims + 1000

    categories = set(
        (await db_session.execute(text("SELECT DISTINCT category FROM products WHERE id >= :low"), {"low": SYNTH_ID_START})).scalars()
    )
    statuses = set(
        (await db_session.execute(text("SELECT DISTINCT status FROM products WHERE id >= :low"), {"low": SYNTH_ID_START})).scalars()
    )
    claim_types = set(
        (await db_session.execute(text("SELECT DISTINCT claim_type FROM claims WHERE claim_number LIKE 'SYNTH-%'"))).scalars()
    )
    claim_statuses = set(
        (await db_session.execute(text("SELECT DISTINCT status FROM claims WHERE claim_number LIKE 'SYNTH-%'"))).scalars()
    )
    assert categories == set(CATEGORIES)
    assert statuses == {"active", "inactive"}
    assert claim_types == set(CATEGORIES)
    assert claim_statuses == set(CLAIM_STATUSES)

    # 外键均指向合成段，不触碰种子主键
    fk_violations = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM claims c "
                "WHERE c.claim_number LIKE 'SYNTH-%' "
                "AND (c.user_id NOT BETWEEN :low AND :high "
                "OR c.product_id IS NULL OR c.product_id NOT BETWEEN :low AND :high)"
            ),
            {"low": SYNTH_ID_START, "high": SYNTH_ID_START + 10_000_000},
        )
    ).scalar_one()
    assert fk_violations == 0

    deleted = await cleanup_synthetic_data(db_session.bind, seed=0)
    assert deleted == inserted
    assert await _count(db_session, "users") == base_users
    assert await _count(db_session, "products") == base_products
    assert await _count(db_session, "claims") == base_claims
    leftover = (
        await db_session.execute(
            text(f"SELECT count(*) FROM products WHERE name LIKE '{PRODUCT_NAME_PREFIX}%'")
        )
    ).scalar_one()
    assert leftover == 0
