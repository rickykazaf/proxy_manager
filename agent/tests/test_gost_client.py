"""Tests for ``gost_agent.gost_client.GostClient``.

These run against a local stub HTTP server (``stub_gost_server``, below)
built on Python's stdlib ``http.server`` that mimics the *shape* this
plan assumes gost v3's runtime management API and metrics endpoint look
like. That shape is this plan's best guess, not yet verified against a
real gost binary (see Task 14) -- these tests verify ``GostClient``'s own
request/response handling logic, independent of whether the real gost
API matches.
"""

import http.server
import json
import threading
from urllib.parse import unquote, urlparse

import pytest

from gost_agent.gost_client import GostClient


class _StubGostHandler(http.server.BaseHTTPRequestHandler):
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

    def _send_text(self, status, text):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else None

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/config/services":
            self._send_json(200, {"services": self.server.services_response})
        elif path == "/metrics":
            self._send_text(200, self.server.metrics_text)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/config/services":
            self.server.last_add_request = self._read_json_body()
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_DELETE(self):
        path = urlparse(self.path).path
        prefix = "/config/services/"
        if path.startswith(prefix):
            self.server.last_removed_name = unquote(path[len(prefix):])
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})


class _StubGostServer(http.server.HTTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.services_response = []
        self.metrics_text = ""
        self.last_add_request = None
        self.last_removed_name = None

    def set_services_response(self, services):
        self.services_response = services

    def set_metrics_text(self, text):
        self.metrics_text = text

    @property
    def url(self):
        host, port = self.server_address[:2]
        return f"http://127.0.0.1:{port}"


@pytest.fixture
def stub_gost_server():
    server = _StubGostServer(("127.0.0.1", 0), _StubGostHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_list_services_parses_response(stub_gost_server):
    stub_gost_server.set_services_response([{"name": "rule-1"}])
    client = GostClient(stub_gost_server.url)
    assert client.list_services() == [{"name": "rule-1"}]


def test_add_service_sends_expected_payload(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.add_service("rule-1", 7878, "up.example.com", 10000)
    assert stub_gost_server.last_add_request == {
        "name": "rule-1", "listen_port": 7878,
        "target_host": "up.example.com", "target_port": 10000}


def test_remove_service_calls_delete(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.remove_service("rule-1")
    assert stub_gost_server.last_removed_name == "rule-1"


def test_get_metrics_parses_prometheus_text(stub_gost_server):
    stub_gost_server.set_metrics_text(
        'gost_service_transfer_bytes_total{service="rule-1",direction="in"} 100\n'
        'gost_service_transfer_bytes_total{service="rule-1",direction="out"} 200\n'
    )
    client = GostClient(stub_gost_server.url)
    metrics = client.get_metrics()
    assert metrics["rule-1"]["bytes_in"] == 100
    assert metrics["rule-1"]["bytes_out"] == 200
