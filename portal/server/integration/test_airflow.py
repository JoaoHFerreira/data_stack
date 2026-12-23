"""The real Airflow of the chart: one pipeline that succeeds, one that fails, and one that tries again.

Its user is made by airflow/jobs/portal_reader.py, the file that the chart runs.
"""

from __future__ import annotations

import base64
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from portal_server.connections import AwayError
from portal_server.connections.orchestrator import Orchestrator
from portal_server.connectors.airflow import Airflow

ROOT = Path(__file__).resolve().parents[3]
PASSWORD = "only-for-this-test"
BACKENDS = "airflow.providers.fab.auth_manager.api.auth.backend.basic_auth,airflow.api.auth.backend.session"
DAGS = """
from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.bash import BashOperator

def pipeline(name, steps, **more):
    with DAG(name, start_date=datetime(2026, 1, 1), schedule="@daily", catchup=False,
             is_paused_upon_creation=False):
        before = None
        for step, command in steps:
            task = BashOperator(task_id=step, bash_command=command, **more)
            if before:
                before >> task
            before = task

pipeline("shop__good", [("bronze_orders", "true"), ("silver_orders", "true")])
pipeline("shop__bad", [("bronze_stock", "true"), ("silver_stock", "exit 1"), ("gold_stock", "true")])
pipeline("shop__again", [("silver_town", "exit 1")], retries=3, retry_delay=timedelta(hours=1))
"""
START = """
echo "$DAGS" > dags/pipelines.py && echo "$JOB" > portal_reader.py &&
airflow db migrate && python portal_reader.py &&
airflow users create --role Admin -u boss -p "$PORTAL_READER_PASSWORD" -e boss@x -f a -l b && {
  { until curl -sf localhost:8080/health; do sleep 2; done; airflow scheduler; } &
  exec airflow webserver --workers 1
}
"""
"""The scheduler waits for the web pages: on a busy machine the two starting together take minutes."""
PATIENCE = 420
TABLES = [
    {"id": step, "madeBy": {"kind": "orchestrator", "pipeline": pipeline, "engine": "duckdb", "task": step}}
    for pipeline, step in [
        ("shop__good", "silver_orders"),
        ("shop__bad", "bronze_stock"),
        ("shop__bad", "silver_stock"),
        ("shop__bad", "gold_stock"),
        ("shop__again", "silver_town"),
        ("shop__none", "gold_none"),
    ]
]


@pytest.fixture(scope="module")
def address(start_tool):
    environment = {
        "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
        "AIRFLOW__API__AUTH_BACKENDS": BACKENDS,
        "AIRFLOW__WEBSERVER__WEB_SERVER_MASTER_TIMEOUT": "600",
        "PORTAL_READER_PASSWORD": PASSWORD,
        "DAGS": DAGS,
        "JOB": (ROOT / "airflow/jobs/portal_reader.py").read_text(),
    }
    command = ("bash", "-c", START)
    found = start_tool("apache/airflow:2.11.0", 8080, *command, env=environment, memory="2g")
    # Longer than `ready` waits: Airflow makes its database first.
    end = time.monotonic() + PATIENCE
    while not _is_up(found):
        assert time.monotonic() < end, "the web pages of Airflow do not answer"
        time.sleep(2)
    return found


def _is_up(address):
    try:
        with urllib.request.urlopen(f"http://{address}/health", timeout=5):
            return True
    except OSError:
        return False


