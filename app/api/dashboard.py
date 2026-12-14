import logging
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.rate_limit import limiter, login_rate_limit
from app.core.security import (
    create_access_token,
    decode_access_token,
    verify_dashboard_credentials,
)
from app.db.models import Appointment, Conversation, Customer, Document, Message, Order
from app.db.session import get_session_factory
from app.rag.embeddings import EmbeddingService
from app.rag.ingestion import SUPPORTED_EXTENSIONS, IngestionService
from app.rag.qdrant_client import QdrantKnowledgeStore
from app.services.memory import MemoryService
from app.services.realtime import DashboardEventHub, get_dashboard_hub
from app.services.whatsapp import WhatsAppClient

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
router = APIRouter(tags=["dashboard"])
_bearer_scheme = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    email: str
    business_name: str


class AIToggleRequest(BaseModel):
    ai_enabled: bool


class HumanReplyRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=4096)


class OrderStatusUpdateRequest(BaseModel):
    status: Literal["pending", "confirmed", "shipped", "cancelled"]


class AppointmentStatusUpdateRequest(BaseModel):
    status: Literal["booked", "rescheduled", "cancelled"]


def get_dashboard_session_factory() -> async_sessionmaker[AsyncSession]:
    """Dependency returning the async SQLAlchemy session factory for dashboard APIs."""
    return get_session_factory()


def get_dashboard_whatsapp_client(
    settings: Settings = Depends(get_settings),
) -> WhatsAppClient:
    """Dependency returning a configured WhatsAppClient."""
    return WhatsAppClient(settings=settings)


def get_dashboard_ingestion_service(
    settings: Settings = Depends(get_settings),
) -> IngestionService:
    """Dependency returning an IngestionService for document uploads and deletions."""
    return IngestionService(
        embedding_service=EmbeddingService(settings=settings),
        knowledge_store=QdrantKnowledgeStore(settings=settings),
        settings=settings,
    )


