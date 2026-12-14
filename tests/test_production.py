import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.health import get_health_session_factory
from app.core import rate_limit
from app.core.config import Settings, get_settings
from app.core.logging import (
    bind_correlation_context,
    clear_correlation_context,
    configure_logging,
)
from app.core.rate_limit import limiter
from app.db.session import create_session_factory
from app.main import app
from app.services.whatsapp import WhatsAppClient

PROD_TEST_SETTINGS = Settings(
    app_env="test",
    log_level="WARNING",
    whatsapp_access_token="test_access_token",
    whatsapp_phone_number_id="1234567890",
    whatsapp_send_max_retries=3,
    dashboard_jwt_secret="test_jwt_secret_0987654321",
    dashboard_admin_email="admin@theeyesclinic.pk",
    dashboard_admin_password="TestPassword123!",
    rate_limit_enabled=True,
    rate_limit_login="2/minute",
)


def test_health_and_ready_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")
    app.dependency_overrides[get_settings] = lambda: PROD_TEST_SETTINGS
    app.dependency_overrides[get_health_session_factory] = lambda: session_factory

    try:
        async def qdrant_ok(_settings: Settings) -> bool:
            return True

        monkeypatch.setattr("app.api.health.check_qdrant_ready", qdrant_ok)
        with TestClient(app) as client:
            r_health = client.get("/health")
            assert r_health.status_code == 200
            assert r_health.json() == {"status": "ok", "phase": 7, "version": "1.0.0"}

            r_ready = client.get("/ready")
            assert r_ready.status_code == 200
            assert r_ready.json() == {
                "status": "ready",
                "checks": {"postgres": "ok", "qdrant": "ok"},
            }

            async def qdrant_down(_settings: Settings) -> bool:
                return False

            monkeypatch.setattr("app.api.health.check_qdrant_ready", qdrant_down)
            r_not_ready = client.get("/ready")
            assert r_not_ready.status_code == 503
            assert r_not_ready.json() == {
                "status": "not_ready",
                "checks": {"postgres": "ok", "qdrant": "error"},
            }
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


async def test_whatsapp_client_retries_transient_errors_and_skips_permanent() -> None:
    attempts_503 = 0

    def handler_503(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_503
        attempts_503 += 1
        if attempts_503 < 3:
            return httpx.Response(503, json={"error": "temporary outage"}, request=request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.retry_ok"}]}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_503)) as http_client:
        client = WhatsAppClient(
            settings=PROD_TEST_SETTINGS,
            http_client=http_client,
            retry_wait_seconds=0.0,
        )
        res = await client.send_text_message("923001234567", "Retry test")
    assert attempts_503 == 3
    assert res == {"messages": [{"id": "wamid.retry_ok"}]}

    attempts_timeout = 0

    def handler_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_timeout
        attempts_timeout += 1
        if attempts_timeout == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.timeout_ok"}]}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_timeout)) as http_client:
        client = WhatsAppClient(
            settings=PROD_TEST_SETTINGS,
            http_client=http_client,
            retry_wait_seconds=0.0,
        )
        res2 = await client.send_text_message("923001234567", "Timeout retry")
    assert attempts_timeout == 2
    assert res2 == {"messages": [{"id": "wamid.timeout_ok"}]}

    attempts_400 = 0

    def handler_400(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_400
        attempts_400 += 1
        return httpx.Response(400, json={"error": "bad request"}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_400)) as http_client:
        client = WhatsAppClient(
            settings=PROD_TEST_SETTINGS,
            http_client=http_client,
            retry_wait_seconds=0.0,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await client.send_text_message("923001234567", "Bad request")
    assert attempts_400 == 1


def test_login_rate_limit_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter._storage.reset()
    monkeypatch.setattr(rate_limit, "get_settings", lambda: PROD_TEST_SETTINGS)
    app.dependency_overrides[get_settings] = lambda: PROD_TEST_SETTINGS

    try:
        with TestClient(app) as client:
            r1 = client.post(
                "/api/auth/login",
                json={"email": "admin@theeyesclinic.pk", "password": "wrong"},
            )
            r2 = client.post(
                "/api/auth/login",
                json={"email": "admin@theeyesclinic.pk", "password": "wrong"},
            )
            r3 = client.post(
                "/api/auth/login",
                json={"email": "admin@theeyesclinic.pk", "password": "wrong"},
            )
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
    finally:
        app.dependency_overrides.clear()
        limiter._storage.reset()


def test_structured_json_logging_and_correlation_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    try:
        configure_logging(log_level="INFO", json_logs=True)
        bind_correlation_context(
            wa_message_id="wamid.log1",
            conversation_id="conv-log-1",
            wa_id="923001112233",
        )
        import logging

        logging.getLogger("test.prod").info("Webhook processed")
        captured = capsys.readouterr().out.strip().splitlines()[-1]
        parsed = json.loads(captured)
        assert parsed["event"] == "Webhook processed"
        assert parsed["wa_message_id"] == "wamid.log1"
        assert parsed["conversation_id"] == "conv-log-1"
        assert parsed["wa_id"] == "923001112233"
    finally:
        clear_correlation_context()
        configure_logging(log_level="WARNING", json_logs=False)
