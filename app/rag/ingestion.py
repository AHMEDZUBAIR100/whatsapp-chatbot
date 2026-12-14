import io
import re
import uuid
from pathlib import Path

import docx
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import Document
from app.rag.embeddings import EmbeddingService
from app.rag.qdrant_client import QdrantKnowledgeStore, RetrievedChunk

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}


def extract_text_from_bytes(filename: str, data: bytes) -> str:
    """Extract UTF-8 text from supported document formats (.pdf, .docx, .txt, .md)."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext}'. Supported types: {sorted(SUPPORTED_EXTENSIONS)}"
        )

    if ext in {".txt", ".md"}:
        text = data.decode("utf-8")
    elif ext == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(page for page in pages if page)
    else:
        document = docx.Document(io.BytesIO(data))
        parts: list[str] = []
        for para in document.paragraphs:
            cleaned = para.text.strip()
            if cleaned:
                parts.append(cleaned)
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        text = "\n\n".join(parts)

    normalized = _normalize_whitespace(text)
    if not normalized:
        raise ValueError(f"No extractable text found in '{filename}'.")
    return normalized


def extract_text_from_file(file_path: Path | str) -> str:
    """Read a document from disk and extract normalized text."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Knowledge document not found: {path}")
    return extract_text_from_bytes(path.name, path.read_bytes())


def _normalize_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_long_block(block: str, chunk_size: int) -> list[str]:
    """Split an oversized block on line, sentence, or word boundaries."""
    if len(block) <= chunk_size:
        return [block]

    units: list[str] = []
    for line in block.split("\n"):
        line = line.strip()
        if not line:
            continue
        if len(line) <= chunk_size:
            units.append(line)
            continue
        sentences = re.split(r"(?<=[.!?])\s+", line)
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= chunk_size:
                units.append(sentence)
            else:
                words = sentence.split()
                buf = ""
                for word in words:
                    candidate = f"{buf} {word}".strip() if buf else word
                    if len(candidate) <= chunk_size:
                        buf = candidate
                    else:
                        if buf:
                            units.append(buf)
                        buf = word[:chunk_size]
                if buf:
                    units.append(buf)

    pieces: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}\n{unit}" if current else unit
        if len(candidate) <= chunk_size:
            current = candidate
        else:
            if current:
                pieces.append(current)
            current = unit
    if current:
        pieces.append(current)
    return pieces


def chunk_text(
    text: str,
    chunk_size: int = 700,
    chunk_overlap: int = 120,
) -> list[str]:
    """Split text into overlapping chunks respecting paragraph and sentence boundaries."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and < chunk_size")

    normalized = _normalize_whitespace(text)
    if not normalized:
        return []

    paragraphs = [p.strip() for p in normalized.split("\n\n") if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        units.extend(_split_long_block(para, chunk_size))

    chunks: list[str] = []
    current_units: list[str] = []
    current_len = 0

    for unit in units:
        sep_len = 2 if current_units else 0
        if current_len + sep_len + len(unit) <= chunk_size:
            current_units.append(unit)
            current_len += sep_len + len(unit)
            continue

        if current_units:
            chunks.append("\n\n".join(current_units))

        if chunk_overlap > 0 and current_units:
            overlap_units: list[str] = []
            overlap_len = 0
            for prev in reversed(current_units):
                added = len(prev) + (2 if overlap_units else 0)
                if overlap_len + added > chunk_overlap and overlap_units:
                    break
                if overlap_len + added + 2 + len(unit) > chunk_size:
                    break
                overlap_units.insert(0, prev)
                overlap_len += added
            current_units = [*overlap_units, unit]
            current_len = sum(len(u) for u in current_units) + 2 * (len(current_units) - 1)
        else:
            current_units = [unit]
            current_len = len(unit)

    if current_units:
        chunks.append("\n\n".join(current_units))

    return chunks


def format_retrieved_context(chunks: list[RetrievedChunk]) -> str:
    """Format retrieved Qdrant chunks into a prompt-ready reference block."""
    if not chunks:
        return ""

    blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        blocks.append(
            f"[Source {idx}: {chunk.filename} (chunk {chunk.chunk_index}, score {chunk.score:.2f})]\n"
            f"{chunk.text}"
        )
    return "\n\n".join(blocks)


class IngestionService:
    """Coordinates document extraction, chunking, embedding, Qdrant upsert, and Postgres tracking."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        knowledge_store: QdrantKnowledgeStore,
        settings: Settings,
    ) -> None:
        self.embedding_service = embedding_service
        self.knowledge_store = knowledge_store
        self.settings = settings

    async def ingest_file(
        self,
        file_path: Path | str,
        session: AsyncSession,
    ) -> Document:
        """Read a file from disk and ingest it into Postgres and Qdrant."""
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Knowledge document not found: {path}")
        return await self.ingest_bytes(path.name, path.read_bytes(), session)

    async def ingest_bytes(
        self,
        filename: str,
        data: bytes,
        session: AsyncSession,
    ) -> Document:
        """Extract, chunk, embed, store in Qdrant, and record a Document row."""
        text = extract_text_from_bytes(filename, data)
        chunks = chunk_text(
            text,
            chunk_size=self.settings.rag_chunk_size,
            chunk_overlap=self.settings.rag_chunk_overlap,
        )
        if not chunks:
            raise ValueError(f"Document '{filename}' produced zero text chunks.")

        doc = Document(
            filename=filename,
            status="processing",
            chunk_count=0,
        )
        session.add(doc)
        await session.flush()

        try:
            vectors = await self.embedding_service.embed_documents(chunks)
            stored_count = await self.knowledge_store.upsert_chunks(
                doc_id=str(doc.id),
                filename=filename,
                chunks=chunks,
                vectors=vectors,
            )
            doc.status = "indexed"
            doc.chunk_count = stored_count
            await session.commit()
            await session.refresh(doc)
            return doc
        except Exception:
            doc.status = "failed"
            await session.commit()
            raise

    async def delete_document(
        self,
        doc_id: uuid.UUID | str,
        session: AsyncSession,
    ) -> bool:
        """Delete a document's vectors from Qdrant and its record from PostgreSQL."""
        parsed_id = uuid.UUID(str(doc_id))
        stmt = select(Document).where(Document.id == parsed_id)
        doc = (await session.execute(stmt)).scalar_one_or_none()
        if doc is None:
            return False

        await self.knowledge_store.delete_document(str(parsed_id))
        await session.delete(doc)
        await session.commit()
        return True
