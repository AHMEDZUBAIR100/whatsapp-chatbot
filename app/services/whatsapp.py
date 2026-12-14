import logging
from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from app.agent.graph import AgentService
from app.core.config import Settings
from app.core.logging import bind_correlation_context, clear_correlation_context
from app.db.session import get_session_factory
from app.rag.retriever import RAGService
from app.services.llm import LLMService
from app.services.memory import MemoryService
from app.services.prompts import (
    LLM_FALLBACK_REPLY,
    NON_TEXT_FALLBACK_REPLY,
    build_system_prompt,
)
from app.services.realtime import get_dashboard_hub

logger = logging.getLogger(__name__)


async def _safe_broadcast(event_type: str, data: dict) -> None:
    try:
        await get_dashboard_hub().broadcast(event_type, data)
    except Exception:
        logger.debug("Dashboard broadcast failed event=%s", event_type, exc_info=True)


@dataclass(slots=True)
class IncomingMessage:
    """Normalized incoming WhatsApp message extracted from Meta webhook payload."""

    wa_id: str
    message_id: str
    msg_type: str
    text: str | None = None
    profile_name: str | None = None


def extract_messages(payload: dict) -> list[IncomingMessage]:
    """Extract customer messages from a Meta WhatsApp webhook payload.

    Status-only webhooks (delivery/read receipts without 'messages') yield an empty list.
    """
    extracted: list[IncomingMessage] = []

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            messages = value.get("messages")
            if not messages:
                continue

            contacts_map: dict[str, str] = {}
            for contact in value.get("contacts", []):
                wa_id = contact.get("wa_id")
                name = contact.get("profile", {}).get("name")
                if wa_id and name:
                    contacts_map[wa_id] = name

            for msg in messages:
                wa_id = msg.get("from")
                message_id = msg.get("id")
                msg_type = msg.get("type", "unknown")
                if not wa_id or not message_id:
                    continue

                text_body = (
                    msg.get("text", {}).get("body")
                    if msg_type == "text"
                    else None
                )
                extracted.append(
                    IncomingMessage(
                        wa_id=wa_id,
                        message_id=message_id,
                        msg_type=msg_type,
                        text=text_body,
                        profile_name=contacts_map.get(wa_id),
                    )
                )

    return extracted


def _is_transient_whatsapp_error(exc: BaseException) -> bool:
    """Retry only transient network/timeout errors or 429/5xx Meta Graph API responses."""
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return False


