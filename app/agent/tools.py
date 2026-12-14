import secrets
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.models import Appointment, Conversation, Customer, Order


class OrderItemInput(BaseModel):
    """Single line item for creating a clinic/optical order."""

    name: str = Field(..., description="Product or service name")
    quantity: int = Field(default=1, ge=1, description="Quantity ordered (at least 1)")
    unit_price: float = Field(..., ge=0, description="Unit price in PKR")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_runtime(
    config: RunnableConfig,
) -> tuple[uuid.UUID, uuid.UUID, async_sessionmaker[AsyncSession], Settings]:
    configurable = config.get("configurable") or {}
    raw_customer_id = configurable.get("customer_id")
    raw_conversation_id = configurable.get("conversation_id")
    session_factory = configurable.get("session_factory")
    settings = configurable.get("settings") or get_settings()

    if not raw_customer_id or not raw_conversation_id or session_factory is None:
        raise RuntimeError(
            "Agent tool runtime configuration is missing customer_id, conversation_id, or session_factory."
        )

    return (
        uuid.UUID(str(raw_customer_id)),
        uuid.UUID(str(raw_conversation_id)),
        session_factory,
        settings,
    )


def _generate_order_number(now_local: datetime) -> str:
    suffix = secrets.token_hex(2).upper()
    return f"EC-{now_local.strftime('%Y%m%d')}-{suffix}"


def _build_daily_slots(target_date: date, settings: Settings) -> list[time]:
    """Generate valid clinic appointment start times for a Mon-Sat date."""
    if target_date.weekday() == 6:
        return []

    slots: list[time] = []
    step = timedelta(minutes=settings.appointment_slot_minutes)
    current = datetime.combine(target_date, time(settings.clinic_open_hour, 0))
    close_dt = datetime.combine(target_date, time(settings.clinic_close_hour, 0))
    friday_break_start = time(13, 0)
    friday_break_end = time(14, 30)

    while current + step <= close_dt:
        slot_t = current.time()
        is_friday_break = (
            target_date.weekday() == 4
            and friday_break_start <= slot_t < friday_break_end
        )
        if not is_friday_break:
            slots.append(slot_t)
        current += step

    return slots


def _format_local_dt(dt: datetime, tz: ZoneInfo) -> str:
    local = _to_utc(dt).astimezone(tz)
    return local.strftime("%Y-%m-%d at %I:%M %p (%H:%M)")


@tool
async def get_customer_info(config: RunnableConfig) -> str:
    """Fetch the current patient's saved profile (name, WhatsApp ID, phone, email)."""
    customer_id, _, session_factory, _ = _get_runtime(config)
    async with session_factory() as session:
        customer = (
            await session.execute(select(Customer).where(Customer.id == customer_id))
        ).scalar_one_or_none()
        if customer is None:
            return "No customer profile record found."

        return (
            f"Customer Profile:\n"
            f"- Name: {customer.name or 'Not set'}\n"
            f"- WhatsApp ID: {customer.wa_id}\n"
            f"- Phone: {customer.phone or 'Not set'}\n"
            f"- Email: {customer.email or 'Not set'}"
        )


@tool
async def list_my_orders(config: RunnableConfig) -> str:
    """List recent orders and clinic appointments belonging strictly to the current patient."""
    customer_id, _, session_factory, settings = _get_runtime(config)
    tz = ZoneInfo(settings.clinic_timezone)

    async with session_factory() as session:
        order_stmt = (
            select(Order)
            .where(Order.customer_id == customer_id)
            .order_by(Order.created_at.desc())
            .limit(10)
        )
        orders = list((await session.execute(order_stmt)).scalars().all())

        appt_stmt = (
            select(Appointment)
            .where(Appointment.customer_id == customer_id)
            .order_by(Appointment.scheduled_at.desc())
            .limit(10)
        )
        appts = list((await session.execute(appt_stmt)).scalars().all())

        if not orders and not appts:
            return "You currently have no orders or appointments on record."

        lines: list[str] = []
        if orders:
            lines.append("Your Orders:")
            for order in orders:
                item_desc = ", ".join(
                    f"{item.get('quantity', 1)}x {item.get('name', 'Item')}"
                    for item in (order.items or [])
                )
                lines.append(
                    f"- {order.order_number}: status={order.status}, "
                    f"total=PKR {order.total_amount:,.2f}, items=[{item_desc or 'N/A'}]"
                )
        else:
            lines.append("Your Orders: No optical/product orders on record.")

        if appts:
            lines.append("Your Clinic Appointments:")
            for appt in appts:
                lines.append(
                    f"- ID {appt.id}: {appt.service_name} on "
                    f"{_format_local_dt(appt.scheduled_at, tz)} (status={appt.status})"
                )
        else:
            lines.append("Your Clinic Appointments: No appointments on record.")

        return "\n".join(lines)


