import logging

from fastapi import FastAPI

from app.api.webhooks import router as webhooks_router
from app.core.config import get_settings

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

app = FastAPI(title="WhatsApp AI Chatbot", version="0.2.0")
app.include_router(webhooks_router)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str | int]:
    """Basic liveness endpoint."""
    return {"status": "ok", "phase": 2}
