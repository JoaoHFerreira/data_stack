"""The Airflow connection with a copy of its answers. server/integration/test_airflow.py asks the real one."""

from __future__ import annotations

import base64
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import pytest

from conftest import away
from portal_server.catalog import read_catalog
from portal_server.connections import AwayError, add_connections
from portal_server.connections.orchestrator import Orchestrator
from portal_server.connectors import airflow

PASSWORD = "a-secret-word"
START, END = "2026-05-01T02:17:00+00:00", "2026-05-01T02:31:00+00:00"
TOMORROW = (datetime.now(UTC) + timedelta(days=1)).isoformat()


class Copy:
    """A web server with the answers of Airflow: `answers[path]` is a body, a code, or a function."""

    def __init__(self):
        self.answers, self.asked = {}, []
        copy = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = unquote(urlsplit(self.path).path).removeprefix("/api/v1/")
                copy.asked.append((self.path, self.headers.get("Authorization")))
                answer = copy.answers.get(path, 404)
                answer = answer() if callable(answer) else answer
                self.send_response(answer if isinstance(answer, int) else 200)
                if answer == 302:
                    self.send_header("Location", "/elsewhere")
                self.end_headers()
                self.wfile.write(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def dags(self, *names, **more):
        dags = [{"dag_id": name, "is_paused": False, "next_dagrun_create_after": TOMORROW} for name in names]
        self.answers["dags"] = {"dags": [{**dag, **more} for dag in dags], "total_entries": len(dags)}

    def runs(self, dag, *states):
        self.answers[f"dags/{dag}/dagRuns"] = {
            "dag_runs": [
                {"dag_run_id": f"r+{index}", "state": state, "start_date": START, "end_date": END}
                for index, state in enumerate(states)
            ]
        }

    def steps(self, dag, *steps):
        self.answers[f"dags/{dag}/dagRuns/r+0/taskInstances"] = {
            "task_instances": [
                {"task_id": name, "state": state, "start_date": START, "end_date": END, "try_number": 1}
                | {"max_tries": 2, "rendered_fields": {"arguments": "a whole job"}}
                for name, state in steps
            ]
        }


@pytest.fixture
def tool():
    copy = Copy()
    copy.dags("shop__daily")
    copy.runs("shop__daily", "success")
    copy.steps("shop__daily", ("bronze_orders", "success"), ("silver_orders", "success"))
    yield copy
    copy.server.shutdown()


@pytest.fixture
def content(repository):
    return read_catalog(repository)


def connection(tool, password=PASSWORD):
    settings = {"PORTAL_AIRFLOW_URL": tool.url, "PORTAL_AIRFLOW_PASSWORD": password}
    return Orchestrator(airflow.connect(settings))


def read(tool, content):
    result = add_connections(content, [connection(tool)])
    assert away(result) == {}
    return {table["id"]: table for table in result["tables"]}, {one["id"]: one for one in result["pipelines"]}


def test_without_an_address_it_is_not_connected():
    assert airflow.connect({}) is None


def test_the_files_say_which_step_makes_a_table(content):
    tables = {table["id"]: table for table in content["tables"]}
    assert tables["silver-shop-orders"]["madeBy"]["task"] == "silver_orders"
    assert "task" not in tables["silver-live-orders"]["madeBy"]


def test_a_table_gets_its_own_step_of_the_last_run(tool, content):
    tables, pipelines = read(tool, content)
    times = {"started": START, "ended": END}
    step = {"name": "silver_orders", "state": "done", **times, "tries": 1, "allowed": 3}
    assert tables["silver-shop-orders"]["step"] == step
    assert pipelines["shop__daily"]["run"] == {"state": "done", **times}
    assert pipelines["shop__daily"]["next"] == TOMORROW
    # The run has no such step, CDC has no pipeline: nothing is said.
    assert "step" not in tables["gold-shop-orders-per-town"]
    assert "step" not in tables["silver-live-orders"]


def test_a_failed_run_does_not_say_how_old_the_data_is(tool, content):
    tool.runs("shop__daily", "failed")
    tool.steps("shop__daily", ("bronze_orders", "failed"), ("silver_orders", "upstream_failed"))
    tables, pipelines = read(tool, content)
    assert tables["silver-shop-orders"]["step"]["state"] == "blocked"
    assert tables["silver-shop-orders"]["age"] is None
    assert pipelines["shop__daily"]["failed"] == ["bronze_orders"]


def test_a_run_that_goes_on_says_how_the_one_before_ended(tool, content):
    tool.runs("shop__daily", "running", "failed")
    tool.steps("shop__daily", ("bronze_orders", "up_for_retry"), ("silver_orders", None))
    tables, pipelines = read(tool, content)
    assert tables["bronze-shop-orders"]["step"]["state"] == "retry"
    assert tables["silver-shop-orders"]["step"]["state"] == "waiting"
    assert (pipelines["shop__daily"]["before"], pipelines["shop__daily"]["retrying"]) == (
        "failed",
        ["bronze_orders"],
    )


def test_a_step_in_parts_is_as_good_as_its_worst_part(tool, content):
    tool.steps("shop__daily", *[("silver_orders", state) for state in ("success", "failed", "success")])
    assert read(tool, content)[0]["silver-shop-orders"]["step"]["state"] == "failed"


def test_late_paused_never_run_and_not_known(tool, content):
    tool.dags("shop__daily", next_dagrun_create_after=START)
    tool.runs("shop__daily")
    assert read(tool, content)[1]["shop__daily"] == {
        "id": "shop__daily",
        "paused": False,
        "run": None,
        "late": START,
    }
    tool.dags("shop__daily", next_dagrun_create_after=START, is_paused=True)
    assert "late" not in read(tool, content)[1]["shop__daily"], "a paused pipeline is not late"
    tool.dags("shop__daily", next_dagrun_create_after=None)
    waits = read(tool, content)[1]["shop__daily"]
    assert "late" not in waits and "next" not in waits, "a pipeline that waits for tables has no time"
    tool.dags()
    assert read(tool, content)[1]["shop__daily"]["unknown"] == "Airflow does not know this pipeline."
    tool.answers["dags"]["total_entries"] = 500
    assert "too many" in read(tool, content)[1]["shop__daily"]["unknown"]


def test_a_visit_makes_few_requests_and_begins_with_the_pipelines_that_make_tables(tool, content):
    others = [f"a__{number}" for number in range(40)]
    tool.dags(*others, "shop__daily")
    for name in others:
        tool.runs(name, "failed")
        tool.steps(name, ("x", "failed"))
    tables, pipelines = read(tool, content)
    assert len(tool.asked) == 1 + 2 * airflow.MOST
    assert tables["silver-shop-orders"]["step"]["state"] == "done"
    assert pipelines["a__9"]["unknown"] == "The portal does not read its runs."


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (401, "does not accept the user"),
        (403, "may not read"),
        (500, "with an error \\(500\\)"),
        (302, "with an error \\(302\\)"),
        (b"<html>", "cannot be read"),
        ([], "cannot be read"),
    ],
)
def test_an_answer_that_is_no_answer_is_away(tool, content, answer, reason):
    tool.answers["dags"] = answer
    with pytest.raises(AwayError, match=reason) as error:
        connection(tool).read(content["tables"])
    assert PASSWORD not in str(error.value)
    assert tool.url not in str(error.value)
    # A redirect is not followed: the password goes to this address only.
    assert len(tool.asked) == 1
    sent = tool.asked[0][1].removeprefix("Basic ")
    assert base64.b64decode(sent) == f"portal:{PASSWORD}".encode()


