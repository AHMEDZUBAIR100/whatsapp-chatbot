import logging
from dataclasses import dataclass

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)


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


def build_auto_reply(message: IncomingMessage) -> str:
    """Generate the Phase 1 automatic reply for an incoming WhatsApp message."""
    greeting = f"Hi {message.profile_name}!" if message.profile_name else "Hi there!"
    if message.msg_type == "text" and message.text and message.text.strip():
        return (
            f"{greeting} Thanks for messaging us. "
            f'We received your message: "{message.text.strip()}"'
        )
    return (
        f"{greeting} Thanks for reaching out! "
        "We currently support text messages only—please send a text message and we'll reply right away."
    )


class WhatsAppClient:
    """Async client for sending messages via the Meta WhatsApp Cloud API."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._http_client = http_client

    @property
    def messages_url(self) -> str:
        """Build the Meta Graph API messages endpoint URL."""
        return (
            f"https://graph.facebook.com/{self.settings.graph_api_version}/"
            f"{self.settings.whatsapp_phone_number_id}/messages"
        )

    async def send_text_message(self, to_wa_id: str, text: str) -> dict:
        """Send a plain text message to a WhatsApp user."""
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


async def handle_incoming_message(
    message: IncomingMessage,
    client: WhatsAppClient,
) -> None:
    """Process a single incoming WhatsApp message and send an automatic reply."""
    logger.info(
        "Processing incoming message wa_id=%s message_id=%s type=%s",
        message.wa_id,
        message.message_id,
        message.msg_type,
    )
    reply_text = build_auto_reply(message)
    try:
        await client.send_text_message(message.wa_id, reply_text)
    except Exception:
        logger.exception(
            "Failed to send WhatsApp reply wa_id=%s message_id=%s",
            message.wa_id,
            message.message_id,
        )
