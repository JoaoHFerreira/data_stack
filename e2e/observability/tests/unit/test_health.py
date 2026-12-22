"""The checks on answers in the form that Prometheus and Grafana gave, one thing wrong at a time."""

import pytest

from observability_e2e.chart import ChartExpectations
from observability_e2e.health import dashboard_problem, noise, rule_problem, target_problem

EXPECTED = ChartExpectations(
    targets=frozenset({"kafka-connect", "cdc-applier/sales-commerce"}), dashboards=frozenset({"cdc"})
)
CONNECT = {"labels": {"job": "kafka-connect", "instance": "10.0.0.9:9404"}, "health": "up", "lastError": ""}
APPLIER = {"labels": {"job": "cdc-applier", "applier": "sales-commerce"}, "health": "up", "lastError": ""}
DOWN = {"health": "down", "lastError": "connection refused"}
RULE = {"name": "CdcApplierDown", "health": "ok", "query": 'absent(up{job="cdc-applier"}[2m])', "alerts": []}
ALERT = {"state": "pending", "labels": {"alertname": "CdcApplierDown", "applier": "sales-commerce"}}


class FakePrometheus:
    def __init__(self, targets=(), rules=(), series=('{__name__="up",job="cdc-applier"}',)):
        self._targets = list(targets)
        self._rules = list(rules)
        self._series = series

    def targets(self):
        return self._targets

    def rule_groups(self):
        return [{"rules": self._rules}]

    def query(self, expression):
        return [{"value": [0, "1"]}] if expression in self._series else []

    def parse(self, _):
        matchers = [{"name": "__name__", "type": "=", "value": "up"}]
        matchers.append({"name": "job", "type": "=", "value": "cdc-applier"})
        selector = {"type": "matrixSelector", "name": "up", "range": 120000, "matchers": matchers}
        return {"type": "call", "func": {"name": "absent"}, "args": [selector]}


class FakeAlertmanager:
    def __init__(self, *alerts):
        self._alerts = alerts

    def alerts(self):
        return self._alerts


class FakeGrafana:
    def __init__(self, result, folder="Data stack"):
        self._result = result
        self._folder = folder

    def dashboards(self):
        return {"cdc": self._folder}

    def panels(self, _):
        return [{"title": "Appliers running", "targets": [{"refId": "A", "expr": "sum(up)"}]}]

    def run_queries(self, _):
        return {"A": self._result}


def frame(*values):
    fields = [{"name": "Time", "type": "time"}, {"name": "Value", "type": "number"}]
    return {"schema": {"fields": fields}, "data": {"values": [[1700000000000] * len(values), list(values)]}}


def test_every_expected_target_is_up():
    assert target_problem(FakePrometheus([CONNECT, APPLIER]), EXPECTED) is None


@pytest.mark.parametrize(
    ("targets", "problem"),
    [
        ([CONNECT], "no target cdc-applier/sales-commerce"),
        ([CONNECT, {**APPLIER, **DOWN}], "cdc-applier/sales-commerce is down: connection refused"),
        ([CONNECT, APPLIER, {**CONNECT, **DOWN}], "kafka-connect is down: connection refused"),
        ([CONNECT, APPLIER, {**CONNECT, "labels": {"job": "other"}}], "unexpected target other"),
        ([], "no target cdc-applier/sales-commerce; no target kafka-connect"),
    ],
)
def test_a_target_that_is_missing_down_or_unknown(targets, problem):
    assert target_problem(FakePrometheus(targets), EXPECTED) == problem


def test_rules_that_work():
    assert rule_problem(FakePrometheus(rules=[RULE]), expected_rules=1) is None


def test_the_rules_of_the_chart_are_not_loaded():
    assert rule_problem(FakePrometheus(), 1) == "Prometheus has 0 alert rules, the chart 1"


def test_a_rule_that_cannot_be_evaluated():
    broken = {**RULE, "health": "err", "lastError": "many-to-many matching"}
    assert "CdcApplierDown is err: many-to-many" in rule_problem(FakePrometheus(rules=[broken]), 1)


def test_a_rule_that_reads_a_series_nobody_sends():
    problem = rule_problem(FakePrometheus(rules=[RULE], series=()), 1)
    assert problem == 'no series {__name__="up",job="cdc-applier"}'


def test_a_panel_with_numbers():
    assert dashboard_problem(FakeGrafana({"frames": [frame(None, 0)]}), EXPECTED) is None


@pytest.mark.parametrize(
    ("result", "problem"),
    [
        ({"frames": []}, "no data for sum(up)"),
        ({"frames": [frame()]}, "no data for sum(up)"),
        ({"frames": [frame(None)]}, "no data for sum(up)"),
        ({"error": "connection refused"}, "connection refused for sum(up)"),
    ],
)
def test_a_panel_without_numbers(result, problem):
    assert dashboard_problem(FakeGrafana(result), EXPECTED) == f"cdc, panel 'Appliers running': {problem}"


def test_a_dashboard_that_is_not_loaded():
    assert dashboard_problem(FakeGrafana({}, folder=""), EXPECTED) == "dashboard cdc is in folder ''"


def test_silence():
    assert noise(FakePrometheus(rules=[RULE]), FakeAlertmanager()) is None


def test_a_waiting_alert_is_noise():
    problem = noise(FakePrometheus(rules=[{**RULE, "alerts": [ALERT]}]), FakeAlertmanager())
    assert problem.startswith("CdcApplierDown is pending")


def test_an_alert_that_only_alertmanager_still_has_is_noise():
    problem = noise(FakePrometheus(rules=[RULE]), FakeAlertmanager({"labels": ALERT["labels"]}))
    assert problem.startswith("Alertmanager still has")
