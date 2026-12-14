import asyncio
import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import AgentResult, AgentService
from app.api.webhooks import (
    get_agent_service,
    get_db_session_factory,
    get_llm_service,
    get_rag_service,
    get_whatsapp_client,
)
from app.core.config import Settings, get_settings
from app.core.rate_limit import limiter
from app.db.models import Base, Conversation, Customer, Message
from app.db.session import create_session_factory
from app.main import app
from app.services.llm import LLMService, LLMServiceError
from app.services.memory import MemoryService
from app.services.prompts import LLM_FALLBACK_REPLY, NON_TEXT_FALLBACK_REPLY
from app.services.whatsapp import WhatsAppClient

TEST_SETTINGS = Settings(
    app_env="test",
    log_level="WARNING",
    whatsapp_verify_token="test_verify_token",
    whatsapp_app_secret="test_app_secret",
    whatsapp_access_token="test_access_token",
    whatsapp_phone_number_id="1234567890",
    graph_api_version="v21.0",
    llm_provider="gemini",
    gemini_api_key="test_gemini_key",
    llm_model="gemini-2.5-flash",
    business_name="Acme Support",
    memory_max_messages=20,
)


def make_signature(raw_body: bytes, secret: str = TEST_SETTINGS.whatsapp_app_secret) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def make_text_webhook_payload(
    wa_id: str = "923001234567",
    profile_name: str = "Ali",
    message_id: str = "wamid.test123",
    text: str = "Hello!",
) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_ID",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "contacts": [
                                {"profile": {"name": profile_name}, "wa_id": wa_id}
                            ],
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": message_id,
                                    "timestamp": "1700000000",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


@pytest.fixture
def mock_whatsapp_client() -> AsyncMock:
    client = AsyncMock(spec=WhatsAppClient)
    client.send_text_message = AsyncMock(return_value={"messages": [{"id": "wamid.out1"}]})
    return client


@pytest.fixture
def mock_llm_service() -> AsyncMock:
    service = AsyncMock(spec=LLMService)
    service.settings = TEST_SETTINGS
    service.generate_reply = AsyncMock(
        return_value="Hello! How may I assist you with Acme Support today?"
    )
    return service


@pytest.fixture
def test_session_factory():
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")

    async def _init() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    yield session_factory
    asyncio.run(engine.dispose())


@pytest.fixture
def api_client(
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
    test_session_factory: async_sessionmaker[AsyncSession],
):
    limiter._storage.reset()
    app.dependency_overrides[get_settings] = lambda: TEST_SETTINGS
    app.dependency_overrides[get_whatsapp_client] = lambda: mock_whatsapp_client
    app.dependency_overrides[get_llm_service] = lambda: mock_llm_service
    app.dependency_overrides[get_db_session_factory] = lambda: test_session_factory
    app.dependency_overrides[get_rag_service] = lambda: None
    app.dependency_overrides[get_agent_service] = lambda: None
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
    limiter._storage.reset()


def test_health_check(api_client: TestClient) -> None:
    response = api_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "phase": 7, "version": "1.0.0"}


def test_webhook_verification_success(api_client: TestClient) -> None:
    response = api_client.get(
        "/webhook/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": TEST_SETTINGS.whatsapp_verify_token,
            "hub.challenge": "123456789",
        },
    )
    assert response.status_code == 200
    assert response.text == "123456789"


@pytest.mark.parametrize(
    "mode,token",
    [
        ("subscribe", "wrong_token"),
        ("unsubscribe", TEST_SETTINGS.whatsapp_verify_token),
        (None, TEST_SETTINGS.whatsapp_verify_token),
    ],
)
def test_webhook_verification_failure(
    api_client: TestClient,
    mode: str | None,
    token: str | None,
) -> None:
    params = {"hub.challenge": "123456789"}
    if mode is not None:
        params["hub.mode"] = mode
    if token is not None:
        params["hub.verify_token"] = token

    response = api_client.get("/webhook/whatsapp", params=params)
    assert response.status_code == 403


