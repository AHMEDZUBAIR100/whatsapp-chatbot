from app.core.config import Settings
from app.rag.embeddings import EmbeddingService
from app.rag.ingestion import format_retrieved_context
from app.rag.qdrant_client import QdrantKnowledgeStore, RetrievedChunk


class RAGService:
    """High-level retrieval service connecting query embeddings and Qdrant search."""

    def __init__(
        self,
        settings: Settings,
        embedding_service: EmbeddingService | None = None,
        knowledge_store: QdrantKnowledgeStore | None = None,
    ) -> None:
        self.settings = settings
        self.embedding_service = embedding_service or EmbeddingService(settings=settings)
        self.knowledge_store = knowledge_store or QdrantKnowledgeStore(settings=settings)

    async def retrieve_chunks(self, query: str) -> list[RetrievedChunk]:
        """Embed the customer query and return matching chunks from Qdrant."""
        clean = query.strip()
        if not clean:
            return []
        query_vector = await self.embedding_service.embed_query(clean)
        return await self.knowledge_store.search(
            query_vector=query_vector,
            top_k=self.settings.rag_top_k,
            score_threshold=self.settings.rag_score_threshold,
        )

    async def retrieve_context(self, query: str) -> str:
        """Retrieve matching chunks and format them for system prompt injection."""
        chunks = await self.retrieve_chunks(query)
        return format_retrieved_context(chunks)
