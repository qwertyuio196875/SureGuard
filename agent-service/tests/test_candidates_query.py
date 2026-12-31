"""候选产品单 SQL 改造的等价性矩阵、单 SQL 断言与理赔查询回归。"""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import event, select, text

from app.modules.claims.models import Claim
from app.modules.claims.repository import ClaimRepository
from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository

# 独立高位产品 id 段，避开种子产品 1~12 与合成数据 910000000 段
_TEST_PRODUCT_ID_START = 940_000_000
_TEST_USER_ID = 940_000_900
_TEST_OTHER_USER_ID = 940_000_901

_TEST_PRODUCTS = (
    (1, "life", Decimal("100.00"), "active"),
    (2, "life", Decimal("100.00"), "active"),  # 与 1 同价，按 id 升序
    (3, "life", Decimal("50.00"), "active"),
    (4, "life", None, "active"),  # 不传上限时排最后
    (5, "life", Decimal("10.00"), "inactive"),  # 停售必须排除
    (6, "medical", Decimal("200.00"), "active"),
    (7, "medical", Decimal("300.00"), "active"),
    (8, "medical", Decimal("150.00"), "active"),
    (9, "medical", None, "active"),
    (10, "accident", Decimal("1000.00"), "active"),
    (11, "accident", Decimal("100.00"), "active"),  # 恰好等于上限时被排除
    (12, "critical_illness", Decimal("50.00"), "inactive"),
)

_MATRIX = (
    (["life", "medical", "life"], None, 2),
    (["life", "medical", "life"], Decimal("100.00"), 5),
    (["medical", "life", "accident", "critical_illness"], None, 3),
    (["accident", "life"], Decimal("1000.00"), 10),
    (["medical", "unknown_category", "medical"], Decimal("250.00"), 1),
    (["critical_illness"], None, 5),
    ([], None, 5),
    (["life"], None, 0),
    (["medical", "life", "accident", "medical"], Decimal("100.00"), 2),
)


async def _reference_find_candidates(session, categories, premium_min, limit_per_category):
    """改造前逐险种循环实现的 oracle，在同一数据快照上逐参数比对。"""
    candidate_products: list[Product] = []
    for category in dict.fromkeys(categories):
        conditions = [Product.status == "active", Product.category == category]
        if premium_min is not None:
            conditions.append(Product.min_premium < premium_min)
        products = await session.scalars(
            select(Product)
            .where(*conditions)
            .order_by(Product.min_premium.asc().nullslast(), Product.id.asc())
            .limit(limit_per_category)
        )
        candidate_products.extend(products.all())
    return candidate_products


async def _seed_products(db_session) -> None:
    rows = [
        {
            "id": _TEST_PRODUCT_ID_START + offset,
            "name": f"[pytest] 候选等价产品 {offset}",
            "clause_name": f"[pytest] 条款 {offset}.pdf",
            "category": category,
            "insurer": "[pytest] 保险公司",
            "min_premium": min_premium,
            "status": status,
        }
        for offset, category, min_premium, status in _TEST_PRODUCTS
    ]
    await db_session.execute(
        text(
            "INSERT INTO products (id, name, clause_name, category, insurer, min_premium, status) "
            "VALUES (:id, :name, :clause_name, :category, :insurer, :min_premium, :status)"
        ),
        rows,
    )


async def test_find_candidates_matches_reference_matrix(db_session):
    await _seed_products(db_session)
    repository = ProductRepository(db_session)
    for categories, premium_min, limit_per_category in _MATRIX:
        actual = await repository.find_candidates(categories, premium_min, limit_per_category)
        expected = await _reference_find_candidates(
            db_session, categories, premium_min, limit_per_category
        )
        assert [p.id for p in actual] == [p.id for p in expected], (
            f"参数不一致: categories={categories}, premium_min={premium_min}, "
            f"limit_per_category={limit_per_category}"
        )


async def test_find_candidates_emits_single_select(db_session):
    await _seed_products(db_session)
    statements: list[str] = []

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    sync_bind = db_session.sync_session.get_bind()
    event.listen(sync_bind, "before_cursor_execute", _before_cursor_execute)
    try:
        products = await ProductRepository(db_session).find_candidates(
            ["life", "medical", "life"], Decimal("500.00"), 3
        )
    finally:
        event.remove(sync_bind, "before_cursor_execute", _before_cursor_execute)

    assert len(statements) == 1
    assert "row_number()" in statements[0]
    assert len(products) > 0


async def test_claim_list_by_user_order_and_isolation(db_session):
    for user_id in (_TEST_USER_ID, _TEST_OTHER_USER_ID):
        await db_session.execute(
            text(
                "INSERT INTO users (id, username, email, password_hash) "
                "VALUES (:id, :username, :email, 'pytest-only')"
            ),
            {
                "id": user_id,
                "username": f"pytest-candidates-{user_id}",
                "email": f"pytest-candidates-{user_id}@test.local",
            },
        )

    same_time = datetime(2026, 1, 10, tzinfo=timezone.utc)
    # 同刻理赔按 id 升序兜底，UUID 必须固定，避免随机 uuid4 导致期望顺序抖动
    claims = [
        (UUID(int=3), _TEST_USER_ID, "PYTEST-ORD-3", datetime(2026, 1, 1, tzinfo=timezone.utc)),
        (UUID(int=2), _TEST_USER_ID, "PYTEST-ORD-2", same_time),
        (UUID(int=1), _TEST_USER_ID, "PYTEST-ORD-1", same_time),
        (UUID(int=4), _TEST_OTHER_USER_ID, "PYTEST-OTHER", datetime(2026, 2, 1, tzinfo=timezone.utc)),
    ]
    await db_session.execute(
        text(
            "INSERT INTO claims (id, user_id, claim_number, claim_type, status, submitted_at) "
            "VALUES (:id, :user_id, :claim_number, 'medical', 'submitted', :submitted_at)"
        ),
        [
            {"id": cid, "user_id": uid, "claim_number": number, "submitted_at": at}
            for cid, uid, number, at in claims
        ],
    )

    found = await ClaimRepository(db_session).list_by_user(_TEST_USER_ID)
    assert [c.claim_number for c in found] == ["PYTEST-ORD-1", "PYTEST-ORD-2", "PYTEST-ORD-3"]
    assert all(c.user_id == _TEST_USER_ID for c in found)

    # 同刻提交按 id 升序兜底
    same_time_ids = [c.id for c in found if c.claim_number in ("PYTEST-ORD-1", "PYTEST-ORD-2")]
    assert same_time_ids == sorted(same_time_ids)
