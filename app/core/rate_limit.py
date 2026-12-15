from slowapi import Limiter
from slowapi.util import get_remote_address

from app.core.config import get_settings

limiter = Limiter(key_func=get_remote_address)


def login_rate_limit() -> str:
    """Return configured rate limit for dashboard login requests."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return "10000/second"
    return settings.rate_limit_login


def webhook_rate_limit() -> str:
    """Return configured rate limit for incoming WhatsApp webhook POSTs."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return "10000/second"
    return settings.rate_limit_webhook
