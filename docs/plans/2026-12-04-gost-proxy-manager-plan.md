# GOST 多机转发中控系统 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a central control server, a per-node agent, a one-click install
script, and a public `get_proxies` API that together let one operator manage
gost TCP-forward rules across ~20 Ubuntu 22.04 servers from a single web
dashboard, with changes taking effect on nodes without any manual restart.

**Architecture:** A FastAPI central server persists nodes/rules/apikeys in
SQLite and keeps a refreshed in-memory read cache for the high-QPS
`get_proxies` path. Each node runs one long-lived `gost` process (managed via
its own runtime HTTP API, never restarted) plus a small Python3 agent that
polls the central server, reconciles gost's live service list against the
desired rule set, and reports status/stats back. A bash install script
bootstraps a brand-new node with one command.

**Tech Stack:** Python 3 + FastAPI + stdlib `sqlite3` (central server);
Jinja2 + htmx (dashboard, no frontend build step); Python 3 stdlib only
(`urllib.request`) for the node agent's HTTP calls, to avoid any `pip
install` step on nodes; `gost` v3 binary driven via its runtime API; bash
for the install script.

**Spec:** `docs/specs/2026-12-04-gost-proxy-manager-design.md` — this plan
implements that document; read both.

## Global Constraints

- Target OS is Ubuntu 22.04; no script may assume a bare `python` command
  exists — only `python3`/`pip3`.
- `get_proxies` must sustain 1000 QPS.
- No MySQL/PostgreSQL/Redis anywhere. SQLite is the only durable store;
  all hot reads go through an in-process memory cache.
- Adding/editing/deleting a rule must take effect on the node without a
  manual restart of anything on that node.
- Design scale: ~20 nodes, 3–10 rules each (~60–200 rules total). No
  batching/throttling is required at this scale.
- Node ↔ central traffic is plain HTTP over the public internet. No
  TLS, no request signing (HMAC) — this is an accepted, explicit
  trade-off. The only入网 protection is a one-time, short-lived
  registration token.
- `gost` listeners are always plain `tcp://:<port>/<target_host>:<target_port>`
  forwards. Credentials are never embedded in the gost listener URL or
  command line; gost never sees or checks them.
- One long-lived `gost` v3 process per node, managed exclusively through
  its runtime HTTP API (loopback-only) plus its metrics endpoint. No
  per-rule systemd units.
- Credential templates: a template with no placeholder renders to itself
  every time; a template containing `{session}`, `{eng:N-M}`, or
  `{num:N-M}` renders a fresh random value on every single render call.
  `{eng:N-M}` → random lowercase letters, length uniformly chosen in
  `[N, M]`. `{num:N-M}` → random digits, length uniformly chosen in
  `[N, M]`.
- All apikeys share one global proxy pool — no apikey-to-node/rule
  scoping exists anywhere in the data model.
- Central server may run multiple worker processes. Each worker keeps
  its own in-memory cache, refreshed from SQLite on a timer (every 1–2s).
  There is no cross-worker push/sync mechanism.
- Single admin username/password login for the dashboard. No multi-user
  accounts, no RBAC.

## Review Focus

- A node that stops reporting (offline) or a rule that's been disabled
  must disappear from `get_proxies` results — otherwise paying callers
  get handed dead proxies. → Task 8.
- Deleting or disabling a rule must cause the node's agent to actually
  remove the corresponding `gost` service, not just stop adding it —
  otherwise a stale forward keeps running forever after you "delete" it
  in the dashboard. → Task 12.
- A consumed or expired registration token must not work a second time
  or after expiry — otherwise a leaked install command lets anyone add a
  rogue node into the shared proxy pool indefinitely. → Task 5.
- Calling `get_proxies` twice for the same placeholder-bearing rule must
  yield two different rendered credentials — a renderer that gets called
  once and then cached per-rule would silently fake the rotation feature
  users are paying for. → Task 8.
- A rule created or deleted through the admin API must show up or
  disappear from `get_proxies` within the documented 1–2s refresh window
  without restarting the server process. → Task 3.

---

## File Structure

```
server/
  app/
    __init__.py
    main.py
    config.py
    db.py
    credentials.py
    cache.py
    auth.py
    routers/
      __init__.py
      node_api.py
      admin_api.py
      public_api.py
      dashboard.py
      install_files.py
    templates/
      base.html
      login.html
      nodes.html
      node_detail.html
      apikeys.html
  tests/
    test_db.py
    test_credentials.py
    test_cache.py
    test_node_api.py
    test_admin_api.py
    test_public_api.py
    test_dashboard.py
    test_integration_e2e.py
agent/
  gost_agent/
    __init__.py
    gost_client.py
    central_client.py
    reconciler.py
    main.py
  tests/
    test_gost_client.py
    test_central_client.py
    test_reconciler.py
    test_main.py
install/
  install.sh
  templates/
    gost.service
    gost-agent.service
```

---

### Task 1: Project scaffold, SQLite schema, DB access layer

**Files:**
- Create: `server/app/__init__.py`, `server/app/config.py`, `server/app/db.py`
- Test: `server/tests/test_db.py`

**Interfaces:**
- Produces: `config.py` exposes module-level constants read from env with
  defaults: `DB_PATH` (env `GPM_DB_PATH`, default `"gpm.db"`),
  `ONLINE_THRESHOLD_SECONDS` (env `GPM_ONLINE_THRESHOLD_SECONDS`, default
  `15`), `CACHE_REFRESH_SECONDS` (env `GPM_CACHE_REFRESH_SECONDS`, default
  `2`), `TOKEN_TTL_SECONDS` (env `GPM_TOKEN_TTL_SECONDS`, default `900`).
  `db.py` exposes:
  - `get_connection(db_path: str) -> sqlite3.Connection` (row_factory set
    to return dict-like rows)
  - `init_db(conn: sqlite3.Connection) -> None`
  - `create_node(conn, name: str, ip_address: str, node_secret: str) -> int`
  - `get_node(conn, node_id: int) -> dict | None`
  - `list_nodes(conn) -> list[dict]`
  - `touch_node_last_seen(conn, node_id: int, ts: str) -> None`
  - `create_register_token(conn, token: str, expires_at: str) -> None`
  - `consume_register_token(conn, token: str, now: str) -> bool`
  - `create_rule(conn, node_id: int, listen_port: int, target_host: str, target_port: int, username_template: str, password_template: str) -> int`
  - `update_rule(conn, rule_id: int, **fields) -> None`
  - `delete_rule(conn, rule_id: int) -> None`
  - `get_rule(conn, rule_id: int) -> dict | None`
  - `list_rules(conn, node_id: int | None = None) -> list[dict]`
  - `create_apikey(conn, key: str, name: str) -> int`
  - `list_apikeys(conn) -> list[dict]`
  - `revoke_apikey(conn, key: str) -> None`
  - `is_apikey_valid(conn, key: str) -> bool`
  - `update_rule_stats(conn, rule_id: int, bytes_in: int, bytes_out: int, conn_count: int, rate_bps: float, ts: str) -> None`
  - `get_rule_stats(conn, rule_id: int) -> dict | None`

  Schema (all tables created in `init_db`):
  - `nodes(id INTEGER PK, name TEXT, ip_address TEXT, node_secret TEXT, created_at TEXT, last_seen_at TEXT)`
  - `register_tokens(token TEXT PK, created_at TEXT, expires_at TEXT, used_at TEXT)`
  - `rules(id INTEGER PK, node_id INTEGER, listen_port INTEGER, target_host TEXT, target_port INTEGER, username_template TEXT, password_template TEXT, enabled INTEGER DEFAULT 1, created_at TEXT)`
  - `apikeys(id INTEGER PK, key TEXT UNIQUE, name TEXT, created_at TEXT, revoked INTEGER DEFAULT 0)`
  - `rule_stats(rule_id INTEGER PK, bytes_in INTEGER DEFAULT 0, bytes_out INTEGER DEFAULT 0, conn_count INTEGER DEFAULT 0, rate_bps REAL DEFAULT 0, updated_at TEXT)`

