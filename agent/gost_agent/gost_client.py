"""Thin HTTP client for gost v3's local runtime management API.

gost v3 can be started with a runtime HTTP API (and a separate
Prometheus-format metrics endpoint) enabled on loopback, letting a
caller add or remove services (forwarding rules) on an already-running
process without restarting it, and scrape its traffic counters.

CAVEAT: the exact request/response JSON shapes and the metrics
label/metric names used below are this plan's best *guess* at gost v3's
runtime API -- they have not been verified against gost's own docs or a
real installed binary. They must be confirmed against the specific
``gost`` version pinned in Task 14 (check ``gost -V`` and that version's
API docs) before this client is trusted against a real gost process.
Until then, this module is only exercised by tests against a local stub
HTTP server shaped to match the assumptions made here (see
``agent/tests/test_gost_client.py``); the real integration check happens
in Task 16.

Uses only the standard library (``urllib.request``), deliberately -- the
node agent must stay dependency-free so the install script never needs
a ``pip install`` step on target servers.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote


class GostClientError(Exception):
    """Raised when a gost runtime API request fails (non-2xx or network error)."""


class GostClient:
    """Client for a single gost process's local runtime API + metrics endpoint."""

    def __init__(self, api_base_url: str) -> None:
        self.api_base_url = api_base_url.rstrip("/")

    def list_services(self) -> list[dict]:
        """Return the list of services currently configured on the gost process.

        Each dict has at least ``{"name": str}``.
        """
        raw = self._request("GET", "/config/services")
        payload = json.loads(raw.decode("utf-8"))
        return payload["services"]

    def add_service(
        self, name: str, listen_port: int, target_host: str, target_port: int
    ) -> None:
        """Add (or replace) a forwarding service on the running gost process."""
        body = {
            "name": name,
            "listen_port": listen_port,
            "target_host": target_host,
            "target_port": target_port,
        }
        self._request("POST", "/config/services", body=body)

    def remove_service(self, name: str) -> None:
        """Remove a service by name from the running gost process."""
        self._request("DELETE", f"/config/services/{quote(name, safe='')}")

    def get_metrics(self) -> dict[str, dict]:
        """Scrape and parse gost's Prometheus-format metrics endpoint.

        Returns ``{service_name: {"bytes_in": int, "bytes_out": int,
        "conn_count": int}}``.
        """
        raw = self._request("GET", "/metrics")
        return _parse_prometheus_metrics(raw.decode("utf-8"))

    def _request(self, method: str, path: str, body: dict | None = None) -> bytes:
        url = f"{self.api_base_url}{path}"
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise GostClientError(
                f"gost API request {method} {path} failed: HTTP {exc.code} {exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            raise GostClientError(
                f"gost API request {method} {path} failed: {exc.reason}"
            ) from exc


def _parse_prometheus_metrics(text: str) -> dict[str, dict]:
    """Parse gost's Prometheus exposition-format metrics text.

    Expects lines shaped like::

        gost_service_transfer_bytes_total{service="rule-1",direction="in"} 100
        gost_service_transfer_bytes_total{service="rule-1",direction="out"} 200
        gost_service_connections_total{service="rule-1"} 3

    Any service named in a recognized metric line ends up in the result
    with all three keys present, defaulting to 0 for anything not found
    in the text.
    """
    metrics: dict[str, dict] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "{" not in line or "}" not in line:
            continue

        metric_name, rest = line.split("{", 1)
        labels_str, _, value_str = rest.partition("}")
        value_str = value_str.strip()
        try:
            value = float(value_str)
        except ValueError:
            continue

        labels = _parse_labels(labels_str)
        service = labels.get("service")
        if not service:
            continue

        entry = metrics.setdefault(
            service, {"bytes_in": 0, "bytes_out": 0, "conn_count": 0}
        )
        if metric_name == "gost_service_transfer_bytes_total":
            direction = labels.get("direction")
            if direction == "in":
                entry["bytes_in"] = int(value)
            elif direction == "out":
                entry["bytes_out"] = int(value)
        elif metric_name == "gost_service_connections_total":
            entry["conn_count"] = int(value)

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
