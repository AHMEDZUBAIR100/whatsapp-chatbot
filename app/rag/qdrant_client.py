import uuid
from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from app.core.config import Settings


@dataclass(slots=True)
class RetrievedChunk:
    """Single retrieved knowledge-base chunk returned by Qdrant."""

    doc_id: str
    filename: str
    chunk_index: int
    text: str
    score: float


class QdrantKnowledgeStore:
    """Async Qdrant wrapper for storing and querying business knowledge chunks."""

    def __init__(
        self,
        settings: Settings,
        client: AsyncQdrantClient | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = client is None
        self._client = client

    def _get_client(self) -> AsyncQdrantClient:
        if self._client is None:
            api_key = self.settings.qdrant_api_key.strip() or None
            self._client = AsyncQdrantClient(
                url=self.settings.qdrant_url,
                api_key=api_key,
                timeout=10.0,
            )
        return self._client

    async def ensure_collection(self) -> None:
        """Create the knowledge collection and doc_id payload index if missing."""
        client = self._get_client()
        collection = self.settings.qdrant_collection_name
        exists = await client.collection_exists(collection_name=collection)
        if not exists:
            await client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(
                    size=self.settings.embedding_dimensions,
                    distance=Distance.COSINE,
                ),
            )
        await client.create_payload_index(
            collection_name=collection,
            field_name="doc_id",
            field_schema=PayloadSchemaType.KEYWORD,
        )

    async def upsert_chunks(
        self,
        doc_id: str,
        filename: str,
        chunks: list[str],
        vectors: list[list[float]],
    ) -> int:
        """Upsert embedded document chunks into Qdrant."""
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors must have the same length")
        if not chunks:
            return 0

        await self.ensure_collection()
        client = self._get_client()
        points = [
            PointStruct(
                id=str(uuid.uuid4()),
                vector=vector,
                payload={
                    "doc_id": doc_id,
                    "filename": filename,
                    "chunk_index": index,
                    "text": text,
                },
            )
            for index, (text, vector) in enumerate(zip(chunks, vectors, strict=True))
        ]
        await client.upsert(
            collection_name=self.settings.qdrant_collection_name,
            points=points,
            wait=True,
        )
        return len(points)

    async def search(
        self,
        query_vector: list[float],
        top_k: int | None = None,
        score_threshold: float | None = None,
    ) -> list[RetrievedChunk]:
        """Query Qdrant for the most similar chunks above the score threshold."""
        client = self._get_client()
        limit = top_k if top_k is not None else self.settings.rag_top_k
        threshold = (
            score_threshold
            if score_threshold is not None
            else self.settings.rag_score_threshold
        )
        response = await client.query_points(
            collection_name=self.settings.qdrant_collection_name,
            query=query_vector,
            limit=limit,
            score_threshold=threshold,
            with_payload=True,
        )

        results: list[RetrievedChunk] = []
        for point in getattr(response, "points", []) or []:
            payload = point.payload or {}
            text = str(payload.get("text", "")).strip()
            if not text:
                continue
            results.append(
                RetrievedChunk(
                    doc_id=str(payload.get("doc_id", "")),
                    filename=str(payload.get("filename", "unknown")),
                    chunk_index=int(payload.get("chunk_index", 0)),
                    text=text,
                    score=float(point.score),
                )
            )
        return results

    async def delete_document(self, doc_id: str) -> None:
        """Delete all Qdrant points belonging to the given document ID."""
        client = self._get_client()
        collection = self.settings.qdrant_collection_name
        if not await client.collection_exists(collection_name=collection):
            return
        await client.delete(
            collection_name=collection,
            points_selector=FilterSelector(
                filter=Filter(
                    must=[
                        FieldCondition(
                            key="doc_id",
                            match=MatchValue(value=doc_id),
                        )
                    ]
                )
            ),
            wait=True,
        )

    async def close(self) -> None:
        """Close the owned Qdrant client if initialized."""
        if self._owns_client and self._client is not None:
            await self._client.close()
            self._client = None
