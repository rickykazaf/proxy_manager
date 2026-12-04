import importlib
import sys

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A TestClient for the FastAPI app, backed by a fresh temp SQLite db.

    Sets the env vars `server.app.main` (and the modules it imports) read
    at import time, then imports `server.app.main.app` fresh so each test
    gets an isolated app/db/cache.
    """
    db_path = tmp_path / "gpm.db"
    monkeypatch.setenv("GPM_DB_PATH", str(db_path))
    monkeypatch.setenv("GPM_ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("GPM_ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.setenv("GPM_SECRET_KEY", "test-secret-key")

    # Ensure a fresh import of every app module that reads config at
    # import time, so env vars set above actually take effect.
    for mod_name in list(sys.modules):
        if mod_name == "server.app" or mod_name.startswith("server.app."):
            del sys.modules[mod_name]

    main = importlib.import_module("server.app.main")

    # Use as a context manager (not a bare `TestClient(main.app)`) so the
    # ASGI lifespan actually runs: entering/exiting triggers FastAPI's
    # startup/shutdown events, which is what schedules (and later cancels)
    # `main.py`'s background cache-refresh loop. Without this, that loop
    # would never be exercised by any test in this suite.
    with TestClient(main.app) as test_client:
        yield test_client
