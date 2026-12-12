from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.claims.models import Claim


class ClaimRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Claim]:
        """按提交时间倒序列出该用户名下的全部理赔案件（id 兜底，同刻提交也稳定）"""

        result = await self.session.scalars(
            select(Claim)
            .where(Claim.user_id == user_id)
            .order_by(Claim.submitted_at.desc(), Claim.id.asc())
        )
        return result.all()
