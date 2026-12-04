import re

from server.tests.helpers import (
    age_node_past_threshold,
    confirm_rule_direct,
    create_apikey_direct,
    create_rule_direct,
    register_node,
    revoke_apikey_direct,
)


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
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=1)
    confirm_rule_direct(client.app, rule_id)
    age_node_past_threshold(client.app, node_id)
    client.app.state.cache.refresh()
    resp = client.get("/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 503


def test_get_proxies_returns_expected_shape(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                                 username_template="u", password_template="p", enabled=1)
    confirm_rule_direct(client.app, rule_id)
    client.app.state.cache.refresh()
    resp = client.get("/api/get_proxies", headers={"X-Api-Key": key})
    assert resp.status_code == 200
    assert re.fullmatch(r"u:p@[\d\.]+:7878", resp.json()["proxy"])


def test_get_proxies_type_txt_returns_bare_string(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                                 username_template="u", password_template="p", enabled=1)
    confirm_rule_direct(client.app, rule_id)
    client.app.state.cache.refresh()
    resp = client.get("/api/get_proxies?type=txt", headers={"X-Api-Key": key})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert re.fullmatch(r"u:p@[\d\.]+:7878", resp.text)


def test_get_proxies_renders_placeholder_fresh_each_call(client):
    key = create_apikey_direct(client.app, "demo")
    node_id, _ = register_node(client, "n1")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000,
                                 username_template="user_{session}", password_template="p",
                                 enabled=1)
    confirm_rule_direct(client.app, rule_id)
    client.app.state.cache.refresh()
    results = {client.get("/api/get_proxies", headers={"X-Api-Key": key}).json()["proxy"]
               for _ in range(10)}
    assert len(results) > 1