def test_webhook_post_rejects_missing_or_invalid_signature(api_client: TestClient) -> None:
    payload = make_text_webhook_payload()
    raw_body = json.dumps(payload).encode("utf-8")

    missing_sig = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )
    assert missing_sig.status_code == 403

    bad_sig = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": "sha256=deadbeef",
        },
    )
    assert bad_sig.status_code == 403


def test_webhook_post_text_message_sends_ai_reply(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
) -> None:
    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        text="Hello bot",
    )
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "queued": 1}
    mock_llm_service.generate_reply.assert_awaited_once()
    llm_messages = mock_llm_service.generate_reply.call_args.args[0]
    assert llm_messages[0]["role"] == "system"
    assert "Acme Support" in llm_messages[0]["content"]
    assert llm_messages[1] == {"role": "user", "content": "Hello bot"}

    mock_whatsapp_client.send_text_message.assert_awaited_once()
    to_wa_id, reply_text = mock_whatsapp_client.send_text_message.call_args.args
    assert to_wa_id == "923001234567"
    assert reply_text == "Hello! How may I assist you with Acme Support today?"


def test_webhook_post_non_text_message_sends_fallback(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
) -> None:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"profile": {"name": "Sara"}, "wa_id": "923009998877"}],
                            "messages": [
                                {
                                    "from": "923009998877",
                                    "id": "wamid.img1",
                                    "type": "image",
                                    "image": {"id": "media_123"},
                                }
                            ],
                        }
                    }
                ]
            }
        ],
    }
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "queued": 1}
    mock_llm_service.generate_reply.assert_not_awaited()
    mock_whatsapp_client.send_text_message.assert_awaited_once()
    to_wa_id, reply_text = mock_whatsapp_client.send_text_message.call_args.args
    assert to_wa_id == "923009998877"
    assert reply_text == NON_TEXT_FALLBACK_REPLY
    assert "text messages only" in reply_text.lower()


def test_webhook_post_llm_failure_sends_graceful_fallback(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
) -> None:
    mock_llm_service.generate_reply.side_effect = LLMServiceError("Invalid API key")
    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        text="What are your hours?",
    )
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "queued": 1}
    mock_llm_service.generate_reply.assert_awaited_once()
    mock_whatsapp_client.send_text_message.assert_awaited_once()
    to_wa_id, reply_text = mock_whatsapp_client.send_text_message.call_args.args
    assert to_wa_id == "923001234567"
    assert reply_text == LLM_FALLBACK_REPLY


