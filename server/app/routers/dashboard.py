from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from server.app import auth, config, db
from server.app.cache import is_recent
from server.app.routers import admin_api

router = APIRouter(prefix="/admin")

# Rendered by Jinja2Templates below; lives alongside this `routers/`
# package under `server/app/templates/`.
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _human_bytes(n: int | float | None) -> str:
    """Render a byte count as B/KB/MB/GB/TB, picking the first unit under 1024."""
    if n is None:
        return "-"
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # unreachable, satisfies type checkers


def _human_rate(bits_per_second: float | None) -> str:
    """Render a bits/s rate as bit/s, kbit/s, Mbit/s or Gbit/s."""
    if bits_per_second is None:
        return "-"
    value = float(bits_per_second)
    for unit in ("bit/s", "kbit/s", "Mbit/s", "Gbit/s"):
        if value < 1000 or unit == "Gbit/s":
            return f"{value:.0f} {unit}" if unit == "bit/s" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} Gbit/s"  # unreachable, satisfies type checkers


def _human_datetime(ts: str | None) -> str:
    """Render a stored UTC ISO timestamp, shifted to display local time, as "YYYY-MM-DD HH:MM:SS"."""
    if not ts:
        return "-"
    try:
        return (datetime.fromisoformat(ts) + config.DISPLAY_TZ_OFFSET).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ts


def _local_now() -> datetime:
    """Current time shifted to display-local (see `config.DISPLAY_TZ_OFFSET`).

    Used anywhere a "calendar day" needs to match what the operator sees
    on screen -- e.g. deciding which day is "today" for the traffic
    summary/chart, consistent with the same-shifted hour buckets
    `node_api.py` writes into `rule_hourly_traffic`.
    """
    return datetime.utcnow() + config.DISPLAY_TZ_OFFSET


templates.env.filters["human_bytes"] = _human_bytes
templates.env.filters["human_rate"] = _human_rate
templates.env.filters["human_datetime"] = _human_datetime


def _current_admin(request: Request) -> str | None:
    """Return the username for a valid admin session cookie, or None.

    Unlike `admin_api.require_admin_session`, this never raises -- dashboard
    pages need to redirect a human to the login page on a missing/invalid
    session, not bare-401 them.
    """
    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
    return auth.verify_session_token(token) if token else None


def _node_traffic_totals(conn, node_id: int) -> dict | None:
    """Byte totals + current rate across a node's rules, or `None` if none have stats yet.

    Bytes come from `db.get_lifetime_traffic_totals` (the accumulated
    hourly-delta table), not by summing `rule_stats` directly -- the
    latter is just gost's latest raw counter for whichever service
    instance happens to be running, which resets to 0 on every rule
    edit/toggle or node restart and would make this number visibly
    shrink. Rate has no such problem (it's already "right now", not a
    running total) so it's still summed straight from `rule_stats`.
    """
    rate_bps = 0.0
    seen_any = False
    for rule in db.list_rules(conn, node_id=node_id):
        stats = db.get_rule_stats(conn, rule["id"])
        if stats is None:
            continue
        seen_any = True
        rate_bps += stats["rate_bps"]
    if not seen_any:
        return None
    lifetime = db.get_lifetime_traffic_totals(conn, node_id=node_id)
    return {"bytes_in": lifetime["bytes_in"], "bytes_out": lifetime["bytes_out"], "rate_bps": rate_bps}


def _nodes_with_status(conn) -> list[dict]:
    """All nodes, each with an `online` flag and summed rule traffic.

    Uses the same `cache.is_recent` threshold logic as `ProxyCache` so the
    dashboard and `get_proxies` can't disagree about what "online" means.
    """
    now = datetime.utcnow()
    return [
        {
            **node,
            "online": is_recent(node["last_seen_at"], now),
            "stats": _node_traffic_totals(conn, node["id"]),
        }
        for node in db.list_nodes(conn)
    ]


def _require_admin_or_redirect(request: Request) -> RedirectResponse | None:
    """Return a redirect to `/admin/login` if unauthenticated, else None."""
    if _current_admin(request) is None:
        return RedirectResponse("/admin/login", status_code=303)
    return None


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    if not auth.verify_admin_credentials(username, password):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "用户名或密码错误"},
            status_code=401,
        )
    token = auth.create_session_token(username)
    response = RedirectResponse("/admin/nodes", status_code=303)
    response.set_cookie(auth.SESSION_COOKIE_NAME, token, httponly=True)
    return response


@router.get("/logout")
def logout() -> RedirectResponse:
    response = RedirectResponse("/admin/login", status_code=303)
    response.delete_cookie(auth.SESSION_COOKIE_NAME)
    return response


@router.get("/")
def admin_root() -> RedirectResponse:
    return RedirectResponse("/admin/nodes", status_code=303)


