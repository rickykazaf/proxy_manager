"""Tests for ``gost_agent.main`` -- the agent's polling main loop.

Uses lightweight hand-written fakes for ``CentralClient``/``GostClient``
(rather than the real network-backed clients exercised in
``test_central_client.py``/``test_gost_client.py``) since this module's
job is purely to wire those two clients plus the reconciler together
correctly.
"""

import json

import pytest

from gost_agent.main import load_or_register, run_once, run_loop


class FakeCentral:
    """Stands in for ``CentralClient`` with the same method names."""

    def __init__(self):
        self.node_id = None
        self.node_secret = None
        self._register_result = None
        self.desired_state = []
        self.reported = False
        self.reported_stats = None
        self.raise_on_fetch_once = False
        self.last_register_call = None

    def register_returns(self, node_id, node_secret):
        self._register_result = (node_id, node_secret)

    def register(self, token, name):
        self.last_register_call = (token, name)
        self.node_id, self.node_secret = self._register_result
        return self._register_result

    def fetch_desired_state(self):
        if self.raise_on_fetch_once:
            self.raise_on_fetch_once = False
            raise RuntimeError("simulated fetch failure")
        return self.desired_state

    def report(self, rule_stats):
        self.reported = True
        self.reported_stats = rule_stats


class FakeGost:
    """Stands in for ``GostClient`` with the same method names."""

    def __init__(self):
        self.services = []
        self.added = []
        self.removed = []
        self.calls = []  # ("add"|"remove", name) in call order
        self.metrics = {}
        self.fail_add_names = set()
        self.fail_remove_names = set()
        self.fail_metrics = False

    def list_services(self):
        return self.services

    def add_service(self, name, listen_port, target_host, target_port):
        self.calls.append(("add", name))
        if name in self.fail_add_names:
            raise RuntimeError(f"simulated add failure for {name}")
        self.added.append((name, listen_port, target_host, target_port))

    def remove_service(self, name):
        self.calls.append(("remove", name))
        if name in self.fail_remove_names:
            raise RuntimeError(f"simulated remove failure for {name}")
        self.removed.append(name)

    def get_metrics(self):
        if self.fail_metrics:
            raise RuntimeError("simulated metrics failure")
        return self.metrics


@pytest.fixture
def fake_central():
    return FakeCentral()


@pytest.fixture
def fake_gost():
    return FakeGost()


def test_load_or_register_persists_credentials(tmp_path, fake_central):
    path = str(tmp_path / "node.json")
    fake_central.register_returns(7, "secret7")
    client = load_or_register(path, "http://central", token="tok", central_factory=lambda url: fake_central)
    assert client.node_id == 7 and client.node_secret == "secret7"
    assert json.loads(open(path).read()) == {"node_id": 7, "node_secret": "secret7"}


def test_load_or_register_reuses_existing_file(tmp_path):
    path = str(tmp_path / "node.json")
    open(path, "w").write(json.dumps({"node_id": 9, "node_secret": "s9"}))
    client = load_or_register(path, "http://central", token=None)
    assert client.node_id == 9 and client.node_secret == "s9"


def test_run_once_adds_and_removes_and_reports(fake_central, fake_gost):
    fake_central.desired_state = [{"rule_id": 1, "listen_port": 7878, "target_host": "up", "target_port": 1}]
    fake_gost.services = [{"name": "rule-2"}]
    summary = run_once(fake_central, fake_gost)
    assert summary == {"added": 1, "removed": 1, "failed": 0}
    assert fake_gost.added == [("rule-1", 7878, "up", 1)]
    assert fake_gost.removed == ["rule-2"]
    assert fake_central.reported is True


def _rule(rule_id, port):
    return {"rule_id": rule_id, "listen_port": port, "target_host": "up", "target_port": 1}


def _by_id(stats):
    return {entry["rule_id"]: entry for entry in stats}


def test_run_once_removes_before_adding(fake_central, fake_gost):
    fake_central.desired_state = [_rule(1, 7878)]
    fake_gost.services = [{"name": "rule-2"}]
    run_once(fake_central, fake_gost)
    assert fake_gost.calls == [("remove", "rule-2"), ("add", "rule-1")]


def test_run_once_one_failed_add_does_not_block_others(fake_central, fake_gost):
    fake_central.desired_state = [_rule(1, 7001), _rule(2, 7002), _rule(3, 7003)]
    fake_gost.services = [{"name": "rule-9"}]
    fake_gost.fail_add_names = {"rule-1"}
    fake_gost.fail_remove_names = {"rule-9"}
    summary = run_once(fake_central, fake_gost)
    assert summary == {"added": 2, "removed": 0, "failed": 2}
    assert [a[0] for a in fake_gost.added] == ["rule-2", "rule-3"]
    assert fake_central.reported is True


