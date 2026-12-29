"""The test must follow the charts: the captured tables, the publication and the versions."""

import re
import tomllib
from pathlib import Path

import pytest
import yaml

from cdc_e2e.changes import CHANGES
from cdc_e2e.scenario import CONNECTOR_INSTANCE, MARKER_TABLE, PUBLICATION, RELOADED_TABLE
from cdc_e2e.tables import load_captured_tables

ROOT = Path(__file__).resolve().parents[4]
CHARTS = ROOT / "k8s/charts"


def chart_values(chart):
    return yaml.safe_load((CHARTS / chart / "values.yaml").read_text())


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    """The tables of the chart's jobs, from the ConfigMap that the chart makes of them."""
    jobs = chart_values("cdc-applier")["jobs"]
    config_map = tmp_path_factory.mktemp("jobs") / "configmap.yaml"
    files = {f"{name}.yaml": yaml.safe_dump(job["spec"]) for name, job in jobs.items()}
    config_map.write_text(yaml.safe_dump({"data": files}))
    return load_captured_tables(config_map)


def test_the_applier_reads_the_tables_that_debezium_captures(tables):
    captured = set()
    for item in chart_values("kafka")["connectors"]["items"]:
        instance = (ROOT / "cdc/connectors/instances" / item["instance"]).read_text()
        captured |= set(re.search(r"^TABLE_INCLUDE_LIST=(.+)$", instance, re.M)[1].split(","))
    assert {table.source for table in tables} == captured


def test_every_table_gets_an_insert_an_update_and_a_delete(tables):
    changed = {(change.connector, table, change.operation) for change in CHANGES for table in change.tables}
    operations = ("insert", "update", "delete")
    assert changed == {(table.connector, table.source, op) for table in tables for op in operations}


def test_the_columns_that_the_connectors_leave_out_are_known(tables):
    left_out = {table.source: table.left_out for table in tables if table.left_out}
    assert {"email", "phone"} <= left_out["crm.customers"]
    assert set(left_out) == {"crm.customers", "sales.orders", "sales.payments"} | {
        "operations.shipments",
        "operations.shipment_events",
    }


def test_both_delete_modes_are_covered(tables):
    assert {table.soft_delete for table in tables} == {True, False}


def test_the_reload_uses_the_deployed_connector(tables):
    postgres = chart_values("kafka")["connectors"]["items"][0]
    assert ROOT / "cdc/connectors/instances" / postgres["instance"] == CONNECTOR_INSTANCE
    assert postgres["vars"]["PUBLICATION_NAME"] == PUBLICATION
    assert {RELOADED_TABLE, MARKER_TABLE} <= {table.source for table in tables}


def test_the_connect_image_matches_the_operator_and_the_chart():
    dockerfile = (ROOT / "cdc/infra/connect/Dockerfile").read_text()
    versions = dict(re.findall(r"^ARG (\w+)=(\S+)$", dockerfile, re.M))
    dependencies = yaml.safe_load((CHARTS / "kafka/Chart.yaml").read_text())["dependencies"]
    operator = next(d["version"] for d in dependencies if d["name"] == "strimzi-kafka-operator")
    kafka = chart_values("kafka")
    assert versions["KAFKA_VERSION"] == kafka["kafkaVersion"]
    assert versions["DEBEZIUM_VERSION"] == kafka["connect"]["build"]["debeziumVersion"]
    expected = f"quay.io/strimzi/kafka:{operator}-kafka-${{KAFKA_VERSION}}"
    assert versions["STRIMZI_KAFKA_IMAGE"] == expected


def test_ci_runs_this_test_when_a_part_of_cdc_changes():
    components = tomllib.loads((ROOT / "ci/components.toml").read_text())["components"]
    assert {"cdc", "k8s", "oltp-simulator"} <= set(components["e2e-cdc"]["depends_on"])
