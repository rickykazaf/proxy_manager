import importlib

from fastapi.testclient import TestClient

# Must match the `GPM_ADMIN_PASSWORD` set by the `client` fixture in
# conftest.py.
ADMIN_PASSWORD = "test-admin-password"

# Must match the cookie name the admin-session-required routes check
# (see `server/app/routers/admin_api.py`).
SESSION_COOKIE_NAME = "session"


def admin_cookie(client: TestClient) -> dict:
    """Return a cookie dict that authenticates as the admin user.

    Logs in via `POST /admin/login` if that route exists yet (Task 9).
    Otherwise falls back to building a session token directly with
    `auth.create_session_token`, so tests written before Task 9 don't
    depend on its route existing.
    """
    resp = client.post(
        "/admin/login",
        data={"username": "test-admin", "password": ADMIN_PASSWORD},
    )
    if resp.status_code != 404:
        return dict(resp.cookies)

    # Import fresh (not at module level): the `client` fixture reloads
    # `server.app.*` per test with test-specific env vars (e.g.
    # `GPM_SECRET_KEY`), so a module-level import here could hold a
    # stale `auth` module signed with a different secret key than the
    # one the running app's routes verify against.
    auth = importlib.import_module("server.app.auth")
    token = auth.create_session_token("admin")
    return {SESSION_COOKIE_NAME: token}
