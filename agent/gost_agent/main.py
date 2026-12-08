"""Agent main loop: ties registration, reconciliation, and reporting together.

The node agent runs this loop forever on each managed server:

1. On first run, register with the central server using a single-use
   token and persist the resulting ``node_id``/``node_secret`` locally
   so subsequent runs can reuse them without a fresh token.
2. Each cycle: fetch the desired forwarding-rule state from the central
   server, list the services currently configured on the local gost
   process, compute the add/remove actions needed to reconcile the two,
   apply them, scrape gost's traffic metrics, and report them back to
   the central server keyed by rule ID.
3. Sleep for a configurable interval and repeat, surviving (logging,
   not crashing on) any single iteration's failure.

Uses only the standard library, deliberately -- see the module
docstrings on ``gost_client`` and ``central_client`` for why.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from typing import Callable

from gost_agent.central_client import CentralClient
from gost_agent.gost_client import GostClient
from gost_agent.reconciler import compute_actions, service_name_for_rule

logger = logging.getLogger("gost_agent.main")

DEFAULT_CONFIG_PATH = "/etc/gost-agent/node.json"
DEFAULT_GOST_API_URL = "http://127.0.0.1:18080"
# gost serves Prometheus metrics on its own `-metrics` listener, separate
# from the `-api` port -- must match `-metrics 127.0.0.1:9000` in
# install/install.sh's embedded gost.service unit.
DEFAULT_GOST_METRICS_URL = "http://127.0.0.1:9000"
DEFAULT_POLL_INTERVAL_SECONDS = 5
# Applies to every HTTP call the agent makes (central server and gost).
DEFAULT_HTTP_TIMEOUT_SECONDS = 10


def load_or_register(
    config_path: str,
    central_url: str,
    token: str | None,
    central_factory: Callable[[str], CentralClient] = CentralClient,
) -> CentralClient:
    """Load a persisted node identity, or register fresh if none exists.

    If ``config_path`` already holds a ``{"node_id", "node_secret"}``
    JSON file (from a previous successful registration), build a client
    via ``central_factory(central_url)`` and restore its identity from
    that file -- no network call is made in this path.

    Otherwise, ``token`` is required: a fresh client is built and used
    to register with the central server, and the resulting identity is
    persisted to ``config_path`` (created with mode ``0600``, since
    ``node_secret`` is a credential) for reuse on the next run.
    """
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            client = central_factory(central_url)
            client.node_id = data["node_id"]
            client.node_secret = data["node_secret"]
            return client
        except (json.JSONDecodeError, KeyError) as exc:
            logger.warning(
                "corrupt node identity file %s (%s), removing it so "
                "re-registration can proceed", config_path, exc,
            )
            os.remove(config_path)

    if not token:
        raise ValueError(
            f"no existing node identity at {config_path!r} and no token provided "
            "for first-time registration"
        )

    client = central_factory(central_url)
    node_id, node_secret = client.register(token, socket.gethostname())

    directory = os.path.dirname(config_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    data = {"node_id": node_id, "node_secret": node_secret}
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data))

    return client


class RateTracker:
    """Derives per-rule throughput from gost's cumulative byte counters.

    gost only exposes cumulative ``*_bytes_total`` counters, so the rate is
    ``(total_now - total_prev) * 8 / seconds_elapsed`` between two
    consecutive cycles, in BITS per second (matching the ``rate_bps``
    name), counting input + output together.

    State is in-memory only: the agent is a long-running process, and the
    cost of not persisting it is a single 0.0 sample for each rule on the
    first cycle after an agent restart.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._prev: dict[int, tuple[int, float]] = {}

    def rate_bps(self, rule_id: int, bytes_in: int, bytes_out: int) -> float:
        now = self._clock()
        total = bytes_in + bytes_out
        prev = self._prev.get(rule_id)
        self._prev[rule_id] = (total, now)
        if prev is None:
            # First sample for this rule (first cycle after agent start, or
            # a newly added rule): no previous counter to diff against.
            return 0.0
        prev_total, prev_time = prev
        elapsed = now - prev_time
        delta = total - prev_total
        if elapsed <= 0 or delta < 0:
            # delta < 0: the counter went backwards, i.e. gost restarted
            # (or the service was re-created) and its counters reset.
            return 0.0
        return delta * 8 / elapsed

    def forget_except(self, rule_ids: set[int]) -> None:
        """Drop state for rules that are no longer desired."""
        for rule_id in list(self._prev):
            if rule_id not in rule_ids:
                del self._prev[rule_id]


