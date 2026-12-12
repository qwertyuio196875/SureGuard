from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base


class Claim(Base):
    """用户理赔案件，对应 claims 表（deploy/postgres/init/01-init-biz-schema.sql）

    表没有 created_at（业务时间用 submitted_at），所以不套 CreateAtMixin；
    updated_at 由库端默认值维护，模型只读不写。
    """

    __tablename__ = "claims"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(BigInteger)
    policy_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    product_id: Mapped[int | None] = mapped_column(BigInteger)
    claim_number: Mapped[str | None] = mapped_column(String(60))
    claim_type: Mapped[str] = mapped_column(String(50))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(30),
        default="submitted",
        server_default="submitted",
    )
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
