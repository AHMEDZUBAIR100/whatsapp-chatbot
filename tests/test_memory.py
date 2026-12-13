import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Base
from app.db.session import create_session_factory
from app.services.memory import MemoryService


@pytest.fixture
async def memory_session_factory():
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield session_factory
    await engine.dispose()


async def test_customer_upsert_creates_and_updates_profile_name(
    memory_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with memory_session_factory() as session:
        memory = MemoryService(session)
        c1 = await memory.get_or_create_customer("923001112233", profile_name="Ali")
        await session.commit()

        assert c1.wa_id == "923001112233"
        assert c1.name == "Ali"
        assert c1.phone == "923001112233"

        c2 = await memory.get_or_create_customer("923001112233", profile_name="Ali Khan")
        await session.commit()

        assert c2.id == c1.id
        assert c2.name == "Ali Khan"


async def test_active_conversation_reused_unless_closed(
    memory_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with memory_session_factory() as session:
        memory = MemoryService(session)
        customer = await memory.get_or_create_customer("923001112233", profile_name="Ali")
        conv1 = await memory.get_or_create_active_conversation(customer)
        conv1_same = await memory.get_or_create_active_conversation(customer)
        assert conv1_same.id == conv1.id
        assert conv1.ai_enabled is True
        assert conv1.status == "active"

        conv1.status = "closed"
        await session.flush()

        conv2 = await memory.get_or_create_active_conversation(customer)
        assert conv2.id != conv1.id
        assert conv2.status == "active"


async def test_deduplication_and_unique_wa_message_id(
    memory_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with memory_session_factory() as session:
        memory = MemoryService(session)
        customer = await memory.get_or_create_customer("923001112233")
        conv = await memory.get_or_create_active_conversation(customer)

        assert await memory.is_duplicate_message("wamid.unique1") is False
        msg1 = await memory.save_incoming_message(conv, "Hi", wa_message_id="wamid.unique1")
        assert msg1 is not None
        await session.commit()

        assert await memory.is_duplicate_message("wamid.unique1") is True
        dup = await memory.save_incoming_message(conv, "Hi", wa_message_id="wamid.unique1")
        assert dup is None
        assert await memory.get_recent_history(conv.id, limit=10) == [
            {"role": "user", "content": "Hi"}
        ]


async def test_recent_history_chronological_limit_and_role_mapping(
    memory_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with memory_session_factory() as session:
        memory = MemoryService(session)
        customer = await memory.get_or_create_customer("923001112233")
        conv = await memory.get_or_create_active_conversation(customer)
        initial_ts = conv.last_message_at

        await memory.save_incoming_message(conv, "Turn 1", wa_message_id="wamid.1")
        await memory.save_outgoing_message(conv, "Reply 1", role="assistant")
        await memory.save_incoming_message(conv, "Turn 2", wa_message_id="wamid.2")
        await memory.save_outgoing_message(conv, "Agent Reply", role="human_agent")
        await session.commit()

        assert conv.last_message_at > initial_ts

        full_history = await memory.get_recent_history(conv.id, limit=10)
        assert full_history == [
            {"role": "user", "content": "Turn 1"},
            {"role": "assistant", "content": "Reply 1"},
            {"role": "user", "content": "Turn 2"},
            {"role": "assistant", "content": "Agent Reply"},
        ]

        limited_history = await memory.get_recent_history(conv.id, limit=2)
        assert limited_history == [
            {"role": "user", "content": "Turn 2"},
            {"role": "assistant", "content": "Agent Reply"},
        ]
