import importlib

from server.tests.helpers import (
    ADMIN_PASSWORD,
    admin_cookie,
    create_rule_direct,
    register_node,
)

# NOTE: `conftest.py`'s `client` fixture sets `GPM_ADMIN_USERNAME=test-admin`
# (not "admin"), so login attempts here use "test-admin" to match -- the
# same username `helpers.admin_cookie()` already logs in with.
ADMIN_USERNAME = "test-admin"


def test_dashboard_redirects_unauthenticated(client):
    resp = client.get("/admin/nodes", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/admin/login" in resp.headers["location"]


def test_node_detail_redirects_unauthenticated(client):
    resp = client.get("/admin/nodes/1", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/admin/login" in resp.headers["location"]


def test_apikeys_redirects_unauthenticated(client):
    resp = client.get("/admin/apikeys", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/admin/login" in resp.headers["location"]


def test_admin_root_redirects_to_nodes(client):
    resp = client.get("/admin/", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/admin/nodes" in resp.headers["location"]


def test_login_sets_cookie_and_allows_access(client):
    resp = client.post(
        "/admin/login",
        data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    resp2 = client.get("/admin/nodes")
    assert resp2.status_code == 200


def test_login_wrong_password_rejected(client):
    resp = client.post(
        "/admin/login",
        data={"username": ADMIN_USERNAME, "password": "wrong"},
        follow_redirects=False,
    )
    assert resp.status_code not in (302, 303)
    resp2 = client.get("/admin/nodes", follow_redirects=False)
    assert resp2.status_code in (302, 303)


def test_logout_clears_session(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    client.get("/admin/logout")
    resp = client.get("/admin/nodes", follow_redirects=False)
    assert resp.status_code in (302, 303)


def test_nodes_page_shows_new_token(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    resp = client.post("/admin/nodes/add")
    assert resp.status_code == 200
    assert "token" in resp.text.lower()


def test_nodes_page_shows_install_command(client, monkeypatch):
    # Imported here (not at module top) so monkeypatching targets the
    # live `server.app.config` module the `client` fixture just
    # (re)imported for this test -- see the comment in
    # test_install_files.py for why a module-top import would be stale.
    config = importlib.import_module("server.app.config")
    monkeypatch.setattr(config, "CENTRAL_URL", "http://1.2.3.4:8000")
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    resp = client.post("/admin/nodes/add")
    assert "curl -fsSL http://1.2.3.4:8000/install/install.sh" in resp.text


def test_node_detail_shows_created_rule(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    resp = client.get(f"/admin/nodes/{node_id}")
    assert resp.status_code == 200
    assert "7878" in resp.text and "up.example.com" in resp.text


def test_node_detail_404_for_unknown_node(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    resp = client.get("/admin/nodes/99999")
    assert resp.status_code == 404


def test_apikeys_page_lists_keys(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    client.post("/admin/api/apikeys", cookies=admin_cookie(client), json={"name": "demo"})
    resp = client.get("/admin/apikeys")
    assert resp.status_code == 200
    assert "demo" in resp.text


def test_nodes_page_shows_online_and_offline(client):
    from server.tests.helpers import age_node_past_threshold
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    register_node(client, "fresh-node")  # registration stamps last_seen_at
    stale_id = register_node(client, "stale-node")[0]
    age_node_past_threshold(client.app, stale_id)
    resp = client.get("/admin/nodes")
    assert resp.status_code == 200
    rows = {line for line in resp.text.split("<tr>") if "-node" in line}
    fresh_row = next(r for r in rows if "fresh-node" in r)
    stale_row = next(r for r in rows if "stale-node" in r)
    assert ">在线<" in fresh_row and ">离线<" not in fresh_row
    assert ">离线<" in stale_row


def test_nodes_page_traffic_column_survives_rule_stats_reset(client):
    from server.app import db
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    conn = client.app.state.db_conn
    db.accumulate_hourly_traffic(conn, rule_id, "2026-01-01T09", 5000, 7000)
    # Simulate gost's per-service counter resetting (rule edit/toggle, or
    # a node/gost restart): the raw rule_stats snapshot drops near zero,
    # but the node row's traffic total must stay at the accumulated value.
    db.update_rule_stats(conn, rule_id, 5, 7, 0, 0.0, "2026-01-01T10:00:00")
    resp = client.get("/admin/nodes")
    assert resp.status_code == 200
    assert "4.9 KB" in resp.text and "6.8 KB" in resp.text


def test_node_detail_shows_rate_and_live_status(client):
    from server.app import db
    from server.tests.helpers import confirm_rule_direct
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    db.update_rule_stats(client.app.state.db_conn, rule_id, 10, 20, 1, 123456.0,
                         "2026-01-01T00:00:00")
    confirm_rule_direct(client.app, rule_id)
    resp = client.get(f"/admin/nodes/{node_id}")
    assert "123.5 kbit/s" in resp.text
    assert ">生效中<" in resp.text


def test_traffic_chart_renders_24_zero_filled_bars_by_default(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    resp = client.get("/admin/nodes/traffic-chart")
    assert resp.status_code == 200
    assert resp.text.count('style="width: 31px;') == 48  # 2 bars (in+out) x 24 hours


def test_traffic_chart_requires_admin(client):
    resp = client.get("/admin/nodes/traffic-chart", follow_redirects=False)
    assert resp.status_code in (302, 303)


def test_traffic_chart_reflects_requested_day(client):
    from server.app import db
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    db.accumulate_hourly_traffic(client.app.state.db_conn, rule_id, "2026-01-01T09", 100, 200)
    resp = client.get("/admin/nodes/traffic-chart?date=2026-01-01")
    assert resp.status_code == 200
    assert '09:00' in resp.text


def test_node_detail_edit_form_prefilled_with_current_config(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                                 username_template="u-{session}", password_template="p-{num:4-4}")
    resp = client.get(f"/admin/nodes/{node_id}")
    assert resp.status_code == 200
    assert f'id="edit-row-{rule_id}"' in resp.text
    assert 'value="7878"' in resp.text
    assert 'value="up.example.com"' in resp.text
    assert 'value="u-{session}"' in resp.text
    assert 'value="p-{num:4-4}"' in resp.text


def test_rule_templates_page_requires_admin(client):
    resp = client.get("/admin/rule-templates", follow_redirects=False)
    assert resp.status_code in (302, 303)


def test_rule_templates_page_lists_created_template(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    cookies = admin_cookie(client)
    items = [
        {"listen_port": 8000 + i, "target_host": "up.example.com", "target_port": 10000 + i,
         "username_template": "u", "password_template": "p"}
        for i in range(3)
    ]
    client.post("/admin/api/rule-templates", cookies=cookies, json={"name": "preset-a", "items": items})
    resp = client.get("/admin/rule-templates")
    assert resp.status_code == 200
    assert "preset-a" in resp.text
    assert "8000&rarr;up.example.com:10000" in resp.text


def test_nodes_page_shows_apply_template_control_only_when_templates_exist(client):
    client.post("/admin/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    resp_without = client.get("/admin/nodes")
    assert 'onclick="openTemplateModal(' not in resp_without.text  # no 更换模板 buttons rendered
    assert 'id="template-modal-select"' in resp_without.text  # modal shell itself is always present

    items = [
        {"listen_port": 8000 + i, "target_host": "up.example.com", "target_port": 10000 + i,
         "username_template": "u", "password_template": "p"}
        for i in range(3)
    ]
    client.post("/admin/api/rule-templates", cookies=admin_cookie(client),
               json={"name": "preset-a", "items": items})
    resp_with = client.get("/admin/nodes")
    assert 'onclick="openTemplateModal(' in resp_with.text
    assert "preset-a" in resp_with.text
