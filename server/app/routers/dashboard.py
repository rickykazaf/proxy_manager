from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from server.app import auth, db
from server.app.cache import is_recent
from server.app.routers import admin_api

router = APIRouter(prefix="/admin")

# Rendered by Jinja2Templates below; lives alongside this `routers/`
# package under `server/app/templates/`.
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _current_admin(request: Request) -> str | None:
    """Return the username for a valid admin session cookie, or None.

    Unlike `admin_api.require_admin_session`, this never raises -- dashboard
    pages need to redirect a human to the login page on a missing/invalid
    session, not bare-401 them.
    """
    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
    return auth.verify_session_token(token) if token else None


def _nodes_with_status(conn) -> list[dict]:
    """All nodes, each with an `online` flag.

    Uses the same `cache.is_recent` threshold logic as `ProxyCache` so the
    dashboard and `get_proxies` can't disagree about what "online" means.
    """
    now = datetime.utcnow()
    return [{**node, "online": is_recent(node["last_seen_at"], now)} for node in db.list_nodes(conn)]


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
            {"error": "Invalid username or password"},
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


@router.get("/nodes", response_class=HTMLResponse)
def nodes_page(request: Request):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    return templates.TemplateResponse(
        request, "nodes.html", {"nodes": _nodes_with_status(conn)}
    )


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
            "nodes": _nodes_with_status(conn),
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


@router.get("/apikeys", response_class=HTMLResponse)
def apikeys_page(request: Request):
    redirect = _require_admin_or_redirect(request)
    if redirect is not None:
        return redirect
    conn = request.app.state.db_conn
    apikeys = db.list_apikeys(conn)
    return templates.TemplateResponse(request, "apikeys.html", {"apikeys": apikeys})
