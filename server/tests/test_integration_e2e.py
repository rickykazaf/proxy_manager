"""End-to-end integration test: the capstone test for the whole system.

Every other test in this project exercises one layer in isolation --
`server/tests/*` drives the FastAPI app via `TestClient` (in-process,
no real sockets), and `agent/tests/*` drives the agent's reconcile loop
against hand-written fakes for `CentralClient`/`GostClient`. Neither
proves the *real* HTTP contract between the two sides actually lines
up.

This test runs a real `uvicorn.Server` in a background thread, bound
to a real `127.0.0.1:<port>`, and drives it with:

- real HTTP calls (via `requests`) for the admin/dashboard flows, and
- the real `agent.gost_agent.central_client.CentralClient` +
  `agent.gost_agent.main.run_once` for the node side,

with only `GostClient` itself swapped for a hand-rolled stub (there is
no real `gost` binary in this test environment). If a wire-format
mismatch ever creeps in between the server's request/response models
and the agent's client code, this is the test that catches it --
unlike every other test file here, which mocks across that boundary.
"""

from __future__ import annotations

import importlib
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
import requests
import uvicorn

# `gost_agent` is deployed standalone (see `agent/conftest.py`'s docstring):
# its own modules import it as `from gost_agent.X import Y`, assuming
# `agent/` itself -- not `agent/gost_agent/` -- is on `sys.path`. Mirror
# that here so this file can import the *real* `CentralClient`/`run_once`
# without needing `agent/` installed as a package.
_AGENT_DIR = str(Path(__file__).resolve().parents[2] / "agent")
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from gost_agent.central_client import CentralClient  # noqa: E402
from gost_agent.main import run_once  # noqa: E402

ADMIN_USERNAME = "test-admin"
ADMIN_PASSWORD = "test-admin-password"


