from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.handoff.models import HandoffTicket


class HandoffTicketRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self,
        *,
        ticket_no: str,
        user_id: int,
        thread_id: str,
        summary: str,
    ) -> HandoffTicket:
        """插入一条待受理工单并 flush 取回库端默认值；事务边界由调用方掌握"""

        ticket = HandoffTicket(
            id=uuid4(),
            ticket_no=ticket_no,
            user_id=user_id,
            thread_id=thread_id,
            summary=summary,
        )
        self.session.add(ticket)
        await self.session.flush()
        return ticket
