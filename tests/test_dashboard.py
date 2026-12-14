import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.api.dashboard import (
    get_dashboard_ingestion_service,
    get_dashboard_session_factory,
    get_dashboard_whatsapp_client,
)
from app.core.config import Settings, get_settings
from app.core.rate_limit import limiter
from app.db.models import Appointment, Base, Conversation, Document, Order
from app.db.session import create_session_factory
from app.main import app
from app.rag.embeddings import EmbeddingService
from app.rag.ingestion import IngestionService
from app.rag.qdrant_client import QdrantKnowledgeStore
from app.services.memory import MemoryService
from app.services.realtime import get_dashboard_hub
from app.services.whatsapp import WhatsAppClient

DASH_SETTINGS = Settings(
    app_env="test",
    log_level="WARNING",
    business_name="The Eyes Clinic",
    dashboard_jwt_secret="test_dashboard_jwt_secret_1234567890",
    dashboard_jwt_expire_minutes=60,
    dashboard_admin_email="admin@theeyesclinic.pk",
    dashboard_admin_password="TestPassword123!",
)


@pytest.fixture
def dash_session_factory():
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")

    async def _init() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    yield session_factory
    asyncio.run(engine.dispose())


@pytest.fixture
def mock_dash_wa() -> AsyncMock:
    client = AsyncMock(spec=WhatsAppClient)
    client.send_text_message = AsyncMock(return_value={"messages": [{"id": "wamid.staff1"}]})
    return client


@pytest.fixture
def mock_ingestion() -> IngestionService:
    mock_embeddings = AsyncMock(spec=EmbeddingService)
    mock_embeddings.embed_documents = AsyncMock(
        side_effect=lambda chunks: [[0.1, 0.2, 0.3, 0.4] for _ in chunks]
    )
    mock_store = AsyncMock(spec=QdrantKnowledgeStore)
    mock_store.upsert_chunks = AsyncMock(
        side_effect=lambda doc_id, filename, chunks, vectors: len(chunks)
    )
    mock_store.delete_document = AsyncMock()
    mock_store.close = AsyncMock()

    return IngestionService(
        embedding_service=mock_embeddings,
        knowledge_store=mock_store,
        settings=DASH_SETTINGS,
    )


@pytest.fixture
def dash_client(
    dash_session_factory: async_sessionmaker[AsyncSession],
    mock_dash_wa: AsyncMock,
    mock_ingestion: IngestionService,
):
    limiter._storage.reset()
    app.dependency_overrides[get_settings] = lambda: DASH_SETTINGS
    app.dependency_overrides[get_dashboard_session_factory] = lambda: dash_session_factory
    app.dependency_overrides[get_dashboard_whatsapp_client] = lambda: mock_dash_wa
    app.dependency_overrides[get_dashboard_ingestion_service] = lambda: mock_ingestion
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
    limiter._storage.reset()


def _login_headers(client: TestClient) -> dict[str, str]:
    res = client.post(
        "/api/auth/login",
        json={
            "email": DASH_SETTINGS.dashboard_admin_email,
            "password": DASH_SETTINGS.dashboard_admin_password,
        },
    )
    assert res.status_code == 200
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_dashboard_auth_and_protected_routes(dash_client: TestClient) -> None:
    unauth = dash_client.get("/api/conversations")
    assert unauth.status_code == 401

    bad_login = dash_client.post(
        "/api/auth/login",
        json={"email": "admin@theeyesclinic.pk", "password": "wrong"},
    )
    assert bad_login.status_code == 401

    headers = _login_headers(dash_client)
    me = dash_client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "admin@theeyesclinic.pk"
    assert me.json()["business_name"] == "The Eyes Clinic"


def test_conversations_toggle_and_human_reply(
    dash_client: TestClient,
    dash_session_factory: async_sessionmaker[AsyncSession],
    mock_dash_wa: AsyncMock,
) -> None:
    async def _seed() -> str:
        async with dash_session_factory() as session:
            memory = MemoryService(session)
            cust = await memory.get_or_create_customer("923001112233", "Ahmed")
            conv = await memory.get_or_create_active_conversation(cust)
            conv.status = "needs_human"
            conv.ai_enabled = False
            conv.handoff_reason = "Patient asked for doctor callback"
            await memory.save_incoming_message(conv, "Please call me", wa_message_id="wamid.c1")
            await session.commit()
            return str(conv.id)

    conv_id = asyncio.run(_seed())
    headers = _login_headers(dash_client)

    listed = dash_client.get("/api/conversations?status=needs_human", headers=headers)
    assert listed.status_code == 200
    convs = listed.json()["conversations"]
    assert len(convs) == 1
    assert convs[0]["customer_name"] == "Ahmed"
    assert convs[0]["status"] == "needs_human"

    # Toggle AI back on -> clears needs_human and sets active
    toggled = dash_client.patch(
        f"/api/conversations/{conv_id}/ai-toggle",
        headers=headers,
        json={"ai_enabled": True},
    )
    assert toggled.status_code == 200
    assert toggled.json()["conversation"]["ai_enabled"] is True
    assert toggled.json()["conversation"]["status"] == "active"

    # Send human reply -> calls WhatsAppClient, saves human_agent, pauses AI
    reply_res = dash_client.post(
        f"/api/conversations/{conv_id}/reply",
        headers=headers,
        json={"content": "Dr. Tariq's team will call you at 4 PM."},
    )
    assert reply_res.status_code == 200
    assert reply_res.json()["message"]["role"] == "human_agent"
    assert reply_res.json()["conversation"]["ai_enabled"] is False
    mock_dash_wa.send_text_message.assert_awaited_once_with(
        "923001112233",
        "Dr. Tariq's team will call you at 4 PM.",
    )

    thread = dash_client.get(f"/api/conversations/{conv_id}/messages", headers=headers)
    assert thread.status_code == 200
    assert [m["role"] for m in thread.json()["messages"]] == ["user", "human_agent"]


