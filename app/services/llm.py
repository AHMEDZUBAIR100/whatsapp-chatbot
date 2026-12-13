import asyncio
from typing import Any

from google import genai
from google.genai import types

from app.core.config import Settings, get_settings


class LLMServiceError(RuntimeError):
    """Raised when an LLM provider call fails, times out, or returns an empty reply."""


def _split_gemini_messages(
    messages: list[dict[str, str]],
) -> tuple[str | None, list[types.Content]]:
    """Separate system instructions from user/assistant turns for Gemini."""
    system_parts: list[str] = []
    contents: list[types.Content] = []

    for msg in messages:
        role = msg.get("role", "user").strip().lower()
        text = msg.get("content", "")
        if role == "system":
            if text.strip():
                system_parts.append(text.strip())
            continue

        gemini_role = "model" if role in {"assistant", "model"} else "user"
        contents.append(
            types.Content(
                role=gemini_role,
                parts=[types.Part.from_text(text=text)],
            )
        )

    if not contents:
        raise LLMServiceError("At least one non-system message is required.")

    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


class LLMService:
    """Provider abstraction for generating AI chatbot replies."""

    def __init__(
        self,
        settings: Settings,
        gemini_client: Any | None = None,
    ) -> None:
        self.settings = settings
        self._gemini_client = gemini_client

    async def generate_reply(self, messages: list[dict[str, str]]) -> str:
        """Generate an assistant reply for the given chat messages."""
        if not messages:
            raise LLMServiceError("Cannot generate a reply for an empty message list.")

        provider = self.settings.llm_provider.strip().lower()
        if provider == "gemini":
            coro = self._generate_gemini_reply(messages)
        elif provider == "openai":
            coro = self._generate_openai_reply(messages)
        else:
            raise LLMServiceError(f"Unsupported LLM_PROVIDER: {self.settings.llm_provider}")

        try:
            reply = await asyncio.wait_for(
                coro,
                timeout=self.settings.llm_timeout_seconds,
            )
        except TimeoutError as exc:
            raise LLMServiceError(
                f"LLM request timed out after {self.settings.llm_timeout_seconds}s"
            ) from exc
        except LLMServiceError:
            raise
        except Exception as exc:
            raise LLMServiceError(f"LLM request failed: {exc}") from exc

        cleaned = reply.strip()
        if not cleaned:
            raise LLMServiceError("LLM returned an empty response.")
        return cleaned

    async def _generate_gemini_reply(self, messages: list[dict[str, str]]) -> str:
        client = self._gemini_client
        if client is None:
            if not self.settings.gemini_api_key:
                raise LLMServiceError("GEMINI_API_KEY is not configured")
            client = genai.Client(api_key=self.settings.gemini_api_key)
            self._gemini_client = client

        system_instruction, contents = _split_gemini_messages(messages)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=self.settings.llm_temperature,
            max_output_tokens=self.settings.llm_max_output_tokens,
        )
        response = await client.aio.models.generate_content(
            model=self.settings.llm_model,
            contents=contents,
            config=config,
        )
        return response.text or ""

    async def _generate_openai_reply(self, messages: list[dict[str, str]]) -> str:
        if not self.settings.openai_api_key:
            raise LLMServiceError("OPENAI_API_KEY is not configured")

        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise LLMServiceError(
                "openai package is not installed. Install it to use LLM_PROVIDER=openai."
            ) from exc

        client = AsyncOpenAI(api_key=self.settings.openai_api_key)
        response = await client.chat.completions.create(
            model=self.settings.llm_model,
            messages=messages,  # type: ignore[arg-type]
            temperature=self.settings.llm_temperature,
            max_tokens=self.settings.llm_max_output_tokens,
        )
        content = response.choices[0].message.content if response.choices else None
        return content or ""


async def generate_reply(
    messages: list[dict[str, str]],
    settings: Settings | None = None,
) -> str:
    """Convenience helper to generate a reply using configured settings."""
    service = LLMService(settings=settings or get_settings())
    return await service.generate_reply(messages)
