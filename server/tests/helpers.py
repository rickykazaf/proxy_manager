import importlib
import secrets
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from server.app import config, db

# Must match the `GPM_ADMIN_PASSWORD` set by the `client` fixture in
# conftest.py.
ADMIN_PASSWORD = "test-admin-password"


def admin_cookie(client: TestClient) -> dict:
    """Return a cookie dict that authenticates as the admin user.

    Logs in via `POST /admin/login` if that route exists yet (Task 9).
    Otherwise falls back to building a session token directly with
    `auth.create_session_token`, so tests written before Task 9 don't
    depend on its route existing.

    Passes `follow_redirects=False`: a successful `/admin/login` responds
    with a 303 redirect carrying the `Set-Cookie` header, so if the
    client followed it automatically, `resp.cookies` on the *final*
    (followed) response would come back empty -- the cookie only shows
    up on the intermediate 303 in `resp.history`.

    Also restores `client`'s own cookie jar to whatever it held *before*
    this call, before returning: `TestClient`/`httpx` merge a response's
    `Set-Cookie` into the client's persistent jar as a side effect of
    processing it, even for a request made with `follow_redirects=False`.
    Plenty of callers (e.g. `register_node`) invoke this helper on a
    shared `client` and then hand its *return value* to a single
    request's `cookies=` kwarg -- they don't expect logging in as a side
    effect to silently authenticate that `client`'s later, deliberately
    -unauthenticated requests (see `test_rules_api_requires_admin`).
    Restoring the prior snapshot (rather than unconditionally deleting
    the session cookie by name) also means this doesn't clobber a
    *real*, already-logged-in session a caller had established on
    `client` before calling this helper.
    """
    cookie_jar_snapshot = dict(client.cookies)
    resp = client.post(
        "/admin/login",
        data={"username": "test-admin", "password": ADMIN_PASSWORD},
        follow_redirects=False,
    )
    if resp.status_code != 404:
        cookies = dict(resp.cookies)
        client.cookies.clear()
        for name, value in cookie_jar_snapshot.items():
            client.cookies.set(name, value)
        return cookies

    # Import fresh (not at module level): the `client` fixture reloads
    # `server.app.*` per test with test-specific env vars (e.g.
    # `GPM_SECRET_KEY`), so a module-level import here could hold a
    # stale `auth` module signed with a different secret key than the
    # one the running app's routes verify against.
    auth = importlib.import_module("server.app.auth")
    token = auth.create_session_token("admin")
    return {auth.SESSION_COOKIE_NAME: token}


def register_node(client: TestClient, name: str) -> tuple[int, str]:
    """Register a fresh node and return `(node_id, node_secret)`.

    Mints a register token via `POST /admin/api/register-tokens` (as
    admin), then redeems it via `POST /api/register`.

    Patches the node's `ip_address` directly afterward: under this
    project's installed `starlette.testclient.TestClient`, the ASGI scope
    always reports the connecting client as the literal string
    `"testclient"` (not a real IP) with no supported override hook, so
    tests that assert on a dotted-quad address need a stand-in. (`POST
    /api/register` itself stamps `last_seen_at` on the real node row --
    see `server/app/routers/node_api.py` -- so a freshly registered node
    is already "online" with no patching needed here; callers that need
    an "offline" node use `age_node_past_threshold` to move `last_seen_at`
    backwards from that baseline.)
    """
    token_resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    token = token_resp.json()["token"]
    resp = client.post("/api/register", json={"token": token, "name": name})
    body = resp.json()
    node_id = body["node_id"]

    conn = client.app.state.db_conn
    conn.execute("UPDATE nodes SET ip_address = ? WHERE id = ?", ("10.0.0.1", node_id))
    conn.commit()

    return node_id, body["node_secret"]


def create_rule_direct(
    app,
    node_id: int,
    listen_port: int,
    target_host: str,
    target_port: int,
    username_template: str = "u",
    password_template: str = "p",
    enabled: int = 1,
) -> int:
    """Create a rule directly against `app.state.db_conn`, bypassing any API.

    Returns the new `rule_id`. `enabled` defaults to `1` (matching the
    `rules` table's default); pass `0` to create a disabled rule.
    """
    conn = app.state.db_conn
    rule_id = db.create_rule(
        conn,
        node_id,
        listen_port,
        target_host,
        target_port,
        username_template,
        password_template,
    )
    if enabled != 1:
        db.update_rule(conn, rule_id, enabled=enabled)
    return rule_id


def create_apikey_direct(app, name: str) -> str:
    """Create an apikey directly against `app.state.db_conn`, bypassing any API.

    Returns the generated key. Does NOT refresh `app.state.cache` -- callers
    that need the key to be visible to `get_proxies` must call
    `app.state.cache.refresh()` themselves.
    """
    conn = app.state.db_conn
    key = secrets.token_urlsafe(24)
    db.create_apikey(conn, key, name)
    return key


def revoke_apikey_direct(app, key: str) -> None:
    """Revoke an apikey directly against `app.state.db_conn`, bypassing any API.

    Does NOT refresh `app.state.cache`.
    """
    conn = app.state.db_conn
    db.revoke_apikey(conn, key)


def confirm_rule_direct(app, rule_id: int) -> None:
    """Mark a rule as confirmed-running "now", as if its node agent had
    just reported it `applied` via `/report`, bypassing any API.

    `ProxyCache` only serves rules with a recent `confirmed_at`, so tests
    that want a rule visible to `get_proxies` without driving a real
    agent report must call this (then `app.state.cache.refresh()`).
    """
    conn = app.state.db_conn
    conn.execute(
        "UPDATE rules SET confirmed_at = ? WHERE id = ?",
        (datetime.utcnow().isoformat(), rule_id),
    )
    conn.commit()


def age_node_past_threshold(app, node_id: int) -> None:
    """Set a node's `last_seen_at` to a timestamp older than
    `config.ONLINE_THRESHOLD_SECONDS` before the real current time, so the
    cache's (real-clock) `refresh()` treats the node as offline.
    """
    conn = app.state.db_conn
    stale = datetime.utcnow() - timedelta(seconds=config.ONLINE_THRESHOLD_SECONDS + 5)
    db.touch_node_last_seen(conn, node_id, stale.isoformat())
