import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.webhooks import get_llm_service, get_whatsapp_client
from app.core.config import Settings, get_settings
from app.main import app
from app.services.llm import LLMService, LLMServiceError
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
def api_client(
    mock_whatsapp_client: AsyncMock,
    mock_llm_service: AsyncMock,
):
    app.dependency_overrides[get_settings] = lambda: TEST_SETTINGS
    app.dependency_overrides[get_whatsapp_client] = lambda: mock_whatsapp_client
    app.dependency_overrides[get_llm_service] = lambda: mock_llm_service
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_health_check(api_client: TestClient) -> None:
    response = api_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "phase": 2}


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
