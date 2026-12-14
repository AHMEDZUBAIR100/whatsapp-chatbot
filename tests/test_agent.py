from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import AgentService
from app.agent.tools import (
    book_appointment,
    cancel_appointment,
    cancel_order,
    check_available_slots,
    create_order,
    escalate_to_human,
    get_customer_info,
    get_order_status,
    list_my_appointments,
    list_my_orders,
)
from app.core.config import Settings
from app.db.models import Appointment, Base, Conversation, Customer, Order
from app.db.session import create_session_factory
from app.services.memory import MemoryService


def make_agent_settings(**overrides) -> Settings:
    defaults = {
        "app_env": "test",
        "llm_provider": "gemini",
        "gemini_api_key": "test_gemini_key",
        "llm_model": "gemini-2.5-flash",
        "business_name": "The Eyes Clinic",
        "clinic_timezone": "Asia/Karachi",
        "clinic_open_hour": 9,
        "clinic_close_hour": 20,
        "appointment_slot_minutes": 30,
        "agent_max_tool_iterations": 6,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture
async def agent_session_factory():
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield session_factory
    await engine.dispose()


def _next_weekday(target_weekday: int, start_from: date | None = None) -> date:
    base = start_from or (datetime.now(ZoneInfo("Asia/Karachi")).date() + timedelta(days=1))
    days_ahead = (target_weekday - base.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return base + timedelta(days=days_ahead)


def _runtime_config(
    customer_id: str,
    conversation_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings | None = None,
) -> RunnableConfig:
    return {
        "configurable": {
            "customer_id": customer_id,
            "conversation_id": conversation_id,
            "session_factory": session_factory,
            "settings": settings or make_agent_settings(),
        }
    }


async def _seed_customer(
    session_factory: async_sessionmaker[AsyncSession],
    wa_id: str,
    name: str,
) -> tuple[Customer, Conversation]:
    async with session_factory() as session:
        memory = MemoryService(session)
        customer = await memory.get_or_create_customer(wa_id, profile_name=name)
        conversation = await memory.get_or_create_active_conversation(customer)
        await session.commit()
        return customer, conversation


async def test_get_customer_info_and_order_lifecycle_with_isolation(
    agent_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    c1, conv1 = await _seed_customer(agent_session_factory, "923001111111", "Ali")
    c2, conv2 = await _seed_customer(agent_session_factory, "923002222222", "Sara")

    cfg1 = _runtime_config(str(c1.id), str(conv1.id), agent_session_factory)
    cfg2 = _runtime_config(str(c2.id), str(conv2.id), agent_session_factory)

    info = await get_customer_info.ainvoke({}, config=cfg1)
    assert "Ali" in info
    assert "923001111111" in info

    created = await create_order.ainvoke(
        {
            "items": [{"name": "Blue-Cut Lenses", "quantity": 1, "unit_price": 4500.0}],
            "notes": "Anti-glare coating",
        },
        config=cfg1,
    )
    assert "Order created successfully" in created
    order_number = [
        line.split(": ")[1].strip()
        for line in created.splitlines()
        if line.startswith("- Order Number:")
    ][0]

    listed = await list_my_orders.ainvoke({}, config=cfg1)
    assert order_number in listed
    assert "4,500.00" in listed

    status_out = await get_order_status.ainvoke({"order_number": order_number}, config=cfg1)
    assert "pending" in status_out
    assert "Blue-Cut Lenses" in status_out

    # Customer 2 must NOT see or cancel Customer 1's order
    other_list = await list_my_orders.ainvoke({}, config=cfg2)
    assert "no orders" in other_list.lower()
    other_status = await get_order_status.ainvoke({"order_number": order_number}, config=cfg2)
    assert "No order found" in other_status
    other_cancel = await cancel_order.ainvoke({"order_number": order_number}, config=cfg2)
    assert "No order found" in other_cancel

    cancelled = await cancel_order.ainvoke({"order_number": order_number}, config=cfg1)
    assert "has been cancelled" in cancelled

    async with agent_session_factory() as session:
        row = (
            await session.execute(select(Order).where(Order.order_number == order_number))
        ).scalar_one()
        assert row.status == "cancelled"


async def test_appointment_slots_booking_double_booking_and_cancellation(
    agent_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    c1, conv1 = await _seed_customer(agent_session_factory, "923001111111", "Ali")
    c2, conv2 = await _seed_customer(agent_session_factory, "923002222222", "Sara")

    cfg1 = _runtime_config(str(c1.id), str(conv1.id), agent_session_factory)
    cfg2 = _runtime_config(str(c2.id), str(conv2.id), agent_session_factory)

    next_sunday = _next_weekday(6)
    sunday_res = await check_available_slots.ainvoke(
        {"date_str": next_sunday.isoformat()}, config=cfg1
    )
    assert "closed for routine OPD" in sunday_res

    next_friday = _next_weekday(4)
    friday_slots = await check_available_slots.ainvoke(
        {"date_str": next_friday.isoformat()}, config=cfg1
    )
    assert "09:00 AM (09:00)" in friday_slots
    assert "(13:00)" not in friday_slots
    assert "(13:30)" not in friday_slots
    assert "(14:00)" not in friday_slots
    assert "02:30 PM (14:30)" in friday_slots

    friday_break_book = await book_appointment.ainvoke(
        {
            "service_name": "General Eye Checkup",
            "date_str": next_friday.isoformat(),
            "time_str": "13:30",
        },
        config=cfg1,
    )
    assert "Friday prayer break" in friday_break_book

    next_monday = _next_weekday(0)
    booked = await book_appointment.ainvoke(
        {
            "service_name": "LASIK Pre-Op Assessment",
            "date_str": next_monday.isoformat(),
            "time_str": "15:00",
        },
        config=cfg1,
    )
    assert "Appointment booked successfully" in booked
    appt_id = [
        line.split(": ")[1].strip()
        for line in booked.splitlines()
        if line.startswith("- Appointment ID:")
    ][0]

    # Slot 15:00 should no longer appear as available and double-booking must fail
    mon_slots = await check_available_slots.ainvoke(
        {"date_str": next_monday.isoformat()}, config=cfg2
    )
    assert "(15:00)" not in mon_slots

    double_booked = await book_appointment.ainvoke(
        {
            "service_name": "General Eye Checkup",
            "date_str": next_monday.isoformat(),
            "time_str": "15:00",
        },
        config=cfg2,
    )
    assert "already booked" in double_booked

    # Customer 2 cannot cancel Customer 1's appointment
    wrong_cancel = await cancel_appointment.ainvoke({"appointment_id": appt_id}, config=cfg2)
    assert "No matching appointment" in wrong_cancel

    c1_list = await list_my_appointments.ainvoke({}, config=cfg1)
    assert "LASIK Pre-Op Assessment" in c1_list

    cancelled = await cancel_appointment.ainvoke({"appointment_id": appt_id}, config=cfg1)
    assert "has been cancelled" in cancelled

    async with agent_session_factory() as session:
        appt = (
            await session.execute(select(Appointment))
        ).scalar_one()
        assert appt.status == "cancelled"


async def test_escalate_to_human_updates_conversation(
    agent_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    c1, conv1 = await _seed_customer(agent_session_factory, "923001111111", "Ali")
    cfg1 = _runtime_config(str(c1.id), str(conv1.id), agent_session_factory)

    res = await escalate_to_human.ainvoke(
        {"reason": "Patient requested human clinic representative"},
        config=cfg1,
    )
    assert "escalated to a human" in res.lower()

    async with agent_session_factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == conv1.id))
        ).scalar_one()
        assert conv.ai_enabled is False
        assert conv.status == "needs_human"
        assert conv.handoff_reason == "Patient requested human clinic representative"


class _FakeToolCallingChatModel(BaseChatModel):
    """Deterministic fake chat model returning scripted tool calls then final reply."""

    responses: list[AIMessage]
    call_index: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        msg = self.responses[self.call_index]
        self.call_index += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _agenerate(
        self, messages, stop=None, run_manager=None, **kwargs
    ) -> ChatResult:
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


async def test_langgraph_agent_service_executes_tools_and_handoff(
    agent_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    c1, conv1 = await _seed_customer(agent_session_factory, "923001111111", "Ali")

    mock_rag = AsyncMock()
    mock_rag.knowledge_store = AsyncMock()
    mock_rag.knowledge_store.close = AsyncMock()
    mock_rag.retrieve_context = AsyncMock(return_value="[Source 1] Clinic hours 9 AM - 8 PM.")

    fake_llm = _FakeToolCallingChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "escalate_to_human",
                        "args": {"reason": "User asked for human staff"},
                        "id": "call_1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="I have connected you with our clinic staff. Someone will reply shortly."
            ),
        ]
    )

    service = AgentService(
        settings=make_agent_settings(),
        rag_service=mock_rag,
        session_factory=agent_session_factory,
        llm=fake_llm,
    )

    result = await service.run(
        history=[{"role": "user", "content": "I want to speak to a human"}],
        customer_id=str(c1.id),
        wa_id=c1.wa_id,
        conversation_id=str(conv1.id),
    )

    assert result.handoff_requested is True
    assert result.tool_calls_made == ["escalate_to_human"]
    assert "clinic staff" in result.reply_text.lower()
    mock_rag.retrieve_context.assert_awaited_once_with("I want to speak to a human")
    mock_rag.knowledge_store.close.assert_awaited_once()

    async with agent_session_factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == conv1.id))
        ).scalar_one()
        assert conv.ai_enabled is False
        assert conv.status == "needs_human"


async def test_list_my_orders_includes_customer_appointments_and_isolates_others(
    agent_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    c1, conv1 = await _seed_customer(agent_session_factory, "923001111111", "Ali")
    c2, conv2 = await _seed_customer(agent_session_factory, "923002222222", "Sara")

    cfg1 = _runtime_config(str(c1.id), str(conv1.id), agent_session_factory)
    cfg2 = _runtime_config(str(c2.id), str(conv2.id), agent_session_factory)

    next_monday = _next_weekday(0)
    booked = await book_appointment.ainvoke(
        {
            "service_name": "Eye Consultation",
            "date_str": next_monday.isoformat(),
            "time_str": "11:00",
        },
        config=cfg1,
    )
    assert "Appointment booked successfully" in booked

    c1_history = await list_my_orders.ainvoke({}, config=cfg1)
    assert "Eye Consultation" in c1_history
    assert "status=booked" in c1_history
    assert "No optical/product orders on record." in c1_history

    c2_history = await list_my_orders.ainvoke({}, config=cfg2)
    assert "no orders or appointments" in c2_history.lower()
    assert "Eye Consultation" not in c2_history
