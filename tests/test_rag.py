import asyncio
import io
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import docx
import pytest
from pypdf import PdfWriter
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Base, Document
from app.db.session import create_session_factory
from app.rag.embeddings import EmbeddingService, EmbeddingServiceError
from app.rag.ingestion import (
    IngestionService,
    chunk_text,
    extract_text_from_bytes,
    format_retrieved_context,
)
from app.rag.qdrant_client import QdrantKnowledgeStore, RetrievedChunk
from app.services.prompts import build_system_prompt


def make_rag_settings(**overrides) -> Settings:
    defaults = {
        "app_env": "test",
        "llm_provider": "gemini",
        "gemini_api_key": "test_gemini_key",
        "embedding_model": "gemini-embedding-001",
        "embedding_dimensions": 4,
        "qdrant_url": "http://localhost:6333",
        "qdrant_collection_name": "test_knowledge",
        "rag_top_k": 3,
        "rag_score_threshold": 0.45,
        "rag_chunk_size": 120,
        "rag_chunk_overlap": 20,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_extract_text_from_txt_and_md() -> None:
    md = b"# The Eyes Clinic\r\n\r\nConsult fee: PKR 3,000.\r\n"
    extracted = extract_text_from_bytes("clinic.md", md)
    assert "# The Eyes Clinic" in extracted
    assert "Consult fee: PKR 3,000." in extracted

    txt = b"Hours: 9 AM - 8 PM"
    assert extract_text_from_bytes("hours.txt", txt) == "Hours: 9 AM - 8 PM"


def test_extract_text_from_docx_includes_paragraphs_and_tables() -> None:
    document = docx.Document()
    document.add_paragraph("The Eyes Clinic Pricing")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Femto-LASIK"
    table.rows[0].cells[1].text = "PKR 185,000"

    buf = io.BytesIO()
    document.save(buf)
    extracted = extract_text_from_bytes("pricing.docx", buf.getvalue())
    assert "The Eyes Clinic Pricing" in extracted
    assert "Femto-LASIK | PKR 185,000" in extracted


def test_extract_text_from_pdf_handles_empty_or_invalid() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)

    with pytest.raises(ValueError, match="No extractable text"):
        extract_text_from_bytes("blank.pdf", buf.getvalue())


def test_extract_text_rejects_unsupported_extension() -> None:
    with pytest.raises(ValueError, match="Unsupported file type"):
        extract_text_from_bytes("sheet.xlsx", b"abc")


def test_chunk_text_respects_size_and_overlap() -> None:
    text = "\n\n".join(
        [
            "Paragraph one describes general eye checkups and optometry.",
            "Paragraph two explains Femto-LASIK laser vision correction pricing.",
            "Paragraph three covers cataract phaco surgery and lens options.",
            "Paragraph four details glaucoma screening and OCT nerve scans.",
        ]
    )
    chunks = chunk_text(text, chunk_size=130, chunk_overlap=40)
    assert len(chunks) >= 2
    assert all(len(c) <= 130 for c in chunks)
    joined = " ".join(chunks)
    assert "cataract" in joined
    assert "glaucoma" in joined


async def test_embedding_service_batches_documents_and_embeds_query() -> None:
    async def fake_embed_content(**kwargs):
        contents = kwargs["contents"]
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.1, 0.2, 0.3, 0.4]) for _ in contents]
        )

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(embed_content=AsyncMock(side_effect=fake_embed_content)))
    )
    service = EmbeddingService(settings=make_rag_settings(), gemini_client=fake_client)

    doc_vecs = await service.embed_documents(["chunk1", "chunk2", "chunk3"], batch_size=2)
    assert len(doc_vecs) == 3
    assert doc_vecs[0] == [0.1, 0.2, 0.3, 0.4]
    assert fake_client.aio.models.embed_content.await_count == 2

    q_vec = await service.embed_query("LASIK price")
    assert q_vec == [0.1, 0.2, 0.3, 0.4]


async def test_embedding_service_rejects_empty_query() -> None:
    service = EmbeddingService(settings=make_rag_settings())
    with pytest.raises(EmbeddingServiceError, match="empty query"):
        await service.embed_query("   ")


