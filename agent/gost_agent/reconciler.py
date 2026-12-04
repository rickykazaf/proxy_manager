"""Reconciler for desired vs. actual gost state."""


def service_name_for_rule(rule_id: int) -> str:
    """Generate a service name for a rule ID.

    Args:
        rule_id: The rule identifier.

    Returns:
        Service name in the format "rule-{rule_id}".
    """
    return f"rule-{rule_id}"


def compute_actions(desired_rules: list[dict], current_services: list[dict]) -> tuple[list[dict], list[str]]:
    """Compute actions to reconcile desired rules with current services.

    Args:
        desired_rules: List of desired rule dicts, each with "rule_id", "listen_port",
                      "target_host", "target_port".
        current_services: List of current service dicts, each with "name".

    Returns:
        Tuple of (to_add, to_remove_names):
        - to_add: desired rules whose service name is not present in current_services.
        - to_remove_names: service names in current_services that start with "rule-"
                          and whose rule_id is not in desired_rules.
    """
    # Build set of desired rule IDs for quick lookup
    desired_rule_ids = {rule["rule_id"] for rule in desired_rules}

    # Build set of current service names
    current_service_names = {service["name"] for service in current_services}

    # Find rules to add: rules whose service name doesn't exist in current services
    to_add = [
        rule for rule in desired_rules
        if service_name_for_rule(rule["rule_id"]) not in current_service_names
    ]

    # Find services to remove: services starting with "rule-" whose rule_id is not desired
    to_remove_names = []
    for service in current_services:
        service_name = service["name"]
        if service_name.startswith("rule-"):
            # Extract rule_id from service name
            try:
                rule_id = int(service_name[5:])  # Skip "rule-" prefix
                if rule_id not in desired_rule_ids:
                    to_remove_names.append(service_name)
            except (ValueError, IndexError):
                # Skip malformed service names that start with "rule-" but don't have valid rule_id
                pass

    return to_add, to_remove_names