- [ ] **Step 1: Write failing tests for schema + CRUD round trips**

```python
def test_init_db_creates_tables(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db"))
    db.init_db(conn)
    tables = {r[0] for r in conn.execute(
        "select name from sqlite_master where type='table'")}
    assert {"nodes", "register_tokens", "rules", "apikeys", "rule_stats"} <= tables

def test_node_create_and_fetch(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "secret1")
    node = db.get_node(conn, node_id)
    assert node["name"] == "n1" and node["ip_address"] == "1.2.3.4"

def test_register_token_single_use(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    db.create_register_token(conn, "tok1", "2999-01-01T00:00:00")
    assert db.consume_register_token(conn, "tok1", "2026-01-01T00:00:00") is True
    assert db.consume_register_token(conn, "tok1", "2026-01-01T00:00:01") is False

def test_register_token_expired(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    db.create_register_token(conn, "tok2", "2020-01-01T00:00:00")
    assert db.consume_register_token(conn, "tok2", "2026-01-01T00:00:00") is False

def test_rule_crud(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "fixeduser", "fixedpass")
    assert db.get_rule(conn, rule_id)["listen_port"] == 7878
    db.update_rule(conn, rule_id, enabled=0)
    assert db.get_rule(conn, rule_id)["enabled"] == 0
    db.delete_rule(conn, rule_id)
    assert db.get_rule(conn, rule_id) is None

def test_apikey_validity(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    db.create_apikey(conn, "key1", "demo")
    assert db.is_apikey_valid(conn, "key1") is True
    db.revoke_apikey(conn, "key1")
    assert db.is_apikey_valid(conn, "key1") is False

def test_rule_stats_roundtrip(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.update_rule_stats(conn, rule_id, 100, 200, 3, 1.5, "2026-01-01T00:00:00")
    stats = db.get_rule_stats(conn, rule_id)
    assert stats == {"rule_id": rule_id, "bytes_in": 100, "bytes_out": 200,
                      "conn_count": 3, "rate_bps": 1.5, "updated_at": "2026-01-01T00:00:00"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_db.py -v`
Expected: FAIL with import/attribute errors (`db` module doesn't exist yet).

- [ ] **Step 3: Implement `server/app/config.py` and `server/app/db.py`**

Implement the constants and functions listed in Interfaces above.
`consume_register_token` must check-and-mark-used atomically within a
single SQL statement or transaction (e.g. an `UPDATE ... WHERE token=? AND
used_at IS NULL AND expires_at > ?` and checking `cursor.rowcount == 1`)
so two concurrent callers can't both succeed.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_db.py -v`
Expected: PASS (all tests green).

- [ ] **Step 5: Commit**

```bash
git init
git add server/app/__init__.py server/app/config.py server/app/db.py server/tests/test_db.py
git commit -m "feat: add SQLite schema and DB access layer"
```

---

### Task 2: Credential template rendering

**Files:**
- Create: `server/app/credentials.py`
- Test: `server/tests/test_credentials.py`

**Interfaces:**
- Produces: `render_template(template: str) -> str`, supporting literal
  passthrough and placeholders `{session}`, `{eng:N-M}`, `{num:N-M}`
  (N, M positive integers, N <= M, length of generated string drawn
  uniformly from `[N, M]`). `{eng:N-M}` → lowercase ASCII letters.
  `{num:N-M}` → ASCII digits. `{session}` → random alphanumeric string,
  length in `[8, 12]`. Multiple placeholders in one template each render
  independently. Unrecognized `{...}` syntax is left untouched (not an
  error) — it is not one of the three supported placeholders.

- [ ] **Step 1: Write failing tests**

```python
def test_literal_template_is_stable():
    results = {render_template("fixeduser") for _ in range(20)}
    assert results == {"fixeduser"}

def test_session_placeholder_varies():
    results = {render_template("user_{session}") for _ in range(20)}
    assert len(results) > 1

def test_eng_placeholder_shape():
    for _ in range(50):
        out = render_template("{eng:6-8}")
        assert re.fullmatch(r"[a-z]{6,8}", out)

def test_num_placeholder_shape():
    for _ in range(50):
        out = render_template("{num:6-8}")
        assert re.fullmatch(r"[0-9]{6,8}", out)

def test_combined_template():
    out = render_template("u-{eng:3-3}-{num:3-3}")
    assert re.fullmatch(r"u-[a-z]{3}-[0-9]{3}", out)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_credentials.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `render_template` in `server/app/credentials.py`**

Use a regex to find `{session}`, `{eng:N-M}`, `{num:N-M}` occurrences and
`re.sub` with a replacement function that draws a fresh random value per
match, per call.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_credentials.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/credentials.py server/tests/test_credentials.py
git commit -m "feat: add credential template rendering"
```

---

### Task 3: In-memory proxy cache

**Files:**
- Create: `server/app/cache.py`
- Test: `server/tests/test_cache.py`

**Interfaces:**
- Consumes: `db.get_connection`, `db.init_db`, `db.create_node`,
  `db.create_rule`, `db.update_rule`, `db.delete_rule`,
  `db.touch_node_last_seen`, `db.create_apikey`, `db.revoke_apikey` (Task 1).
  `config.ONLINE_THRESHOLD_SECONDS` (Task 1).
- Produces:
  - `@dataclass CacheEntry: rule_id: int; node_id: int; ip_address: str; listen_port: int; username_template: str; password_template: str`
  - `class ProxyCache:`
    - `__init__(self, db_path: str, now_fn: Callable[[], datetime] = datetime.utcnow)`
    - `refresh(self) -> None` — reloads from SQLite; rebuilds the entry
      list limited to `rules.enabled == 1` whose node's
      `last_seen_at` is within `ONLINE_THRESHOLD_SECONDS` of `now_fn()`;
      also rebuilds the set of valid (non-revoked) apikeys.
    - `get_active_entries(self) -> list[CacheEntry]`
    - `get_valid_apikeys(self) -> set[str]`

- [ ] **Step 1: Write failing tests**

```python
def _iso(dt): return dt.strftime("%Y-%m-%dT%H:%M:%S")

def test_refresh_includes_online_enabled_rule(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    entries = cache.get_active_entries()
    assert len(entries) == 1
    assert entries[0].ip_address == "1.2.3.4" and entries[0].listen_port == 7878

def test_refresh_excludes_offline_node(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now - timedelta(seconds=999)))
    db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []

def test_refresh_excludes_disabled_rule(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.update_rule(conn, rule_id, enabled=0)
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []

def test_refresh_picks_up_new_and_deleted_rules_without_restart(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    cache.refresh()
    assert len(cache.get_active_entries()) == 1
    db.delete_rule(conn, rule_id)
    cache.refresh()
    assert cache.get_active_entries() == []

def test_valid_apikeys(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    db.create_apikey(conn, "k1", "demo")
    cache = ProxyCache(str(tmp_path / "t.db"))
    cache.refresh()
    assert cache.get_valid_apikeys() == {"k1"}
    db.revoke_apikey(conn, "k1")
    cache.refresh()
    assert cache.get_valid_apikeys() == set()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_cache.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `CacheEntry` and `ProxyCache` in `server/app/cache.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_cache.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/cache.py server/tests/test_cache.py
git commit -m "feat: add in-memory proxy cache with online/enabled filtering"
```

---

### Task 4: Admin session auth and node bearer auth

**Files:**
- Create: `server/app/auth.py`
- Modify: `server/app/config.py` (add `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `SECRET_KEY`)
- Test: `server/tests/test_auth.py`

