import base64
import binascii
import hashlib
import hmac
import sqlite3
import time

from . import config

# Default lifetime for an admin dashboard session token.
SESSION_TOKEN_TTL_SECONDS = 24 * 60 * 60


def _sign(payload_b64: str, secret_key: str) -> str:
    """Compute the HMAC-SHA256 signature for a base64-encoded payload."""
    sig = hmac.new(secret_key.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode("ascii")


def create_session_token(username: str, ttl_seconds: int = SESSION_TOKEN_TTL_SECONDS) -> str:
    """Create a signed, expiring session token for the given username.

    The token is `base64(username:expires_at).base64(hmac_signature)`,
    signed with `config.SECRET_KEY`.
    """
    expires_at = int(time.time()) + ttl_seconds
    payload = f"{username}:{expires_at}"
    payload_b64 = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    sig_b64 = _sign(payload_b64, config.SECRET_KEY)
    return f"{payload_b64}.{sig_b64}"


def verify_session_token(token: str) -> str | None:
    """Verify a session token's signature and expiry.

    Returns the username if the token is well-formed, the HMAC signature
    is valid, and the token has not expired. Otherwise returns None.
    """
    try:
        payload_b64, sig_b64 = token.split(".", 1)
    except ValueError:
        return None

    expected_sig_b64 = _sign(payload_b64, config.SECRET_KEY)
    if not hmac.compare_digest(sig_b64, expected_sig_b64):
        return None

    try:
        payload = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        username, expires_at_str = payload.rsplit(":", 1)
        expires_at = int(expires_at_str)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None

    if time.time() >= expires_at:
        return None

    return username


def verify_admin_credentials(username: str, password: str) -> bool:
    """Check username/password against the configured admin credentials."""
    username_ok = hmac.compare_digest(username, config.ADMIN_USERNAME)
    password_ok = hmac.compare_digest(password, config.ADMIN_PASSWORD)
    return username_ok and password_ok


def verify_node_secret(conn: sqlite3.Connection, node_id: int, node_secret: str) -> bool:
    """Check that `node_secret` matches the stored secret for `node_id`."""
    cursor = conn.cursor()
    cursor.execute("SELECT node_secret FROM nodes WHERE id = ?", (node_id,))
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return False
    return hmac.compare_digest(row[0], node_secret)
