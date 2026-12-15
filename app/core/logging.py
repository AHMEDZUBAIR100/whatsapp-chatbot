import logging
import sys
from typing import Any

import structlog


def bind_correlation_context(
    wa_message_id: str | None = None,
    conversation_id: str | None = None,
    wa_id: str | None = None,
) -> None:
    """Bind WhatsApp correlation identifiers to structlog contextvars."""
    ctx: dict[str, Any] = {}
    if wa_message_id is not None:
        ctx["wa_message_id"] = wa_message_id
    if conversation_id is not None:
        ctx["conversation_id"] = conversation_id
    if wa_id is not None:
        ctx["wa_id"] = wa_id
    if ctx:
        structlog.contextvars.bind_contextvars(**ctx)


def clear_correlation_context() -> None:
    """Clear bound structlog contextvars at the end of a background task."""
    structlog.contextvars.clear_contextvars()


def configure_logging(log_level: str = "INFO", json_logs: bool = False) -> None:
    """Configure structlog and stdlib logging with JSON or console formatting."""
    level = getattr(logging, log_level.upper(), logging.INFO)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: Any = (
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=False)
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
