import importlib
import sys
import time
from datetime import datetime

from fastapi.testclient import TestClient

from server.app import db
from server.tests.helpers import admin_cookie, create_rule_direct, register_node


def test_register_with_valid_token(client):
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    token = resp.json()["token"]
    resp2 = client.post("/api/register", json={"token": token, "name": "node-a"})
    assert resp2.status_code == 200
    body = resp2.json()
    assert "node_id" in body and "node_secret" in body


def test_register_stamps_last_seen_at_immediately(client):
    """A freshly registered node must be immediately "online" (non-null,
    recent `last_seen_at`), not just discoverable after its first real
    `/desired-state` poll. Calls `/api/register` directly (bypassing the
    `register_node` test helper's patching) so this exercises exactly what
    production code does on registration.
    """
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    token = resp.json()["token"]
    resp2 = client.post("/api/register", json={"token": token, "name": "node-a"})
    node_id = resp2.json()["node_id"]

    node = db.get_node(client.app.state.db_conn, node_id)
    assert node["last_seen_at"] is not None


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


def test_background_cache_refresh_loop_picks_up_new_rule_without_manual_refresh(
    tmp_path, monkeypatch
):
    """Prove `main.py`'s startup-scheduled background loop actually runs.

    This does not use the shared `client` fixture: that fixture's app is
    built under the default `config.CACHE_REFRESH_SECONDS` (2s), too slow
    for a snappy test, and `GPM_CACHE_REFRESH_SECONDS` can't be set to a
    sub-second value via env var since `config.py` casts it with `int()`.
    Instead, monkeypatch the `config.CACHE_REFRESH_SECONDS` attribute
    directly (bypassing that int cast) before importing `main`, since
    `main.py`'s background loop reads `config.CACHE_REFRESH_SECONDS` fresh
    on every iteration -- not a value captured once at import time.
    """
    db_path = tmp_path / "gpm.db"
    monkeypatch.setenv("GPM_DB_PATH", str(db_path))
    monkeypatch.setenv("GPM_ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("GPM_ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.setenv("GPM_SECRET_KEY", "test-secret-key")

    for mod_name in list(sys.modules):
        if mod_name == "server.app" or mod_name.startswith("server.app."):
            del sys.modules[mod_name]

    config = importlib.import_module("server.app.config")
    monkeypatch.setattr(config, "CACHE_REFRESH_SECONDS", 0.05)

    main = importlib.import_module("server.app.main")

    with TestClient(main.app) as test_client:
        conn = test_client.app.state.db_conn
        node_id = db.create_node(conn, "bg-node", "127.0.0.1", "secret")
        db.touch_node_last_seen(conn, node_id, datetime.utcnow().isoformat())
        rule_id = db.create_rule(conn, node_id, 7979, "up.example.com", 10000, "u", "p")
        db.confirm_rule_applied(conn, node_id, rule_id, 7979, "up.example.com", 10000,
                                datetime.utcnow().isoformat())

        # Give the background loop (sleeping 0.05s between refreshes) a
        # few cycles to pick this up on its own -- no manual
        # `.refresh()` call here.
        time.sleep(0.3)

        active_rule_ids = {e.rule_id for e in test_client.app.state.cache.get_active_entries()}
        assert rule_id in active_rule_ids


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


def _report(client, node_id, secret, entries):
    return client.post(f"/api/nodes/{node_id}/report",
                       headers={"Authorization": f"Bearer {secret}"},
                       json={"rule_stats": entries})


def test_desired_state_poll_does_not_count_as_heartbeat(client):
    """Polling happens before the agent talks to gost, so it must not make
    the node look online -- only /report does."""
    node_id, secret = register_node(client, "n1")
    conn = client.app.state.db_conn
    db.touch_node_last_seen(conn, node_id, "2000-01-01T00:00:00")
    client.get(f"/api/nodes/{node_id}/desired-state",
               headers={"Authorization": f"Bearer {secret}"})
    assert db.get_node(conn, node_id)["last_seen_at"] == "2000-01-01T00:00:00"
    _report(client, node_id, secret, [])
    assert db.get_node(conn, node_id)["last_seen_at"] > "2000-01-01T00:00:00"


def test_report_applied_false_does_not_make_rule_servable(client):
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    resp = _report(client, node_id, secret, [{
        "rule_id": rule_id, "bytes_in": 0, "bytes_out": 0, "conn_count": 0, "rate_bps": 0.0,
        "applied": False, "listen_port": 7878, "target_host": "up.example.com",
        "target_port": 10000}])
    assert resp.status_code == 204
    assert db.get_rule(client.app.state.db_conn, rule_id)["confirmed_at"] is None
    client.app.state.cache.refresh()
    assert client.app.state.cache.get_active_entries() == []


def test_report_applied_true_confirms_matching_rule(client):
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    _report(client, node_id, secret, [{
        "rule_id": rule_id, "applied": True, "listen_port": 7878,
        "target_host": "up.example.com", "target_port": 10000}])
    client.app.state.cache.refresh()
    assert [e.rule_id for e in client.app.state.cache.get_active_entries()] == [rule_id]


def test_report_applied_with_stale_config_does_not_confirm(client):
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    _report(client, node_id, secret, [{
        "rule_id": rule_id, "applied": True, "listen_port": 1111,
        "target_host": "up.example.com", "target_port": 10000}])
    assert db.get_rule(client.app.state.db_conn, rule_id)["confirmed_at"] is None


def test_node_cannot_confirm_or_report_another_nodes_rule(client):
    node_a, _ = register_node(client, "a")
    node_b, secret_b = register_node(client, "b")
    rule_a = create_rule_direct(client.app, node_a, 7878, "up.example.com", 10000)
    _report(client, node_b, secret_b, [{
        "rule_id": rule_a, "bytes_in": 5, "bytes_out": 5, "conn_count": 1, "rate_bps": 1.0,
        "applied": True, "listen_port": 7878, "target_host": "up.example.com",
        "target_port": 10000}])
    conn = client.app.state.db_conn
    assert db.get_rule(conn, rule_a)["confirmed_at"] is None
    assert db.get_rule_stats(conn, rule_a) is None


def test_report_without_counters_keeps_previous_stats(client):
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    _report(client, node_id, secret, [{"rule_id": rule_id, "bytes_in": 10, "bytes_out": 20,
                                       "conn_count": 1, "rate_bps": 2.0}])
    _report(client, node_id, secret, [{"rule_id": rule_id, "applied": True, "listen_port": 7878,
                                       "target_host": "up.example.com", "target_port": 10000}])
    stats = db.get_rule_stats(client.app.state.db_conn, rule_id)
    assert (stats["bytes_in"], stats["bytes_out"]) == (10, 20)


def test_report_counter_reset_uses_current_reading_as_the_delta(client):
    """A lower counter than last time means gost's own counter reset (the
    service got removed/re-added, or the node restarted) -- the current
    reading is this interval's whole delta, not a negative diff clamped
    to 0 (which would silently drop that interval's real traffic)."""
    node_id, secret = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    # First report ever for this rule has no baseline to diff against, so
    # nothing is accumulated yet -- same "no previous sample" rule as
    # RateTracker's first-cycle 0.0. This just establishes the baseline.
    _report(client, node_id, secret, [{"rule_id": rule_id, "bytes_in": 5000, "bytes_out": 7000,
                                       "conn_count": 1, "rate_bps": 2.0}])
    _report(client, node_id, secret, [{"rule_id": rule_id, "bytes_in": 5200, "bytes_out": 7300,
                                       "conn_count": 1, "rate_bps": 2.0}])
    # Counter reset: new reading is smaller than the stored previous one.
    _report(client, node_id, secret, [{"rule_id": rule_id, "bytes_in": 300, "bytes_out": 400,
                                       "conn_count": 1, "rate_bps": 2.0}])
    totals = db.get_lifetime_traffic_totals(client.app.state.db_conn)
    # 200/300 from the real pre-reset delta, plus 300/400 taken whole as
    # the post-reset delta -- never a negative number silently dropped.
    assert totals == {"bytes_in": 500, "bytes_out": 700}
