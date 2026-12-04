"""Thin HTTP client for the central control server's node-facing API.

A node agent uses this client to:

- register itself with the central server using a single-use token,
  obtaining a persistent ``node_id``/``node_secret`` pair;
- fetch its desired forwarding-rule state;
- report per-rule traffic stats back to the server.

Uses only the standard library (``urllib.request``), deliberately -- the
node agent must stay dependency-free so the install script never needs
a ``pip install`` step on target servers.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

# The central server is reached over the public internet; without a
# timeout a stalled connection would block the agent's loop forever (and
# systemd only restarts the agent if it exits, not if it hangs).
DEFAULT_TIMEOUT_SECONDS = 10.0


class CentralClientError(Exception):
    """Raised when a central server API request fails (non-2xx or network error)."""


class CentralClient:
    """Client for the central control server's node-facing HTTP API."""

    def __init__(
        self,
        base_url: str,
        node_id: int | None = None,
        node_secret: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.node_id = node_id
        self.node_secret = node_secret
        self.timeout = timeout

    def register(self, token: str, name: str) -> tuple[int, str]:
        """Register this node with the central server using a single-use token.

        Sets ``self.node_id``/``self.node_secret`` from the response and
        returns them as a tuple.
        """
        body = {"token": token, "name": name}
        raw = self._request("POST", "/api/register", body=body)
        payload = json.loads(raw.decode("utf-8"))
        self.node_id = payload["node_id"]
        self.node_secret = payload["node_secret"]
        return self.node_id, self.node_secret

    def fetch_desired_state(self) -> list[dict]:
        """Fetch this node's desired forwarding-rule state from the server."""
        raw = self._request(
            "GET", f"/api/nodes/{self.node_id}/desired-state", auth=True
        )
        payload = json.loads(raw.decode("utf-8"))
        return payload["rules"]

    def report(self, rule_stats: list[dict]) -> None:
        """Report per-rule traffic stats back to the central server."""
        body = {"rule_stats": rule_stats}
        self._request("POST", f"/api/nodes/{self.node_id}/report", body=body, auth=True)

    def _request(
        self, method: str, path: str, body: dict | None = None, auth: bool = False
    ) -> bytes:
        url = f"{self.base_url}{path}"
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.node_secret}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise CentralClientError(
                f"central server request {method} {path} failed: HTTP {exc.code} {exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            raise CentralClientError(
                f"central server request {method} {path} failed: {exc.reason}"
            ) from exc
        except (TimeoutError, OSError) as exc:
            # A timeout during response.read() surfaces as TimeoutError /
            # OSError rather than URLError.
            raise CentralClientError(
                f"central server request {method} {path} failed: {exc}"
            ) from exc
