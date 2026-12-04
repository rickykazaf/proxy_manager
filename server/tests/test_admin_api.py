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