class WhatsAppClient:
    """Async client for sending messages via the Meta WhatsApp Cloud API."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        retry_wait_seconds: float | None = None,
    ) -> None:
        self.settings = settings
        self._http_client = http_client
        self._retry_wait_seconds = retry_wait_seconds

    @property
    def messages_url(self) -> str:
        """Build the Meta Graph API messages endpoint URL."""
        return (
            f"https://graph.facebook.com/{self.settings.graph_api_version}/"
            f"{self.settings.whatsapp_phone_number_id}/messages"
        )

    async def send_text_message(self, to_wa_id: str, text: str) -> dict:
        """Send a plain text message to a WhatsApp user with exponential backoff retries."""
        headers = {
            "Authorization": f"Bearer {self.settings.whatsapp_access_token}",
            "Content-Type": "application/json",
        }
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "text",
            "text": {"preview_url": False, "body": text},
        }

        max_attempts = max(1, self.settings.whatsapp_send_max_retries)
        wait_strategy = (
            wait_exponential(
                multiplier=self._retry_wait_seconds,
                min=self._retry_wait_seconds,
                max=self._retry_wait_seconds,
            )
            if self._retry_wait_seconds is not None
            else wait_exponential(multiplier=0.5, min=0.5, max=4.0)
        )

        async def _post_once() -> dict:
            if self._http_client is not None:
                response = await self._http_client.post(
                    self.messages_url,
                    headers=headers,
                    json=body,
                )
                response.raise_for_status()
                return response.json()

            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    self.messages_url,
                    headers=headers,
                    json=body,
                )
                response.raise_for_status()
                return response.json()

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_strategy,
            retry=retry_if_exception(_is_transient_whatsapp_error),
            reraise=True,
        ):
            with attempt:
                return await _post_once()
        raise RuntimeError("Unreachable retry loop exit")


async def handle_incoming_message(
    message: IncomingMessage,
    client: WhatsAppClient,
    llm_service: LLMService | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    rag_service: RAGService | None = None,
    agent_service: AgentService | None = None,
) -> None:
    """Deduplicate, persist, generate an AI/fallback reply, and send via WhatsApp."""
    bind_correlation_context(wa_message_id=message.message_id, wa_id=message.wa_id)
    try:
        await _process_incoming_message(
            message=message,
            client=client,
            llm_service=llm_service,
            session_factory=session_factory,
            rag_service=rag_service,
            agent_service=agent_service,
        )
    finally:
        clear_correlation_context()


async def _process_incoming_message(
    message: IncomingMessage,
    client: WhatsAppClient,
    llm_service: LLMService | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    rag_service: RAGService | None = None,
    agent_service: AgentService | None = None,
) -> None:
    logger.info(
        "Processing incoming message wa_id=%s message_id=%s type=%s",
        message.wa_id,
        message.message_id,
        message.msg_type,
    )
    active_session_factory = session_factory or get_session_factory()
    async with active_session_factory() as session:
        memory = MemoryService(session)

        if await memory.is_duplicate_message(message.message_id):
            logger.info("Ignoring duplicate message wa_message_id=%s", message.message_id)
            return

        customer = await memory.get_or_create_customer(
            wa_id=message.wa_id,
            profile_name=message.profile_name,
        )
        conversation = await memory.get_or_create_active_conversation(customer)
        bind_correlation_context(conversation_id=str(conversation.id))

        is_text = message.msg_type == "text" and bool(
            message.text and message.text.strip()
        )
        incoming_content = (
            message.text.strip() if is_text and message.text else f"[{message.msg_type} message]"
        )

        saved_incoming = await memory.save_incoming_message(
            conversation=conversation,
            content=incoming_content,
            wa_message_id=message.message_id,
        )
        if saved_incoming is None:
            logger.info(
                "Ignoring concurrent duplicate message wa_message_id=%s",
                message.message_id,
            )
            await session.rollback()
            return

        await session.commit()

        await _safe_broadcast(
            "message_received",
            {
                "conversation_id": str(conversation.id),
                "customer_id": str(customer.id),
                "wa_id": customer.wa_id,
                "customer_name": customer.name,
                "status": conversation.status,
                "ai_enabled": conversation.ai_enabled,
                "message": {
                    "id": str(saved_incoming.id),
                    "role": saved_incoming.role,
                    "content": saved_incoming.content,
                    "created_at": saved_incoming.created_at.isoformat(),
                },
            },
        )

        if not conversation.ai_enabled:
            logger.info(
                "AI disabled for conversation_id=%s; skipping automated reply",
                conversation.id,
            )
            return

        if not is_text:
            reply_text = NON_TEXT_FALLBACK_REPLY
        else:
            active_llm = llm_service or LLMService(settings=client.settings)
            history = await memory.get_recent_history(
                conversation.id,
                limit=active_llm.settings.memory_max_messages,
            )
            if agent_service is not None:
                try:
                    agent_result = await agent_service.run(
                        history=history,
                        customer_id=str(customer.id),
                        wa_id=message.wa_id,
                        conversation_id=str(conversation.id),
                    )
                    reply_text = agent_result.reply_text
                    if agent_result.handoff_requested:
                        await session.refresh(conversation)
                        await _safe_broadcast(
                            "handoff_alert",
                            {
                                "conversation_id": str(conversation.id),
                                "customer_id": str(customer.id),
                                "wa_id": customer.wa_id,
                                "customer_name": customer.name,
                                "status": conversation.status,
                                "ai_enabled": conversation.ai_enabled,
                                "handoff_reason": conversation.handoff_reason,
                            },
                        )
                except Exception:
                    logger.exception(
                        "Agent execution failed wa_id=%s message_id=%s",
                        message.wa_id,
                        message.message_id,
                    )
                    reply_text = LLM_FALLBACK_REPLY
            else:
                retrieved_context: str | None = None
                if rag_service is not None:
                    try:
                        retrieved_context = await rag_service.retrieve_context(
                            incoming_content
                        )
                    except Exception:
                        logger.warning(
                            "RAG retrieval failed wa_id=%s message_id=%s; continuing without context",
                            message.wa_id,
                            message.message_id,
                            exc_info=True,
                        )
                    finally:
                        store = getattr(rag_service, "knowledge_store", None)
                        close_fn = getattr(store, "close", None)
                        if callable(close_fn):
                            await close_fn()

                messages = [
                    {
                        "role": "system",
                        "content": build_system_prompt(
                            active_llm.settings.business_name,
                            retrieved_context=retrieved_context,
                        ),
                    },
                    *history,
                ]
                try:
                    reply_text = await active_llm.generate_reply(messages)
                except Exception:
                    logger.exception(
                        "LLM generation failed wa_id=%s message_id=%s",
                        message.wa_id,
                        message.message_id,
                    )
                    reply_text = LLM_FALLBACK_REPLY

        try:
            await client.send_text_message(message.wa_id, reply_text)
        except Exception:
            logger.exception(
                "Failed to send WhatsApp reply wa_id=%s message_id=%s",
                message.wa_id,
                message.message_id,
            )
            return

        saved_outgoing = await memory.save_outgoing_message(
            conversation=conversation,
            content=reply_text,
            role="assistant",
        )
        await session.commit()
        await _safe_broadcast(
            "message_sent",
            {
                "conversation_id": str(conversation.id),
                "message": {
                    "id": str(saved_outgoing.id),
                    "role": saved_outgoing.role,
                    "content": saved_outgoing.content,
                    "created_at": saved_outgoing.created_at.isoformat(),
                },
            },
        )