@dataclass
class LiveServer:
    """A real server bound to a real port, running in a background thread."""

    url: str
    server: uvicorn.Server
    thread: threading.Thread


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    """Start the real FastAPI app under a real `uvicorn.Server`.

    Sets the env vars `server.app.config` (and the modules that import
    it) read at import time -- same approach as `server/tests/conftest.py`'s
    `client` fixture -- then re-imports `server.app.main` fresh so this
    test gets an isolated app/db/cache, and finally runs that app under
    a real `uvicorn.Server` in a daemon thread bound to `127.0.0.1` on
    an OS-assigned free port.

    `GPM_CACHE_REFRESH_SECONDS` is set to `1` (rather than left at
    production's default of 2). This isn't actually load-bearing for
    this test's assertions: `admin_api.py`'s `create_rule`/`delete_rule`
    routes already call `request.app.state.cache.refresh()`
    synchronously, inline, before returning, so `get_proxies` reflects
    each change the instant the corresponding admin HTTP call returns --
    before `test_full_lifecycle`'s `time.sleep(2.0)` calls even start.
    The lower value just keeps the background loop (which is still
    genuinely running throughout the test, in its own thread) ticking
    frequently in case that assumption ever changes; the background
    loop's own dedicated coverage lives in
    `test_node_api.py::test_background_cache_refresh_loop_picks_up_new_rule_without_manual_refresh`.

    Shuts the server down cleanly (`should_exit = True` + thread join)
    after the test, so no thread/port leaks across test runs.
    """
    db_path = tmp_path / "gpm.db"
    monkeypatch.setenv("GPM_DB_PATH", str(db_path))
    monkeypatch.setenv("GPM_ADMIN_USERNAME", ADMIN_USERNAME)
    monkeypatch.setenv("GPM_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("GPM_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("GPM_CACHE_REFRESH_SECONDS", "1")

    for mod_name in list(sys.modules):
        if mod_name == "server.app" or mod_name.startswith("server.app."):
            del sys.modules[mod_name]
    main = importlib.import_module("server.app.main")

    # Grab a free port by binding to port 0 and immediately releasing it,
    # then hand that specific port to uvicorn. (Small theoretical TOCTOU
    # race if something else grabs the port first; acceptable for tests.)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    uvicorn_config = uvicorn.Config(
        main.app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"
    )
    server = uvicorn.Server(uvicorn_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "uvicorn server failed to start within 10s"

    try:
        yield LiveServer(url=f"http://127.0.0.1:{port}", server=server, thread=thread)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "uvicorn server thread failed to shut down"


class StubGost:
    """Hand-rolled double for the `GostClient`-shaped object `run_once` needs.

    Not the real `gost_client.GostClient` -- there is no real `gost`
    binary in this test environment (see module docstring) -- just
    enough behavior to let `run_once`'s reconcile-and-report cycle run
    against it and to record what it was told to add/remove.
    """

    def __init__(self):
        self.services: list[dict] = []
        self.added: list[tuple] = []
        self.removed: list[str] = []
        # Names whose add_service call should fail (e.g. port in use).
        self.fail_add_names: set[str] = set()

    def list_services(self) -> list[dict]:
        return self.services

    def add_service(self, name, listen_port, target_host, target_port) -> None:
        if name in self.fail_add_names:
            raise RuntimeError(f"simulated gost add failure for {name}")
        self.added.append((name, listen_port, target_host, target_port))
        # Mirror the real gost ServiceConfig shape `list_services` returns.
        self.services.append({
            "name": name,
            "addr": f":{listen_port}",
            "handler": {"type": "tcp"},
            "listener": {"type": "tcp"},
            "forwarder": {"nodes": [{"name": f"{name}-target",
                                     "addr": f"{target_host}:{target_port}"}]},
        })

    def remove_service(self, name) -> None:
        self.removed.append(name)
        self.services = [s for s in self.services if s["name"] != name]

    def get_metrics(self) -> dict:
        return {}


@pytest.fixture
def stub_gost():
    return StubGost()


class AdminHttpHelper:
    """Small wrapper over `requests` driving the real admin HTTP API.

    Uses a `requests.Session` so the admin session cookie set by
    `login()` is persisted and sent automatically on every subsequent
    call made through this helper -- just like a real browser/API
    consumer, and unlike `server/tests/helpers.py`'s `admin_cookie()`
    (which exists only because `TestClient` tests don't want login to
    be a side effect on a shared client).
    """

    def __init__(self, base_url: str):
        self.base_url = base_url
        self.session = requests.Session()

    def login(self, username: str = ADMIN_USERNAME, password: str = ADMIN_PASSWORD) -> None:
        resp = self.session.post(
            f"{self.base_url}/admin/login",
            data={"username": username, "password": password},
            allow_redirects=False,
        )
        assert resp.status_code == 303, f"login failed: {resp.status_code} {resp.text}"

    def create_apikey(self, name: str) -> dict:
        resp = self.session.post(f"{self.base_url}/admin/api/apikeys", json={"name": name})
        resp.raise_for_status()
        return resp.json()

    def create_register_token(self) -> dict:
        resp = self.session.post(f"{self.base_url}/admin/api/register-tokens")
        resp.raise_for_status()
        return resp.json()

    def create_rule(
        self,
        node_id: int,
        listen_port: int,
        target_host: str,
        target_port: int,
        username_template: str,
        password_template: str,
    ) -> dict:
        resp = self.session.post(
            f"{self.base_url}/admin/api/nodes/{node_id}/rules",
            json={
                "listen_port": listen_port,
                "target_host": target_host,
                "target_port": target_port,
                "username_template": username_template,
                "password_template": password_template,
            },
        )
        resp.raise_for_status()
        return resp.json()

    def delete_rule(self, rule_id: int) -> None:
        resp = self.session.delete(f"{self.base_url}/admin/api/rules/{rule_id}")
        resp.raise_for_status()


def test_full_lifecycle(live_server, stub_gost):
    """Register, create a rule, reconcile, observe get_proxies, then tear it down.

    Walks the entire system exactly as a real admin + a real node agent
    + a real API consumer would, over real HTTP, against a real running
    server:

    1. Admin logs in, mints an apikey and a register-token.
    2. A simulated node registers with that token (real `CentralClient`
       against the real `/api/register` endpoint).
    3. Admin creates a forwarding rule for that node.
    4. `run_once(central, stub_gost)` fetches desired state over real
       HTTP and reconciles it against the stub -- confirming the add.
    5. `GET /api/get_proxies` (real HTTP, real apikey) now returns a
       proxy matching the rule.
    6. Admin deletes the rule.
    7. `run_once` again -- confirming the removal.
    8. `GET /api/get_proxies` now 503s (no active entries left).
    """
    base_url = live_server.url

    admin = AdminHttpHelper(base_url)
    admin.login()
    key = admin.create_apikey("demo")["key"]
    token = admin.create_register_token()["token"]

    central = CentralClient(base_url)
    node_id, secret = central.register(token, "n1")
    assert secret

    rule = admin.create_rule(
        node_id,
        listen_port=7878,
        target_host="up.example.com",
        target_port=10000,
        username_template="u",
        password_template="p",
    )
    assert "id" in rule

    summary = run_once(central, stub_gost)
    assert summary == {"added": 1, "removed": 0, "failed": 0}
    assert stub_gost.added == [(f"rule-{rule['id']}", 7878, "up.example.com", 10000)]

    # The rule only becomes servable once the agent's `/report` (sent at
    # the end of `run_once` above) has confirmed it `applied` -- creating
    # the rule alone is not enough. `/report` does not refresh the cache
    # inline, so this sleep waits for the background cache-refresh loop
    # (GPM_CACHE_REFRESH_SECONDS=1 in this fixture) to pick the
    # confirmation up.
    time.sleep(2.0)
    resp = requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 200
    proxy = resp.json()["proxy"]
    assert re.fullmatch(r"u:p@[\d.]+:7878", proxy), proxy

    admin.delete_rule(rule["id"])
    summary2 = run_once(central, stub_gost)
    assert summary2 == {"added": 0, "removed": 1, "failed": 0}
    assert stub_gost.removed == [f"rule-{rule['id']}"]

    # Same as above: `admin_api.delete_rule` also calls `cache.refresh()`
    # synchronously before returning, so the rule is already gone from
    # the cache by the time `admin.delete_rule()` returns; this sleep is
    # just a defensive margin, not a wait on the background loop.
    time.sleep(2.0)
    resp2 = requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key})
    assert resp2.status_code == 503