@tool
async def get_order_status(order_number: str, config: RunnableConfig) -> str:
    """Check the detailed status of a specific order number belonging to the current patient."""
    customer_id, _, session_factory, _ = _get_runtime(config)
    clean_num = order_number.strip().upper()
    if not clean_num:
        return "Please provide a valid order number."

    async with session_factory() as session:
        stmt = select(Order).where(
            Order.customer_id == customer_id,
            Order.order_number == clean_num,
        )
        order = (await session.execute(stmt)).scalar_one_or_none()
        if order is None:
            return f"No order found with order number '{clean_num}' under your account."

        item_desc = ", ".join(
            f"{item.get('quantity', 1)}x {item.get('name', 'Item')} "
            f"(PKR {float(item.get('unit_price', 0)):,.2f})"
            for item in (order.items or [])
        )
        return (
            f"Order {order.order_number}:\n"
            f"- Status: {order.status}\n"
            f"- Total: PKR {order.total_amount:,.2f}\n"
            f"- Items: {item_desc or 'N/A'}\n"
            f"- Notes: {order.notes or 'None'}"
        )


@tool
async def create_order(
    items: list[OrderItemInput],
    config: RunnableConfig,
    notes: str = "",
) -> str:
    """Create a new optical or clinic order after the patient has explicitly confirmed items and pricing."""
    if not items:
        return "Cannot create an order with an empty items list."

    customer_id, _, session_factory, settings = _get_runtime(config)
    tz = ZoneInfo(settings.clinic_timezone)
    now_local = datetime.now(tz)

    normalized_items: list[dict[str, Any]] = []
    total = Decimal("0.00")
    for item in items:
        clean_name = item.name.strip()
        if not clean_name:
            return "Each order item must have a valid name."
        unit_price_dec = Decimal(str(round(item.unit_price, 2)))
        line_total = unit_price_dec * item.quantity
        total += line_total
        normalized_items.append(
            {
                "name": clean_name,
                "quantity": item.quantity,
                "unit_price": float(unit_price_dec),
            }
        )

    order = Order(
        order_number=_generate_order_number(now_local),
        customer_id=customer_id,
        items=normalized_items,
        total_amount=total,
        status="pending",
        notes=notes.strip() or None,
    )
    async with session_factory() as session:
        session.add(order)
        await session.commit()
        await session.refresh(order)

    return (
        f"Order created successfully.\n"
        f"- Order Number: {order.order_number}\n"
        f"- Status: {order.status}\n"
        f"- Total: PKR {order.total_amount:,.2f}"
    )


@tool
async def cancel_order(order_number: str, config: RunnableConfig) -> str:
    """Cancel a pending or confirmed order after explicit patient confirmation."""
    customer_id, _, session_factory, _ = _get_runtime(config)
    clean_num = order_number.strip().upper()
    if not clean_num:
        return "Please provide an order number to cancel."

    async with session_factory() as session:
        stmt = select(Order).where(
            Order.customer_id == customer_id,
            Order.order_number == clean_num,
        )
        order = (await session.execute(stmt)).scalar_one_or_none()
        if order is None:
            return f"No order found with order number '{clean_num}' under your account."
        if order.status == "cancelled":
            return f"Order {order.order_number} is already cancelled."
        if order.status not in {"pending", "confirmed"}:
            return (
                f"Order {order.order_number} cannot be cancelled because its status is "
                f"'{order.status}'. Please contact clinic staff for assistance."
            )

        order.status = "cancelled"
        await session.commit()
        return f"Order {order.order_number} has been cancelled."


