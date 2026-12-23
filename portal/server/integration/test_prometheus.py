"""Prometheus itself, the version of the chart, with the alert rules of the chart and invented numbers.

The rules are rendered from k8s/charts/observability by Helm (only its waiting times are shortened, which the
chart allows). A small web server answers as the exporters, the appliers and Kafka Connect do.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.monitoring import Monitoring
from portal_server.connectors import prometheus

REPOSITORY = Path(__file__).resolve().parents[3]
CHART = REPOSITORY / "k8s/charts/observability"
PROMETHEUS = "prom/prometheus:v3.17.0"  # the Prometheus of the chart: k8s/scripts/install-tools.sh
HELM = "alpine/helm:3.22.2"
PORTS = 8000, 9090


def docker(*arguments: str) -> str:
    result = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"docker {arguments[0]}: {result.stderr}"
    return result.stdout


def render_rules(folder: Path) -> str:
    """The `spec` of the PrometheusRule, without the upstream chart, which holds no rule of ours."""
    chart = folder / "chart"
    shutil.copytree(CHART, chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
    shutil.copytree(REPOSITORY / "k8s/charts/common", chart / "charts/data-stack-common")
    about = yaml.safe_load((chart / "Chart.yaml").read_text())
    about["dependencies"] = [d for d in about["dependencies"] if d["name"] == "data-stack-common"]
    (chart / "Chart.yaml").write_text(yaml.safe_dump(about))
    command = ["template", "observability", "/chart", "--show-only", "templates/alerts.yaml"]
    command += ["--set", "alerts.for=4s", "--set", "alerts.window=20s"]
    out = docker("run", "--rm", "--volume", f"{chart}:/chart:ro", HELM, *command)
    return yaml.safe_dump(yaml.safe_load(out)["spec"])


def exporters(pipelines: list[str]) -> dict[str, str]:
    """What each target serves: one failed pipeline, one live table that is 15 minutes behind."""
    airflow = "".join(
        f'airflow_dag_last_run_failed{{dag_id="{name}"}} {int(name == "commerce__lake_daily")}\n'
        f'airflow_dag_overdue_seconds{{dag_id="{name}"}} 0\n'
        for name in pipelines
    )
    tables = {"sales-commerce": ["orders", "order_items", "payments", "customers"]}
    tables["operations-mysql"] = ["inventory", "stock_movements", "shipments", "shipment_events"]
    found = {"airflow-exporter": airflow, "replication-slot-exporter": SLOT}
    for applier, names in tables.items():
        found[applier] = "".join(
            f'cdc_applier_lag_seconds{{table="{name}"}} {900 if name == "orders" else 0}\n'
            f'cdc_applier_lag_messages{{table="{name}"}} {40 if name == "orders" else 0}\n'
            for name in names
        )
    found["kafka-connect"] = "".join(
        f'kafka_connect_connector_task_running{{connector="{name}",task="0"}} 1\n'
        for name in ("cdc-sales-commerce-pg", "cdc-operations-operations-mysql")
    )
    return found


SLOT = 'postgres_replication_slot_retained_bytes{slot_name="cdc_sales_commerce_pg"} 1000\n'


def config(exporter: str) -> str:
    """The labels that the PodMonitors of the chart give: templates/monitors.yaml."""
    jobs = [
        ("airflow-exporter", {"instance": "airflow-exporter"}, ["airflow-exporter"]),
        ("replication-slot-exporter", {"instance": "replication-slot-exporter"}, None),
        ("cdc-applier", {"applier": "sales-commerce", "instance": "sales-commerce"}, ["sales-commerce"]),
        ("cdc-applier", {"applier": "operations-mysql", "instance": "operations-mysql"}, None),
        ("kafka-connect", {}, ["kafka-connect"]),
    ]
    scrapes = []
    for number, (job, labels, _) in enumerate(jobs):
        path = labels.get("applier", job)
        scrapes.append(
            {
                "job_name": f"{job}-{number}",
                "metrics_path": f"/{path}",
                "static_configs": [{"targets": [f"{exporter}:8000"], "labels": {**labels, "job": job}}],
            }
        )
    shared = {"scrape_interval": "1s", "evaluation_interval": "1s", "scrape_timeout": "1s"}
    content = {"global": shared, "rule_files": ["rules.yaml"], "scrape_configs": scrapes}
    for scrape in scrapes:
        scrape["fallback_scrape_protocol"] = "PrometheusText0.0.4"
    return yaml.safe_dump(content)


class Platform:
    def __init__(self, address: str, served: Path) -> None:
        self.address, self.served = address, served

    def serve(self, files: dict[str, str]) -> None:
        for path in self.served.iterdir():
            path.write_text(files.get(path.name, ""))

    def look(self, **settings: str) -> dict:
        tool = prometheus.connect({"PORTAL_PROMETHEUS_URL": self.address, **settings})
        found = Monitoring(tool, REPOSITORY)
        result = add_connections(read_catalog(REPOSITORY), [found])
        result["byId"] = {table["id"]: table for table in result["tables"]}
        return result

    def until(self, ready: Callable[[dict], bool], seconds: int = 90) -> dict:
        end = time.monotonic() + seconds
        while True:
            result = self.look()
            if ready(result):
                return result
            assert time.monotonic() < end, result.get("monitoring", away(result))
            time.sleep(1)


def names(result: dict) -> set[str]:
    return {alert["name"] for alert in result.get("monitoring", {}).get("alerts", [])}


@pytest.fixture(scope="module")
def pipelines() -> list[str]:
    tables = read_catalog(REPOSITORY)["tables"]
    return sorted(
        {t["madeBy"]["pipeline"] for t in tables if "madeBy" in t and t["madeBy"]["engine"] != "cdc"}
    )


@pytest.fixture(scope="module")
def platform(tmp_path_factory, pipelines) -> Iterator[Platform]:
    folder = tmp_path_factory.mktemp("prometheus")
    served, settings = folder / "served", folder / "etc"
    served.mkdir()
    settings.mkdir()
    for name, content in exporters(pipelines).items():
        (served / name).write_text(content)
    network = f"portal-test-{uuid.uuid4().hex[:8]}"
    exporter, server = f"{network}-exporter", f"{network}-prometheus"
    (settings / "prometheus.yml").write_text(config(exporter))
    (settings / "rules.yaml").write_text(render_rules(folder))
    for path in (folder, served, settings, *served.iterdir(), *settings.iterdir()):
        path.chmod(0o755)  # the containers run as other users
    docker("network", "create", network)
    try:
        web = ["python", "-m", "http.server", "8000", "--directory", "/served"]
        shared = ["run", "--detach", "--network", network, "--memory", "512m"]
        docker(*shared, "--name", exporter, "--volume", f"{served}:/served:ro", "python:3.12-slim", *web)
        options = ["--publish", "127.0.0.1::9090", "--volume", f"{settings}:/etc/portal-test:ro"]
        flag = "--config.file=/etc/portal-test/prometheus.yml"
        docker(*shared, "--name", server, *options, PROMETHEUS, flag)
        address = f"http://{docker('port', server, '9090/tcp').splitlines()[0]}"
        _wait(f"{address}/-/ready", server)
        yield Platform(address, served)
    finally:
        for name in (exporter, server):
            subprocess.run(["docker", "rm", "--force", "--volumes", name], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", network], capture_output=True, check=False)


def _wait(url: str, name: str) -> None:
    end = time.monotonic() + 60
    while True:
        try:
            with urllib.request.urlopen(url, timeout=3):  # noqa: S310
                return
        except (urllib.error.URLError, OSError):
            assert time.monotonic() < end, docker("logs", "--tail", "30", name)
            time.sleep(1)


def test_a_real_alert_fires_and_a_live_table_shows_its_delay(platform, pipelines):
    wanted = {"PipelineFailed", "CdcApplierBehind"}
    result = platform.until(lambda r: names(r) >= wanted and not r["monitoring"]["unknown"])
    assert names(result) == wanted
    alerts = {alert["name"]: alert for alert in result["monitoring"]["alerts"]}
    assert alerts["CdcApplierBehind"]["tables"] == ["silver-sales-orders"]
    assert "gold-commerce-daily-sales" in alerts["PipelineFailed"]["tables"]
    assert all(alert["since"] and alert["steps"] and alert["runbook"] for alert in alerts.values())
    watch = result["byId"]["silver-sales-orders"]["watch"]
    assert watch == {"unknown": [], "delaySeconds": 900, "waiting": 40}


def test_missing_metrics_are_unknown_and_the_rules_of_the_chart_say_so(platform, pipelines):
    platform.serve({})
    try:
        wanted = {"CdcConnectorDown"}
        result = platform.until(lambda r: names(r) >= wanted and r["monitoring"]["unknown"])
        # The targets still answer, so the rules on `up` (applier down, ...DataMissing) stay silent:
        # only the portal can say that the numbers are not there.
        unknown = " ".join(result["monitoring"]["unknown"])
        assert "No data about the runs of" in unknown
        assert "No delay is known for" in unknown
        watch = result["byId"]["silver-sales-orders"]["watch"]
        assert "delaySeconds" not in watch
        assert watch["unknown"]
    finally:
        platform.serve(exporters(pipelines))


def test_the_portal_cannot_change_prometheus(platform):
    """The chart does not switch the admin API on: without it, Prometheus refuses to delete or stop."""
    for path in ("/api/v1/admin/tsdb/delete_series?match[]=up", "/-/quit", "/-/reload"):
        request = urllib.request.Request(platform.address + path, method="POST")  # noqa: S310
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=5)  # noqa: S310
        assert error.value.code in (403, 405, 500), path


def test_prometheus_that_is_away_says_so():
    found = Monitoring(prometheus.connect({"PORTAL_PROMETHEUS_URL": "http://127.0.0.1:9"}), REPOSITORY)
    result = add_connections(read_catalog(REPOSITORY), [found])
    assert away(result) == {"monitoring": "Prometheus does not answer."}
    assert answered(result) == ["files"]
    assert prometheus.TIMEOUT * 2 < 10
