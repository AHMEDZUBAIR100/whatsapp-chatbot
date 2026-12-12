import hashlib
import hmac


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
