"""Prometheus, with a copy of its answers: the names and labels are those of the observability chart."""

from __future__ import annotations

import io
import json
import re
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections, monitoring
from portal_server.connections.monitoring import Monitoring
from portal_server.connectors import prometheus

REPOSITORY = Path(__file__).resolve().parents[3]
SINCE = "2026-05-01T10:00:00Z"
ALL_RULES = tuple(monitoring.PLAIN)
CONNECTOR = "cdc-live-shop-pg"


def rule(name, *alerts, health="ok"):
    return {"name": name, "type": "alerting", "health": health, "alerts": list(alerts)}


def firing(name, state="firing", **labels):
    return {
        "labels": {"alertname": name, "severity": "critical", **labels},
        "annotations": {"summary": f"{name} happened", "runbook_url": "https://example.org/run#x"},
        "state": state,
        "activeAt": SINCE,
    }


def sample(name, value=1, **labels):
    return {"metric": {"__name__": name, **labels}, "value": [0, str(value)]}


HEALTHY = [
    *(
        sample(metric, 0, dag_id="shop__daily")
        for metric in ("airflow_dag_last_run_failed", "airflow_dag_overdue_seconds")
    ),
    sample("cdc_applier_lag_seconds", 0, applier="shop", table="orders"),
    sample("cdc_applier_lag_messages", 0, applier="shop", table="orders"),
    sample("cdc_applier_lag_seconds", 754.2, applier="stock", table="stock"),
    sample("kafka_connect_connector_task_running", connector=CONNECTOR),
    sample("kafka_connect_connector_task_running", connector="cdc-live-stock-mysql"),
    sample("postgres_replication_slot_retained_bytes", 100, slot_name="cdc_live_shop_pg"),
]


@pytest.fixture
def repository(repository):
    # The copy of the repository has tables with no `name`; the applier file gives each live table one.
    values = repository / "k8s/charts/cdc-applier/values.yaml"
    text = values.read_text().replace("{topic: cdc.live.shop_pg", "{name: orders, topic: cdc.live.shop_pg")
    values.write_text(text.replace("{topic: cdc.live.stock", "{name: stock, topic: cdc.live.stock"))
    return repository


class Answers:
    """Stands for Prometheus: keeps what it was asked."""

    def __init__(self, rules=(), series=()):
        self.asked = []
        self.answers = {
            "/api/v1/rules": {"groups": [{"rules": list(rules)}]},
            "/api/v1/query": {"resultType": "vector", "result": list(series)},
        }

    def __call__(self, address, timeout):
        assert isinstance(address, str), "a string, so only GET"
        assert timeout <= prometheus.TIMEOUT
        parts = urllib.parse.urlsplit(address)
        self.asked.append(parts.path)
        body = json.dumps({"status": "success", "data": self.answers[parts.path]})
        return io.BytesIO(body.encode())


def look(repository, monkeypatch, rules=None, series=HEALTHY, **settings):
    answers = Answers([rule(name) for name in ALL_RULES] if rules is None else rules, series)
    monkeypatch.setattr(prometheus.urllib.request, "urlopen", answers)
    tool = prometheus.connect({"PORTAL_PROMETHEUS_URL": "http://prometheus:9090", **settings})
    found = Monitoring(tool, repository)
    result = add_connections(read_catalog(repository), [found])
    result["asked"] = answers.asked
    result["byId"] = {table["id"]: table for table in result["tables"]}
    return result


def test_without_an_address_nothing_is_connected():
    assert prometheus.connect({}) is None


def test_all_is_quiet_and_known(repository, monkeypatch):
    result = look(repository, monkeypatch)
    assert answered(result) == ["files", "monitoring"]
    assert result["monitoring"] == {"alerts": [], "unknown": []}
    assert result["asked"] == ["/api/v1/rules", "/api/v1/query"]
    assert result["byId"]["silver-shop-orders"]["watch"] == {"unknown": []}
    assert result["byId"]["silver-live-orders"]["watch"] == {"unknown": [], "delaySeconds": 0, "waiting": 0}
    assert result["byId"]["silver-live-stock"]["watch"]["delaySeconds"] == 754
    assert "watch" not in result["byId"]["source-shop-sales-orders"]


def test_missing_metrics_are_unknown_and_not_good(repository, monkeypatch):
    result = look(repository, monkeypatch, series=[])
    unknown = " ".join(result["monitoring"]["unknown"])
    assert "No data about the runs of: shop__daily." in unknown
    assert "No delay is known for: shop: orders, stock: stock." in unknown
    assert CONNECTOR in unknown
    assert "source database keeps" in unknown
    watch = result["byId"]["silver-live-orders"]["watch"]
    assert "delaySeconds" not in watch
    assert "no data about the delay" in watch["unknown"][0]
    assert result["byId"]["silver-shop-orders"]["watch"]["unknown"] != []


