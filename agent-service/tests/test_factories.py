"""数据工厂约束、覆盖与事务回滚隔离验证。"""
import pytest
from sqlalchemy import text

from app.infra.database import engine
from tests.factories import (
    create_chat_thread,
    create_claim,
    create_handoff_ticket,
    create_product,
    create_user,
)

pytestmark = pytest.mark.integration

_TAG_A = "pytest-factory-a"
_TAG_B = "pytest-factory-b"


async def test_factories_generate_constraint_safe_unique_defaults(db_session):
    """不传参时五类工厂都能生成满足约束且不冲突的默认值。"""
    user_a = await create_user(db_session)
    user_b = await create_user(db_session)
    assert user_a["id"] != user_b["id"]
    assert user_a["username"] != user_b["username"]
    assert user_a["email"] != user_b["email"]

    product_a = await create_product(db_session)
    product_b = await create_product(db_session)
    assert product_a.id != product_b.id
    assert product_a.category in ("medical", "critical_illness", "accident", "life")
    assert product_a.status == "active"

    thread = await create_chat_thread(db_session, user_id=user_a["id"])
    assert thread.user_id == user_a["id"]
    assert thread.id is not None

    claim_a = await create_claim(db_session, user_id=user_a["id"])
    claim_b = await create_claim(db_session, user_id=user_a["id"])
    assert claim_a.claim_number != claim_b.claim_number
    assert claim_a.claim_type in ("medical", "critical_illness", "accident", "life")
    assert claim_a.status in ("submitted", "reviewing", "approved", "rejected", "paid")
    assert claim_a.submitted_at is not None

    ticket_a = await create_handoff_ticket(db_session, user_id=user_a["id"])
    ticket_b = await create_handoff_ticket(db_session, user_id=user_a["id"])
    assert ticket_a.ticket_no != ticket_b.ticket_no
    assert ticket_a.status in ("pending", "processing", "closed")
    assert ticket_a.created_at is not None


async def test_factories_accept_keyword_overrides_and_auto_create_parent_user(db_session):
    """覆盖任意字段生效；未传 user_id 的从属工厂自动建父用户满足外键。"""
    product = await create_product(
        db_session, category="life", min_premium=None, status="inactive"
    )
    assert product.category == "life"
    assert product.min_premium is None
    assert product.status == "inactive"

    claim = await create_claim(db_session, claim_type="accident", status="paid", amount="12.34")
    user_id = claim.user_id
    assert claim.claim_type == "accident"
    assert claim.status == "paid"

    ticket = await create_handoff_ticket(db_session, status="processing", thread_id="fact-thread")
    assert ticket.status == "processing"
    assert ticket.thread_id == "fact-thread"
    assert ticket.user_id != user_id  # 各自自动建父用户，不撞唯一约束

    users = (await db_session.execute(
        text("SELECT id FROM users WHERE id IN (:a, :b)"),
        {"a": claim.user_id, "b": ticket.user_id},
    )).scalars().all()
    assert set(users) == {claim.user_id, ticket.user_id}


async def test_factory_rows_roll_back_with_outer_transaction(db_session):
    """工厂只 flush 不 commit：同事务可见，另一条连接看不到。"""
    await create_user(db_session, username=_TAG_A, email=f"{_TAG_A}@test.local")
    assert (await db_session.execute(
        text("SELECT count(*) FROM users WHERE username = :tag"), {"tag": _TAG_A}
    )).scalar_one() == 1
    async with engine.connect() as probe:
        assert (await probe.execute(
            text("SELECT count(*) FROM users WHERE username = :tag"), {"tag": _TAG_A}
        )).scalar_one() == 0


async def test_previous_test_factory_rows_are_not_visible(db_session):
    """上一个用例造的行随外层事务回滚，本用例在独立连接与事务里都查不到。"""
    async with engine.connect() as probe:
        left = (await probe.execute(
            text("SELECT count(*) FROM users WHERE username LIKE :tag"), {"tag": "pytest-factory-%"}
        )).scalar_one()
    assert left == 0
    await create_user(db_session, username=_TAG_B, email=f"{_TAG_B}@test.local")
    assert (await db_session.execute(
        text("SELECT count(*) FROM users WHERE username = :tag"), {"tag": _TAG_B}
    )).scalar_one() == 1
