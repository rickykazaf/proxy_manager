import pytest
from gost_agent.reconciler import service_name_for_rule, compute_actions


def test_adds_missing_rule():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = []
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired and to_remove == []


def test_no_op_when_already_matching():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == [] and to_remove == []


def test_removes_rule_dropped_from_desired_state():
    desired = []
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == [] and to_remove == ["rule-1"]


def test_leaves_unrelated_service_names_alone():
    desired = []
    current = [{"name": "some-other-service"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_remove == []


def test_mixed_add_and_remove():
    desired = [{"rule_id": 2, "listen_port": 1, "target_host": "up", "target_port": 1}]
    current = [{"name": "rule-1"}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired
    assert to_remove == ["rule-1"]


def _svc(name, port, target):
    """A gost ServiceConfig as real `GET /config/services` returns it."""
    return {"name": name, "addr": f":{port}", "handler": {"type": "tcp"},
            "listener": {"type": "tcp"},
            "forwarder": {"nodes": [{"name": f"{name}-target", "addr": target}]}}


def test_no_op_when_full_config_matches():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = [_svc("rule-1", 7878, "up:1")]
    assert compute_actions(desired, current) == ([], [])


def test_listen_port_change_recreates_service():
    desired = [{"rule_id": 1, "listen_port": 7979, "target_host": "up", "target_port": 1}]
    current = [_svc("rule-1", 7878, "up:1")]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired and to_remove == ["rule-1"]


def test_target_change_recreates_service():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "new", "target_port": 2}]
    current = [_svc("rule-1", 7878, "up:1")]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired and to_remove == ["rule-1"]


def test_gost_normalized_listen_addr_still_matches():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = [_svc("rule-1", 7878, "up:1") | {"addr": "[::]:7878"}]
    assert compute_actions(desired, current) == ([], [])


def test_ipv6_target_matches_bracketed_addr():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "2001:db8::1", "target_port": 1}]
    current = [_svc("rule-1", 7878, "[2001:db8::1]:1")]
    assert compute_actions(desired, current) == ([], [])


def test_unexpected_forwarder_shape_is_recreated():
    desired = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    current = [_svc("rule-1", 7878, "up:1") | {"forwarder": {"nodes": []}}]
    to_add, to_remove = compute_actions(desired, current)
    assert to_add == desired and to_remove == ["rule-1"]
