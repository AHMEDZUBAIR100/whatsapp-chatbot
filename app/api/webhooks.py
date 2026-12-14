import json

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import AgentService
from app.core.config import Settings, get_settings
from app.core.rate_limit import limiter, webhook_rate_limit
from app.core.security import verify_meta_signature, verify_webhook_token
from app.db.session import get_session_factory
from app.rag.retriever import RAGService
from app.services.llm import LLMService
from app.services.whatsapp import (
    WhatsAppClient,
    extract_messages,
    handle_incoming_message,
)

router = APIRouter(prefix="/webhook", tags=["webhooks"])


def get_whatsapp_client(settings: Settings = Depends(get_settings)) -> WhatsAppClient:
    """Dependency returning a configured WhatsAppClient."""
    return WhatsAppClient(settings=settings)


def get_llm_service(settings: Settings = Depends(get_settings)) -> LLMService:
    """Dependency returning a configured LLMService."""
    return LLMService(settings=settings)


def get_db_session_factory() -> async_sessionmaker[AsyncSession]:
    """Dependency returning the application's async SQLAlchemy session factory."""
    return get_session_factory()


def get_rag_service(settings: Settings = Depends(get_settings)) -> RAGService | None:
    """Dependency returning a configured RAGService."""
    return RAGService(settings=settings)


def get_agent_service(
    settings: Settings = Depends(get_settings),
    rag_service: RAGService | None = Depends(get_rag_service),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_db_session_factory),
) -> AgentService | None:
    """Dependency returning a configured Phase 5 LangGraph AgentService."""
    return AgentService(
        settings=settings,
        rag_service=rag_service,
        session_factory=session_factory,
    )


@router.get("/whatsapp", response_class=PlainTextResponse)
async def verify_whatsapp_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    settings: Settings = Depends(get_settings),
) -> PlainTextResponse:
    """Handle Meta webhook subscription verification."""
    if not verify_webhook_token(
        mode=hub_mode,
        token=hub_verify_token,
        expected_token=settings.whatsapp_verify_token,
    ) or hub_challenge is None:
        raise HTTPException(status_code=403, detail="Webhook verification failed")

    return PlainTextResponse(content=hub_challenge, status_code=200)


@router.post("/whatsapp")
@limiter.limit(webhook_rate_limit)
async def receive_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    settings: Settings = Depends(get_settings),
    client: WhatsAppClient = Depends(get_whatsapp_client),
    llm_service: LLMService = Depends(get_llm_service),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_db_session_factory),
    rag_service: RAGService | None = Depends(get_rag_service),
    agent_service: AgentService | None = Depends(get_agent_service),
) -> dict[str, str | int]:
    """Verify Meta signature, extract messages, and queue async AI replies."""
    raw_body = await request.body()
    if not verify_meta_signature(
        raw_body=raw_body,
        signature_header=x_hub_signature_256,
        app_secret=settings.whatsapp_app_secret,
    ):
        raise HTTPException(status_code=403, detail="Invalid signature")

    try:
        payload = json.loads(raw_body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    messages = extract_messages(payload)
    for message in messages:
        background_tasks.add_task(
            handle_incoming_message,
            message,
            client,
            llm_service,
            session_factory,
            rag_service,
            agent_service,
        )

    return {"status": "ok", "queued": len(messages)}
