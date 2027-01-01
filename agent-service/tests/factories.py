"""测试业务数据工厂：统一生成满足 DB 约束的默认行，仅 flush 不 commit。

所有工厂共享调用方传入的 db_session（外层测试事务），因此数据随测试回滚；
唯一字段用递增计数 + 短随机后缀，避免并行或反复运行撞唯一约束。
"""
from datetime import datetime, timezone
from decimal import Decimal
from itertools import count
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chat_thread.models import ChatThread
from app.modules.claims.models import Claim
from app.modules.handoff.models import HandoffTicket
from app.modules.product.models import Product

_user_seq = count(1)
_product_seq = count(1)
_thread_seq = count(1)
_claim_seq = count(1)
_ticket_seq = count(1)

_USER_ID_BASE = 950_000_000
_PRODUCT_ID_BASE = 960_000_000


async def create_user(db_session: AsyncSession, **overrides) -> dict:
    """创建 users 行，返回含 id/username/email 等列的 dict。"""
    seq = next(_user_seq)
    suffix = uuid4().hex[:8]
    values = {
        "id": _USER_ID_BASE + seq,
        "username": f"factory-user-{seq}-{suffix}",
        "email": f"factory-user-{seq}-{suffix}@test.local",
        "password_hash": "factory-placeholder-hash",
        "display_name": f"factory-user-{seq}",
        "status": "active",
        **overrides,
    }
    columns = ", ".join(values)
    params = {f"v_{k}": v for k, v in values.items()}
    bindings = ", ".join(f":v_{k}" for k in values)
    result = await db_session.execute(
        text(f"INSERT INTO users ({columns}) VALUES ({bindings}) "
             "RETURNING id, username, email, password_hash, display_name, status"),
        params,
    )
    return dict(result.mappings().one())


async def _ensure_user_id(db_session: AsyncSession, user_id) -> int:
    if user_id is None:
        user = await create_user(db_session)
        return user["id"]
    return user_id


async def create_product(db_session: AsyncSession, **overrides) -> Product:
    """创建 products 行；category 与 status 默认取合法枚举值。"""
    seq = next(_product_seq)
    values = {
        "id": _PRODUCT_ID_BASE + seq,
        "name": f"factory-product-{seq}",
        "clause_name": f"factory-clause-{seq}",
        "category": "medical",
        "insurer": "factory-insurer",
        "image_url": "",
        "description": "",
        "min_premium": Decimal("100.00"),
        "status": "active",
        **overrides,
    }
    product = Product(**values)
    db_session.add(product)
    await db_session.flush()
    return product


async def create_chat_thread(db_session: AsyncSession, **overrides) -> ChatThread:
    """创建 chat_threads 行；未传 user_id 时自动建父用户。"""
    seq = next(_thread_seq)
    user_id = await _ensure_user_id(db_session, overrides.pop("user_id", None))
    values = {
        "id": uuid4(),
        "user_id": user_id,
        "title": f"factory-thread-{seq}",
        **overrides,
    }
    thread = ChatThread(**values)
    db_session.add(thread)
    await db_session.flush()
    return thread


async def create_claim(db_session: AsyncSession, **overrides) -> Claim:
    """创建 claims 行；claim_number 唯一，user_id 外键自动满足。"""
    seq = next(_claim_seq)
    user_id = await _ensure_user_id(db_session, overrides.pop("user_id", None))
    now = datetime.now(timezone.utc)
    values = {
        "id": uuid4(),
        "user_id": user_id,
        "claim_number": f"FACT-CLM-{seq}-{uuid4().hex[:8]}",
        "claim_type": "medical",
        "amount": None,
        "description": f"factory-claim-{seq}",
        "status": "submitted",
        "submitted_at": now,
        **overrides,
    }
    claim = Claim(**values)
    db_session.add(claim)
    await db_session.flush()
    return claim


async def create_handoff_ticket(db_session: AsyncSession, **overrides) -> HandoffTicket:
    """创建 handoff_tickets 行；ticket_no 唯一，user_id 外键自动满足。"""
    seq = next(_ticket_seq)
    user_id = await _ensure_user_id(db_session, overrides.pop("user_id", None))
    values = {
        "id": uuid4(),
        "ticket_no": f"FACT-HT-{seq}-{uuid4().hex[:8]}",
        "user_id": user_id,
        "thread_id": f"factory-thread-{seq}",
        "summary": f"factory-handoff-{seq}",
        "status": "pending",
        "created_at": datetime.now(timezone.utc),
        **overrides,
    }
    ticket = HandoffTicket(**values)
    db_session.add(ticket)
    await db_session.flush()
    return ticket