def test_a_slow_airflow_is_away_within_the_time_of_a_visit(tool, content, monkeypatch):
    monkeypatch.setattr(airflow, "SECONDS", 0.4)
    monkeypatch.setattr(airflow, "TIMEOUT", 0.3)
    tool.answers["dags/shop__daily/dagRuns"] = lambda: time.sleep(2) or {}
    start = time.monotonic()
    with pytest.raises(AwayError, match="does not answer"):
        connection(tool).read(content["tables"])
    assert time.monotonic() - start < 1


def test_the_time_of_a_visit_is_shared_by_its_requests(tool, monkeypatch):
    monkeypatch.setattr(airflow, "SECONDS", 0.0)
    with pytest.raises(AwayError, match="in time"):
        connection(tool).read([])
    assert tool.asked == []


@pytest.mark.parametrize(
    ("url", "password", "reason"),
    [
        ("http://127.0.0.1:9", PASSWORD, "does not answer"),
        ("http://127.0.0.1:9", "", "no password"),
        (f"http://portal:{PASSWORD}@localhost", PASSWORD, "address"),
        ("file:///etc/passwd", PASSWORD, "address"),
    ],
)
def test_settings_that_do_not_work_say_so_without_a_secret(url, password, reason, caplog):
    settings = {"PORTAL_AIRFLOW_URL": url, "PORTAL_AIRFLOW_PASSWORD": password}
    with pytest.raises(AwayError, match=reason) as error:
        airflow.connect(settings).pipelines([])
    assert PASSWORD not in str(error.value) + caplog.text
