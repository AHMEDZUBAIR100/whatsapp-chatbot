from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def create_session_factory(
    database_url: str,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Create a fresh async engine and sessionmaker for the given database URL."""
    engine = create_async_engine(database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, session_factory


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the lazily initialized application async sessionmaker."""
    global _engine, _session_factory
    if _session_factory is None:
        settings = get_settings()
        _engine, _session_factory = create_session_factory(settings.database_url)
    return _session_factory


async def dispose_engine() -> None:
    """Dispose the active async engine and reset cached database handles."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