def require_dashboard_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> str:
    """Validate Bearer JWT token and return the authenticated admin email."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Not authenticated")

    payload = decode_access_token(
        token=credentials.credentials,
        secret=settings.dashboard_jwt_secret,
    )
    if payload is None or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return str(payload["sub"])


def _parse_uuid(raw_id: str, label: str = "ID") -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {label}") from exc


async def _close_ingestion_store(service: IngestionService) -> None:
    store = getattr(service, "knowledge_store", None)
    close_fn = getattr(store, "close", None)
    if callable(close_fn):
        await close_fn()


@router.post("/api/auth/login", response_model=LoginResponse)
@limiter.limit(login_rate_limit)
async def dashboard_login(
    request: Request,
    body: LoginRequest,
    settings: Settings = Depends(get_settings),
) -> LoginResponse:
    """Authenticate clinic staff credentials and issue a signed JWT."""
    if not settings.dashboard_jwt_secret.strip() or not settings.dashboard_admin_password:
        raise HTTPException(
            status_code=503,
            detail="Dashboard authentication is not configured",
        )

    if not verify_dashboard_credentials(
        email=body.email,
        password=body.password,
        expected_email=settings.dashboard_admin_email,
        expected_password=settings.dashboard_admin_password,
    ):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    clean_email = settings.dashboard_admin_email.strip()
    token = create_access_token(
        subject=clean_email,
        secret=settings.dashboard_jwt_secret,
        expire_minutes=settings.dashboard_jwt_expire_minutes,
    )
    return LoginResponse(
        access_token=token,
        email=clean_email,
        business_name=settings.business_name,
    )


@router.get("/api/auth/me")
async def dashboard_me(
    user_email: str = Depends(require_dashboard_user),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """Return the authenticated admin identity and business name."""
    return {"email": user_email, "business_name": settings.business_name}


@router.get("/api/conversations")
async def list_conversations(
    status: str = Query(default="all"),
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, list[dict[str, Any]]]:
    """List customer conversations with optional status filter and latest message preview."""
    allowed_statuses = {"all", "active", "needs_human", "closed"}
    clean_status = status.strip().lower()
    if clean_status not in allowed_statuses:
        raise HTTPException(status_code=400, detail="Invalid conversation status filter")

    async with session_factory() as session:
        stmt = (
            select(Conversation, Customer)
            .join(Customer, Conversation.customer_id == Customer.id)
            .order_by(Conversation.last_message_at.desc(), Conversation.created_at.desc())
        )
        if clean_status != "all":
            stmt = stmt.where(Conversation.status == clean_status)

        rows = (await session.execute(stmt)).all()
        conv_ids = [conv.id for conv, _ in rows]

        previews: dict[uuid.UUID, tuple[str, str]] = {}
        counts: dict[uuid.UUID, int] = {}
        if conv_ids:
            msg_stmt = (
                select(Message)
                .where(Message.conversation_id.in_(conv_ids))
                .order_by(Message.created_at.desc())
            )
            for msg in (await session.execute(msg_stmt)).scalars().all():
                counts[msg.conversation_id] = counts.get(msg.conversation_id, 0) + 1
                if msg.conversation_id not in previews:
                    previews[msg.conversation_id] = (msg.content, msg.role)

        items: list[dict[str, Any]] = []
        for conv, cust in rows:
            preview_text, preview_role = previews.get(conv.id, ("", ""))
            items.append(
                {
                    "id": str(conv.id),
                    "customer_id": str(cust.id),
                    "wa_id": cust.wa_id,
                    "customer_name": cust.name or cust.wa_id,
                    "customer_phone": cust.phone,
                    "status": conv.status,
                    "ai_enabled": conv.ai_enabled,
                    "handoff_reason": conv.handoff_reason,
                    "last_message_at": conv.last_message_at.isoformat(),
                    "last_message_preview": preview_text[:120],
                    "last_message_role": preview_role,
                    "message_count": counts.get(conv.id, 0),
                }
            )
        return {"conversations": items}


@router.get("/api/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, Any]:
    """Return full chronological message history and metadata for a conversation."""
    conv_uuid = _parse_uuid(conversation_id, "conversation ID")

    async with session_factory() as session:
        stmt = (
            select(Conversation, Customer)
            .join(Customer, Conversation.customer_id == Customer.id)
            .where(Conversation.id == conv_uuid)
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        conv, cust = row
        msg_stmt = (
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        messages = list((await session.execute(msg_stmt)).scalars().all())

        return {
            "conversation": {
                "id": str(conv.id),
                "customer_id": str(cust.id),
                "wa_id": cust.wa_id,
                "customer_name": cust.name or cust.wa_id,
                "customer_phone": cust.phone,
                "customer_email": cust.email,
                "status": conv.status,
                "ai_enabled": conv.ai_enabled,
                "handoff_reason": conv.handoff_reason,
                "last_message_at": conv.last_message_at.isoformat(),
            },
            "messages": [
                {
                    "id": str(m.id),
                    "role": m.role,
                    "content": m.content,
                    "wa_message_id": m.wa_message_id,
                    "created_at": m.created_at.isoformat(),
                }
                for m in messages
            ],
        }


@router.patch("/api/conversations/{conversation_id}/ai-toggle")
async def toggle_conversation_ai(
    conversation_id: str,
    body: AIToggleRequest,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
    hub: DashboardEventHub = Depends(get_dashboard_hub),
) -> dict[str, Any]:
    """Enable or pause automated AI replies for a conversation."""
    conv_uuid = _parse_uuid(conversation_id, "conversation ID")

    async with session_factory() as session:
        conv = (
            await session.execute(
                select(Conversation).where(Conversation.id == conv_uuid)
            )
        ).scalar_one_or_none()
        if conv is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        conv.ai_enabled = body.ai_enabled
        if body.ai_enabled and conv.status == "needs_human":
            conv.status = "active"
            conv.handoff_reason = None

        await session.commit()
        await session.refresh(conv)

        payload = {
            "id": str(conv.id),
            "status": conv.status,
            "ai_enabled": conv.ai_enabled,
            "handoff_reason": conv.handoff_reason,
        }

    await hub.broadcast("conversation_updated", payload)
    return {"conversation": payload}


@router.post("/api/conversations/{conversation_id}/reply")
async def send_human_reply(
    conversation_id: str,
    body: HumanReplyRequest,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
    whatsapp_client: WhatsAppClient = Depends(get_dashboard_whatsapp_client),
    hub: DashboardEventHub = Depends(get_dashboard_hub),
) -> dict[str, Any]:
    """Send a manual human-agent reply via WhatsApp and pause AI for the thread."""
    conv_uuid = _parse_uuid(conversation_id, "conversation ID")
    clean_text = body.content.strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Reply content cannot be empty")

    async with session_factory() as session:
        stmt = (
            select(Conversation, Customer)
            .join(Customer, Conversation.customer_id == Customer.id)
            .where(Conversation.id == conv_uuid)
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        conv, cust = row
        try:
            await whatsapp_client.send_text_message(cust.wa_id, clean_text)
        except Exception as exc:
            logger.exception("Failed sending human reply wa_id=%s", cust.wa_id)
            raise HTTPException(
                status_code=502,
                detail=f"Failed to deliver WhatsApp message: {exc}",
            ) from exc

        memory = MemoryService(session)
        saved_msg = await memory.save_outgoing_message(
            conversation=conv,
            content=clean_text,
            role="human_agent",
        )
        conv.ai_enabled = False
        if conv.status == "needs_human":
            conv.status = "active"
        await session.commit()
        await session.refresh(saved_msg)

        msg_payload = {
            "id": str(saved_msg.id),
            "role": saved_msg.role,
            "content": saved_msg.content,
            "created_at": saved_msg.created_at.isoformat(),
        }
        conv_payload = {
            "id": str(conv.id),
            "status": conv.status,
            "ai_enabled": conv.ai_enabled,
            "handoff_reason": conv.handoff_reason,
            "last_message_at": conv.last_message_at.isoformat(),
        }

    await hub.broadcast(
        "message_sent",
        {
            "conversation_id": str(conv.id),
            "ai_enabled": conv.ai_enabled,
            "status": conv.status,
            "message": msg_payload,
        },
    )
    return {"message": msg_payload, "conversation": conv_payload}


@router.get("/api/orders")
async def list_orders(
    status: str = Query(default="all"),
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, list[dict[str, Any]]]:
    """List optical/product orders joined with customer contact info."""
    allowed = {"all", "pending", "confirmed", "shipped", "cancelled"}
    clean_status = status.strip().lower()
    if clean_status not in allowed:
        raise HTTPException(status_code=400, detail="Invalid order status filter")

    async with session_factory() as session:
        stmt = (
            select(Order, Customer)
            .join(Customer, Order.customer_id == Customer.id)
            .order_by(Order.created_at.desc())
        )
        if clean_status != "all":
            stmt = stmt.where(Order.status == clean_status)

        rows = (await session.execute(stmt)).all()
        return {
            "orders": [
                {
                    "id": str(order.id),
                    "order_number": order.order_number,
                    "customer_id": str(cust.id),
                    "customer_name": cust.name or cust.wa_id,
                    "wa_id": cust.wa_id,
                    "items": order.items,
                    "total_amount": float(order.total_amount),
                    "status": order.status,
                    "notes": order.notes,
                    "created_at": order.created_at.isoformat(),
                }
                for order, cust in rows
            ]
        }


@router.patch("/api/orders/{order_id}")
async def update_order_status(
    order_id: str,
    body: OrderStatusUpdateRequest,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, Any]:
    """Update an order's operational status."""
    order_uuid = _parse_uuid(order_id, "order ID")

    async with session_factory() as session:
        order = (
            await session.execute(select(Order).where(Order.id == order_uuid))
        ).scalar_one_or_none()
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")

        order.status = body.status
        await session.commit()
        await session.refresh(order)
        return {
            "order": {
                "id": str(order.id),
                "order_number": order.order_number,
                "status": order.status,
            }
        }