def _with_total(totals: dict) -> dict:
    """Add a `total` (bytes_in + bytes_out) field to a {bytes_in, bytes_out} dict."""
    return {**totals, "total": totals["bytes_in"] + totals["bytes_out"]}


def _traffic_summary(conn) -> dict:
    """Global lifetime and today's (display-local day) traffic totals, across all nodes,
    plus a real-time bandwidth estimate split into upload/download."""
    today = _local_now().date().isoformat()

    total_rate = 0.0
    total_bytes_in = 0
    total_bytes_out = 0
    for node in db.list_nodes(conn):
        for rule in db.list_rules(conn, node_id=node["id"]):
            stats = db.get_rule_stats(conn, rule["id"])
            if stats is None:
                continue
            total_rate += stats["rate_bps"]
            total_bytes_in += stats["bytes_in"]
            total_bytes_out += stats["bytes_out"]

    total_bytes = total_bytes_in + total_bytes_out
    if total_bytes > 0:
        rate_in = total_rate * total_bytes_in / total_bytes
        rate_out = total_rate * total_bytes_out / total_bytes
    else:
        rate_in = rate_out = 0.0

    return {
        "lifetime": _with_total(db.get_lifetime_traffic_totals(conn)),
        "today": _with_total(db.get_daily_traffic_totals(conn, today)),
        "rate_in": rate_in,
        "rate_out": rate_out,
    }


_CHART_HEIGHT_PX = 140


def _traffic_chart_context(conn, day: str) -> dict:
    """Build the context for `traffic_chart.html`: `day` plus 24 hour bars,
    each with in/out bar heights (px, out of `_CHART_HEIGHT_PX`) scaled so
    the single largest in/out value across the day reaches the top."""
    hours = db.get_hourly_traffic_breakdown(conn, day)
    peak = max((h["bytes_in"] for h in hours), default=0)
    peak = max(peak, max((h["bytes_out"] for h in hours), default=0), 1)  # avoid /0
    bars = [
        {
            **h,
            "in_px": round(h["bytes_in"] / peak * _CHART_HEIGHT_PX),
            "out_px": round(h["bytes_out"] / peak * _CHART_HEIGHT_PX),
        }
        for h in hours
    ]
    return {"day": day, "bars": bars, "chart_height": _CHART_HEIGHT_PX}


@router.get("/nodes/traffic-chart", response_class=HTMLResponse)
def traffic_chart(request: Request, date: str | None = None):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    day = date or _local_now().date().isoformat()
    return templates.TemplateResponse(
        request, "traffic_chart.html", _traffic_chart_context(conn, day)
    )


def _nodes_page_context(conn) -> dict:
    return {
        "nodes": _nodes_with_status(conn),
        "summary": _traffic_summary(conn),
        "rule_templates": db.list_rule_templates(conn),
    }


@router.get("/nodes", response_class=HTMLResponse)
def nodes_page(request: Request):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    return templates.TemplateResponse(request, "nodes.html", _nodes_page_context(conn))


@router.post("/nodes/add", response_class=HTMLResponse)
def add_node(request: Request):
    admin = _current_admin(request)
    if admin is None:
        return RedirectResponse("/admin/login", status_code=303)

    # Reuse Task 5's register-token logic directly (the same function the
    # HTTP route `POST /admin/api/register-tokens` calls) rather than
    # re-implementing token minting here.
    token_data = admin_api.create_register_token(request, admin)

    conn = request.app.state.db_conn
    return templates.TemplateResponse(
        request,
        "nodes.html",
        {
            **_nodes_page_context(conn),
            "new_token": token_data["token"],
            "new_token_expires": token_data["expires_at"],
            "install_command": token_data["install_command"],
        },
    )


@router.get("/nodes/{node_id}", response_class=HTMLResponse)
def node_detail_page(request: Request, node_id: int):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    node = db.get_node(conn, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="node not found")
    now = datetime.utcnow()
    node = {**node, "online": is_recent(node["last_seen_at"], now)}
    rules = [
        {
            **rule,
            "stats": db.get_rule_stats(conn, rule["id"]),
            # Same condition `ProxyCache` uses to decide what get_proxies
            # serves: enabled, node online, and recently confirmed running.
            "live": bool(rule["enabled"])
            and node["online"]
            and is_recent(rule.get("confirmed_at"), now),
        }
        for rule in db.list_rules(conn, node_id=node_id)
    ]
    return templates.TemplateResponse(
        request, "node_detail.html", {"node": node, "rules": rules}
    )


@router.get("/rule-templates", response_class=HTMLResponse)
def rule_templates_page(request: Request):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    return templates.TemplateResponse(
        request, "rule_templates.html", {"rule_templates": db.list_rule_templates(conn)}
    )


@router.get("/apikeys", response_class=HTMLResponse)
def apikeys_page(request: Request):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    apikeys = db.list_apikeys(conn)
    return templates.TemplateResponse(
        request, "apikeys.html", {"apikeys": apikeys, "central_url": config.CENTRAL_URL}
    )
