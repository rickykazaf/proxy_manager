import secrets
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from server.app import db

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

    return {"node_id": node_id, "node_secret": node_secret}