@router.get("/api/appointments")
async def list_appointments(
    status: str = Query(default="all"),
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, list[dict[str, Any]]]:
    """List clinic appointments joined with patient contact info."""
    allowed = {"all", "booked", "rescheduled", "cancelled"}
    clean_status = status.strip().lower()
    if clean_status not in allowed:
        raise HTTPException(status_code=400, detail="Invalid appointment status filter")

    async with session_factory() as session:
        stmt = (
            select(Appointment, Customer)
            .join(Customer, Appointment.customer_id == Customer.id)
            .order_by(Appointment.scheduled_at.desc())
        )
        if clean_status != "all":
            stmt = stmt.where(Appointment.status == clean_status)

        rows = (await session.execute(stmt)).all()
        return {
            "appointments": [
                {
                    "id": str(appt.id),
                    "customer_id": str(cust.id),
                    "customer_name": cust.name or cust.wa_id,
                    "wa_id": cust.wa_id,
                    "service_name": appt.service_name,
                    "scheduled_at": appt.scheduled_at.isoformat(),
                    "status": appt.status,
                    "notes": appt.notes,
                    "created_at": appt.created_at.isoformat(),
                }
                for appt, cust in rows
            ]
        }


@router.patch("/api/appointments/{appointment_id}")
async def update_appointment_status(
    appointment_id: str,
    body: AppointmentStatusUpdateRequest,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, Any]:
    """Update an appointment's status (booked, rescheduled, cancelled)."""
    appt_uuid = _parse_uuid(appointment_id, "appointment ID")

    async with session_factory() as session:
        appt = (
            await session.execute(
                select(Appointment).where(Appointment.id == appt_uuid)
            )
        ).scalar_one_or_none()
        if appt is None:
            raise HTTPException(status_code=404, detail="Appointment not found")

        appt.status = body.status
        await session.commit()
        await session.refresh(appt)
        return {
            "appointment": {
                "id": str(appt.id),
                "service_name": appt.service_name,
                "status": appt.status,
            }
        }