def test_orders_and_appointments_endpoints(
    dash_client: TestClient,
    dash_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _seed() -> tuple[str, str]:
        async with dash_session_factory() as session:
            memory = MemoryService(session)
            cust = await memory.get_or_create_customer("923009998877", "Sara")
            order = Order(
                order_number="EC-20261214-ABCD",
                customer_id=cust.id,
                items=[{"name": "Blue-Cut Lenses", "quantity": 1, "unit_price": 4500.0}],
                total_amount=Decimal("4500.00"),
                status="pending",
            )
            appt = Appointment(
                customer_id=cust.id,
                service_name="Eye Consultation",
                scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
                status="booked",
            )
            session.add_all([order, appt])
            await session.commit()
            return str(order.id), str(appt.id)

    order_id, appt_id = asyncio.run(_seed())
    headers = _login_headers(dash_client)

    orders_res = dash_client.get("/api/orders", headers=headers)
    assert orders_res.status_code == 200
    assert len(orders_res.json()["orders"]) == 1
    assert orders_res.json()["orders"][0]["order_number"] == "EC-20261214-ABCD"

    patch_order = dash_client.patch(
        f"/api/orders/{order_id}",
        headers=headers,
        json={"status": "confirmed"},
    )
    assert patch_order.status_code == 200
    assert patch_order.json()["order"]["status"] == "confirmed"

    appts_res = dash_client.get("/api/appointments", headers=headers)
    assert appts_res.status_code == 200
    assert len(appts_res.json()["appointments"]) == 1

    patch_appt = dash_client.patch(
        f"/api/appointments/{appt_id}",
        headers=headers,
        json={"status": "cancelled"},
    )
    assert patch_appt.status_code == 200
    assert patch_appt.json()["appointment"]["status"] == "cancelled"


def test_documents_upload_list_and_delete(
    dash_client: TestClient,
    dash_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    headers = _login_headers(dash_client)

    bad_upload = dash_client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("sheet.xlsx", b"abc", "application/octet-stream")},
    )
    assert bad_upload.status_code == 400

    upload = dash_client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("faq.md", b"The Eyes Clinic opens at 9 AM.", "text/markdown")},
    )
    assert upload.status_code == 200
    doc = upload.json()["document"]
    assert doc["filename"] == "faq.md"
    assert doc["status"] == "indexed"
    assert doc["chunk_count"] >= 1

    listed = dash_client.get("/api/documents", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["documents"]) == 1

    deleted = dash_client.delete(f"/api/documents/{doc['id']}", headers=headers)
    assert deleted.status_code == 200

    async def _count_docs() -> int:
        async with dash_session_factory() as session:
            rows = (await session.execute(select(Document))).scalars().all()
            return len(rows)

    assert asyncio.run(_count_docs()) == 0


def test_dashboard_websocket_auth_and_broadcast(
    dash_client: TestClient,
    dash_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(WebSocketDisconnect):
        with dash_client.websocket_connect("/ws/dashboard?token=invalid_token"):
            pass

    async def _seed_conv() -> str:
        async with dash_session_factory() as session:
            memory = MemoryService(session)
            cust = await memory.get_or_create_customer("923007776655", "Zara")
            conv = await memory.get_or_create_active_conversation(cust)
            await session.commit()
            return str(conv.id)

    conv_id = asyncio.run(_seed_conv())
    headers = _login_headers(dash_client)
    token = headers["Authorization"].split(" ")[1]

    with dash_client.websocket_connect(f"/ws/dashboard?token={token}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"
        assert hello["data"]["email"] == "admin@theeyesclinic.pk"

        res = dash_client.patch(
            f"/api/conversations/{conv_id}/ai-toggle",
            headers=headers,
            json={"ai_enabled": False},
        )
        assert res.status_code == 200

        evt = ws.receive_json()
        assert evt["type"] == "conversation_updated"
        assert evt["data"]["id"] == conv_id
        assert evt["data"]["ai_enabled"] is False


def test_dashboard_login_fails_closed_when_secrets_unset(
    dash_client: TestClient,
) -> None:
    unconfigured = Settings(
        app_env="test",
        dashboard_jwt_secret="",
        dashboard_admin_email="admin@theeyesclinic.pk",
        dashboard_admin_password="",
    )
    app.dependency_overrides[get_settings] = lambda: unconfigured
    res = dash_client.post(
        "/api/auth/login",
        json={"email": "admin@theeyesclinic.pk", "password": "anything"},
    )
    assert res.status_code == 503
    assert "not configured" in res.json()["detail"].lower()
