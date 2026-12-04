from server.tests.helpers import admin_cookie, create_rule_direct, register_node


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


def test_patch_nonexistent_rule_returns_404(client):
    resp = client.patch("/admin/api/rules/99999", cookies=admin_cookie(client),
                         json={"enabled": False})
    assert resp.status_code == 404


def test_create_and_revoke_apikey(client):
    resp = client.post("/admin/api/apikeys", cookies=admin_cookie(client), json={"name": "demo"})
    assert resp.status_code == 201
    key = resp.json()["key"]
    resp2 = client.delete(f"/admin/api/apikeys/{key}", cookies=admin_cookie(client))
    assert resp2.status_code == 204


def test_list_apikeys(client):
    client.post("/admin/api/apikeys", cookies=admin_cookie(client), json={"name": "demo"})
    resp = client.get("/admin/api/apikeys", cookies=admin_cookie(client))
    assert resp.status_code == 200
    assert any(entry["name"] == "demo" for entry in resp.json())


def test_apikeys_require_admin(client):
    resp = client.get("/admin/api/apikeys")
    assert resp.status_code == 401


def _rule_body(**overrides):
    body = {"listen_port": 7878, "target_host": "up.example.com", "target_port": 10000,
            "username_template": "u", "password_template": "p"}
    body.update(overrides)
    return body


def test_create_rule_rejects_inverted_placeholder_range(client):
    node_id = register_node(client, "n1")[0]
    resp = client.post(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client),
                       json=_rule_body(username_template="user-{eng:8-6}"))
    assert resp.status_code == 422
    assert "greater than maximum" in resp.text


def test_create_rule_rejects_oversized_placeholder(client):
    node_id = register_node(client, "n1")[0]
    resp = client.post(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client),
                       json=_rule_body(password_template="{num:1-99999999}"))
    assert resp.status_code == 422
    assert "exceeds the limit" in resp.text


def test_patch_rule_rejects_bad_template(client):
    node_id = register_node(client, "n1")[0]
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    resp = client.patch(f"/admin/api/rules/{rule_id}", cookies=admin_cookie(client),
                        json={"username_template": "{eng:8-6}"})
    assert resp.status_code == 422
    resp = client.patch(f"/admin/api/rules/{rule_id}", cookies=admin_cookie(client),
                        json={"password_template": "{num:1-500}"})
    assert resp.status_code == 422


def test_delete_node_removes_node_rules_stats_and_revokes_secret(client):
    from server.app import db
    from server.tests.helpers import confirm_rule_direct, create_apikey_direct
    key = create_apikey_direct(client.app, "demo")
    node_id, secret = register_node(client, "n1")
    other_id, _ = register_node(client, "n2")
    rule_id = create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    other_rule = create_rule_direct(client.app, other_id, 7878, "up.example.com", 10000)
    conn = client.app.state.db_conn
    db.update_rule_stats(conn, rule_id, 1, 2, 3, 4.0, "2026-01-01T00:00:00")
    confirm_rule_direct(client.app, rule_id)
    client.app.state.cache.refresh()

    resp = client.delete(f"/admin/api/nodes/{node_id}", cookies=admin_cookie(client))
    assert resp.status_code == 204
    assert db.get_node(conn, node_id) is None
    assert db.get_rule(conn, rule_id) is None
    assert db.get_rule_stats(conn, rule_id) is None
    assert db.get_rule(conn, other_rule) is not None  # other nodes untouched
    # cache refreshed inline: the deleted node's rule is no longer served
    assert client.get("/api/get_proxies", headers={"X-Api-Key": key}).status_code == 503
    # secret revoked
    resp = client.get(f"/api/nodes/{node_id}/desired-state",
                      headers={"Authorization": f"Bearer {secret}"})
    assert resp.status_code == 401


def test_delete_node_404_and_requires_admin(client):
    node_id = register_node(client, "n1")[0]
    assert client.delete(f"/admin/api/nodes/{node_id}").status_code == 401
    assert client.delete("/admin/api/nodes/99999", cookies=admin_cookie(client)).status_code == 404


def test_create_rule_rejects_duplicate_enabled_port_on_same_node(client):
    node_id = register_node(client, "n1")[0]
    other_id = register_node(client, "n2")[0]
    url = f"/admin/api/nodes/{node_id}/rules"
    assert client.post(url, cookies=admin_cookie(client), json=_rule_body()).status_code == 201
    resp = client.post(url, cookies=admin_cookie(client), json=_rule_body(target_port=1))
    assert resp.status_code == 422
    assert "already used" in resp.text
    # Same port on a different node is fine.
    resp = client.post(f"/admin/api/nodes/{other_id}/rules", cookies=admin_cookie(client),
                       json=_rule_body())
    assert resp.status_code == 201


