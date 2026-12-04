"""Reconciler for desired vs. actual gost state."""

from __future__ import annotations

from gost_agent.gost_client import format_host_port


def service_name_for_rule(rule_id: int) -> str:
    """Generate a service name for a rule ID.

    Args:
        rule_id: The rule identifier.

    Returns:
        Service name in the format "rule-{rule_id}".
    """
    return f"rule-{rule_id}"


def _desired_config(rule: dict) -> tuple[int, str]:
    """The (listen_port, "host:port" target) a rule should be running with."""
    return rule["listen_port"], format_host_port(rule["target_host"], rule["target_port"])


def _running_config(service: dict) -> tuple[int, str] | None:
    """Extract (listen_port, target addr) from a gost ``ServiceConfig`` dict.

    Real gost's ``GET /config/services`` returns each service's full
    ``ServiceConfig`` (``addr`` like ``":7878"`` and
    ``forwarder.nodes[].addr`` like ``"host:port"``), which is what lets us
    detect drift without tracking "what we last told gost" locally --
    and, unlike a local record, it also reflects reality after a gost
    restart or a manual change.

    Returns ``None`` when the entry carries no config at all (just
    ``{"name": ...}``): that is treated as "config unknown, assume it
    matches" so a bare listing never causes endless remove/re-add churn.
    A config that is present but not a single-target forward (zero or
    several nodes, unparseable port) is returned as a sentinel that will
    never equal a desired config, so it gets re-created.
    """
    addr = service.get("addr")
    forwarder = service.get("forwarder")
    if addr is None and forwarder is None:
        return None

    nodes = (forwarder or {}).get("nodes") or []
    try:
        listen_port = int(str(addr).rsplit(":", 1)[-1])
    except ValueError:
        return (-1, "")
    if len(nodes) != 1:
        return (-1, "")
    return listen_port, str(nodes[0].get("addr", ""))


def compute_actions(desired_rules: list[dict], current_services: list[dict]) -> tuple[list[dict], list[str]]:
    """Compute actions to reconcile desired rules with current services.

    Args:
        desired_rules: List of desired rule dicts, each with "rule_id", "listen_port",
                      "target_host", "target_port".
        current_services: List of current gost service dicts, each with
                          "name" and (from real gost) the full ServiceConfig.

    Returns:
        Tuple of (to_add, to_remove_names):
        - to_add: desired rules whose service is missing, or present but
          running a different listen port/target (drifted, e.g. after an
          admin PATCH).
        - to_remove_names: service names starting with "rule-" whose rule_id
          is not desired, plus the names of drifted services. A drifted
          rule therefore appears in BOTH lists: the caller removes the old
          service first, then re-adds it with the new config.
    """
    current_by_name = {service["name"]: service for service in current_services}
    desired_rule_ids = {rule["rule_id"] for rule in desired_rules}

    to_add = []
    drifted_names = []
    for rule in desired_rules:
        name = service_name_for_rule(rule["rule_id"])
        service = current_by_name.get(name)
        if service is None:
            to_add.append(rule)
            continue
        running = _running_config(service)
        if running is not None and running != _desired_config(rule):
            to_add.append(rule)
            drifted_names.append(name)

    to_remove_names = []
    for service in current_services:
        service_name = service["name"]
        if service_name.startswith("rule-"):
            try:
                rule_id = int(service_name[5:])  # Skip "rule-" prefix
            except ValueError:
                # Malformed "rule-..." name not created by this agent.
                continue
            if rule_id not in desired_rule_ids:
                to_remove_names.append(service_name)

    return to_add, to_remove_names + drifted_names
