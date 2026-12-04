"""Tests for ``gost_agent.central_client.CentralClient``.

These run against a local stub HTTP server (``stub_central_server``,
below) built on Python's stdlib ``http.server`` that mimics the wire
contract of the central control server's node-facing API
(``/api/register``, ``/api/nodes/{id}/desired-state``,
``/api/nodes/{id}/report``). The real server lives in a separate half
of this project (``server/``); these tests only verify
``CentralClient``'s own request/response handling against that
contract, not the real server's behavior.
"""

import http.server
import json
import threading
import time
from urllib.parse import urlparse

import pytest

from gost_agent.central_client import CentralClient, CentralClientError


class _StubCentralHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - matches BaseHTTPRequestHandler signature
        # Keep test output pristine: don't let the stub server log every
        # request to stderr.
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else None

    def do_GET(self):
        path = urlparse(self.path).path
        self.server.last_auth_header = self.headers.get("Authorization")
        if self.server.delay:
            time.sleep(self.server.delay)
        if path.endswith("/desired-state"):
            self._send_json(200, self.server.desired_state_response)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        self.server.last_auth_header = self.headers.get("Authorization")
        if path == "/api/register":
            self.server.last_register_body = self._read_json_body()
            if self.server.register_status != 200:
                self._send_json(self.server.register_status, {"error": "bad request"})
            else:
                self._send_json(200, self.server.register_response)
        elif path.endswith("/report"):
            self.server.last_report_body = self._read_json_body()
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})


class _StubCentralServer(http.server.HTTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.register_response = {}
        self.register_status = 200
        self.desired_state_response = {"rules": []}
        self.last_auth_header = None
        self.last_register_body = None
        self.last_report_body = None
        self.delay = 0

    def set_register_response(self, payload):
        self.register_response = payload

    def set_register_status(self, status):
        self.register_status = status

    def set_desired_state_response(self, payload):
        self.desired_state_response = payload

    @property
    def url(self):
        host, port = self.server_address[:2]
        return f"http://127.0.0.1:{port}"


@pytest.fixture
def stub_central_server():
    server = _StubCentralServer(("127.0.0.1", 0), _StubCentralHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_register_sets_node_id_and_secret(stub_central_server):
    stub_central_server.set_register_response({"node_id": 42, "node_secret": "abc"})
    client = CentralClient(stub_central_server.url)
    node_id, secret = client.register("tok", "n1")
    assert (node_id, secret) == (42, "abc")
    assert client.node_id == 42 and client.node_secret == "abc"


def test_fetch_desired_state_sends_bearer_header(stub_central_server):
    stub_central_server.set_desired_state_response({"rules": [{"rule_id": 1, "listen_port": 7878,
                                                                 "target_host": "up", "target_port": 1}]})
    client = CentralClient(stub_central_server.url, node_id=42, node_secret="abc")
    rules = client.fetch_desired_state()
    assert rules[0]["rule_id"] == 1
    assert stub_central_server.last_auth_header == "Bearer abc"


def test_report_posts_stats(stub_central_server):
    client = CentralClient(stub_central_server.url, node_id=42, node_secret="abc")
    client.report([{"rule_id": 1, "bytes_in": 1, "bytes_out": 2, "conn_count": 1, "rate_bps": 0.1}])
    assert stub_central_server.last_report_body["rule_stats"][0]["rule_id"] == 1


def test_non_2xx_raises(stub_central_server):
    stub_central_server.set_register_status(400)
    client = CentralClient(stub_central_server.url)
    with pytest.raises(CentralClientError):
        client.register("badtoken", "n1")


def test_request_times_out_instead_of_hanging(stub_central_server):
    stub_central_server.delay = 1
    client = CentralClient(stub_central_server.url, node_id=42, node_secret="abc", timeout=0.2)
    start = time.monotonic()
    with pytest.raises(CentralClientError):
        client.fetch_desired_state()
    assert time.monotonic() - start < 1.0
