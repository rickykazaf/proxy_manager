import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from server.app import auth, config, db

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
    # seen: stamp it online immediately so the dashboard shows it as online
    # right away. (This alone never makes any of its rules servable --
    # `get_proxies` additionally requires a per-rule `confirmed_at` that only
    # the agent's `/report` can set; see `ProxyCache.refresh`.)
    db.touch_node_last_seen(conn, node_id, now)

    # Auto-apply the default rule template (if one is set) so new nodes
    # come online with a ready-made set of forwarding rules instead of
    # requiring the admin to manually apply a template after every install.
    default_tpl = db.get_default_template(conn)
    if default_tpl is not None:
        for item in default_tpl["items"]:
            if db.enabled_rule_with_port(conn, node_id, item["listen_port"]) is None:
                db.create_rule(
                    conn, node_id, item["listen_port"], item["target_host"],
                    item["target_port"], item["username_template"], item["password_template"],
                    source_template_id=default_tpl["id"],
                )
        request.app.state.cache.refresh()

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
    """One rule's status as observed by the node agent in one cycle.

    `applied` is the agent's claim that this rule's gost service is
    running *right now* with exactly `listen_port`/`target_host`/
    `target_port` (it was already present and matched, or the agent's
    `add_service` call for it just succeeded). Only an `applied=True`
    entry whose config matches the rule's current DB row refreshes the
    rule's `confirmed_at` -- which is what makes it servable via
    `get_proxies` (see `ProxyCache.refresh`). Defaults to False so a
    report that doesn't say anything about it never makes a rule live.

    The traffic counters are optional: `None` means "no fresh metrics this
    cycle" (e.g. gost's metrics endpoint failed) and leaves the stored
    stats untouched rather than overwriting them with zeros.
    """

    rule_id: int
    bytes_in: int | None = None
    bytes_out: int | None = None
    conn_count: int | None = None
    rate_bps: float | None = None
    applied: bool = False
    listen_port: int | None = None
    target_host: str | None = None
    target_port: int | None = None


class ReportRequest(BaseModel):
    rule_stats: list[RuleStatEntry]


@router.get("/nodes/{node_id}/desired-state")
def get_desired_state(
    node_id: int, request: Request, _auth: None = Depends(require_node_secret)
) -> dict:
    conn = request.app.state.db_conn

    # Deliberately NOT a heartbeat: the agent polls this *before* it has
    # talked to gost in a cycle, so "polled recently" says nothing about
    # whether any forwarding actually works. `last_seen_at` is only
    # touched from `/report`, which the agent sends after it has applied
    # (or failed to apply) changes and scraped gost.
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

    own_rule_ids = {r["id"] for r in db.list_rules(conn, node_id=node_id)}

    for entry in body.rule_stats:
        # A node may only report on (and confirm) its own rules.
        if entry.rule_id not in own_rule_ids:
            continue

        if None not in (entry.bytes_in, entry.bytes_out, entry.conn_count, entry.rate_bps):
            # Accumulate this hour's delta BEFORE overwriting the lifetime
            # cumulative counters below, using the previous report's
            # totals as the baseline. A lower-than-previous reading means
            # gost's own counter reset (e.g. the service was removed and
            # re-added for a rule edit/toggle, or the node restarted) --
            # traffic didn't go backwards, the counter just started over
            # from 0, so the current reading itself (not a negative diff)
            # is this interval's delta. Bucketed in display-local time
            # (config.DISPLAY_TZ_OFFSET) so a calendar day picked in the
            # dashboard lines up with these buckets without a read-time
            # shift.
            previous = db.get_rule_stats(conn, entry.rule_id)
            if previous is not None:
                delta_in = (entry.bytes_in - previous["bytes_in"]
                           if entry.bytes_in >= previous["bytes_in"] else entry.bytes_in)
                delta_out = (entry.bytes_out - previous["bytes_out"]
                            if entry.bytes_out >= previous["bytes_out"] else entry.bytes_out)
                if delta_in or delta_out:
                    local_hour = (datetime.utcnow() + config.DISPLAY_TZ_OFFSET).strftime("%Y-%m-%dT%H")
                    db.accumulate_hourly_traffic(
                        conn, entry.rule_id, local_hour, delta_in, delta_out
                    )

            db.update_rule_stats(
                conn,
                entry.rule_id,
                entry.bytes_in,
                entry.bytes_out,
                entry.conn_count,
                entry.rate_bps,
                now,
            )

        if entry.applied and None not in (
            entry.listen_port, entry.target_host, entry.target_port
        ):
            db.confirm_rule_applied(
                conn,
                node_id,
                entry.rule_id,
                entry.listen_port,
                entry.target_host,
                entry.target_port,
                now,
            )

    # Heartbeat: the agent only reports after a cycle in which it reached
    # gost (listing services is a prerequisite for building the report),
    # so this is evidence the agent *and* gost are alive -- unlike the
    # /desired-state poll, which happens before gost is contacted.
    db.touch_node_last_seen(conn, node_id, now)
