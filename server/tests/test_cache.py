from datetime import datetime, timedelta

from server.app import db
from server.app.cache import CacheEntry, ProxyCache


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def test_refresh_includes_online_enabled_rule(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000, _iso(now))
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
    db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000, _iso(now))
    cache.refresh()
    assert len(cache.get_active_entries()) == 1
    db.delete_rule(conn, rule_id)
    cache.refresh()
    assert cache.get_active_entries() == []


def test_refresh_excludes_rule_never_confirmed_by_agent(tmp_path):
    """Node is online, rule enabled -- but the agent never confirmed the
    rule is running in gost (e.g. its add_service failed). Must not serve."""
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []


def test_refresh_excludes_stale_confirmation(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000,
                            _iso(now - timedelta(seconds=999)))
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []


def test_config_change_clears_confirmation(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    db.touch_node_last_seen(conn, node_id, _iso(now))
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000, _iso(now))
    db.update_rule(conn, rule_id, listen_port=7979)
    cache = ProxyCache(str(tmp_path / "t.db"), now_fn=lambda: now)
    cache.refresh()
    assert cache.get_active_entries() == []
    # A confirmation for the OLD config must not re-activate it...
    assert db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000, _iso(now)) is False
    # ...only one matching the new config does.
    assert db.confirm_rule_applied(conn, node_id, rule_id, 7979, "up.example.com", 10000, _iso(now)) is True
    cache.refresh()
    assert [e.listen_port for e in cache.get_active_entries()] == [7979]


def test_non_config_update_keeps_confirmation(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    now = datetime(2026, 1, 1, 12, 0, 0)
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.confirm_rule_applied(conn, node_id, rule_id, 7878, "up.example.com", 10000, _iso(now))
    db.update_rule(conn, rule_id, username_template="other", listen_port=7878)
    assert db.get_rule(conn, rule_id)["confirmed_at"] == _iso(now)


def test_init_db_migrates_old_rules_table(tmp_path):
    path = str(tmp_path / "old.db")
    conn = db.get_connection(path)
    conn.execute("""CREATE TABLE rules (id INTEGER PRIMARY KEY, node_id INTEGER,
                    listen_port INTEGER, target_host TEXT, target_port INTEGER,
                    username_template TEXT, password_template TEXT,
                    enabled INTEGER DEFAULT 1, created_at TEXT)""")
    conn.commit()
    db.init_db(conn)
    db.init_db(conn)  # idempotent
    cols = {row[1] for row in conn.execute("PRAGMA table_info(rules)")}
    assert "confirmed_at" in cols


def test_valid_apikeys(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    db.create_apikey(conn, "k1", "demo")
    cache = ProxyCache(str(tmp_path / "t.db"))
    cache.refresh()
    assert cache.get_valid_apikeys() == {"k1"}
    db.revoke_apikey(conn, "k1")
    cache.refresh()
    assert cache.get_valid_apikeys() == set()