def ask(address, method, path, body=None, user="portal"):
    secret = base64.b64encode(f"{user}:{PASSWORD}".encode()).decode()
    headers = {"Authorization": f"Basic {secret}", "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://{address}/api/v1{path}", data, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code


@pytest.fixture(scope="module")
def answer(address):
    """What the portal reads, once every run has got as far as it can."""
    end = time.monotonic() + PATIENCE
    connection = Orchestrator(Airflow(f"http://{address}", "portal", PASSWORD))
    while True:
        found = connection.read(TABLES)
        states = {one["id"]: (one["run"] or {}).get("state") for one in found.catalog["pipelines"]}
        retrying = found.tables.get("silver_town", {"step": {}})["step"].get("state") == "retry"
        if retrying and (states["shop__good"], states["shop__bad"]) == ("done", "failed"):
            return found
        assert time.monotonic() < end, states
        time.sleep(3)


def test_each_table_has_its_step(answer):
    states = {name: news["step"]["state"] for name, news in answer.tables.items()}
    assert states == {
        "silver_orders": "done",
        "bronze_stock": "done",
        "silver_stock": "failed",
        "gold_stock": "blocked",
        "silver_town": "retry",
    }
    again = answer.tables["silver_town"]["step"]
    assert (again["tries"], again["allowed"]) == (1, 4)


def test_each_pipeline_has_its_last_run(answer):
    pipelines = {one["id"]: one for one in answer.catalog["pipelines"]}
    good, bad, again = (pipelines[f"shop__{name}"] for name in ("good", "bad", "again"))
    assert good["run"]["started"] < good["run"]["ended"] < good["next"]
    assert bad["failed"] == ["silver_stock"]
    assert (again["run"]["state"], again["run"]["ended"], again["retrying"]) == (
        "running",
        None,
        ["silver_town"],
    )
    assert pipelines["shop__none"]["unknown"] == "Airflow does not know this pipeline."


CHANGES = [
    ("POST", "/dags/shop__good/dagRuns", {}),
    ("POST", "/dags/shop__good/clearTaskInstances", {"dry_run": False}),
    ("POST", "/dags/shop__good/updateTaskInstancesState", {}),
    ("PATCH", "/dags/shop__good", {"is_paused": True}),
    ("DELETE", "/dags/shop__good", None),
    ("PATCH", "/dags/shop__good/dagRuns/x", {"state": "failed"}),
    ("POST", "/dags/shop__good/dagRuns/x/clear", {"dry_run": False}),
    ("DELETE", "/dags/shop__good/dagRuns/x", None),
    ("PATCH", "/dags/shop__good/dagRuns/x/taskInstances/silver_orders", {"new_state": "failed"}),
    ("POST", "/variables", {"key": "a", "value": "b"}),
    ("POST", "/connections", {"connection_id": "a", "conn_type": "http"}),
    ("POST", "/pools", {"name": "a", "slots": 1}),
    ("PATCH", "/users/portal", {}),
]
HIDDEN = [
    "/connections",
    "/variables",
    "/config",
    "/users",
    "/roles",
    "/pools",
    "/eventLogs",
    "/importErrors",
    "/datasets",
    "/dags/shop__good/dagRuns/x/taskInstances/silver_orders/logs/1",
    "/dags/shop__good/dagRuns/x/taskInstances/silver_orders/xcomEntries",
]


@pytest.mark.parametrize(("method", "path", "body"), CHANGES)
def test_the_user_of_the_portal_changes_nothing(address, method, path, body):
    assert ask(address, method, path, body) == 403


@pytest.mark.parametrize("path", HIDDEN)
def test_the_user_of_the_portal_reads_nothing_else(address, path):
    assert ask(address, "GET", path) == 403
    assert ask(address, "GET", path, user="boss") != 403, "the refusal is about the user, not the address"


def test_a_wrong_password_is_away(address):
    with pytest.raises(AwayError, match="does not accept"):
        Airflow(f"http://{address}", "portal", "wrong").pipelines([])


def test_the_job_takes_back_what_somebody_added_and_takes_no_other_user(address):
    port = address.rsplit(":", 1)[1]
    listed = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"publish={port}"], capture_output=True, text=True, check=True
    )
    inside = ["docker", "exec", "--env", "PORTAL_READER_USER", listed.stdout.strip()]
    add = ["airflow", "roles", "add-perms", "portal_reader", "-a", "can_read", "-r", "Pools"]
    subprocess.run([*inside, *add], capture_output=True, check=True)
    assert ask(address, "GET", "/pools") == 200, "somebody gave the role a right"
    subprocess.run([*inside, "python", "portal_reader.py"], capture_output=True, check=True)
    assert ask(address, "GET", "/pools") == 403
    assert ask(address, "GET", "/dags") == 200

    inside[3] = "PORTAL_READER_USER=boss"
    refused = subprocess.run(
        [*inside, "python", "portal_reader.py"], capture_output=True, text=True, check=False
    )
    assert refused.returncode == 2
    assert "does not belong to the portal" in refused.stderr
    assert ask(address, "GET", "/variables", user="boss") == 200
