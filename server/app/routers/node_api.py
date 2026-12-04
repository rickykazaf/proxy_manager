import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from server.app import auth, db

router = APIRouter(prefix="/api")


class RegisterRequest(BaseModel):
    token: str
    name: str


@router.post("/register")
def register_node(body: RegisterRequest, request: Request) -> dict:
    conn = request.app.state.db_conn
    now = datetime.utcnow().isoformat()

    if not db.consume_register_token(conn, body.token, now):
        raise HTTPException(status_code=400, detail="invalid, used, or expired token")

    ip_address = request.client.host if request.client else None
    node_secret = secrets.token_urlsafe(32)
    node_id = db.create_node(conn, body.name, ip_address, node_secret)

    # A node that just successfully registered has, by definition, just been
    # seen: stamp it online immediately so it's visible to get_proxies right
    # away, rather than leaving it invisible until its first /desired-state
    # poll (up to one polling interval later).
    db.touch_node_last_seen(conn, node_id, now)

    return {"node_id": node_id, "node_secret": node_secret}


def require_node_secret(node_id: int, request: Request) -> None:
    """FastAPI dependency: require a valid `Authorization: Bearer <node_secret>` header.

    `node_id` is taken from the path (FastAPI resolves it the same way it
    would for the route function itself). Raises 401 if the header is
    missing/malformed or the secret doesn't match the node's stored secret.
    """
    authz = request.headers.get("Authorization", "")
    if not authz.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing or malformed Authorization header")
    node_secret = authz[len("Bearer "):]

    conn = request.app.state.db_conn
    if not auth.verify_node_secret(conn, node_id, node_secret):
        raise HTTPException(status_code=401, detail="invalid node secret")


class RuleStatEntry(BaseModel):
    rule_id: int
    bytes_in: int
    bytes_out: int
    conn_count: int
    rate_bps: float


class ReportRequest(BaseModel):
    rule_stats: list[RuleStatEntry]


@router.get("/nodes/{node_id}/desired-state")
def get_desired_state(
    node_id: int, request: Request, _auth: None = Depends(require_node_secret)
) -> dict:
    conn = request.app.state.db_conn
    now = datetime.utcnow().isoformat()

    # Heartbeat: the node polling for its desired state counts as "seen".
    db.touch_node_last_seen(conn, node_id, now)

    rules = db.list_rules(conn, node_id=node_id)
    enabled_rules = [r for r in rules if r["enabled"] == 1]

    return {
        "rules": [
            {
                "rule_id": r["id"],
                "listen_port": r["listen_port"],
                "target_host": r["target_host"],
                "target_port": r["target_port"],
            }
            for r in enabled_rules
        ]
    }


@router.post("/nodes/{node_id}/report", status_code=204)
def report_node_stats(
    node_id: int,
    body: ReportRequest,
    request: Request,
    _auth: None = Depends(require_node_secret),
) -> None:
    conn = request.app.state.db_conn
    now = datetime.utcnow().isoformat()

    for entry in body.rule_stats:
        db.update_rule_stats(
            conn, entry.rule_id, entry.bytes_in, entry.bytes_out, entry.conn_count, entry.rate_bps, now
        )

    # Heartbeat: reporting stats counts as "seen", too.
    db.touch_node_last_seen(conn, node_id, now)