**Interfaces:**
- Consumes: `config` constants from Task 1 (add here:
  `ADMIN_USERNAME`/env `GPM_ADMIN_USERNAME`,
  `ADMIN_PASSWORD`/env `GPM_ADMIN_PASSWORD`,
  `SECRET_KEY`/env `GPM_SECRET_KEY`).
- Produces:
  - `create_session_token(username: str) -> str` (signs `username` + an
    expiry using `hmac` + `config.SECRET_KEY`, base64-encoded)
  - `verify_session_token(token: str) -> str | None` (returns username if
    valid and not expired, else `None`)
  - `verify_admin_credentials(username: str, password: str) -> bool`
  - `verify_node_secret(conn, node_id: int, node_secret: str) -> bool`
    (looks up node, compares secret)

- [ ] **Step 1: Write failing tests**

```python
def test_admin_credentials_check(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "secret")
    assert auth.verify_admin_credentials("admin", "secret") is True
    assert auth.verify_admin_credentials("admin", "wrong") is False

def test_session_token_roundtrip(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    token = auth.create_session_token("admin")
    assert auth.verify_session_token(token) == "admin"
    assert auth.verify_session_token("garbage") is None

def test_verify_node_secret(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "realsecret")
    assert auth.verify_node_secret(conn, node_id, "realsecret") is True
    assert auth.verify_node_secret(conn, node_id, "wrong") is False
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_auth.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `server/app/auth.py`, extend `config.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_auth.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/auth.py server/app/config.py server/tests/test_auth.py
git commit -m "feat: add admin session auth and node secret verification"
```

---

### Task 5: Node registration API

**Files:**
- Create: `server/app/routers/__init__.py`, `server/app/routers/node_api.py`, `server/app/main.py`
- Modify: `server/app/routers/admin_api.py` (created in this task for the
  token-creation endpoint only; Task 7 extends it)
- Create: `server/tests/conftest.py`, `server/tests/helpers.py`
- Test: `server/tests/test_node_api.py`

**Shared test infrastructure (this task creates it; later tasks extend
`helpers.py`, never redefine their own copies of these names):**
- `server/tests/conftest.py`: a `client` pytest fixture that sets
  `GPM_DB_PATH` to a fresh `tmp_path`-based file, `GPM_ADMIN_USERNAME`/
  `GPM_ADMIN_PASSWORD`/`GPM_SECRET_KEY` to fixed test values, imports
  `server.app.main.app` after those env vars are set, and yields
  `fastapi.testclient.TestClient(app)`.
- `server/tests/helpers.py`: `ADMIN_PASSWORD = "test-admin-password"`
  (matching the fixture's `GPM_ADMIN_PASSWORD`) and
  `admin_cookie(client) -> dict` — logs in via `POST /admin/login` if
  that route exists yet, otherwise falls back to calling
  `auth.create_session_token("admin")` directly and building the cookie
  dict by hand, so tasks before Task 9 don't depend on Task 9's route.

**Interfaces:**
- Consumes: `db.*` (Task 1), `auth.verify_session_token` (Task 4),
  `cache.ProxyCache` (Task 3).
- Produces:
  - `POST /admin/api/register-tokens` (requires valid admin session
    cookie) → `{"token": str, "expires_at": str}`
  - `POST /api/register` body `{"token": str, "name": str}` (no auth) →
    on success `{"node_id": int, "node_secret": str}`; on invalid/used/
    expired token → HTTP 400.
  - `main.py` creates the FastAPI `app`, opens one shared `sqlite3`
    connection (`check_same_thread=False`) and stores it as
    `app.state.db_conn` — fixed as a single shared connection, not a
    connection-per-request dependency, because test helpers from Task 6
    onward reach the DB directly via `client.app.state.db_conn` — calls
    `db.init_db`, constructs one
    `ProxyCache(config.DB_PATH)`, calls `cache.refresh()` once
    synchronously, and stores it as `app.state.cache` — every later
    task that touches `app.state.cache` (Tasks 7, 8, 9, 16) depends on
    this existing. It also registers a FastAPI startup-event background
    `asyncio` task that loops forever: `await
    asyncio.sleep(config.CACHE_REFRESH_SECONDS)` then
    `app.state.cache.refresh()` — this is what lets `get_proxies`
    (Task 8) and the dashboard (Task 9) see admin-made changes without
    a process restart, per the plan's Global Constraints. `main.py`
    includes `node_api.router` and `admin_api.router`.

- [ ] **Step 1: Write failing tests**

```python
def test_register_with_valid_token(client):
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    token = resp.json()["token"]
    resp2 = client.post("/api/register", json={"token": token, "name": "node-a"})
    assert resp2.status_code == 200
    body = resp2.json()
    assert "node_id" in body and "node_secret" in body

def test_register_token_cannot_be_reused(client):
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    token = resp.json()["token"]
    client.post("/api/register", json={"token": token, "name": "node-a"})
    resp2 = client.post("/api/register", json={"token": token, "name": "node-b"})
    assert resp2.status_code == 400

def test_register_with_unknown_token_rejected(client):
    resp = client.post("/api/register", json={"token": "does-not-exist", "name": "x"})
    assert resp.status_code == 400

def test_register_token_requires_admin_session(client):
    resp = client.post("/admin/api/register-tokens")  # no cookie
    assert resp.status_code == 401
```

(`client` comes from `conftest.py`, `admin_cookie` from `helpers.py`, as
described above.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_node_api.py -v`
Expected: FAIL (module/route not found).

