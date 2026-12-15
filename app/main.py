import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.dashboard import router as dashboard_router
from app.api.webhooks import router as webhooks_router
from app.core.config import get_settings
from app.db.session import dispose_engine
from app.rag.qdrant_client import QdrantKnowledgeStore

logger = logging.getLogger(__name__)

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage application startup, Qdrant initialization, and engine disposal."""
    store = QdrantKnowledgeStore(settings=get_settings())
    try:
        await store.ensure_collection()
    except Exception:
        logger.warning(
            "Could not initialize Qdrant collection on startup; continuing without RAG init",
            exc_info=True,
        )
    finally:
        await store.close()

    yield
    await dispose_engine()


app = FastAPI(title="WhatsApp AI Chatbot", version="0.6.0", lifespan=lifespan)

cors_origins = [
    origin.strip()
    for origin in settings.dashboard_cors_origins.split(",")
    if origin.strip()
]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(webhooks_router)
app.include_router(dashboard_router)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str | int]:
    """Basic liveness endpoint."""
    return {"status": "ok", "phase": 6}