def run_once(
    central: CentralClient,
    gost: GostClient,
    rate_tracker: RateTracker | None = None,
) -> dict:
    """Run a single reconcile-and-report cycle.

    Order matters and is deliberate:

    1. Fetch desired state, list what gost is actually running. If either
       fails, the whole cycle aborts with no report -- and since the
       server only heartbeats a node from ``/report``, a node whose gost
       is unreachable goes offline instead of looking healthy.
    2. Apply REMOVALS FIRST, then additions, so a port freed by a removed
       (or about-to-be-replaced) service is available to the service that
       needs it in the same cycle.
    3. Each ``remove_service``/``add_service`` call gets its own
       try/except: one rule's failure is logged and recorded but never
       blocks the other rules' changes in the same cycle.
    4. Report every desired rule with ``applied`` = whether its gost
       service is confirmed running with exactly this config right now
       (already present and matching at list time, or its add just
       succeeded). The server only serves rules with a recent
       ``applied`` confirmation via ``get_proxies``.

    ``rate_tracker`` carries previous-cycle counters so a real ``rate_bps``
    can be reported; ``run_loop`` passes one long-lived tracker. Without
    one (a fresh tracker per call), every rate is the first-sample 0.0.

    Returns ``{"added": int, "removed": int, "failed": int}`` counting the
    successful adds/removes and the failed calls of either kind.
    """
    if rate_tracker is None:
        rate_tracker = RateTracker()
    desired_rules = central.fetch_desired_state()
    current_services = gost.list_services()
    to_add, to_remove = compute_actions(desired_rules, current_services)

    failed = 0
    removed = 0
    for name in to_remove:
        try:
            gost.remove_service(name)
            removed += 1
        except Exception:  # noqa: BLE001 - isolate per-service failures
            failed += 1
            logger.exception("gost-agent: failed to remove gost service %s", name)

    to_add_ids = {rule["rule_id"] for rule in to_add}
    added_ids: set[int] = set()
    for rule in to_add:
        name = service_name_for_rule(rule["rule_id"])
        try:
            gost.add_service(
                name, rule["listen_port"], rule["target_host"], rule["target_port"]
            )
            added_ids.add(rule["rule_id"])
        except Exception:  # noqa: BLE001 - isolate per-rule failures
            failed += 1
            logger.exception("gost-agent: failed to add gost service %s", name)

    # Services gost reported at list time that we did not just remove.
    # (`compute_actions` only leaves a desired rule out of `to_add` when a
    # same-named service already exists and matches its config.)
    running_names = {s.get("name") for s in current_services} - set(to_remove)

    def _applied(rule: dict) -> bool:
        rule_id = rule["rule_id"]
        if rule_id in to_add_ids:
            return rule_id in added_ids
        return service_name_for_rule(rule_id) in running_names

    try:
        metrics: dict | None = gost.get_metrics()
    except Exception:  # noqa: BLE001 - metrics are best-effort
        # Still report `applied` status (forwarding may be fine even if
        # the separate metrics listener is broken); `None` counters tell
        # the server to keep its previously stored stats.
        logger.exception("gost-agent: failed to scrape gost metrics")
        metrics = None

    rule_stats = []
    for rule in desired_rules:
        entry = {
            "rule_id": rule["rule_id"],
            "applied": _applied(rule),
            "listen_port": rule["listen_port"],
            "target_host": rule["target_host"],
            "target_port": rule["target_port"],
        }
        if metrics is not None:
            stats = metrics.get(service_name_for_rule(rule["rule_id"]), {})
            bytes_in = stats.get("bytes_in", 0)
            bytes_out = stats.get("bytes_out", 0)
            entry.update(
                {
                    "bytes_in": bytes_in,
                    "bytes_out": bytes_out,
                    "conn_count": stats.get("conn_count", 0),
                    "rate_bps": rate_tracker.rate_bps(rule["rule_id"], bytes_in, bytes_out),
                }
            )
        rule_stats.append(entry)
    rate_tracker.forget_except({rule["rule_id"] for rule in desired_rules})
    central.report(rule_stats)

    return {"added": len(added_ids), "removed": removed, "failed": failed}


def run_loop(
    central: CentralClient,
    gost: GostClient,
    iterations: int | None,
    sleep_fn: Callable[[int], None],
    interval_seconds: int,
) -> None:
    """Run ``run_once`` repeatedly, sleeping ``interval_seconds`` between cycles.

    Runs ``iterations`` times, or forever when ``iterations is None``. A
    failing iteration is caught and logged so it doesn't kill the loop.
    """
    rate_tracker = RateTracker()
    count = 0
    while iterations is None or count < iterations:
        try:
            run_once(central, gost, rate_tracker)
        except Exception:  # noqa: BLE001 - one bad cycle must not kill the loop
            logger.exception("gost-agent: reconcile cycle failed")
        sleep_fn(interval_seconds)
        count += 1


def main() -> None:
    logging.basicConfig(level=logging.INFO)

    central_url = os.environ["GOST_AGENT_CENTRAL_URL"]
    token = os.environ.get("GOST_AGENT_TOKEN")
    config_path = os.environ.get("GOST_AGENT_CONFIG_PATH", DEFAULT_CONFIG_PATH)
    gost_api_url = os.environ.get("GOST_AGENT_GOST_API_URL", DEFAULT_GOST_API_URL)
    gost_metrics_url = os.environ.get(
        "GOST_AGENT_GOST_METRICS_URL", DEFAULT_GOST_METRICS_URL
    )
    interval_seconds = int(
        os.environ.get("GOST_AGENT_POLL_INTERVAL_SECONDS", DEFAULT_POLL_INTERVAL_SECONDS)
    )

    timeout = float(
        os.environ.get("GOST_AGENT_HTTP_TIMEOUT_SECONDS", DEFAULT_HTTP_TIMEOUT_SECONDS)
    )

    central = load_or_register(
        config_path,
        central_url,
        token,
        central_factory=lambda url: CentralClient(url, timeout=timeout),
    )
    gost = GostClient(gost_api_url, metrics_base_url=gost_metrics_url, timeout=timeout)

    run_loop(
        central,
        gost,
        iterations=None,
        sleep_fn=time.sleep,
        interval_seconds=interval_seconds,
    )


if __name__ == "__main__":
    main()
