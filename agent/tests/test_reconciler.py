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