def test_create_rule_allows_port_of_disabled_rule(client):
    node_id = register_node(client, "n1")[0]
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000, enabled=0)
    resp = client.post(f"/admin/api/nodes/{node_id}/rules", cookies=admin_cookie(client),
                       json=_rule_body())
    assert resp.status_code == 201


def test_patch_rule_rejects_port_or_reenable_clash(client):
    node_id = register_node(client, "n1")[0]
    create_rule_direct(client.app, node_id, 7878, "up.example.com", 10000)
    other = create_rule_direct(client.app, node_id, 7979, "up.example.com", 10000)
    disabled = create_rule_direct(client.app, node_id, 7878, "up.example.com", 1, enabled=0)
    cookies = admin_cookie(client)
    assert client.patch(f"/admin/api/rules/{other}", cookies=cookies,
                        json={"listen_port": 7878}).status_code == 422
    assert client.patch(f"/admin/api/rules/{disabled}", cookies=cookies,
                        json={"enabled": True}).status_code == 422
    # Patching a rule to its own current port is not a clash.
    assert client.patch(f"/admin/api/rules/{other}", cookies=cookies,
                        json={"listen_port": 7979}).status_code == 200


def test_create_rule_for_unknown_node_404(client):
    resp = client.post("/admin/api/nodes/99999/rules", cookies=admin_cookie(client),
                       json=_rule_body())
    assert resp.status_code == 404


def test_bulk_delete_rules(client):
    node_id = register_node(client, "n1")[0]
    rule_a = create_rule_direct(client.app, node_id, 7878, "up.example.com", 1, enabled=1)
    rule_b = create_rule_direct(client.app, node_id, 7879, "up.example.com", 1, enabled=1)
    cookies = admin_cookie(client)
    resp = client.post("/admin/api/rules/bulk-delete", cookies=cookies,
                        json={"rule_ids": [rule_a, rule_b, 999999]})
    assert resp.status_code == 200
    assert resp.json()["deleted"] == 2  # 999999 never existed, not counted
    assert client.get(f"/admin/api/nodes/{node_id}/rules", cookies=cookies).json() == []


def test_bulk_delete_requires_admin(client):
    resp = client.post("/admin/api/rules/bulk-delete", json={"rule_ids": [1]})
    assert resp.status_code == 401


def test_bulk_delete_rejects_empty_list(client):
    resp = client.post("/admin/api/rules/bulk-delete", cookies=admin_cookie(client),
                        json={"rule_ids": []})
    assert resp.status_code == 422


def test_bulk_set_enabled_disables_and_reenables(client):
    node_id = register_node(client, "n1")[0]
    rule_a = create_rule_direct(client.app, node_id, 7878, "up.example.com", 1, enabled=1)
    rule_b = create_rule_direct(client.app, node_id, 7879, "up.example.com", 1, enabled=1)
    cookies = admin_cookie(client)

    resp = client.post("/admin/api/rules/bulk-set-enabled", cookies=cookies,
                        json={"rule_ids": [rule_a, rule_b], "enabled": False})
    assert resp.status_code == 200
    assert resp.json() == {"updated": 2, "skipped": []}
    rules = {r["id"]: r for r in client.get(
        f"/admin/api/nodes/{node_id}/rules", cookies=cookies).json()}
    assert rules[rule_a]["enabled"] == 0 and rules[rule_b]["enabled"] == 0

    resp2 = client.post("/admin/api/rules/bulk-set-enabled", cookies=cookies,
                         json={"rule_ids": [rule_a, rule_b], "enabled": True})
    assert resp2.json() == {"updated": 2, "skipped": []}


def test_bulk_set_enabled_skips_duplicate_port_clash(client):
    node_id = register_node(client, "n1")[0]
    # Same port on the same node: one enabled, one disabled.
    kept_on = create_rule_direct(client.app, node_id, 7878, "up.example.com", 1, enabled=1)
    clashing = create_rule_direct(client.app, node_id, 7878, "up.example.com", 1, enabled=0)
    cookies = admin_cookie(client)
    resp = client.post("/admin/api/rules/bulk-set-enabled", cookies=cookies,
                        json={"rule_ids": [kept_on, clashing], "enabled": True})
    assert resp.status_code == 200
    assert resp.json() == {"updated": 1, "skipped": [clashing]}