async def test_qdrant_knowledge_store_upsert_query_points_and_delete() -> None:
    mock_client = AsyncMock()
    mock_client.collection_exists = AsyncMock(return_value=False)
    mock_client.create_collection = AsyncMock()
    mock_client.create_payload_index = AsyncMock()
    mock_client.upsert = AsyncMock()
    mock_client.delete = AsyncMock()
    mock_client.query_points = AsyncMock(
        return_value=SimpleNamespace(
            points=[
                SimpleNamespace(
                    score=0.88,
                    payload={
                        "doc_id": "doc-1",
                        "filename": "guide.md",
                        "chunk_index": 2,
                        "text": "Femto-LASIK costs PKR 185,000.",
                    },
                )
            ]
        )
    )

    store = QdrantKnowledgeStore(settings=make_rag_settings(), client=mock_client)
    count = await store.upsert_chunks(
        doc_id="doc-1",
        filename="guide.md",
        chunks=["Femto-LASIK costs PKR 185,000."],
        vectors=[[0.1, 0.2, 0.3, 0.4]],
    )
    assert count == 1
    mock_client.create_collection.assert_awaited_once()
    mock_client.create_payload_index.assert_awaited_once()
    mock_client.upsert.assert_awaited_once()

    hits = await store.search([0.1, 0.2, 0.3, 0.4])
    assert len(hits) == 1
    assert hits[0].filename == "guide.md"
    assert hits[0].score == 0.88
    assert "PKR 185,000" in hits[0].text
    mock_client.query_points.assert_awaited_once()

    mock_client.collection_exists = AsyncMock(return_value=True)
    await store.delete_document("doc-1")
    mock_client.delete.assert_awaited_once()


async def test_ingestion_service_tracks_document_in_db_and_deletes() -> None:
    engine, session_factory = create_session_factory("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    settings = make_rag_settings(rag_chunk_size=80, rag_chunk_overlap=10)
    mock_embeddings = AsyncMock(spec=EmbeddingService)
    mock_embeddings.embed_documents = AsyncMock(
        side_effect=lambda chunks: [[0.5, 0.5, 0.5, 0.5] for _ in chunks]
    )
    mock_store = AsyncMock(spec=QdrantKnowledgeStore)
    mock_store.upsert_chunks = AsyncMock(side_effect=lambda doc_id, filename, chunks, vectors: len(chunks))
    mock_store.delete_document = AsyncMock()

    ingestion = IngestionService(
        embedding_service=mock_embeddings,
        knowledge_store=mock_store,
        settings=settings,
    )

    try:
        async with session_factory() as session:
            doc = await ingestion.ingest_bytes(
                "clinic_faq.md",
                b"Clinic hours are 9 AM to 8 PM Monday to Saturday.",
                session,
            )
            assert doc.filename == "clinic_faq.md"
            assert doc.status == "indexed"
            assert doc.chunk_count >= 1
            doc_id = doc.id

            deleted = await ingestion.delete_document(doc_id, session)
            assert deleted is True
            remaining = (
                await session.execute(select(Document).where(Document.id == uuid.UUID(str(doc_id))))
            ).scalar_one_or_none()
            assert remaining is None
            mock_store.delete_document.assert_awaited_once_with(str(doc_id))
    finally:
        await engine.dispose()


def test_format_context_and_grounded_prompt() -> None:
    chunks = [
        RetrievedChunk(
            doc_id="1",
            filename="the_eyes_clinic_guide.md",
            chunk_index=0,
            text="Regular Clinic Hours: 9:00 AM - 8:00 PM.",
            score=0.81,
        )
    ]
    ctx = format_retrieved_context(chunks)
    assert "the_eyes_clinic_guide.md" in ctx
    assert "9:00 AM - 8:00 PM" in ctx

    prompt = build_system_prompt("The Eyes Clinic", retrieved_context=ctx)
    assert "[BUSINESS KNOWLEDGE]" in prompt
    assert "[/BUSINESS KNOWLEDGE]" in prompt
    assert "9:00 AM - 8:00 PM" in prompt
    assert "ONLY the [BUSINESS KNOWLEDGE]" in prompt