@tool
async def check_available_slots(date_str: str, config: RunnableConfig) -> str:
    """Check open 30-minute clinic appointment slots for a given date (YYYY-MM-DD)."""
    _, _, session_factory, settings = _get_runtime(config)
    try:
        target_date = date.fromisoformat(date_str.strip())
    except ValueError:
        return "Invalid date format. Please use YYYY-MM-DD (e.g., 2026-12-15)."

    tz = ZoneInfo(settings.clinic_timezone)
    now_local = datetime.now(tz)
    if target_date < now_local.date():
        return f"{target_date.isoformat()} is in the past. Please choose today or a future date."

    if target_date.weekday() == 6:
        return (
            f"{target_date.isoformat()} (Sunday) is closed for routine OPD appointments. "
            "Emergency on-call consultation is available 10:00 AM - 2:00 PM by phone call. "
            "Routine appointments are available Monday to Saturday."
        )

    all_slots = _build_daily_slots(target_date, settings)
    day_start_utc = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(timezone.utc)
    day_end_utc = (
        datetime.combine(target_date, time.min, tzinfo=tz) + timedelta(days=1)
    ).astimezone(timezone.utc)

    async with session_factory() as session:
        stmt = select(Appointment.scheduled_at).where(
            Appointment.status == "booked",
            Appointment.scheduled_at >= day_start_utc,
            Appointment.scheduled_at < day_end_utc,
        )
        booked_rows = (await session.execute(stmt)).scalars().all()
        booked_times = {_to_utc(dt).astimezone(tz).time().replace(second=0, microsecond=0) for dt in booked_rows}

    open_slots: list[str] = []
    for slot_t in all_slots:
        if target_date == now_local.date():
            slot_dt = datetime.combine(target_date, slot_t, tzinfo=tz)
            if slot_dt <= now_local:
                continue
        if slot_t in booked_times:
            continue
        label = datetime.combine(target_date, slot_t).strftime("%I:%M %p (%H:%M)")
        open_slots.append(label)

    if not open_slots:
        return f"No open appointment slots remain on {target_date.isoformat()}."

    extra = " (excludes 1:00 PM - 2:30 PM Friday prayer break)" if target_date.weekday() == 4 else ""
    return (
        f"Available slots for {target_date.strftime('%A, %Y-%m-%d')}{extra}:\n"
        + ", ".join(open_slots)
    )


@tool
async def list_my_appointments(config: RunnableConfig) -> str:
    """List appointments belonging strictly to the current patient."""
    customer_id, _, session_factory, settings = _get_runtime(config)
    tz = ZoneInfo(settings.clinic_timezone)

    async with session_factory() as session:
        stmt = (
            select(Appointment)
            .where(Appointment.customer_id == customer_id)
            .order_by(Appointment.scheduled_at.desc())
            .limit(10)
        )
        appts = list((await session.execute(stmt)).scalars().all())
        if not appts:
            return "You currently have no appointments on record."

        lines = ["Your Appointments:"]
        for appt in appts:
            lines.append(
                f"- ID {appt.id}: {appt.service_name} on "
                f"{_format_local_dt(appt.scheduled_at, tz)} (status={appt.status})"
            )
        return "\n".join(lines)


