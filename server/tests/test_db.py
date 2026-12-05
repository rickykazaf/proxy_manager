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


def test_accumulate_hourly_traffic_adds_across_calls(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 100, 200)
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 50, 25)
    totals = db.get_daily_traffic_totals(conn, "2026-01-01")
    assert totals == {"bytes_in": 150, "bytes_out": 225}


def test_get_daily_traffic_totals_sums_only_matching_day(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 100, 200)
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-02T00", 999, 999)
    assert db.get_daily_traffic_totals(conn, "2026-01-01") == {"bytes_in": 100, "bytes_out": 200}


def test_get_daily_traffic_totals_can_scope_to_one_node(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_a = db.create_node(conn, "a", "1.2.3.4", "s1")
    node_b = db.create_node(conn, "b", "1.2.3.5", "s2")
    rule_a = db.create_rule(conn, node_a, 7878, "up.example.com", 10000, "u", "p")
    rule_b = db.create_rule(conn, node_b, 7879, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_a, "2026-01-01T09", 10, 20)
    db.accumulate_hourly_traffic(conn, rule_b, "2026-01-01T09", 100, 200)
    assert db.get_daily_traffic_totals(conn, "2026-01-01", node_id=node_a) == {"bytes_in": 10, "bytes_out": 20}
    assert db.get_daily_traffic_totals(conn, "2026-01-01") == {"bytes_in": 110, "bytes_out": 220}


def test_get_lifetime_traffic_totals_survives_rule_stats_reset(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 500, 700)
    # rule_stats holds gost's raw per-service counter, which resets to 0
    # whenever the service is removed/re-added (a rule edit, a toggle, or
    # the node's gost process restarting) -- lifetime totals must be read
    # from the accumulated hourly table instead, so they don't shrink.
    db.update_rule_stats(conn, rule_id, 5, 7, 1, 0.0, "2026-01-01T10:00:00")
    assert db.get_lifetime_traffic_totals(conn) == {"bytes_in": 500, "bytes_out": 700}


def test_get_lifetime_traffic_totals_can_scope_to_one_node(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_a = db.create_node(conn, "a", "1.2.3.4", "s1")
    node_b = db.create_node(conn, "b", "1.2.3.5", "s2")
    rule_a = db.create_rule(conn, node_a, 7878, "up.example.com", 10000, "u", "p")
    rule_b = db.create_rule(conn, node_b, 7879, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_a, "2026-01-01T09", 10, 20)
    db.accumulate_hourly_traffic(conn, rule_b, "2026-01-01T09", 100, 200)
    assert db.get_lifetime_traffic_totals(conn, node_id=node_a) == {"bytes_in": 10, "bytes_out": 20}
    assert db.get_lifetime_traffic_totals(conn) == {"bytes_in": 110, "bytes_out": 220}


def test_get_hourly_traffic_breakdown_is_zero_filled_for_all_24_hours(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 100, 200)
    breakdown = db.get_hourly_traffic_breakdown(conn, "2026-01-01")
    assert len(breakdown) == 24
    assert [b["hour"] for b in breakdown] == list(range(24))
    assert breakdown[9] == {"hour": 9, "bytes_in": 100, "bytes_out": 200}
    assert breakdown[0] == {"hour": 0, "bytes_in": 0, "bytes_out": 0}


def test_delete_node_removes_hourly_traffic_rows(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "s")
    rule_id = db.create_rule(conn, node_id, 7878, "up.example.com", 10000, "u", "p")
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 100, 200)
    db.delete_node(conn, node_id)
    assert db.get_daily_traffic_totals(conn, "2026-01-01") == {"bytes_in": 0, "bytes_out": 0}


def _template_items(n=3):
    return [
        {"listen_port": 8000 + i, "target_host": "up.example.com", "target_port": 10000 + i,
         "username_template": "u", "password_template": "p"}
        for i in range(n)
    ]


def test_create_and_list_rule_template(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    template_id = db.create_rule_template(conn, "preset-a", _template_items(3))
    templates = db.list_rule_templates(conn)
    assert len(templates) == 1
    assert templates[0]["id"] == template_id
    assert templates[0]["name"] == "preset-a"
    assert len(templates[0]["items"]) == 3
    assert templates[0]["items"][0]["listen_port"] == 8000


def test_get_rule_template_returns_none_when_missing(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    assert db.get_rule_template(conn, 999) is None


def test_delete_rule_template_removes_items_too(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    template_id = db.create_rule_template(conn, "preset-a", _template_items(3))
    assert db.delete_rule_template(conn, template_id) is True
    assert db.get_rule_template(conn, template_id) is None
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM rule_template_items WHERE template_id = ?", (template_id,))
    assert cursor.fetchone()[0] == 0


def test_delete_rule_template_returns_false_when_missing(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    assert db.delete_rule_template(conn, 999) is False
