"""合成数据小规模生成与清理测试（在 db_session 外层事务内回滚，不污染种子数据）。"""
import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration

from scripts.generate_synthetic_data import (
    CATEGORIES,
    CLAIM_STATUSES,
    PRODUCT_NAME_PREFIX,
    SYNTH_ID_START,
    SyntheticDataConfig,
    cleanup_synthetic_data,
    generate_synthetic_data,
)


async def _count(db_session, table: str) -> int:
    return (await db_session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()


async def _distinct(db_session, sql: str) -> set:
    return set((await db_session.execute(text(sql))).scalars())


async def _assert_distribution(db_session) -> None:
    categories = await _distinct(
        db_session, f"SELECT DISTINCT category FROM products WHERE id >= {SYNTH_ID_START}"
    )
    statuses = await _distinct(
        db_session, f"SELECT DISTINCT status FROM products WHERE id >= {SYNTH_ID_START}"
    )
    claim_types = await _distinct(
        db_session, "SELECT DISTINCT claim_type FROM claims WHERE claim_number LIKE 'SYNTH-%'"
    )
    claim_statuses = await _distinct(
        db_session, "SELECT DISTINCT status FROM claims WHERE claim_number LIKE 'SYNTH-%'"
    )
    assert categories == set(CATEGORIES)
    assert statuses == {"active", "inactive"}
    assert claim_types == set(CATEGORIES)
    assert claim_statuses == set(CLAIM_STATUSES)


async def _assert_fk_isolation(db_session) -> None:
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


async def _assert_counts(db_session, users: int, products: int, claims: int) -> None:
    assert await _count(db_session, "users") == users
    assert await _count(db_session, "products") == products
    assert await _count(db_session, "claims") == claims


async def test_generate_and_cleanup_synthetic_data(db_session):
    base = (await _count(db_session, "users"), await _count(db_session, "products"), await _count(db_session, "claims"))
    config = SyntheticDataConfig(users=20, products=200, claims=1000, seed=0, batch_size=50)
    inserted = await generate_synthetic_data(db_session.bind, config)
    assert inserted == {"users": 20, "products": 200, "claims": 1000}
    await _assert_counts(db_session, base[0] + 20, base[1] + 200, base[2] + 1000)
    await _assert_distribution(db_session)
    await _assert_fk_isolation(db_session)

    deleted = await cleanup_synthetic_data(db_session.bind, seed=0)
    assert deleted == inserted
    await _assert_counts(db_session, *base)
    leftover = await _distinct(
        db_session, f"SELECT id FROM products WHERE name LIKE '{PRODUCT_NAME_PREFIX}%'"
    )
    assert leftover == set()
