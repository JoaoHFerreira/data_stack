"""The test must follow the charts, the pipeline and the CI registry, and only shorten the waiting."""

import re
import tomllib
from pathlib import Path

import yaml

from observability_e2e.chart import CHART, ChartExpectations
from observability_e2e.rules import rule_differences

ROOT = Path(__file__).resolve().parents[4]
E2E = ROOT / "e2e/observability"
SCRIPT = (E2E / "scripts/kind-observability-e2e.sh").read_text()
MAY_BE_SHORTENED = {
    "alerts.for",
    "alerts.window",
    "sqlExporter.scrapeInterval",
    "cdc.scrapeInterval",
    "kube-prometheus-stack.prometheus.prometheusSpec.evaluationInterval",
}
WINDOWS = ("10m", "2m")
DEFAULT = [
    {"alert": "Down", "expr": "absent(avg_over_time(up[10m]) >= 0.5)\n", "for": "5m"},
    {"alert": "Failed", "expr": "failed == 1\n"},
]
SHORTENED = [
    {"alert": "Down", "expr": "absent(avg_over_time(up[2m]) >= 0.5)\n", "for": "1m"},
    {"alert": "Failed", "expr": "failed == 1\n"},
]


def script_variable(name):
    return re.search(rf"^{name}=(\S+)$", SCRIPT, re.M)[1]


def paths(values, prefix=""):
    for key, value in values.items():
        if isinstance(value, dict):
            yield from paths(value, f"{prefix}{key}.")
        else:
            yield prefix + key


def test_the_values_only_shorten_the_waiting():
    values = yaml.safe_load((E2E / "values-observability.yaml").read_text())
    assert set(paths(values)) <= MAY_BE_SHORTENED


def test_shorter_waiting_is_no_difference():
    assert rule_differences(DEFAULT, SHORTENED, WINDOWS) == []


def test_another_threshold_is_a_difference():
    easier = [{**SHORTENED[0], "expr": "absent(avg_over_time(up[2m]) >= 0.9)\n"}, SHORTENED[1]]
    assert len(rule_differences(DEFAULT, easier, WINDOWS)) == 1


def test_a_rule_that_no_longer_waits_is_a_difference():
    eager = [{key: value for key, value in SHORTENED[0].items() if key != "for"}, SHORTENED[1]]
    assert len(rule_differences(DEFAULT, eager, WINDOWS)) == 1


def test_a_missing_rule_is_a_difference():
    assert rule_differences(DEFAULT, SHORTENED[:1], WINDOWS) == ["2 rules by default, 1 in the test"]


def test_the_expectations_come_from_the_chart():
    expected = ChartExpectations.load()
    monitors = re.findall(
        r'"component" "([a-z-]+-exporter)"', (CHART / "templates/monitors.yaml").read_text()
    )
    assert monitors
    assert set(monitors) | {"kafka-connect"} <= expected.targets
    assert expected.dashboards == {"data-stack-pipelines", "data-stack-cdc"}


def test_what_the_script_breaks_is_watched_by_the_chart():
    cdc = yaml.safe_load((CHART / "values.yaml").read_text())["cdc"]
    assert script_variable("APPLIER") in cdc["applierJobs"]
    assert script_variable("CONNECTOR") in cdc["connectors"]


def test_the_pipeline_uses_the_applier_image_and_the_lake_password_of_cdc():
    domain, name = script_variable("DAG").split("__")
    pipeline = yaml.safe_load((ROOT / f"airflow/dags/domains/{domain}/{name}.yaml").read_text())
    for task in pipeline["tasks"]:
        assert task["image"].startswith("cdc-applier:")
        assert task["namespace"] == "cdc"
        assert {"secret": "lake-s3-credentials", "optional": True} in task["env_from"]


def test_ci_runs_this_test_when_a_part_changes():
    component = tomllib.loads((ROOT / "ci/components.toml").read_text())["components"]["e2e-observability"]
    assert {"cdc", "k8s", "oltp-simulator"} <= set(component["depends_on"])
    pipeline = f"airflow/dags/domains/{script_variable('DAG').replace('__', '/')}.yaml"
    shared = {"e2e/scripts/kind-lib.sh", "e2e/cdc/scripts/install-cdc.sh", "e2e/values-airflow.yaml"}
    assert shared | {pipeline} <= set(component["paths"])
