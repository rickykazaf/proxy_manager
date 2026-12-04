import importlib
import tarfile

from server.tests.helpers import admin_cookie


def test_install_sh_served(client):
    resp = client.get("/install/install.sh")
    assert resp.status_code == 200
    assert "apt-get" in resp.text


def test_agent_bundle_served_as_tarball(client):
    resp = client.get("/install/agent-bundle.tar.gz")
    assert resp.status_code == 200
    assert resp.headers["content-type"] in ("application/gzip", "application/x-gzip")


def test_agent_bundle_extracts_with_gost_agent_at_root(client, tmp_path):
    """Regression guard for the tar-root pitfall called out in the Task 15
    brief: extracting the served tarball must yield `gost_agent/` as a
    top-level directory (matching `agent/gost_agent/` in this repo), not
    nested under an extra `agent/` level -- otherwise
    `/opt/gost-agent/gost_agent/__init__.py` would not exist after
    `install.sh`'s `tar -xzf ... -C /opt/gost-agent` and the agent would
    fail with `ModuleNotFoundError` at runtime.
    """
    resp = client.get("/install/agent-bundle.tar.gz")
    archive_path = tmp_path / "bundle.tar.gz"
    archive_path.write_bytes(resp.content)
    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    with tarfile.open(archive_path) as tar:
        tar.extractall(extract_dir)

    assert (extract_dir / "gost_agent" / "__init__.py").exists()
    assert (extract_dir / "gost_agent" / "main.py").exists()
    assert not (extract_dir / "agent").exists()


def test_register_token_response_includes_install_command(client, monkeypatch):
    # Imported here (not at module top) rather than
    # `from server.app import config`: the `client` fixture deletes and
    # reimports every `server.app.*` module per test, so a module-level
    # import captured at collection time would be a stale object by the
    # time this test body runs, and monkeypatching it would have no
    # effect on the app the request actually hits. Importing after
    # `client` has already run its fixture setup gets the live module.
    config = importlib.import_module("server.app.config")
    monkeypatch.setattr(config, "CENTRAL_URL", "http://1.2.3.4:8000")
    resp = client.post("/admin/api/register-tokens", cookies=admin_cookie(client))
    assert "curl -fsSL http://1.2.3.4:8000/install/install.sh" in resp.json()["install_command"]
