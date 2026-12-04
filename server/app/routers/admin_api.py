import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request

from server.app import auth, config, db

router = APIRouter(prefix="/admin")

# Name of the cookie that carries the admin session token. `helpers.py`'s
# `admin_cookie()` test helper builds a cookie dict under this exact key
# (whether or not Task 9's `/admin/login` route exists yet), so this name
# must stay in sync with that helper.
SESSION_COOKIE_NAME = "session"


def require_admin_session(request: Request) -> str:
    """FastAPI dependency: require a valid admin session cookie.

    Returns the username encoded in the session token. Raises 401 if the
    cookie is missing or the token is invalid/expired.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    username = auth.verify_session_token(token) if token else None
    if username is None:
        raise HTTPException(status_code=401, detail="admin session required")
    return username


@router.post("/api/register-tokens")
def create_register_token(request: Request, _admin: str = Depends(require_admin_session)) -> dict:
    conn = request.app.state.db_conn
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.utcnow() + timedelta(seconds=config.TOKEN_TTL_SECONDS)).isoformat()
    db.create_register_token(conn, token, expires_at)
    return {"token": token, "expires_at": expires_at}
