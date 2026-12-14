import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Document
from app.db.session import dispose_engine, get_session_factory
from app.rag.embeddings import EmbeddingService
from app.rag.ingestion import IngestionService
from app.rag.qdrant_client import QdrantKnowledgeStore
from app.rag.retriever import RAGService


async def _cmd_ingest(file_path: Path) -> int:
    settings = get_settings()
    store = QdrantKnowledgeStore(settings=settings)
    embeddings = EmbeddingService(settings=settings)
    service = IngestionService(
        embedding_service=embeddings,
        knowledge_store=store,
        settings=settings,
    )
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            doc = await service.ingest_file(file_path, session)
        print(
            f"Ingested doc_id={doc.id} filename={doc.filename} "
            f"status={doc.status} chunks={doc.chunk_count}"
        )
        return 0
    finally:
        await store.close()
        await dispose_engine()


async def _cmd_list() -> int:
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            stmt = select(Document).order_by(Document.uploaded_at.desc())
            docs = list((await session.execute(stmt)).scalars().all())
        if not docs:
            print("No ingested documents found.")
            return 0
        for doc in docs:
            print(
                f"{doc.id} | {doc.filename} | status={doc.status} | "
                f"chunks={doc.chunk_count} | uploaded_at={doc.uploaded_at.isoformat()}"
            )
        return 0
    finally:
        await dispose_engine()


async def _cmd_delete(doc_id: str) -> int:
    settings = get_settings()
    store = QdrantKnowledgeStore(settings=settings)
    embeddings = EmbeddingService(settings=settings)
    service = IngestionService(
        embedding_service=embeddings,
        knowledge_store=store,
        settings=settings,
    )
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            deleted = await service.delete_document(doc_id, session)
        if not deleted:
            print(f"Document not found: {doc_id}", file=sys.stderr)
            return 1
        print(f"Deleted doc_id={doc_id}")
        return 0
    finally:
        await store.close()
        await dispose_engine()


async def _cmd_query(text: str, top_k: int | None, threshold: float | None) -> int:
    settings = get_settings()
    store = QdrantKnowledgeStore(settings=settings)
    embeddings = EmbeddingService(settings=settings)
    rag = RAGService(
        settings=settings,
        embedding_service=embeddings,
        knowledge_store=store,
    )
    try:
        vector = await embeddings.embed_query(text)
        chunks = await store.search(
            query_vector=vector,
            top_k=top_k,
            score_threshold=threshold,
        )
        if not chunks:
            print("No chunks matched above score threshold.")
            return 0
        for idx, chunk in enumerate(chunks, start=1):
            preview = chunk.text.replace("\n", " ")
            if len(preview) > 180:
                preview = preview[:177] + "..."
            print(
                f"[{idx}] score={chunk.score:.4f} file={chunk.filename} "
                f"chunk={chunk.chunk_index} | {preview}"
            )
        return 0
    finally:
        await store.close()
        _ = rag


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.rag.cli",
        description="Manage RAG knowledge base documents in Qdrant and PostgreSQL.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ingest_p = sub.add_parser("ingest", help="Ingest a PDF, DOCX, TXT, or MD file")
    ingest_p.add_argument("file", type=Path, help="Path to the document file")

    sub.add_parser("list", help="List tracked knowledge base documents")

    delete_p = sub.add_parser("delete", help="Delete a document by UUID")
    delete_p.add_argument("doc_id", help="Document UUID")

    query_p = sub.add_parser("query", help="Search Qdrant chunks for a query")
    query_p.add_argument("text", help="Search query text")
    query_p.add_argument("--top-k", type=int, default=None, help="Override top_k")
    query_p.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="Override score_threshold",
    )

    args = parser.parse_args(argv)
    if args.command == "ingest":
        return asyncio.run(_cmd_ingest(args.file))
    if args.command == "list":
        return asyncio.run(_cmd_list())
    if args.command == "delete":
        return asyncio.run(_cmd_delete(args.doc_id))
    if args.command == "query":
        return asyncio.run(_cmd_query(args.text, args.top_k, args.threshold))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
