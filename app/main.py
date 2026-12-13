import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.webhooks import router as webhooks_router
from app.core.config import get_settings
from app.db.session import dispose_engine

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage application startup and clean database engine disposal."""
    yield
    await dispose_engine()


app = FastAPI(title="WhatsApp AI Chatbot", version="0.3.0", lifespan=lifespan)
app.include_router(webhooks_router)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str | int]:
    """Basic liveness endpoint."""
    return {"status": "ok", "phase": 3}
