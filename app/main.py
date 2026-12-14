import logging
from contextlib import asynccontextmanager

import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.api.dashboard import router as dashboard_router
from app.api.health import router as health_router
from app.api.webhooks import router as webhooks_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.rate_limit import limiter
from app.db.session import dispose_engine
from app.rag.qdrant_client import QdrantKnowledgeStore

settings = get_settings()
configure_logging(log_level=settings.log_level, json_logs=settings.log_json)
logger = logging.getLogger(__name__)

if settings.sentry_dsn.strip():
    sentry_sdk.init(
        dsn=settings.sentry_dsn.strip(),
        traces_sample_rate=settings.sentry_traces_sample_rate,
        environment=settings.app_env,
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


app = FastAPI(title="WhatsApp AI Chatbot", version="1.0.0", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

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

app.include_router(health_router)
app.include_router(webhooks_router)
app.include_router(dashboard_router)