def test_without_the_rules_no_alert_means_nothing(repository, monkeypatch):
    result = look(repository, monkeypatch, rules=[])
    assert result["monitoring"]["unknown"] == [
        "Prometheus has none of the alert rules of the platform, so no alert means nothing."
    ]
    assert result["byId"]["silver-shop-orders"]["watch"]["unknown"] != []


def test_a_rule_that_cannot_be_evaluated_is_not_checked(repository, monkeypatch):
    rules = [rule(name, health="err" if name == "PipelineFailed" else "ok") for name in ALL_RULES]
    result = look(repository, monkeypatch, rules=rules)
    assert result["monitoring"]["unknown"] == ["These alerts are not being checked: PipelineFailed."]


@pytest.mark.parametrize(
    ("name", "labels", "tables"),
    [
        ("PipelineFailed", {"dag_id": "shop__daily"}, 3),
        ("PipelineLate", {"dag_id": "other__pipeline"}, 0),
        ("CdcApplierBehind", {"applier": "stock", "table": "stock"}, ["silver-live-stock"]),
        ("CdcApplierDown", {"applier": "shop"}, ["silver-live-orders"]),
        ("CdcConnectorDown", {"connector": CONNECTOR}, ["silver-live-orders"]),
        ("CdcConnectorDown", {"server": "cdc.live.stock_mysql"}, ["silver-live-stock"]),
        ("CdcConnectorBehind", {"server": "cdc.live.unknown"}, 0),
        ("ReplicationSlotGrowing", {"slot_name": "cdc_live_shop_pg"}, 0),
        ("SomebodyElsesAlert", {"applier": "shop"}, 0),
    ],
)
def test_an_alert_is_at_a_table_only_when_its_labels_name_it(repository, monkeypatch, name, labels, tables):
    rules = [rule(other) for other in ALL_RULES if other != name] + [rule(name, firing(name, **labels))]
    (alert,) = look(repository, monkeypatch, rules=rules)["monitoring"]["alerts"]
    if isinstance(tables, int):
        assert len(alert["tables"]) == tables
    else:
        assert alert["tables"] == tables
    assert (alert["name"], alert["since"], alert["severity"]) == (name, SINCE, "critical")
    assert alert["means"] and alert["todo"]


def test_an_alert_that_only_waits_is_not_shown(repository, monkeypatch):
    rules = [rule("PipelineFailed", firing("PipelineFailed", state="pending", dag_id="shop__daily"))]
    assert look(repository, monkeypatch, rules=rules)["monitoring"]["alerts"] == []


def test_the_link_to_grafana_is_a_web_address_without_a_password(repository, monkeypatch):
    for address, shown in [
        ("http://localhost:3001/", "http://localhost:3001"),
        ("http://admin:secret@localhost:3001", None),
        ("javascript:alert(1)", None),
    ]:
        result = look(repository, monkeypatch, PORTAL_PROMETHEUS_GRAFANA_URL=address)
        link = {"dashboards": {"title": "Grafana", "link": shown}} if shown else {}
        assert {k: v for k, v in result["monitoring"].items() if k == "dashboards"} == link


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (urllib.error.URLError("refused"), "Prometheus does not answer."),
        (TimeoutError(), "Prometheus does not answer."),
        (
            urllib.error.HTTPError("http://u:secret@p", 401, "no", {}, None),  # type: ignore[arg-type]
            "Prometheus answers with an error (401).",
        ),
        (io.BytesIO(b"<html>"), "The answer of Prometheus cannot be read."),
        (io.BytesIO(b'{"status": "error"}'), "Prometheus answers with an error."),
    ],
)
def test_prometheus_that_is_away_costs_only_its_part(repository, monkeypatch, failure, said):
    def ask(*_, **__):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(prometheus.urllib.request, "urlopen", ask)
    tool = prometheus.connect({"PORTAL_PROMETHEUS_URL": "http://u:secret@prometheus:9090"})
    found = Monitoring(tool, repository)
    result = add_connections(read_catalog(repository), [found])
    assert away(result) == {"monitoring": said}
    assert result["tables"] and "monitoring" not in result


def test_every_rule_of_the_chart_has_plain_words_and_steps():
    chart = REPOSITORY / "k8s/charts/observability"
    names = set(re.findall(r'"name" "(\w+)"', (chart / "templates/alerts.yaml").read_text()))
    assert names == set(monitoring.PLAIN)
    assert names == set(monitoring.PIPELINE_RULES + monitoring.CDC_RULES + monitoring.SLOT_RULES) | {
        "PipelineDataMissing",
        "ReplicationSlotDataMissing",
    }
    steps = monitoring._runbook(REPOSITORY)
    assert all(steps[name] for name in names)
    assert not any("](" in step or "`" in step for found in steps.values() for step in found)


def test_the_live_tables_of_this_repository_are_matched():
    live = monitoring._live(REPOSITORY)
    assert live
    assert all(item.connector and item.table_id.startswith("silver-") for item in live)
    chart = (REPOSITORY / "k8s/charts/observability/values.yaml").read_text()
    assert all(item.connector in chart and item.applier in chart for item in live)
