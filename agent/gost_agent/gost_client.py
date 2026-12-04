"""Thin HTTP client for gost v3's local runtime management API + metrics.

gost v3 can be started with a runtime HTTP API (``-api``) and a separate
Prometheus-format metrics endpoint (``-metrics``), both on loopback,
letting a caller add or remove services (forwarding rules) on an
already-running process without restarting it, and scrape its traffic
counters. The two are DIFFERENT listeners on DIFFERENT ports: the
metrics endpoint cannot share the API port (see gost.run's metrics
tutorial), which is why this client takes two base URLs.

Wire shapes used below were checked (2026-12-04) against gost's own
published docs:

- Web API swagger spec: https://api.gost.run/docs/swagger.yaml
  * ``GET  /config/services``        -> ``serviceList`` WRAPPED in gost's
    generic ``Response{code, msg, data}`` envelope, i.e. on the wire:
    ``{"data": {"count": <int>, "list": [<ServiceConfig>, ...]}}``.
    (The swagger ``in: body Data serviceList`` annotation makes it look
    unwrapped; it is not -- confirmed against go-gost/x v0.5.5 and master
    ``api/config_service.go`` ``getServiceList``, which does
    ``ctx.JSON(200, Response{Data: serviceList{...}})``.) This endpoint
    does NOT exist in go-gost/x v0.3.1 (gost v3.0.0); it is present from
    gost v3.1.0 (go-gost/x v0.5.5), hence the install script's pin.
  * ``POST /config/services``        body: ``ServiceConfig``
  * ``DELETE /config/services/{service}`` -- delete by service name
  * ``ServiceConfig`` has ``name``, ``addr``, ``handler`` (HandlerConfig,
    ``type``), ``listener`` (ListenerConfig, ``type``), ``forwarder``
    (ForwarderConfig, ``nodes: [ForwardNodeConfig{name, addr}]``).
- Port-forwarding tutorial (https://gost.run/en/tutorials/port-forwarding/):
  plain local TCP forwarding is ``handler.type=tcp``,
  ``listener.type=tcp``, ``forwarder.nodes=[{name, addr: host:port}]``.
- Metrics tutorial (https://gost.run/en/tutorials/metrics/): per-service
  counters are ``gost_service_transfer_input_bytes_total`` /
  ``gost_service_transfer_output_bytes_total`` /
  ``gost_service_requests_total``, all labelled ``{host, service}`` --
  there is no ``direction`` label and no ``gost_service_connections_total``.

STILL TO RE-VERIFY on a real box before the deferred manual VM test:
these shapes come from gost's published docs and Go source, not from
exercising a real gost binary in this sandbox. Run the pinned binary (``gost -V``), then
``curl http://127.0.0.1:18080/config/services`` after the agent has added
a rule and ``curl http://127.0.0.1:9000/metrics`` after pushing some
traffic through it, and confirm both match what this module parses.

Uses only the standard library (``urllib.request``), deliberately -- the
node agent must stay dependency-free so the install script never needs
a ``pip install`` step on target servers.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote

# Every call is to a loopback gost process; a wedged gost must not be able
# to hang the agent's reconcile loop forever (systemd only restarts the
# agent if it *exits*, not if it blocks).
DEFAULT_TIMEOUT_SECONDS = 10.0

# Prometheus metric names exposed by gost v3 (see module docstring).
_METRIC_INPUT_BYTES = "gost_service_transfer_input_bytes_total"
_METRIC_OUTPUT_BYTES = "gost_service_transfer_output_bytes_total"
# gost counts every accepted client connection on a TCP-forwarding
# service as one handled "request", so this cumulative counter is the
# closest real equivalent of "total connections served" for a rule.
_METRIC_REQUESTS = "gost_service_requests_total"


class GostClientError(Exception):
    """Raised when a gost runtime API request fails (non-2xx or network error)."""


def format_host_port(host: str, port: int) -> str:
    """Join host and port as gost expects in an ``addr`` field.

    IPv6 literals need brackets (``[::1]:80``); everything else is plain
    ``host:port``.
    """
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def build_service_config(
    name: str, listen_port: int, target_host: str, target_port: int
) -> dict:
    """Build a gost v3 ``ServiceConfig`` for plain TCP port forwarding.

    Equivalent to ``gost -L tcp://:<listen_port>/<target_host>:<target_port>``.
    """
    return {
        "name": name,
        "addr": f":{listen_port}",
        "handler": {"type": "tcp"},
        "listener": {"type": "tcp"},
        "forwarder": {
            "nodes": [
                {
                    "name": f"{name}-target",
                    "addr": format_host_port(target_host, target_port),
                }
            ]
        },
    }


class GostClient:
    """Client for a single gost process's local runtime API + metrics endpoint."""

    def __init__(
        self,
        api_base_url: str,
        metrics_base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.api_base_url = api_base_url.rstrip("/")
        # Defaults to the API URL only so single-stub-server tests keep
        # working; production wiring (main.py) always passes the separate
        # metrics listener's URL.
        self.metrics_base_url = (metrics_base_url or api_base_url).rstrip("/")
        self.timeout = timeout

    def list_services(self) -> list[dict]:
        """Return the services currently configured on the gost process.

        Each entry is a full gost ``ServiceConfig`` dict (at least
        ``{"name": str}``; normally also ``addr``/``forwarder`` etc.).
        """
        raw = self._request(self.api_base_url, "GET", "/config/services")
        payload = json.loads(raw.decode("utf-8"))
        # Real gost wraps the serviceList in its generic Response envelope:
        # {"data": {"count": N, "list": [...]}} (go-gost/x
        # api/config_service.go getServiceList). Fall back to a top-level
        # `list` only for resilience against other gost API versions.
        service_list = payload.get("data") or payload
        # gost returns `"list": null` (Go nil slice) when there are no services.
        return service_list.get("list") or []

    def add_service(
        self, name: str, listen_port: int, target_host: str, target_port: int
    ) -> None:
        """Create a TCP forwarding service on the running gost process.

        gost requires the name to be unique; adding a name that already
        exists fails (HTTP 4xx) -- callers must remove first to replace.
        """
        body = build_service_config(name, listen_port, target_host, target_port)
        self._request(self.api_base_url, "POST", "/config/services", body=body)

    def remove_service(self, name: str) -> None:
        """Remove a service by name from the running gost process."""
        self._request(
            self.api_base_url, "DELETE", f"/config/services/{quote(name, safe='')}"
        )

    def get_metrics(self) -> dict[str, dict]:
        """Scrape and parse gost's Prometheus-format metrics endpoint.

        Returns ``{service_name: {"bytes_in": int, "bytes_out": int,
        "conn_count": int}}`` -- all cumulative counters since gost started.
        """
        raw = self._request(self.metrics_base_url, "GET", "/metrics")
        return _parse_prometheus_metrics(raw.decode("utf-8"))

    def _request(
        self, base_url: str, method: str, path: str, body: dict | None = None
    ) -> bytes:
        url = f"{base_url}{path}"
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise GostClientError(
                f"gost API request {method} {path} failed: HTTP {exc.code} {exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            raise GostClientError(
                f"gost API request {method} {path} failed: {exc.reason}"
            ) from exc
        except (TimeoutError, OSError) as exc:
            # socket.timeout during read() surfaces as TimeoutError/OSError,
            # not URLError.
            raise GostClientError(f"gost API request {method} {path} failed: {exc}") from exc


def _parse_prometheus_metrics(text: str) -> dict[str, dict]:
    """Parse gost's Prometheus exposition-format metrics text.

    Recognizes lines shaped like::

        gost_service_transfer_input_bytes_total{host="h",service="rule-1"} 100
        gost_service_transfer_output_bytes_total{host="h",service="rule-1"} 200
        gost_service_requests_total{host="h",service="rule-1"} 3

    Any service named in a recognized metric line ends up in the result
    with all three keys present, defaulting to 0 for anything not found.
    """
    metrics: dict[str, dict] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "{" not in line or "}" not in line:
            continue

        metric_name, rest = line.split("{", 1)
        if metric_name not in (_METRIC_INPUT_BYTES, _METRIC_OUTPUT_BYTES, _METRIC_REQUESTS):
            continue
        labels_str, _, value_str = rest.partition("}")
        # Exposition format allows an optional trailing timestamp.
        value_fields = value_str.split()
        if not value_fields:
            continue
        try:
            value = float(value_fields[0])
        except ValueError:
            continue

        labels = _parse_labels(labels_str)
        service = labels.get("service")
        if not service:
            continue

        entry = metrics.setdefault(
            service, {"bytes_in": 0, "bytes_out": 0, "conn_count": 0}
        )
        # Sum rather than assign: the same service could in principle
        # appear under more than one `host` label.
        if metric_name == _METRIC_INPUT_BYTES:
            entry["bytes_in"] += int(value)
        elif metric_name == _METRIC_OUTPUT_BYTES:
            entry["bytes_out"] += int(value)
        elif metric_name == _METRIC_REQUESTS:
            entry["conn_count"] += int(value)

    return metrics


def _parse_labels(labels_str: str) -> dict:
    """Parse a Prometheus ``key="value",key2="value2"`` label fragment."""
    labels: dict[str, str] = {}
    for part in labels_str.split(","):
        part = part.strip()
        if not part:
            continue
        key, _, value = part.partition("=")
        labels[key.strip()] = value.strip().strip('"')
    return labels