@tool
async def book_appointment(
    service_name: str,
    date_str: str,
    time_str: str,
    config: RunnableConfig,
    notes: str = "",
) -> str:
    """Book an eye clinic appointment for a given service, date (YYYY-MM-DD), and 24-hour time (HH:MM)."""
    clean_service = service_name.strip()
    if not clean_service:
        return "Please specify the eye clinic service or doctor for the appointment."

    try:
        target_date = date.fromisoformat(date_str.strip())
    except ValueError:
        return "Invalid date format. Please use YYYY-MM-DD (e.g., 2026-12-15)."

    try:
        parsed_time = datetime.strptime(time_str.strip(), "%H:%M").time()
    except ValueError:
        return "Invalid time format. Please provide 24-hour HH:MM (e.g., 15:00 for 3:00 PM)."

    customer_id, _, session_factory, settings = _get_runtime(config)
    tz = ZoneInfo(settings.clinic_timezone)
    now_local = datetime.now(tz)

    if target_date.weekday() == 6:
        return "The Eyes Clinic is closed for routine OPD appointments on Sundays. Please pick Monday to Saturday."

    valid_slots = _build_daily_slots(target_date, settings)
    if parsed_time not in valid_slots:
        if target_date.weekday() == 4 and time(13, 0) <= parsed_time < time(14, 30):
            return "1:00 PM - 2:30 PM is the Friday prayer break. Please choose another slot."
        return (
            f"Requested time {parsed_time.strftime('%H:%M')} is outside clinic slot hours "
            f"(09:00-19:30 on {settings.appointment_slot_minutes}-minute intervals)."
        )

    scheduled_local = datetime.combine(target_date, parsed_time, tzinfo=tz)
    if scheduled_local <= now_local:
        return "Cannot book an appointment in the past. Please choose a future slot."

    scheduled_utc = scheduled_local.astimezone(timezone.utc)

    async with session_factory() as session:
        conflict_stmt = select(Appointment.id).where(
            Appointment.status == "booked",
            Appointment.scheduled_at == scheduled_utc,
        )
        existing = (await session.execute(conflict_stmt)).scalar_one_or_none()
        if existing is not None:
            return (
                f"Sorry, the slot {scheduled_local.strftime('%Y-%m-%d at %I:%M %p')} "
                "is already booked. Please check available slots and choose another time."
            )

        appt = Appointment(
            customer_id=customer_id,
            service_name=clean_service,
            scheduled_at=scheduled_utc,
            status="booked",
            notes=notes.strip() or None,
        )
        session.add(appt)
        await session.commit()
        await session.refresh(appt)

    return (
        f"Appointment booked successfully.\n"
        f"- Appointment ID: {appt.id}\n"
        f"- Service: {appt.service_name}\n"
        f"- Date & Time: {scheduled_local.strftime('%A, %Y-%m-%d at %I:%M %p')} ({settings.clinic_timezone})\n"
        f"- Status: {appt.status}"
    )


@tool
async def cancel_appointment(appointment_id: str, config: RunnableConfig) -> str:
    """Cancel one of the current patient's booked appointments by appointment UUID."""
    customer_id, _, session_factory, settings = _get_runtime(config)
    try:
        parsed_id = uuid.UUID(appointment_id.strip())
    except ValueError:
        return "Invalid appointment ID format. Please provide the appointment UUID."

    tz = ZoneInfo(settings.clinic_timezone)
    async with session_factory() as session:
        stmt = select(Appointment).where(
            Appointment.id == parsed_id,
            Appointment.customer_id == customer_id,
        )
        appt = (await session.execute(stmt)).scalar_one_or_none()
        if appt is None:
            return "No matching appointment found under your account."
        if appt.status == "cancelled":
            return f"Appointment {appt.id} is already cancelled."

        appt.status = "cancelled"
        await session.commit()
        return (
            f"Appointment {appt.id} ({appt.service_name} on "
            f"{_format_local_dt(appt.scheduled_at, tz)}) has been cancelled."
        )


@tool
async def escalate_to_human(reason: str, config: RunnableConfig) -> str:
    """Hand off the conversation to a human clinic representative and pause automated AI replies."""
    _, conversation_id, session_factory, _ = _get_runtime(config)
    clean_reason = reason.strip() or "Patient requested human clinic assistance."

    async with session_factory() as session:
        stmt = select(Conversation).where(Conversation.id == conversation_id)
        conversation = (await session.execute(stmt)).scalar_one_or_none()
        if conversation is None:
            return "Unable to locate active conversation for handoff."

        conversation.ai_enabled = False
        conversation.status = "needs_human"
        conversation.handoff_reason = clean_reason
        await session.commit()

    return (
        "Conversation escalated to a human clinic representative. "
        "Automated AI replies are now paused until a staff member responds or re-enables AI."
    )


AGENT_TOOLS = [
    get_customer_info,
    list_my_orders,
    get_order_status,
    create_order,
    cancel_order,
    check_available_slots,
    list_my_appointments,
    book_appointment,
    cancel_appointment,
    escalate_to_human,
]
