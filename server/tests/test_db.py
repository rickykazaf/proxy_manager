import sys
sys.path.insert(0, '/E/global_proxy_manager/.worktrees/gost-proxy-manager')

import pytest
from server.app import db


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
