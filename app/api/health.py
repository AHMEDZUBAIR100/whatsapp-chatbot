import logging
from typing import Any

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


def get_health_session_factory() -> async_sessionmaker[AsyncSession]:
    """Dependency returning the async SQLAlchemy session factory for readiness probes."""
    return get_session_factory()


async def check_qdrant_ready(settings: Settings) -> bool:
    """Return True if the configured Qdrant instance responds healthy on /readyz."""
    url = f"{settings.qdrant_url.rstrip('/')}/readyz"
    headers = (
        {"api-key": settings.qdrant_api_key.strip()}
        if settings.qdrant_api_key.strip()
        else None
    )
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(url, headers=headers)
            return response.status_code == 200
    except Exception:
        logger.warning("Qdrant readiness check failed", exc_info=True)
        return False


@router.get("/health")
async def health_check() -> dict[str, str | int]:
    """Basic liveness endpoint."""
    return {"status": "ok", "phase": 7, "version": "1.0.0"}


@router.get("/ready")
async def readiness_check(
    settings: Settings = Depends(get_settings),
    session_factory: async_sessionmaker[AsyncSession] = Depends(
        get_health_session_factory
    ),
) -> JSONResponse:
    """Verify PostgreSQL and Qdrant connectivity before serving production traffic."""
    checks: dict[str, str] = {"postgres": "error", "qdrant": "error"}

    try:
        async with session_factory() as session:
            await session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception:
        logger.warning("PostgreSQL readiness check failed", exc_info=True)

    if await check_qdrant_ready(settings):
        checks["qdrant"] = "ok"

    all_ok = all(status == "ok" for status in checks.values())
    payload: dict[str, Any] = {
        "status": "ready" if all_ok else "not_ready",
        "checks": checks,
    }
    return JSONResponse(status_code=200 if all_ok else 503, content=payload)