- [ ] **Step 3: Implement `server/app/main.py`, `server/app/routers/node_api.py`, `server/app/routers/admin_api.py` (register-tokens endpoint only)**

Registration endpoint must call `db.consume_register_token` and only
proceed to create the node if it returns `True`. Generate `node_secret`
with `secrets.token_urlsafe(32)`. Record `ip_address` from
`request.client.host`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_node_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/main.py server/app/routers/__init__.py server/app/routers/node_api.py server/app/routers/admin_api.py server/tests/conftest.py server/tests/helpers.py server/tests/test_node_api.py
git commit -m "feat: add node registration API with single-use tokens"
```

---

### Task 6: Node sync API (desired-state + report)

**Files:**
- Modify: `server/app/routers/node_api.py`, `server/tests/helpers.py`
  (add `register_node`, `create_rule_direct`)
- Test: `server/tests/test_node_api.py` (extend)

**Interfaces:**
- Consumes: `db.list_rules`, `db.touch_node_last_seen`,
  `db.update_rule_stats` (Task 1), `auth.verify_node_secret` (Task 4),
  `app.state.db_conn` (Task 5).
- Produces (added to `server/tests/helpers.py`, reused by every later
  task's tests — do not redefine these elsewhere):
  - `register_node(client, name: str) -> tuple[int, str]` — POSTs a
    fresh register-token then `/api/register`, returns `(node_id,
    node_secret)`.
  - `create_rule_direct(app, node_id: int, listen_port: int, target_host: str, target_port: int, username_template: str = "u", password_template: str = "p", enabled: int = 1) -> int`
    — calls `db.create_rule`/`db.update_rule` directly against
    `app.state.db_conn`, returns the new `rule_id`.
- Produces:
  - `GET /api/nodes/{node_id}/desired-state` header
    `Authorization: Bearer <node_secret>` → `{"rules": [{"rule_id": int,
    "listen_port": int, "target_host": str, "target_port": int}, ...]}`
    containing only `enabled == 1` rules for that node; also touches
    `last_seen_at`. Wrong/missing secret → 401.
  - `POST /api/nodes/{node_id}/report` same auth, body
    `{"rule_stats": [{"rule_id": int, "bytes_in": int, "bytes_out": int,
    "conn_count": int, "rate_bps": float}, ...]}` → 204; writes each
    entry via `db.update_rule_stats` and touches `last_seen_at`.

- [ ] **Step 1: Write failing tests**

```python
def test_desired_state_returns_only_enabled_rules(client):
    node_id, secret = register_node(client, "n1")
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    disabled_id = create_rule_direct(client.app, node_id, 7979, "up2.example.com", 10001, enabled=0)
    resp = client.get(f"/api/nodes/{node_id}/desired-state",
                       headers={"Authorization": f"Bearer {secret}"})
    rule_ids = {r["rule_id"] for r in resp.json()["rules"]}
    assert disabled_id not in rule_ids
    assert resp.status_code == 200

