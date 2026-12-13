import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, Customer, Message, utc_now


def _next_message_timestamp(conversation: Conversation) -> datetime:
    """Return a strictly increasing UTC timestamp relative to conversation.last_message_at."""
    now = utc_now()
    last_ts = conversation.last_message_at
    if last_ts is None:
        return now
    if last_ts.tzinfo is None:
        last_ts = last_ts.replace(tzinfo=timezone.utc)
    return max(now, last_ts + timedelta(microseconds=1))


class MemoryService:
    """Persistence and conversation-history helper backed by SQLAlchemy async sessions."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def is_duplicate_message(self, wa_message_id: str | None) -> bool:
        """Return True if a message with the given Meta wa_message_id already exists."""
        if not wa_message_id:
            return False
        stmt = select(Message.id).where(Message.wa_message_id == wa_message_id).limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def get_or_create_customer(
        self,
        wa_id: str,
        profile_name: str | None = None,
    ) -> Customer:
        """Fetch customer by wa_id, creating or updating profile name if needed."""
        stmt = select(Customer).where(Customer.wa_id == wa_id)
        customer = (await self.session.execute(stmt)).scalar_one_or_none()
        if customer is None:
            try:
                async with self.session.begin_nested():
                    customer = Customer(
                        wa_id=wa_id,
                        name=profile_name,
                        phone=wa_id,
                    )
                    self.session.add(customer)
                    await self.session.flush()
                    return customer
            except IntegrityError:
                customer = (await self.session.execute(stmt)).scalar_one()

        if profile_name and profile_name != customer.name:
            customer.name = profile_name
            await self.session.flush()

        return customer

    async def get_or_create_active_conversation(
        self,
        customer: Customer,
    ) -> Conversation:
        """Return the customer's latest non-closed conversation or create a new one."""
        stmt = (
            select(Conversation)
            .where(
                Conversation.customer_id == customer.id,
                Conversation.status != "closed",
            )
            .order_by(Conversation.last_message_at.desc(), Conversation.created_at.desc())
            .limit(1)
        )
        conversation = (await self.session.execute(stmt)).scalar_one_or_none()
        if conversation is not None:
            return conversation

        conversation = Conversation(
            customer_id=customer.id,
            status="active",
            ai_enabled=True,
        )
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def save_incoming_message(
        self,
        conversation: Conversation,
        content: str,
        wa_message_id: str | None = None,
    ) -> Message | None:
        """Persist an incoming user message; return None if wa_message_id collides."""
        timestamp = _next_message_timestamp(conversation)
        msg = Message(
            conversation_id=conversation.id,
            wa_message_id=wa_message_id,
            role="user",
            content=content,
            created_at=timestamp,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(msg)
                await self.session.flush()
        except IntegrityError:
            return None

        conversation.last_message_at = timestamp
        await self.session.flush()
        return msg

    async def get_recent_history(
        self,
        conversation_id: uuid.UUID,
        limit: int = 20,
    ) -> list[dict[str, str]]:
        """Fetch up to `limit` recent messages in chronological LLM chat format."""
        if limit <= 0:
            return []
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        rows.reverse()

        history: list[dict[str, str]] = []
        for msg in rows:
            mapped_role = "assistant" if msg.role == "human_agent" else msg.role
            history.append({"role": mapped_role, "content": msg.content})
        return history

    async def save_outgoing_message(
        self,
        conversation: Conversation,
        content: str,
        role: str = "assistant",
    ) -> Message:
        """Persist an outgoing assistant/human_agent reply and update last_message_at."""
        timestamp = _next_message_timestamp(conversation)
        msg = Message(
            conversation_id=conversation.id,
            wa_message_id=None,
            role=role,
            content=content,
            created_at=timestamp,
        )
        self.session.add(msg)
        conversation.last_message_at = timestamp
        await self.session.flush()
        return msg
