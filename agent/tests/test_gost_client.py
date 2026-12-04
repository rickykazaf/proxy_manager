"""Tests for ``gost_agent.gost_client.GostClient``.

These run against local stub HTTP servers built on Python's stdlib
``http.server``, shaped after gost v3's *published* wire contract (see
the module docstring of ``gost_agent.gost_client`` for sources):

- the Web API (``GET /config/services`` returning the ``serviceList``
  wrapped in gost's ``{"data": ...}`` Response envelope, exactly as
  go-gost/x's ``getServiceList`` handler emits it; ``POST
  /config/services`` accepting a ``ServiceConfig``; ``DELETE
  /config/services/{name}``), and
- the separate Prometheus ``/metrics`` listener, using gost's real
  metric names and ``{host, service}`` labels.

The API and metrics stubs are deliberately two different servers on two
different ports, mirroring how real gost exposes them (``-api`` vs
``-metrics``), so a client that fetches ``/metrics`` from the API port
fails these tests.
"""

import http.server
import json
import threading
import time
import urllib.request
from urllib.parse import unquote, urlparse

import pytest

from gost_agent.gost_client import GostClient, GostClientError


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
            services = self.server.services_response
            # gost serializes an empty Go slice as `null`.
            service_list = {"count": len(services), "list": services or None}
            if self.server.services_unwrapped:
                # Hypothetical older/alternate shape, only for the
                # client's fallback path.
                self._send_json(200, service_list)
            else:
                # Real gost (go-gost/x api/config_service.go
                # getServiceList) wraps the serviceList in its generic
                # `Response{Code, Msg, Data}` envelope, so `list` is
                # nested under `data`, NOT at the top level.
                self._send_json(200, {"data": service_list})
        elif path == "/metrics" and self.server.serves_metrics:
            if self.server.metrics_delay:
                time.sleep(self.server.metrics_delay)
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
        self.services_unwrapped = False
        self.metrics_text = ""
        self.serves_metrics = False
        self.metrics_delay = 0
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


def _run_stub(serves_metrics):
    server = _StubGostServer(("127.0.0.1", 0), _StubGostHandler)
    server.serves_metrics = serves_metrics
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_stub(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@pytest.fixture
def stub_gost_server():
    """Stands in for gost's `-api` listener (no /metrics on this port)."""
    server, thread = _run_stub(serves_metrics=False)
    try:
        yield server
    finally:
        _stop_stub(server, thread)


@pytest.fixture
def stub_metrics_server():
    """Stands in for gost's separate `-metrics` listener."""
    server, thread = _run_stub(serves_metrics=True)
    try:
        yield server
    finally:
        _stop_stub(server, thread)


_SERVICE = {"name": "rule-1", "addr": ":7878", "handler": {"type": "tcp"},
            "listener": {"type": "tcp"},
            "forwarder": {"nodes": [{"name": "rule-1-target", "addr": "up:1"}]}}


def test_stub_serves_real_gost_data_envelope(stub_gost_server):
    """Guard the stub itself: real gost nests `list` under `data`. If the
    stub ever drifts back to an unwrapped shape, the client tests below
    would stop proving anything about the real wire format."""
    stub_gost_server.set_services_response([_SERVICE])
    with urllib.request.urlopen(f"{stub_gost_server.url}/config/services") as resp:
        payload = json.loads(resp.read())
    assert "list" not in payload
    assert payload["data"] == {"count": 1, "list": [_SERVICE]}


def test_list_services_unwraps_gost_data_envelope(stub_gost_server):
    """Regression: gost returns {"data": {"count": N, "list": [...]}};
    reading top-level `list` always yields [] against real gost."""
    second = dict(_SERVICE, name="rule-2", addr=":7879")
    stub_gost_server.set_services_response([_SERVICE, second])
    client = GostClient(stub_gost_server.url)
    assert client.list_services() == [_SERVICE, second]


def test_list_services_handles_null_list(stub_gost_server):
    stub_gost_server.set_services_response([])
    client = GostClient(stub_gost_server.url)
    assert client.list_services() == []


def test_list_services_falls_back_to_unwrapped_shape(stub_gost_server):
    stub_gost_server.services_unwrapped = True
    stub_gost_server.set_services_response([_SERVICE])
    client = GostClient(stub_gost_server.url)
    assert client.list_services() == [_SERVICE]


def test_add_service_sends_gost_service_config(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.add_service("rule-1", 7878, "up.example.com", 10000)
    assert stub_gost_server.last_add_request == {
        "name": "rule-1",
        "addr": ":7878",
        "handler": {"type": "tcp"},
        "listener": {"type": "tcp"},
        "forwarder": {"nodes": [{"name": "rule-1-target", "addr": "up.example.com:10000"}]},
    }


def test_add_service_brackets_ipv6_target(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.add_service("rule-1", 7878, "2001:db8::1", 10000)
    node = stub_gost_server.last_add_request["forwarder"]["nodes"][0]
    assert node["addr"] == "[2001:db8::1]:10000"


def test_remove_service_calls_delete(stub_gost_server):
    client = GostClient(stub_gost_server.url)
    client.remove_service("rule-1")
    assert stub_gost_server.last_removed_name == "rule-1"


REAL_SHAPED_METRICS = "\n".join([
    "# HELP gost_service_transfer_input_bytes_total Total service input data transfer size in bytes",
    "# TYPE gost_service_transfer_input_bytes_total counter",
    'gost_service_transfer_input_bytes_total{host="node1",service="rule-1"} 100',
    'gost_service_transfer_output_bytes_total{host="node1",service="rule-1"} 200',
    'gost_service_requests_total{host="node1",service="rule-1"} 3',
    'gost_service_requests_in_flight{host="node1",service="rule-1"} 1',
    'gost_services{host="node1"} 1',
    "",
])


def test_get_metrics_parses_real_gost_metric_names(stub_gost_server, stub_metrics_server):
    stub_metrics_server.set_metrics_text(REAL_SHAPED_METRICS)
    client = GostClient(stub_gost_server.url, metrics_base_url=stub_metrics_server.url)
    metrics = client.get_metrics()
    assert metrics == {"rule-1": {"bytes_in": 100, "bytes_out": 200, "conn_count": 3}}


def test_get_metrics_uses_metrics_url_not_api_url(stub_gost_server, stub_metrics_server):
    """Regression guard: gost serves /metrics on its own `-metrics`
    listener, not on the `-api` port. The API stub 404s /metrics."""
    stub_metrics_server.set_metrics_text(REAL_SHAPED_METRICS)
    wrong = GostClient(stub_gost_server.url, metrics_base_url=stub_gost_server.url)
    with pytest.raises(GostClientError):
        wrong.get_metrics()


def test_requests_time_out_instead_of_hanging(stub_metrics_server):
    stub_metrics_server.metrics_delay = 1
    client = GostClient(stub_metrics_server.url, timeout=0.2)
    start = time.monotonic()
    with pytest.raises(GostClientError):
        client.get_metrics()
    assert time.monotonic() - start < 1.5