def test_run_once_reports_applied_only_for_confirmed_rules(fake_central, fake_gost):
    fake_central.desired_state = [_rule(1, 7001), _rule(2, 7002), _rule(3, 7003)]
    # rule-3 already running (bare-name entries carry no config, so they
    # are treated as matching -- see reconciler); rule-1 add fails.
    fake_gost.services = [{"name": "rule-3"}]
    fake_gost.fail_add_names = {"rule-1"}
    run_once(fake_central, fake_gost)
    stats = _by_id(fake_central.reported_stats)
    assert stats[1]["applied"] is False
    assert stats[2]["applied"] is True
    assert stats[3]["applied"] is True
    assert (stats[2]["listen_port"], stats[2]["target_host"], stats[2]["target_port"]) == (7002, "up", 1)


def test_run_once_still_reports_applied_when_metrics_fail(fake_central, fake_gost):
    fake_central.desired_state = [_rule(1, 7001)]
    fake_gost.fail_metrics = True
    run_once(fake_central, fake_gost)
    entry = fake_central.reported_stats[0]
    assert entry["applied"] is True
    # No fresh counters -> omitted, so the server keeps its stored stats.
    assert "bytes_in" not in entry and "rate_bps" not in entry


def test_run_once_does_not_report_when_gost_unreachable(fake_central, fake_gost):
    def boom():
        raise RuntimeError("gost down")
    fake_central.desired_state = [_rule(1, 7001)]
    fake_gost.list_services = boom
    with pytest.raises(RuntimeError):
        run_once(fake_central, fake_gost)
    assert fake_central.reported is False


def test_run_loop_survives_iteration_failure(fake_central, fake_gost):
    fake_central.raise_on_fetch_once = True
    sleeps = []
    run_loop(fake_central, fake_gost, iterations=2, sleep_fn=sleeps.append, interval_seconds=5)
    assert sleeps == [5, 5]  # loop completed both iterations despite the first failing


def test_run_once_recreates_drifted_service_remove_then_add(fake_central, fake_gost):
    """PATCHing a rule's port must reach gost: old service removed, new added."""
    fake_central.desired_state = [_rule(1, 7979)]
    fake_gost.services = [{"name": "rule-1", "addr": ":7878",
                           "forwarder": {"nodes": [{"name": "rule-1-target", "addr": "up:1"}]}}]
    summary = run_once(fake_central, fake_gost)
    assert fake_gost.calls == [("remove", "rule-1"), ("add", "rule-1")]
    assert fake_gost.added == [("rule-1", 7979, "up", 1)]
    assert summary == {"added": 1, "removed": 1, "failed": 0}
    assert fake_central.reported_stats[0]["applied"] is True


def test_run_once_drifted_service_whose_remove_fails_is_not_applied(fake_central, fake_gost):
    fake_central.desired_state = [_rule(1, 7979)]
    fake_gost.services = [{"name": "rule-1", "addr": ":7878",
                           "forwarder": {"nodes": [{"name": "rule-1-target", "addr": "up:1"}]}}]
    fake_gost.fail_remove_names = {"rule-1"}
    fake_gost.fail_add_names = {"rule-1"}  # real gost rejects a duplicate name
    run_once(fake_central, fake_gost)
    assert fake_central.reported_stats[0]["applied"] is False


def test_rate_tracker_first_sample_is_zero_then_real_rate():
    from gost_agent.main import RateTracker
    t = [100.0]
    tracker = RateTracker(clock=lambda: t[0])
    assert tracker.rate_bps(1, 1000, 1000) == 0.0
    t[0] = 110.0
    # +5000 bytes (in+out) over 10 s = 500 B/s = 4000 bit/s
    assert tracker.rate_bps(1, 3000, 4000) == 4000.0


def test_rate_tracker_counter_reset_reports_zero():
    from gost_agent.main import RateTracker
    t = [0.0]
    tracker = RateTracker(clock=lambda: t[0])
    tracker.rate_bps(1, 5000, 5000)
    t[0] = 5.0
    assert tracker.rate_bps(1, 10, 10) == 0.0  # gost restarted
    t[0] = 10.0
    assert tracker.rate_bps(1, 20, 20) == 32.0  # +20 B over 5 s = 32 bit/s from new baseline


def test_run_once_reports_rate_from_previous_cycle(fake_central, fake_gost):
    from gost_agent.main import RateTracker
    t = [0.0]
    tracker = RateTracker(clock=lambda: t[0])
    fake_central.desired_state = [_rule(1, 7001)]
    fake_gost.services = [{"name": "rule-1"}]
    fake_gost.metrics = {"rule-1": {"bytes_in": 100, "bytes_out": 100, "conn_count": 1}}
    run_once(fake_central, fake_gost, tracker)
    assert fake_central.reported_stats[0]["rate_bps"] == 0.0
    t[0] = 2.0
    fake_gost.metrics = {"rule-1": {"bytes_in": 600, "bytes_out": 100, "conn_count": 1}}
    run_once(fake_central, fake_gost, tracker)
    assert fake_central.reported_stats[0]["rate_bps"] == 2000.0  # 500 B / 2 s * 8