@router.get("/api/documents")
async def list_documents(
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
) -> dict[str, list[dict[str, Any]]]:
    """List ingested knowledge base documents tracked in PostgreSQL."""
    async with session_factory() as session:
        stmt = select(Document).order_by(Document.uploaded_at.desc())
        docs = list((await session.execute(stmt)).scalars().all())
        return {
            "documents": [
                {
                    "id": str(doc.id),
                    "filename": doc.filename,
                    "status": doc.status,
                    "chunk_count": doc.chunk_count,
                    "uploaded_at": doc.uploaded_at.isoformat(),
                }
                for doc in docs
            ]
        }


@router.post("/api/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
    ingestion_service: IngestionService = Depends(get_dashboard_ingestion_service),
) -> dict[str, Any]:
    """Upload a clinic document (.pdf, .docx, .txt, .md) and index it into Qdrant."""
    filename = Path(file.filename or "").name
    ext = Path(filename).suffix.lower()
    if not filename or ext not in SUPPORTED_EXTENSIONS:
        await _close_ingestion_store(ingestion_service)
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type. Allowed: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )

    data = await file.read()
    if not data:
        await _close_ingestion_store(ingestion_service)
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        await _close_ingestion_store(ingestion_service)
        raise HTTPException(
            status_code=413,
            detail="File exceeds maximum allowed size of 15 MB",
        )

    try:
        async with session_factory() as session:
            doc = await ingestion_service.ingest_bytes(filename, data, session)
            return {
                "document": {
                    "id": str(doc.id),
                    "filename": doc.filename,
                    "status": doc.status,
                    "chunk_count": doc.chunk_count,
                    "uploaded_at": doc.uploaded_at.isoformat(),
                }
            }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Document ingestion failed filename=%s", filename)
        raise HTTPException(
            status_code=500,
            detail=f"Document ingestion failed: {exc}",
        ) from exc
    finally:
        await _close_ingestion_store(ingestion_service)


@router.delete("/api/documents/{doc_id}")
async def delete_document(
    doc_id: str,
    _user: str = Depends(require_dashboard_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_dashboard_session_factory
    ),
    ingestion_service: IngestionService = Depends(get_dashboard_ingestion_service),
) -> dict[str, Any]:
    """Delete a knowledge base document from Qdrant and PostgreSQL."""
    parsed_id = _parse_uuid(doc_id, "document ID")
    try:
        async with session_factory() as session:
            deleted = await ingestion_service.delete_document(parsed_id, session)
            if not deleted:
                raise HTTPException(status_code=404, detail="Document not found")
            return {"status": "deleted", "id": str(parsed_id)}
    finally:
        await _close_ingestion_store(ingestion_service)


@router.websocket("/ws/dashboard")
async def dashboard_websocket(
    websocket: WebSocket,
    token: str | None = Query(default=None),
    settings: Settings = Depends(get_settings),
    hub: DashboardEventHub = Depends(get_dashboard_hub),
) -> None:
    """Authenticated real-time WebSocket stream for live inbox and handoff alerts."""
    payload = (
        decode_access_token(token=token, secret=settings.dashboard_jwt_secret)
        if token
        else None
    )
    if payload is None or not payload.get("sub"):
        await websocket.close(code=1008)
        return

    await hub.connect(websocket)
    try:
        await websocket.send_json(
            {"type": "connected", "data": {"email": payload["sub"]}}
        )
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await hub.disconnect(websocket)
    except Exception:
        await hub.disconnect(websocket)
