from server.app import auth, config, db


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


def test_session_token_rejects_tampered_payload(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    token = auth.create_session_token("admin")
    payload_b64, sig_b64 = token.split(".", 1)
    tampered = payload_b64[:-1] + ("A" if payload_b64[-1] != "A" else "B")
    assert auth.verify_session_token(tampered + "." + sig_b64) is None


def test_session_token_rejects_tampered_signature(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    token = auth.create_session_token("admin")
    payload_b64, sig_b64 = token.split(".", 1)
    tampered_sig = sig_b64[:-1] + ("A" if sig_b64[-1] != "A" else "B")
    assert auth.verify_session_token(payload_b64 + "." + tampered_sig) is None


def test_session_token_rejects_wrong_key(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    token = auth.create_session_token("admin")
    monkeypatch.setattr(config, "SECRET_KEY", "otherkey")
    assert auth.verify_session_token(token) is None


def test_session_token_rejects_expired(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    token = auth.create_session_token("admin", ttl_seconds=-1)
    assert auth.verify_session_token(token) is None


def test_session_token_rejects_non_ascii_without_raising(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    # Non-ASCII signature half: hmac.compare_digest raises TypeError on
    # non-ASCII str input unless both sides are encoded to bytes first.
    assert auth.verify_session_token("AAAA.é") is None
    # Non-ASCII payload half too.
    assert auth.verify_session_token("é.AAAA") is None


def test_admin_credentials_rejects_non_ascii_without_raising(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "secret")
    assert auth.verify_admin_credentials("admin", "é") is False
    assert auth.verify_admin_credentials("é", "secret") is False


def test_verify_node_secret_rejects_non_ascii_without_raising(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "realsecret")
    assert auth.verify_node_secret(conn, node_id, "é") is False


def test_session_token_rejects_lone_surrogate_without_raising(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", "testkey")
    # A lone UTF-16 surrogate is a valid Python str (e.g. json.loads can
    # produce one from "\ud800") but plain .encode("utf-8") raises
    # UnicodeEncodeError on it. Must still be rejected, not crash.
    assert auth.verify_session_token("AAAA.\ud800") is None
    assert auth.verify_session_token("\ud800.AAAA") is None


def test_admin_credentials_rejects_lone_surrogate_without_raising(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "secret")
    assert auth.verify_admin_credentials("admin", "\ud800") is False
    assert auth.verify_admin_credentials("\ud800", "secret") is False


def test_verify_node_secret_rejects_lone_surrogate_without_raising(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "realsecret")
    assert auth.verify_node_secret(conn, node_id, "\ud800") is False


def test_verify_node_secret(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    node_id = db.create_node(conn, "n1", "1.2.3.4", "realsecret")
    assert auth.verify_node_secret(conn, node_id, "realsecret") is True
    assert auth.verify_node_secret(conn, node_id, "wrong") is False


def test_verify_node_secret_unknown_node(tmp_path):
    conn = db.get_connection(str(tmp_path / "t.db")); db.init_db(conn)
    assert auth.verify_node_secret(conn, 999, "anything") is False