def test_webhook_post_multi_turn_memory_passes_history(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    mock_llm_service.generate_reply.side_effect = [
        "Nice to meet you, Ali!",
        "Your name is Ali.",
    ]

    p1 = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.turn1",
        text="My name is Ali",
    )
    raw1 = json.dumps(p1).encode("utf-8")
    r1 = api_client.post(
        "/webhook/whatsapp",
        content=raw1,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw1),
        },
    )
    assert r1.status_code == 200

    p2 = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.turn2",
        text="What is my name?",
    )
    raw2 = json.dumps(p2).encode("utf-8")
    r2 = api_client.post(
        "/webhook/whatsapp",
        content=raw2,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw2),
        },
    )
    assert r2.status_code == 200

    assert mock_llm_service.generate_reply.await_count == 2
    second_call_messages = mock_llm_service.generate_reply.call_args_list[1].args[0]
    assert second_call_messages[0]["role"] == "system"
    assert second_call_messages[1:] == [
        {"role": "user", "content": "My name is Ali"},
        {"role": "assistant", "content": "Nice to meet you, Ali!"},
        {"role": "user", "content": "What is my name?"},
    ]
    assert mock_whatsapp_client.send_text_message.call_args_list[1].args == (
        "923001234567",
        "Your name is Ali.",
    )

    async def _inspect() -> tuple[list[Customer], list[Conversation], list[Message]]:
        async with test_session_factory() as session:
            customers = list((await session.execute(select(Customer))).scalars().all())
            convs = list((await session.execute(select(Conversation))).scalars().all())
            msgs = list(
                (
                    await session.execute(
                        select(Message).order_by(Message.created_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            return customers, convs, msgs

    customers, convs, msgs = asyncio.run(_inspect())
    assert len(customers) == 1
    assert customers[0].wa_id == "923001234567"
    assert customers[0].name == "Ali"
    assert len(convs) == 1
    assert [(m.role, m.content) for m in msgs] == [
        ("user", "My name is Ali"),
        ("assistant", "Nice to meet you, Ali!"),
        ("user", "What is my name?"),
        ("assistant", "Your name is Ali."),
    ]


def test_webhook_post_deduplicates_replayed_message_id(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.dup1",
        text="Hello once",
    )
    raw_body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": make_signature(raw_body),
    }

    r1 = api_client.post("/webhook/whatsapp", content=raw_body, headers=headers)
    r2 = api_client.post("/webhook/whatsapp", content=raw_body, headers=headers)

    assert r1.status_code == 200
    assert r2.status_code == 200
    mock_llm_service.generate_reply.assert_awaited_once()
    mock_whatsapp_client.send_text_message.assert_awaited_once()

    async def _count_msgs() -> int:
        async with test_session_factory() as session:
            rows = (
                await session.execute(
                    select(Message).where(Message.wa_message_id == "wamid.dup1")
                )
            ).scalars().all()
            return len(rows)

    assert asyncio.run(_count_msgs()) == 1


def test_webhook_post_skips_ai_when_conversation_ai_disabled(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _seed_paused_conversation() -> None:
        async with test_session_factory() as session:
            memory = MemoryService(session)
            customer = await memory.get_or_create_customer("923001234567", "Ali")
            conv = await memory.get_or_create_active_conversation(customer)
            conv.ai_enabled = False
            await session.commit()

    asyncio.run(_seed_paused_conversation())

    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.paused1",
        text="Are you there?",
    )
    raw_body = json.dumps(payload).encode("utf-8")
    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    mock_llm_service.generate_reply.assert_not_awaited()
    mock_whatsapp_client.send_text_message.assert_not_awaited()

    async def _fetch_msgs() -> list[Message]:
        async with test_session_factory() as session:
            return list((await session.execute(select(Message))).scalars().all())

    msgs = asyncio.run(_fetch_msgs())
    assert len(msgs) == 1
    assert msgs[0].role == "user"
    assert msgs[0].content == "Are you there?"


def test_webhook_post_ignores_status_updates(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
) -> None:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "statuses": [
                                {"id": "wamid.out1", "status": "delivered"}
                            ],
                        }
                    }
                ]
            }
        ],
    }
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "queued": 0}
    mock_whatsapp_client.send_text_message.assert_not_awaited()


async def test_whatsapp_client_send_text_message_payload() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"messages": [{"id": "wamid.sent1"}]})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = WhatsAppClient(settings=TEST_SETTINGS, http_client=http_client)
        result = await client.send_text_message("923001234567", "Test reply")

    assert result == {"messages": [{"id": "wamid.sent1"}]}
    assert captured["method"] == "POST"
    assert (
        captured["url"]
        == "https://graph.facebook.com/v21.0/1234567890/messages"
    )
    assert captured["auth"] == "Bearer test_access_token"
    assert captured["body"] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "923001234567",
        "type": "text",
        "text": {"preview_url": False, "body": "Test reply"},
    }