def test_desired_state_rejects_wrong_secret(client):
    node_id, _ = register_node(client, "n1")
    resp = client.get(f"/api/nodes/{node_id}/desired-state",
                       headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401

def test_report_updates_stats_and_last_seen(client):
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    resp = client.post(f"/api/nodes/{node_id}/report",
                        headers={"Authorization": f"Bearer {secret}"},
                        json={"rule_stats": [{"rule_id": rule_id, "bytes_in": 10,
                                               "bytes_out": 20, "conn_count": 1, "rate_bps": 2.0}]})
    assert resp.status_code == 204
```

(`register_node` and `create_rule_direct` live in `server/tests/helpers.py`, as described above.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_node_api.py -v`
Expected: FAIL on the new tests.

- [ ] **Step 3: Implement the two routes in `server/app/routers/node_api.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_node_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/routers/node_api.py server/tests/helpers.py server/tests/test_node_api.py
git commit -m "feat: add node desired-state and stats report endpoints"
```

---

### Task 7: Rules admin API

**Files:**
- Modify: `server/app/routers/admin_api.py`
- Test: `server/tests/test_admin_api.py`

**Interfaces:**
- Consumes: `db.create_rule`, `db.update_rule`, `db.delete_rule`,
  `db.list_rules`, `db.get_rule` (Task 1), `app.state.cache` (the shared
  `ProxyCache` instance `main.py` creates in Task 5 — reach it in a
  route as `request.app.state.cache`, so each route needs a `Request`
  parameter), `auth.verify_session_token` (Task 4), `register_node`,
  `create_rule_direct` (Task 6, from `server/tests/helpers.py`),
  `admin_cookie` (Task 5, from `server/tests/helpers.py`).
- Produces:
  - `POST /admin/api/nodes/{node_id}/rules` body `{"listen_port": int,
    "target_host": str, "target_port": int, "username_template": str,
    "password_template": str}` → 201 + created rule dict. Validates
    `1 <= listen_port <= 65535`, `1 <= target_port <= 65535`,
    non-empty `target_host`; invalid → 422. Calls `cache.refresh()`
    before returning.
  - `GET /admin/api/nodes/{node_id}/rules` → list of rule dicts.
  - `PATCH /admin/api/rules/{rule_id}` body with any subset of
    `{listen_port, target_host, target_port, username_template,
    password_template, enabled}` → updated rule dict; calls
    `cache.refresh()`.
  - `DELETE /admin/api/rules/{rule_id}` → 204; calls `cache.refresh()`.
  - All four require a valid admin session cookie → 401 otherwise.

- [ ] **Step 1: Write failing tests**

```python
def test_create_rule_validates_ports(client):
    node_id = register_node(client, "n1")[0]
    resp = client.post(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client),
                        json={"listen_port": 70000, "target_host": "up.example.com",
                              "target_port": 10000, "username_template": "u",
                              "password_template": "p"})
    assert resp.status_code == 422

def test_create_then_get_rule(client):
    node_id = register_node(client, "n1")[0]
    resp = client.post(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client),
                        json={"listen_port": 7878, "target_host": "up.example.com",
                              "target_port": 10000, "username_template": "u",
                              "password_template": "p"})
    assert resp.status_code == 201
    rule_id = resp.json()["id"]
    resp2 = client.get(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client))
    assert rule_id in [r["id"] for r in resp2.json()]

def test_patch_rule_disables_it(client):
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    resp = client.patch(f"/admin/api/rules/{rule_id}", cookies=admin_cookie(client),
                         json={"enabled": False})
    assert resp.status_code == 200 and resp.json()["enabled"] in (0, False)

def test_delete_rule(client):
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    resp = client.delete(f"/admin/api/rules/{rule_id}", cookies=admin_cookie(client))
    assert resp.status_code == 204

def test_rules_api_requires_admin(client):
    node_id = register_node(client, "n1")[0]
    resp = client.get(f"/admin/api/nodes/{node_id}/rules")  # no cookie
    assert resp.status_code == 401
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_admin_api.py -v`
Expected: FAIL (routes not found).

- [ ] **Step 3: Implement the four routes in `server/app/routers/admin_api.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_admin_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/routers/admin_api.py server/tests/test_admin_api.py
git commit -m "feat: add rules admin CRUD API with cache invalidation"
```

---

### Task 8: ApiKey admin API and `get_proxies` public endpoint

**Files:**
- Modify: `server/app/routers/admin_api.py`
- Create: `server/app/routers/public_api.py`
- Modify: `server/app/main.py` (include `public_api.router`),
  `server/tests/helpers.py` (add `create_apikey_direct`,
  `revoke_apikey_direct`, `age_node_past_threshold`)
- Test: `server/tests/test_admin_api.py` (extend), `server/tests/test_public_api.py`

**Interfaces:**
- Consumes: `db.create_apikey`, `db.list_apikeys`, `db.revoke_apikey`,
  `db.touch_node_last_seen` (Task 1), `cache.get_active_entries`,
  `cache.get_valid_apikeys` (Task 3), `credentials.render_template`
  (Task 2), `register_node`, `create_rule_direct` (Task 6).
- Produces (added to `server/tests/helpers.py`):
  - `create_apikey_direct(app, name: str) -> str` — calls
    `db.create_apikey` against `app.state.db_conn`, returns the key.
  - `revoke_apikey_direct(app, key: str) -> None`
  - `age_node_past_threshold(app, node_id: int) -> None` — sets that
    node's `last_seen_at` via `db.touch_node_last_seen` to a timestamp
    older than `config.ONLINE_THRESHOLD_SECONDS` before the real
    current time.
- Also produces:
  - `POST /admin/api/apikeys` body `{"name": str}` (admin auth) → 201
    `{"key": str, "name": str}`. Key generated with
    `secrets.token_urlsafe(24)`.
  - `GET /admin/api/apikeys` (admin auth) → list.
  - `DELETE /admin/api/apikeys/{key}` (admin auth) → 204, calls
    `cache.refresh()`.
  - `GET /api/get_proxies` header `X-Api-Key: <key>` → 200
    `{"proxy": "user:pass@ip:port"}` chosen by round-robin across
    `cache.get_active_entries()`, with `username`/`password` rendered
    fresh via `credentials.render_template` on every call. Missing/
    invalid/revoked key (checked against `cache.get_valid_apikeys()`)
    → 401. No active entries → 503.

- [ ] **Step 1: Write failing tests**

```python
# test_admin_api.py additions
def test_create_and_revoke_apikey(client):
    resp = client.post("/admin/api/apikeys", cookies=admin_cookie(client), json={"name": "demo"})
    assert resp.status_code == 201
    key = resp.json()["key"]
    resp2 = client.delete(f"/admin/api/apikeys/{key}", cookies=admin_cookie(client))
    assert resp2.status_code == 204
```

```python
# test_public_api.py
def test_get_proxies_rejects_missing_key(client):
    resp = client.get("/api/get_proxies")
    assert resp.status_code == 401

def test_get_proxies_rejects_revoked_key(client):
    key = create_apikey_direct(client.app, "demo")
    revoke_apikey_direct(client.app, key)
    resp = client.get("/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 401

def test_get_proxies_excludes_offline_node(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    # node never reports again -> last_seen_at stays at registration time,
    # test advances the cache's now_fn past ONLINE_THRESHOLD_SECONDS
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    age_node_past_threshold(client.app, node_id)
    client.app.state.cache.refresh()
    resp = client.get("/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 503

def test_get_proxies_returns_expected_shape(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                        username_template="u", password_template="p", enabled=1)
    client.app.state.cache.refresh()
    resp = client.get("/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 200
    assert re.fullmatch(r"u:p@[\d\.]+:7878", resp.json()["proxy"])

def test_get_proxies_renders_placeholder_fresh_each_call(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                        username_template="user_{session}", password_template="p", enabled=1)
    client.app.state.cache.refresh()
    results = {client.get("/api/get_proxies", headers={"X-Api-Key": key}).json()["proxy"]
               for _ in range(10)}
    assert len(results) > 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_admin_api.py server/tests/test_public_api.py -v`
Expected: FAIL (routes not found).

- [ ] **Step 3: Implement apikey routes and `get_proxies` in the respective files**

Round-robin: a module-level `itertools.count()`-backed index modulo
`len(entries)` is sufficient; exact algorithm is left to you (noted in
the spec as not needing weighting).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_admin_api.py server/tests/test_public_api.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/routers/admin_api.py server/app/routers/public_api.py server/app/main.py server/tests/helpers.py server/tests/test_admin_api.py server/tests/test_public_api.py
git commit -m "feat: add apikey management and get_proxies public API"
```

---

### Task 9: Admin dashboard (login, nodes, rules, apikeys pages)

**Files:**
- Create: `server/app/routers/dashboard.py`, `server/app/templates/base.html`,
  `server/app/templates/login.html`, `server/app/templates/nodes.html`,
  `server/app/templates/node_detail.html`, `server/app/templates/apikeys.html`
- Modify: `server/app/main.py` (include `dashboard.router`, mount Jinja2)
- Test: `server/tests/test_dashboard.py`

**Interfaces:**
- Consumes: everything from Tasks 1, 3, 4, 7, 8 (calls the same `db.*`
  functions and `cache.refresh()` directly; does not re-implement
  business logic, only renders HTML); `ADMIN_PASSWORD`, `register_node`,
  `create_rule_direct` (Task 6, from `server/tests/helpers.py`).
- Produces:
  - `GET /admin/login`, `POST /admin/login` (sets session cookie via
    `auth.create_session_token`), `GET /admin/logout`
  - `GET /admin/` → redirect to `/admin/nodes`
  - `GET /admin/nodes` → node list + "add node" action that calls the
    Task 5 register-token endpoint server-side and renders the raw
    `token` and `expires_at` it returns for the admin to copy. (Task 15
    later upgrades this same page to render a full ready-to-paste
    install command once the register-token response grows an
    `install_command` field — that is Task 15's change, not this one.)
  - `GET /admin/nodes/{node_id}` → rule table for that node with
    htmx-powered add/enable-disable/delete controls, each hitting the
    Task 7 admin API routes directly (`hx-post`, `hx-patch`, `hx-delete`
    with `hx-target` re-fetching `/admin/nodes/{node_id}` fragment) and
    a stats column reading `db.get_rule_stats`.
  - `GET /admin/apikeys` → apikey list + create/revoke controls hitting
    Task 8's admin API routes.
  - All `/admin/*` pages except `/admin/login` require a valid session
    cookie, redirecting to `/admin/login` otherwise.

- [ ] **Step 1: Write failing tests**

```python
def test_dashboard_redirects_unauthenticated(client):
    resp = client.get("/admin/nodes", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/admin/login" in resp.headers["location"]

def test_login_sets_cookie_and_allows_access(client):
    resp = client.post("/admin/login", data={"username": "admin", "password": ADMIN_PASSWORD})
    assert resp.status_code in (302, 303)
    resp2 = client.get("/admin/nodes")
    assert resp2.status_code == 200

def test_nodes_page_shows_new_token(client):
    client.post("/admin/login", data={"username": "admin", "password": ADMIN_PASSWORD})
    resp = client.post("/admin/nodes/add")  # or whatever route triggers token creation
    assert "token" in resp.text.lower()

def test_node_detail_shows_created_rule(client):
    client.post("/admin/login", data={"username": "admin", "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    resp = client.get(f"/admin/nodes/{node_id}")
    assert "7878" in resp.text and "up.example.com" in resp.text
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_dashboard.py -v`
Expected: FAIL (routes/templates not found).

- [ ] **Step 3: Implement `dashboard.py` and the five templates**

Templates extend `base.html`; keep styling minimal (plain CSS, no
build step). Use htmx via a CDN `<script>` tag in `base.html`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_dashboard.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/routers/dashboard.py server/app/templates server/app/main.py server/tests/test_dashboard.py
git commit -m "feat: add admin dashboard (login, nodes, rules, apikeys)"
```

---

### Task 10: gost runtime API client (agent side)

**Files:**
- Create: `agent/gost_agent/__init__.py`, `agent/gost_agent/gost_client.py`
- Test: `agent/tests/test_gost_client.py`

**Interfaces:**
- Produces:
  - `class GostClient:`
    - `__init__(self, api_base_url: str)`
    - `list_services(self) -> list[dict]` — each dict has at least
      `{"name": str}`
    - `add_service(self, name: str, listen_port: int, target_host: str, target_port: int) -> None`
    - `remove_service(self, name: str) -> None`
    - `get_metrics(self) -> dict[str, dict]` — `{service_name: {"bytes_in": int, "bytes_out": int, "conn_count": int}}`, parsed from gost's Prometheus-format metrics text.

**Note:** gost v3's exact runtime-API request/response JSON shape and
metrics label names must be confirmed against the specific `gost`
version pinned in Task 14 (check `gost -V` and the version's own API
docs) before finalizing the request bodies below — do not assume this
plan's guessed field names are correct without checking. Tests in this
task run against a local stub HTTP server built with `http.server` (or
equivalent) that mimics the *shape* this client expects, so the client's
logic is verified independently of gost's exact wire format; re-verify
the stub's shape matches real gost before Task 16's integration test.

- [ ] **Step 1: Write failing tests**

```python
def test_list_services_parses_response(stub_gost_server):
    stub_gost_server.set_services_response([{"name": "rule-1"}])
    client = GostClient(stub_gost_server.url)
    assert client.list_services() == [{"name": "rule-1"}]

def test_add_service_sends_expected_payload(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.add_service("rule-1", 7878, "up.example.com", 10000)
    assert stub_gost_server.last_add_request == {
        "name": "rule-1", "listen_port": 7878,
        "target_host": "up.example.com", "target_port": 10000}

def test_remove_service_calls_delete(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.remove_service("rule-1")
    assert stub_gost_server.last_removed_name == "rule-1"

def test_get_metrics_parses_prometheus_text(stub_gost_server):
    stub_gost_server.set_metrics_text(
        'gost_service_transfer_bytes_total{service="rule-1",direction="in"} 100\n'
        'gost_service_transfer_bytes_total{service="rule-1",direction="out"} 200\n'
    )
    client = GostClient(stub_gost_server.url)
    metrics = client.get_metrics()
    assert metrics["rule-1"]["bytes_in"] == 100
    assert metrics["rule-1"]["bytes_out"] == 200
```

(`stub_gost_server` is a pytest fixture in this test file: a small
`http.server.HTTPServer` subclass run on a background thread, bound to
`127.0.0.1:0`, recording requests and serving configurable canned
responses.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest agent/tests/test_gost_client.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `GostClient` in `agent/gost_agent/gost_client.py`**

Use stdlib `urllib.request` only (no third-party HTTP library — keeps
the agent dependency-free so the install script never needs `pip
install`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest agent/tests/test_gost_client.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent/gost_agent/__init__.py agent/gost_agent/gost_client.py agent/tests/test_gost_client.py
git commit -m "feat: add gost runtime API client for the node agent"
```

---

### Task 11: Central server client (agent side)

**Files:**
- Create: `agent/gost_agent/central_client.py`
- Test: `agent/tests/test_central_client.py`

**Interfaces:**
- Produces:
  - `class CentralClient:`
    - `__init__(self, base_url: str, node_id: int | None = None, node_secret: str | None = None)`
    - `register(self, token: str, name: str) -> tuple[int, str]` — POSTs
      `/api/register`, sets `self.node_id`/`self.node_secret`, returns
      them.
    - `fetch_desired_state(self) -> list[dict]` — GETs
      `/api/nodes/{node_id}/desired-state` with
      `Authorization: Bearer {node_secret}`, returns the `"rules"` list.
    - `report(self, rule_stats: list[dict]) -> None` — POSTs
      `/api/nodes/{node_id}/report` with the same auth header.
  - Raises `CentralClientError(Exception)` on any non-2xx response or
    network error, carrying the original message.

- [ ] **Step 1: Write failing tests**

```python
def test_register_sets_node_id_and_secret(stub_central_server):
    stub_central_server.set_register_response({"node_id": 42, "node_secret": "abc"})
    client = CentralClient(stub_central_server.url)
    node_id, secret = client.register("tok", "n1")
    assert (node_id, secret) == (42, "abc")
    assert client.node_id == 42 and client.node_secret == "abc"

def test_fetch_desired_state_sends_bearer_header(stub_central_server):
    stub_central_server.set_desired_state_response({"rules": [{"rule_id": 1, "listen_port": 7878,
                                                                 "target_host": "up", "target_port": 1}]})
    client = CentralClient(stub_central_server.url, node_id=42, node_secret="abc")
    rules = client.fetch_desired_state()
    assert rules[0]["rule_id"] == 1
    assert stub_central_server.last_auth_header == "Bearer abc"

def test_report_posts_stats(stub_central_server):
    client = CentralClient(stub_central_server.url, node_id=42, node_secret="abc")
    client.report([{"rule_id": 1, "bytes_in": 1, "bytes_out": 2, "conn_count": 1, "rate_bps": 0.1}])
    assert stub_central_server.last_report_body["rule_stats"][0]["rule_id"] == 1

def test_non_2xx_raises(stub_central_server):
    stub_central_server.set_register_status(400)
    client = CentralClient(stub_central_server.url)
    with pytest.raises(CentralClientError):
        client.register("badtoken", "n1")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest agent/tests/test_central_client.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `CentralClient` using stdlib `urllib.request` + `json`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest agent/tests/test_central_client.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent/gost_agent/central_client.py agent/tests/test_central_client.py
git commit -m "feat: add central server client for the node agent"
```

---

### Task 12: Reconciler (desired vs. actual gost state)

**Files:**
- Create: `agent/gost_agent/reconciler.py`
- Test: `agent/tests/test_reconciler.py`

**Interfaces:**
- Consumes: the `rules` shape from `CentralClient.fetch_desired_state`
  (Task 11: `{"rule_id", "listen_port", "target_host", "target_port"}`
  per item) and the `services` shape from `GostClient.list_services`
  (Task 10: `{"name"}` per item).
- Produces:
  - `service_name_for_rule(rule_id: int) -> str` → `f"rule-{rule_id}"`
  - `compute_actions(desired_rules: list[dict], current_services: list[dict]) -> tuple[list[dict], list[str]]`
    returns `(to_add, to_remove_names)`:
    - `to_add`: desired rules whose `service_name_for_rule(rule_id)` is
      not present among `current_services`.
    - `to_remove_names`: service names present in `current_services`
      that start with `"rule-"` and whose rule id is not in
      `desired_rules`. Service names that don't start with `"rule-"`
      are never touched.

- [ ] **Step 1: Write failing tests**

```python
def test_adds_missing_rule():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = []
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired and to_remove == []

def test_no_op_when_already_matching():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == [] and to_remove == []

def test_removes_rule_dropped_from_desired_state():
    desired = []
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == [] and to_remove == ["rule-1"]

def test_leaves_unrelated_service_names_alone():
    desired = []
    current = [{"name": "some-other-service"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_remove == []

def test_mixed_add_and_remove():
    desired = [{"rule_id": 2, "listen_port": 1, "target_host": "up", "target_port": 1}]
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired
    assert to_remove == ["rule-1"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest agent/tests/test_reconciler.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `service_name_for_rule` and `compute_actions` in `agent/gost_agent/reconciler.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest agent/tests/test_reconciler.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent/gost_agent/reconciler.py agent/tests/test_reconciler.py
git commit -m "feat: add reconciler diffing desired rules against live gost services"
```

---

### Task 13: Agent main loop

**Files:**
- Create: `agent/gost_agent/main.py`
- Test: `agent/tests/test_main.py`

**Interfaces:**
- Consumes: `CentralClient` (Task 11), `GostClient` (Task 10),
  `compute_actions`, `service_name_for_rule` (Task 12).
- Produces:
  - `load_or_register(config_path: str, central_url: str, token: str | None, central_factory: Callable[[str], CentralClient] = CentralClient) -> CentralClient`
    — reads `{"node_id", "node_secret"}` JSON from `config_path` if it
    exists, constructing the client via `central_factory(central_url)`
    and setting its `node_id`/`node_secret` from the file; otherwise
    requires `token`, calls `central_factory(central_url).register(token,
    ...)`, writes the result to `config_path` with mode `0600`.
    `central_factory` defaults to the real `CentralClient` class and
    exists only so tests can inject a fake.
  - `run_once(central: CentralClient, gost: GostClient) -> dict` —
    fetches desired state, lists current services, computes actions,
    applies `gost.add_service(...)` for each `to_add` and
    `gost.remove_service(name)` for each `to_remove`, fetches metrics,
    builds a `rule_stats` payload (metrics keyed by service name mapped
    back to `rule_id`), calls `central.report(...)`, and returns
    `{"added": int, "removed": int}`.
  - `run_loop(central: CentralClient, gost: GostClient, iterations: int, sleep_fn: Callable[[int], None], interval_seconds: int) -> None`
    — calls `run_once` `iterations` times (or forever when
    `iterations is None`), catching and logging any exception from a
    single iteration so one failed cycle doesn't kill the loop, calling
    `sleep_fn(interval_seconds)` between iterations.
  - `main() -> None` — reads env vars `GOST_AGENT_CENTRAL_URL`,
    `GOST_AGENT_TOKEN` (optional), `GOST_AGENT_CONFIG_PATH` (default
    `/etc/gost-agent/node.json`), `GOST_AGENT_GOST_API_URL` (default
    `http://127.0.0.1:18080`), `GOST_AGENT_POLL_INTERVAL_SECONDS`
    (default `5`), wires up `load_or_register` + `run_loop(...,
    iterations=None, sleep_fn=time.sleep, ...)`.

- [ ] **Step 1: Write failing tests**

```python
def test_load_or_register_persists_credentials(tmp_path, fake_central):
    path = str(tmp_path / "node.json")
    fake_central.register_returns(7, "secret7")
    client = load_or_register(path, "http://central", token="tok", central_factory=lambda url: fake_central)
    assert client.node_id == 7 and client.node_secret == "secret7"
    assert json.loads(open(path).read()) == {"node_id": 7, "node_secret": "secret7"}

def test_load_or_register_reuses_existing_file(tmp_path):
    path = str(tmp_path / "node.json")
    open(path, "w").write(json.dumps({"node_id": 9, "node_secret": "s9"}))
    client = load_or_register(path, "http://central", token=None)
    assert client.node_id == 9 and client.node_secret == "s9"

def test_run_once_adds_and_removes_and_reports(fake_central, fake_gost):
    fake_central.desired_state = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    fake_gost.services = [{"name": "rule-2"}]
    summary = run_once(fake_central, fake_gost)
    assert summary == {"added": 1, "removed": 1}
    assert fake_gost.added == [("rule-1", 7878, "up", 1)]
    assert fake_gost.removed == ["rule-2"]
    assert fake_central.reported is True

def test_run_loop_survives_iteration_failure(fake_central, fake_gost):
    fake_central.raise_on_fetch_once = True
    sleeps = []
    run_loop(fake_central, fake_gost, iterations=2, sleep_fn=sleeps.append, interval_seconds=5)
    assert sleeps == [5, 5]  # loop completed both iterations despite the first failing
```

(`fake_central` / `fake_gost` are lightweight hand-written test doubles
defined in this test file implementing the same method names as
`CentralClient`/`GostClient`.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest agent/tests/test_main.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `agent/gost_agent/main.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest agent/tests/test_main.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent/gost_agent/main.py agent/tests/test_main.py
git commit -m "feat: add agent main loop tying registration, reconciliation, and reporting together"
```

---

### Task 14: Install script and systemd unit templates

**Files:**
- Create: `install/install.sh`, `install/templates/gost.service`, `install/templates/gost-agent.service`

**Interfaces:**
- Produces: `install/install.sh` accepting `--central-url <url>
  --token <token>`. Steps: verify running as root; `apt-get install -y
  python3 curl tar` only if `python3` is missing (`command -v python3 ||
  apt-get install -y python3`); download the pinned `gost` v3 release
  binary for `linux-amd64` from its GitHub releases URL, `chmod +x`, move
  to `/usr/local/bin/gost`; download the agent bundle from
  `${CENTRAL_URL}/install/agent-bundle.tar.gz` (Task 15) and extract to
  `/opt/gost-agent`; write `/etc/gost-agent/env` with
  `GOST_AGENT_CENTRAL_URL=<url>` and `GOST_AGENT_TOKEN=<token>`
  (`chmod 600`); copy `gost.service`/`gost-agent.service` into
  `/etc/systemd/system/`; `systemctl daemon-reload && systemctl enable
  --now gost.service gost-agent.service`.
  `gost.service` starts `gost` with its runtime API and metrics endpoint
  bound to `127.0.0.1` (exact flags confirmed in Task 10 against the
  pinned gost version). `gost-agent.service` runs
  `/usr/bin/python3 /opt/gost-agent/gost_agent/main.py`,
  `EnvironmentFile=/etc/gost-agent/env`, `Restart=always`.

**Note:** this script needs root and real `apt`/`systemctl`, which are
not available in an automated test sandbox. Verification here is:
`bash -n install/install.sh` (syntax check) plus a manual run on a
disposable Ubuntu 22.04 VM/container, recorded as a manual QA step —
this task does not produce an automated pytest.

- [ ] **Step 1: Write `install/install.sh` and the two systemd unit templates**

- [ ] **Step 2: Syntax-check the script**

Run: `bash -n install/install.sh`
Expected: no output, exit code 0.

- [ ] **Step 3: Manually verify on a disposable Ubuntu 22.04 host/container**

Run the one-liner against a real central server instance with a real
register-token; confirm the node shows up in `/admin/nodes` and a rule
created in the dashboard starts forwarding traffic. Record the result
in the task's commit message or a short note — this is a manual gate,
not an automated one.

- [ ] **Step 4: Commit**

```bash
git add install/install.sh install/templates/gost.service install/templates/gost-agent.service
git commit -m "feat: add one-click install script and systemd unit templates"
```

---

### Task 15: Serve install script and agent bundle from the central server

**Files:**
- Create: `server/app/routers/install_files.py`
- Modify: `server/app/main.py` (include router), `server/app/config.py`
  (add `CENTRAL_URL`/env `GPM_CENTRAL_URL` — this is the sole task that
  adds this constant), `server/app/routers/admin_api.py`
  (register-token response includes `install_command`),
  `server/app/templates/nodes.html` (Task 9's node list page: render
  `install_command` as a copy-paste `<pre>`/`<code>` block instead of
  the raw token now that the field exists)
- Test: `server/tests/test_install_files.py`, `server/tests/test_dashboard.py` (extend)

**Interfaces:**
- Consumes: `config.CENTRAL_URL` (this task).
- Produces:
  - `GET /install/install.sh` → returns the raw contents of
    `install/install.sh` (Task 14) as `text/x-shellscript`.
  - `GET /install/agent-bundle.tar.gz` → returns a tarball of the
    `agent/gost_agent/` directory, built once at process startup into a
    temp file and served via `FileResponse` on every request (not
    rebuilt per request).
  - `POST /admin/api/register-tokens` (Task 5, modified here) response
    becomes `{"token": str, "expires_at": str, "install_command": str}`
    where `install_command` is
    `f"curl -fsSL {CENTRAL_URL}/install/install.sh | sudo bash -s -- --central-url {CENTRAL_URL} --token {token}"`.

- [ ] **Step 1: Write failing tests**

```python
def test_install_sh_served(client):
    resp = client.get("/install/install.sh")
    assert resp.status_code == 200
    assert "apt-get" in resp.text

def test_agent_bundle_served_as_tarball(client):
    resp = client.get("/install/agent-bundle.tar.gz")
    assert resp.status_code == 200
    assert resp.headers["content-type"] in ("application/gzip", "application/x-gzip")

def test_register_token_response_includes_install_command(client, monkeypatch):
    monkeypatch.setattr(config, "CENTRAL_URL", "http://1.2.3.4:8000")
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    assert "curl -fsSL http://1.2.3.4:8000/install/install.sh" in resp.json()["install_command"]
```

```python
# test_dashboard.py addition
def test_nodes_page_shows_install_command(client, monkeypatch):
    monkeypatch.setattr(config, "CENTRAL_URL", "http://1.2.3.4:8000")
    client.post("/admin/login", data={"username": "admin", "password": ADMIN_PASSWORD})
    resp = client.post("/admin/nodes/add")
    assert "curl -fsSL http://1.2.3.4:8000/install/install.sh" in resp.text
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/tests/test_install_files.py server/tests/test_dashboard.py -v`
Expected: FAIL (route not found / template still shows raw token).

- [ ] **Step 3: Implement `install_files.py`; update `admin_api.py`'s register-token response; update `nodes.html`**

Build the tarball once at app startup (e.g. in a FastAPI startup event)
with `tarfile`, writing to a path under the system temp directory.
Update `nodes.html` to render the new `install_command` field in a
`<pre>`/`<code>` block.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/tests/test_install_files.py server/tests/test_dashboard.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/app/routers/install_files.py server/app/routers/admin_api.py server/app/main.py server/app/config.py server/app/templates/nodes.html server/tests/test_install_files.py server/tests/test_dashboard.py
git commit -m "feat: serve install script and agent bundle; add install command to register-token response"
```

---

### Task 16: End-to-end integration test

**Files:**
- Create: `server/tests/test_integration_e2e.py`

**Interfaces:**
- Consumes: the full central server app (Tasks 1–9, 15) run as a real
  HTTP server via `uvicorn` in a background thread bound to
  `127.0.0.1:<free-port>`; `CentralClient` (Task 11) pointed at that
  real address; `run_once` (Task 13) with a hand-written stub
  `GostClient`-shaped double (not the real `gost_client.py`, since there
  is no real `gost` binary in the test environment).

- [ ] **Step 1: Write the failing end-to-end test**

```python
def test_full_lifecycle(live_server, stub_gost):
    base_url = live_server.url
    admin = AdminHttpHelper(base_url)  # small wrapper using requests/urllib + cookie jar
    admin.login()
    key = admin.create_apikey("demo")["key"]
    token = admin.create_register_token()["token"]

    central = CentralClient(base_url)
    node_id, secret = central.register(token, "n1")

    rule = admin.create_rule(node_id, listen_port=7878, target_host="up.example.com",
                              target_port=10000, username_template="u", password_template="p")

    summary = run_once(central, stub_gost)
    assert summary["added"] == 1
    assert stub_gost.added == [("rule-%d" % rule["id"], 7878, "up.example.com", 10000)]

    time.sleep(2.5)  # allow the server's background cache refresh to pick up the new rule
    proxy = requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key}).json()["proxy"]
    assert re.fullmatch(r"u:p@[\d\.]+:7878", proxy)

    admin.delete_rule(rule["id"])
    summary2 = run_once(central, stub_gost)
    assert summary2["removed"] == 1
    assert stub_gost.removed == ["rule-%d" % rule["id"]]

    time.sleep(2.5)
    resp = requests.get(f"{base_url}/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 503
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `pytest server/tests/test_integration_e2e.py -v`
Expected: FAIL (helpers/fixtures not yet written, or an assertion fails
against the real wired-up app).

- [ ] **Step 3: Implement the `live_server` fixture, `stub_gost` fixture, and `AdminHttpHelper`**

`live_server` starts `uvicorn.Server` in a daemon thread against a temp
DB and `config.CACHE_REFRESH_SECONDS` left at its default, yielding an
object with `.url`, and shuts it down after the test.

- [ ] **Step 4: Run the test to verify it passes**

Run: `pytest server/tests/test_integration_e2e.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/tests/test_integration_e2e.py
git commit -m "test: add end-to-end integration test covering register, rule lifecycle, and get_proxies"
```
