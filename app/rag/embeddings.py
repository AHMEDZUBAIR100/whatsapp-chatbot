import asyncio
from typing import Any

from google import genai
from google.genai import types

from app.core.config import Settings


class EmbeddingServiceError(RuntimeError):
    """Raised when embedding generation fails, times out, or is misconfigured."""


class EmbeddingService:
    """Async embedding abstraction supporting Gemini and OpenAI."""

    def __init__(
        self,
        settings: Settings,
        gemini_client: Any | None = None,
    ) -> None:
        self.settings = settings
        self._gemini_client = gemini_client

    async def embed_documents(
        self,
        texts: list[str],
        batch_size: int = 32,
    ) -> list[list[float]]:
        """Embed document chunks in batches for Qdrant indexing."""
        if not texts:
            return []
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        vectors: list[list[float]] = []
        for idx in range(0, len(texts), batch_size):
            batch = texts[idx : idx + batch_size]
            batch_vectors = await self._embed_texts(batch, task_type="RETRIEVAL_DOCUMENT")
            vectors.extend(batch_vectors)
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single user query for similarity search."""
        clean = text.strip()
        if not clean:
            raise EmbeddingServiceError("Cannot embed an empty query.")
        vectors = await self._embed_texts([clean], task_type="RETRIEVAL_QUERY")
        return vectors[0]

    async def _embed_texts(
        self,
        texts: list[str],
        task_type: str,
    ) -> list[list[float]]:
        provider = self.settings.llm_provider.strip().lower()
        if provider == "gemini":
            coro = self._embed_gemini(texts, task_type=task_type)
        elif provider == "openai":
            coro = self._embed_openai(texts)
        else:
            raise EmbeddingServiceError(
                f"Unsupported LLM_PROVIDER for embeddings: {self.settings.llm_provider}"
            )

        try:
            return await asyncio.wait_for(
                coro,
                timeout=max(self.settings.llm_timeout_seconds, 30.0),
            )
        except TimeoutError as exc:
            raise EmbeddingServiceError("Embedding request timed out") from exc
        except EmbeddingServiceError:
            raise
        except Exception as exc:
            raise EmbeddingServiceError(f"Embedding request failed: {exc}") from exc

    async def _embed_gemini(
        self,
        texts: list[str],
        task_type: str,
    ) -> list[list[float]]:
        client = self._gemini_client
        if client is None:
            if not self.settings.gemini_api_key:
                raise EmbeddingServiceError("GEMINI_API_KEY is not configured")
            client = genai.Client(api_key=self.settings.gemini_api_key)
            self._gemini_client = client

        config = types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=self.settings.embedding_dimensions,
        )
        response = await client.aio.models.embed_content(
            model=self.settings.embedding_model,
            contents=texts,
            config=config,
        )
        embeddings = getattr(response, "embeddings", None) or []
        if len(embeddings) != len(texts):
            raise EmbeddingServiceError(
                f"Expected {len(texts)} embeddings from Gemini, got {len(embeddings)}"
            )
        return [list(item.values) for item in embeddings]

    async def _embed_openai(self, texts: list[str]) -> list[list[float]]:
        if not self.settings.openai_api_key:
            raise EmbeddingServiceError("OPENAI_API_KEY is not configured")

        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise EmbeddingServiceError(
                "openai package is not installed. Install it to use OpenAI embeddings."
            ) from exc

        client = AsyncOpenAI(api_key=self.settings.openai_api_key)
        response = await client.embeddings.create(
            model=self.settings.embedding_model,
            input=texts,
        )
        return [list(item.embedding) for item in response.data]
