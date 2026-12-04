from server.tests.helpers import admin_cookie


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
