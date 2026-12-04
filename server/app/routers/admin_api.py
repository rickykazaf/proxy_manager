import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from server.app import auth, config, db
from server.app.credentials import validate_template

router = APIRouter(prefix="/admin")


def require_admin_session(request: Request) -> str:
    """FastAPI dependency: require a valid admin session cookie.

    Returns the username encoded in the session token. Raises 401 if the
    cookie is missing or the token is invalid/expired.
    """
    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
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
    install_command = (
        f"curl -fsSL {config.CENTRAL_URL}/install/install.sh | sudo bash -s -- "
        f"--central-url {config.CENTRAL_URL} --token {token}"
    )
    return {"token": token, "expires_at": expires_at, "install_command": install_command}


class CreateRuleRequest(BaseModel):
    listen_port: int = Field(ge=1, le=65535)
    target_host: str = Field(min_length=1)
    target_port: int = Field(ge=1, le=65535)
    username_template: str
    password_template: str

    @field_validator("username_template", "password_template")
    @classmethod
    def _check_template(cls, value: str) -> str:
        # ValueError -> FastAPI 422 with this message.
        validate_template(value)
        return value


class UpdateRuleRequest(BaseModel):
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    target_host: str | None = Field(default=None, min_length=1)
    target_port: int | None = Field(default=None, ge=1, le=65535)
    username_template: str | None = None
    password_template: str | None = None
    enabled: bool | None = None

    @field_validator("username_template", "password_template")
    @classmethod
    def _check_template(cls, value: str | None) -> str | None:
        if value is not None:
            validate_template(value)
        return value


@router.post("/api/nodes/{node_id}/rules", status_code=201)
def create_rule(
    node_id: int,
    body: CreateRuleRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    rule_id = db.create_rule(
        conn,
        node_id,
        body.listen_port,
        body.target_host,
        body.target_port,
        body.username_template,
        body.password_template,
    )
    request.app.state.cache.refresh()
    return db.get_rule(conn, rule_id)


@router.get("/api/nodes/{node_id}/rules")
def list_rules(
    node_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> list[dict]:
    conn = request.app.state.db_conn
    return db.list_rules(conn, node_id=node_id)


@router.patch("/api/rules/{rule_id}")
def update_rule(
    rule_id: int,
    body: UpdateRuleRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if db.get_rule(conn, rule_id) is None:
        raise HTTPException(status_code=404, detail="rule not found")

    fields = body.model_dump(exclude_unset=True)
    if "enabled" in fields:
        fields["enabled"] = int(fields["enabled"])
    if fields:
        db.update_rule(conn, rule_id, **fields)
    request.app.state.cache.refresh()
    return db.get_rule(conn, rule_id)


@router.delete("/api/rules/{rule_id}", status_code=204)
def delete_rule(
    rule_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    conn = request.app.state.db_conn
    db.delete_rule(conn, rule_id)
    request.app.state.cache.refresh()


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1)


@router.post("/api/apikeys", status_code=201)
def create_apikey(
    body: CreateApiKeyRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    key = secrets.token_urlsafe(24)
    db.create_apikey(conn, key, body.name)
    request.app.state.cache.refresh()
    return {"key": key, "name": body.name}


@router.get("/api/apikeys")
def list_apikeys(
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> list[dict]:
    conn = request.app.state.db_conn
    return db.list_apikeys(conn)


@router.delete("/api/apikeys/{key}", status_code=204)
def revoke_apikey(
    key: str,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    conn = request.app.state.db_conn
    db.revoke_apikey(conn, key)
    request.app.state.cache.refresh()