def test_rule_whose_gost_add_fails_is_never_served(live_server, stub_gost):
    """A node that is polling and reporting normally (so it is "online"),
    but whose gost `add_service` call fails for one rule, must NOT have
    that rule handed out by `get_proxies` -- while its other, successfully
    applied rule is served. Exercised over real HTTP end to end.
    """
    base_url = live_server.url
    admin = AdminHttpHelper(base_url)
    admin.login()
    key = admin.create_apikey("demo")["key"]
    token = admin.create_register_token()["token"]

    central = CentralClient(base_url)
    node_id, _ = central.register(token, "n1")

    good = admin.create_rule(node_id, 7001, "up.example.com", 10000, "u", "p")
    bad = admin.create_rule(node_id, 7002, "up.example.com", 10001, "u", "p")
    stub_gost.fail_add_names = {f"rule-{bad['id']}"}

    # Two cycles: the failure persists, and the node keeps reporting (so it
    # stays online) the whole time.
    for _ in range(2):
        summary = run_once(central, stub_gost)
        assert summary["failed"] == 1
    time.sleep(2.0)  # let the background cache refresh pick up the reports

    proxies = {
        requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key}).json()["proxy"]
        for _ in range(10)
    }
    assert {p.rsplit(":", 1)[1] for p in proxies} == {"7001"}, proxies


def test_patched_port_reaches_gost_and_get_proxies_follows(live_server, stub_gost):
    """PATCHing a rule's listen_port must re-create the gost service with
    the new port, and get_proxies must only advertise the new port once
    the agent has confirmed it (never the new port while gost still runs
    the old one)."""
    base_url = live_server.url
    admin = AdminHttpHelper(base_url)
    admin.login()
    key = admin.create_apikey("demo")["key"]
    central = CentralClient(base_url)
    node_id, _ = central.register(admin.create_register_token()["token"], "n1")
    rule = admin.create_rule(node_id, 7001, "up.example.com", 10000, "u", "p")
    run_once(central, stub_gost)

    resp = admin.session.patch(f"{base_url}/admin/api/rules/{rule['id']}",
                               json={"listen_port": 7002})
    resp.raise_for_status()
    # Before the agent re-applies: the PATCH cleared the confirmation, so
    # neither the stale port nor the not-yet-live new port is served.
    time.sleep(2.0)
    assert requests.get(f"{base_url}/api/get_proxies",
                        headers={"X-Api-Key": key}).status_code == 503

    summary = run_once(central, stub_gost)
    assert summary == {"added": 1, "removed": 1, "failed": 0}
    assert stub_gost.added[-1] == (f"rule-{rule['id']}", 7002, "up.example.com", 10000)
    time.sleep(2.0)
    proxy = requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key}).json()["proxy"]
    assert proxy.endswith(":7002"), proxy
