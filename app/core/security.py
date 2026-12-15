import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt


def verify_webhook_token(mode: str | None, token: str | None, expected_token: str) -> bool:
    """Verify Meta's GET webhook verification challenge parameters."""
    if mode != "subscribe" or not expected_token or token is None:
        return False
    return hmac.compare_digest(token, expected_token)


def verify_meta_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Verify the X-Hub-Signature-256 HMAC-SHA256 header against the raw request body."""
    if not app_secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    digest = hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    expected_signature = f"sha256={digest}"
    return hmac.compare_digest(signature_header, expected_signature)


def verify_dashboard_credentials(
    email: str,
    password: str,
    expected_email: str,
    expected_password: str,
) -> bool:
    """Constant-time check of dashboard admin email and password."""
    clean_email = email.strip().lower()
    clean_expected = expected_email.strip().lower()
    if not clean_email or not clean_expected or not password or not expected_password:
        return False
    email_ok = hmac.compare_digest(clean_email, clean_expected)
    pass_ok = hmac.compare_digest(password, expected_password)
    return email_ok and pass_ok


def create_access_token(
    subject: str,
    secret: str,
    expire_minutes: int = 720,
) -> str:
    """Create a signed HS256 JWT for dashboard authentication."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_access_token(token: str, secret: str) -> dict[str, Any] | None:
    """Decode and validate an HS256 dashboard JWT, returning None if invalid or expired."""
    if not token or not secret:
        return None
    try:
        return jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