def test_webhook_post_text_message_injects_rag_context(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
) -> None:
    mock_rag = AsyncMock()
    mock_rag.knowledge_store = AsyncMock()
    mock_rag.knowledge_store.close = AsyncMock()
    mock_rag.retrieve_context = AsyncMock(
        return_value="[Source 1: the_eyes_clinic_guide.md]\nFemto-LASIK (Both Eyes): PKR 185,000."
    )
    app.dependency_overrides[get_rag_service] = lambda: mock_rag

    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.rag1",
        text="How much is Femto-LASIK?",
    )
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    mock_rag.retrieve_context.assert_awaited_once_with("How much is Femto-LASIK?")
    mock_rag.knowledge_store.close.assert_awaited_once()
    llm_messages = mock_llm_service.generate_reply.call_args.args[0]
    assert "[BUSINESS KNOWLEDGE]" in llm_messages[0]["content"]
    assert "PKR 185,000" in llm_messages[0]["content"]
    mock_whatsapp_client.send_text_message.assert_awaited_once()


def test_webhook_post_rag_failure_degrades_gracefully(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
) -> None:
    mock_rag = AsyncMock()
    mock_rag.knowledge_store = AsyncMock()
    mock_rag.knowledge_store.close = AsyncMock()
    mock_rag.retrieve_context = AsyncMock(side_effect=RuntimeError("Qdrant unavailable"))
    app.dependency_overrides[get_rag_service] = lambda: mock_rag

    payload = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.rag_fail1",
        text="What are your hours?",
    )
    raw_body = json.dumps(payload).encode("utf-8")

    response = api_client.post(
        "/webhook/whatsapp",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw_body),
        },
    )

    assert response.status_code == 200
    mock_rag.knowledge_store.close.assert_awaited_once()
    llm_messages = mock_llm_service.generate_reply.call_args.args[0]
    assert "[BUSINESS KNOWLEDGE]" not in llm_messages[0]["content"]
    mock_whatsapp_client.send_text_message.assert_awaited_once()


def test_webhook_post_uses_agent_service_and_skips_after_handoff(
    api_client: TestClient,
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def _run_agent_with_handoff(**kwargs) -> AgentResult:
        async with test_session_factory() as session:
            conv = (
                await session.execute(
                    select(Conversation).where(
                        Conversation.customer_id
                        == (
                            await session.execute(
                                select(Customer.id).where(Customer.wa_id == kwargs["wa_id"])
                            )
                        ).scalar_one()
                    )
                )
            ).scalar_one()
            conv.ai_enabled = False
            conv.status = "needs_human"
            await session.commit()
        return AgentResult(
            reply_text="Connecting you to a clinic representative now.",
            handoff_requested=True,
            tool_calls_made=["escalate_to_human"],
        )

    mock_agent = AsyncMock(spec=AgentService)
    mock_agent.run = AsyncMock(side_effect=_run_agent_with_handoff)
    app.dependency_overrides[get_agent_service] = lambda: mock_agent

    p1 = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.agent1",
        text="I want to speak to a human",
    )
    raw1 = json.dumps(p1).encode("utf-8")
    r1 = api_client.post(
        "/webhook/whatsapp",
        content=raw1,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw1),
        },
    )
    assert r1.status_code == 200
    mock_agent.run.assert_awaited_once()
    mock_llm_service.generate_reply.assert_not_awaited()
    mock_whatsapp_client.send_text_message.assert_awaited_once_with(
        "923001234567",
        "Connecting you to a clinic representative now.",
    )

    # Subsequent message after handoff must NOT trigger AI or send automated reply
    p2 = make_text_webhook_payload(
        wa_id="923001234567",
        profile_name="Ali",
        message_id="wamid.agent2",
        text="Hello?",
    )
    raw2 = json.dumps(p2).encode("utf-8")
    r2 = api_client.post(
        "/webhook/whatsapp",
        content=raw2,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(raw2),
        },
    )
    assert r2.status_code == 200
    mock_agent.run.assert_awaited_once()
    mock_whatsapp_client.send_text_message.assert_awaited_once()
