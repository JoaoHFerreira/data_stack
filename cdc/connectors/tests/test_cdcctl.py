"""Connector config rendering (no Kafka Connect needed)."""

import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import cdcctl

INSTANCES = sorted((HERE.parent / "instances").rglob("*.env"))


def write(tmp_path, text):
    path = tmp_path / "i.env"
    path.write_text(text)
    return path


PG = (
    "TEMPLATE=postgres\nDOMAIN=sales\nSOURCE_NAME=app_pg\nDB_HOST=h\nDB_NAME=app\nDB_USER=u\n"
    "TABLE_INCLUDE_LIST=public.t\n"
)


@pytest.mark.parametrize("path", INSTANCES, ids=lambda p: p.name)
def test_committed_instances_render(path):
    doc = cdcctl.render(path)
    assert doc["name"].startswith("cdc-") and "{{" not in json.dumps(doc["config"])
    assert doc["config"]["key.converter.schemas.enable"] == "true"


def test_defaults_and_naming(tmp_path):
    doc = cdcctl.render(write(tmp_path, PG))
    c = doc["config"]
    assert doc["name"] == "cdc-sales-app_pg"
    assert c["topic.prefix"] == "cdc.sales.app_pg" and c["slot.name"] == "cdc_sales_app_pg"
    assert c["plugin.name"] == "pgoutput" and c["decimal.handling.mode"] == "precise"
    assert c["database.password"] == "${env:CDC_PG_PASSWORD}"  # resolved by Connect, not by us


def test_config_overrides_and_set(tmp_path):
    path = write(tmp_path, PG + "config.heartbeat.action.query=SELECT 1\nconfig.snapshot.mode=no_data\n")
    c = cdcctl.render(path, {"TOPIC_PARTITIONS": "3"})["config"]
    assert c["heartbeat.action.query"] == "SELECT 1" and c["snapshot.mode"] == "no_data"
    assert c["topic.creation.default.partitions"] == "3"


@pytest.mark.parametrize(
    "text, message",
    [
        (PG + "TYPO=1\n", "unknown variable"),
        (PG.replace("DB_HOST=h\n", ""), "required variable"),
        ("DOMAIN=x\n", "TEMPLATE is required"),
        ("TEMPLATE=oracle\n", "unknown TEMPLATE"),
        (PG + "SLOT_NAME={{SLOT_NAME}}\n", "cyclic"),
        (PG + "DOMAIN=again\n", "set twice"),
    ],
)
def test_invalid_instances(tmp_path, text, message):
    with pytest.raises(cdcctl.UsageError, match=message):
        cdcctl.render(write(tmp_path, text))


def test_mysql_template_requires_server_id(tmp_path):
    text = (
        "TEMPLATE=mysql\nDOMAIN=ops\nSOURCE_NAME=m\nDB_HOST=h\nDB_USER=u\nDATABASE_INCLUDE_LIST=ops\n"
        "TABLE_INCLUDE_LIST=ops.t\nKAFKA_BOOTSTRAP_SERVERS=k:9092\n"
    )
    with pytest.raises(cdcctl.UsageError, match="SERVER_ID"):
        cdcctl.render(write(tmp_path, text))
    c = cdcctl.render(write(tmp_path, text + "SERVER_ID=99\n"))["config"]
    assert c["signal.data.collection"] == "ops.debezium_signal"
    assert c["schema.history.internal.kafka.topic"] == "_cdc-schema-history.ops.m"


def test_signal_sql(tmp_path, capsys):
    code = cdcctl.main(["signal-sql", str(write(tmp_path, PG)), "--tables", "public.t", "--id", "s1"])
    assert code == 0
    sql = capsys.readouterr().out
    assert sql.startswith(
        "INSERT INTO public.debezium_signal (id, type, data) VALUES ('s1', 'execute-snapshot'"
    )
    assert '"data-collections": ["public.t"]' in sql


def test_unhealthy_detection():
    assert (
        cdcctl.unhealthy({"connector": {"state": "RUNNING"}, "tasks": [{"id": 0, "state": "RUNNING"}]}) == []
    )
    problems = cdcctl.unhealthy(
        {"connector": {"state": "RUNNING"}, "tasks": [{"id": 0, "state": "FAILED", "trace": "boom\nat x"}]}
    )
    assert problems == ["task 0 FAILED: boom"]
    assert cdcctl.unhealthy(None) == ["not found"]


def test_cli_exit_code_2_on_bad_instance(tmp_path):
    assert cdcctl.main(["render", str(write(tmp_path, "TEMPLATE=nope\n"))]) == 2


@pytest.mark.parametrize("template", ["postgres", "mysql"])
def test_template_variables_are_documented(template):
    """Every {{VAR}} used by a template has a documented line in its .defaults.env."""
    templates = HERE.parent / "templates"
    used = set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", (templates / f"{template}.json").read_text()))
    documented = set(cdcctl.parse_env_file(templates / f"{template}.defaults.env"))
    assert used - documented == set()
