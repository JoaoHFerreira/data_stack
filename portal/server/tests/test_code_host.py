"""From a request to a proposal: what is checked and refused. The plans have tests of their own."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from portal_server.app import create_app
from portal_server.connections import AwayError
from portal_server.connections.code_host import CodeHost
from portal_server.connections.known import PLANS
from portal_server.connectors import FileChange, git
from portal_server.requests import CANNOT_MASK, Plan, RequestError

ROOT = Path(__file__).resolve().parents[3]
PIPELINE = "airflow/dags/domains/commerce/towns.yaml"
TABLE = "analytics/tables/silver/commerce/towns.yaml"
JOB = """'{"version": 1, "source": {"path": "s3://lake/bronze/commerce/%s"},
           "target": {"path": "s3://lake/silver/commerce/towns"}}'"""
GOOD = {
    PIPELINE: f"""description: Towns
schedule: "5 4 * * *"
tasks:
  - task_id: silver_towns
    operator: kubernetes_pod
    image: "duckdb-silver:dev"
    service_account_name: silver-runner
    arguments:
      - --job-json
      - {JOB % "towns"}
""",
    TABLE: """description: One row per town
owner: data-team
keys: [town]
columns:
  - {name: town, type: varchar, description: The town}
""",
}
ASKED = {
    "version": 1,
    "kind": "bring-in",
    "source": "source-commerce-crm-addresses",
    "domain": "commerce",
    "name": "towns",
    "meaning": "One town",
    "owner": "data-team",
    "refresh": "Every day",
    "readyBy": "06:00",
    "columns": [{"name": "town", "keep": "keep", "personal": False, "meaning": ""}],
    "rules": [],
}


class Databases:
    found, away = [{"id": "source-commerce-crm-addresses"}], {}

    def ask(self):
        return self.found, self.away


@pytest.fixture(scope="module")
def committed(tmp_path_factory):
    """The files of this repository as they are now, in a Git of their own."""
    folder = tmp_path_factory.mktemp("repository")
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for name in filter(None, listed.split("\0")):
        if (ROOT / name).is_file():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, folder / name)
    who = ["-c", "user.name=Someone", "-c", "user.email=someone@localhost"]
    for command in (
        ["init", "--quiet", "-b", "main"],
        ["add", "--all"],
        ["commit", "--quiet", "-m", "Start"],
    ):
        subprocess.run(["git", "-C", str(folder), *who, *command], check=True)
    return folder


@pytest.fixture
def portal(committed):
    """`portal(files)`: a portal whose plan is these files."""

    def make(files=GOOD, databases=Databases, plan=None, give=False):
        def planned(asked, platform):
            changes = tuple(FileChange(path=path, content=content) for path, content in files.items())
            return Plan(title=f"Bring in {asked.name}", body="Why", files=changes)

        host = git.LocalGit(committed)
        plans = PLANS if give else {"bring-in": plan or planned}
        found = CodeHost(host, None, plans, databases and databases())
        app = create_app(committed, committed / "page", ["localhost"], [found])
        return TestClient(app, base_url="http://localhost")

    yield make
    for branch in branches(committed):
        subprocess.run(["git", "-C", str(committed), "branch", "--quiet", "-D", branch], check=True)


def branches(committed):
    command = ["git", "-C", str(committed), "branch", "--list", "portal/*", "--format=%(refname:short)"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()


def test_a_preview_shows_the_files_and_makes_nothing(portal, committed):
    answer = portal().post("/api/code_host/preview", json=ASKED)
    assert answer.status_code == 200
    assert answer.json() == {
        "title": "Bring in towns",
        "files": [{"path": path, "content": content} for path, content in GOOD.items()],
        "problems": [],
    }
    assert branches(committed) == []


def test_a_proposal_is_in_the_catalog_from_then_on(portal, committed):
    client = portal()
    made = client.post("/api/code_host/propose", json=ASKED)
    assert made.status_code == 200
    assert made.json()["where"] == "portal/bring-in-commerce-towns"
    assert branches(committed) == ["portal/bring-in-commerce-towns"]
    catalog = client.get("/api/catalog").json()
    assert catalog["proposals"] == [made.json()]
    assert {"kind": "code_host", "title": "Git on this computer", "state": "connected"} in catalog[
        "connections"
    ]
    again = client.post("/api/code_host/propose", json=ASKED)
    assert again.status_code == 422
    assert "proposes this already" in again.json()["error"]


@pytest.mark.parametrize(
    ("file", "change", "problem"),
    [
        (PIPELINE, ("duckdb-silver:dev", "duckdb-slver:dev"), "duckdb-slver"),
        (PIPELINE, ('"version": 1', '"version": 7'), "version"),
        (TABLE, ("data-team", "dta-team"), 'owner "dta-team" is not known'),
        (TABLE, ("type: varchar", "type: text"), 'type "text" is not known'),
        (PIPELINE, ("silver/commerce/towns", "silver/commerce/orders"), "written by two jobs"),
        (TABLE, ("description: One row per town\n", ""), "description is missing"),
        (PIPELINE, ("tasks:", "tasks: ["), "towns.yaml"),
    ],
)
def test_what_a_checker_finds_is_shown_and_not_sent(portal, committed, file, change, problem):
    assert change[0] in GOOD[file]
    client = portal({**GOOD, file: GOOD[file].replace(*change)})
    problems = client.post("/api/code_host/preview", json=ASKED).json()["problems"]
    assert any(problem in each for each in problems), problems
    refused = client.post("/api/code_host/propose", json=ASKED)
    assert refused.status_code == 422
    assert problem in refused.json()["error"]
    assert branches(committed) == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"columns": [{"name": "town", "keep": "mask"}]}, CANNOT_MASK),
        ({"kind": "something"}, "cannot be read"),
        ({"name": "../../etc"}, "name"),
        ({"name": "Towns"}, "name"),
        ({"domain": "{{ x }}"}, "domain"),
        ({"readyBy": "25:00"}, "readyBy"),
        ({"columns": []}, "columns"),
        ({"password": "x"}, "password"),
        ({"version": 2}, "version"),
    ],
)
def test_a_request_that_cannot_be_built_is_refused_in_words(portal, change, error):
    answer = portal().post("/api/code_host/preview", json={**ASKED, **change})
    assert answer.status_code == 422
    assert error in answer.json()["error"]


def test_a_plan_that_refuses_says_why(portal):
    def refuses(asked, platform):
        platform.check_place(asked, ["silver"])
        raise RequestError("Nobody looked at the column street.")

    client = portal(plan=refuses)
    for change, error in (
        ({}, "Nobody looked at the column street."),
        ({"domain": "sales"}, "no domain sales"),
        ({"owner": "Sales team"}, "Sales team is not a team yet"),
        ({"name": "orders"}, "commerce has a table orders already"),
    ):
        answer = client.post("/api/code_host/preview", json={**ASKED, **change})
        assert (answer.status_code, error in answer.json()["error"]) == (422, True)


def test_an_api_is_checked_as_in_ci_and_sent(portal, committed):
    asked = {
        "version": 1,
        "kind": "give-data",
        "domain": "commerce",
        "name": "orders_per_day",
        "title": "Orders",
        "meaning": "Orders of each day",
        "owner": "data-team",
        "purpose": "To try",
        "table": "gold-commerce-daily-sales",
        "numbers": ["net_sales"],
        "splitBy": ["day", "currency"],
    }
    client = portal(give=True)
    assert client.post("/api/code_host/preview", json=asked).json()["problems"] == []
    wrong = {**asked, "splitBy": ["day"]}
    (problem,) = client.post("/api/code_host/preview", json=wrong).json()["problems"]
    assert "money must have currency" in problem
    refused = client.post("/api/code_host/propose", json=wrong)
    assert (refused.status_code, problem in refused.json()["error"]) == (422, True)
    assert branches(committed) == []
    fine = {**asked, "splitBy": ["day", "currency", "channel", "country"]}
    assert client.post("/api/code_host/preview", json=fine).json()["warnings"]
    sent = client.post("/api/code_host/propose", json=asked)
    assert (sent.status_code, sent.json()["where"]) == (200, "portal/give-data-commerce-orders-per-day")
    assert sent.json()["files"] == ["analytics/apis/commerce/orders_per_day.yaml"]


def test_a_database_that_is_away_only_matters_when_it_could_have_the_table(portal):
    class HalfAway(Databases):
        away = {"operations": "The database operations does not answer."}

    def asks(asked, platform):
        found = platform.source_tables()
        raise RequestError(f"{len(found)} found")

    client = portal(databases=HalfAway, plan=asks)
    assert client.post("/api/code_host/preview", json=ASKED).json()["error"] == "1 found"
    other = {**ASKED, "source": "source-operations-carriers"}
    answer = client.post("/api/code_host/preview", json=other)
    assert (answer.status_code, answer.json()["error"]) == (503, "The database operations does not answer.")
    without = portal(databases=None, plan=asks).post("/api/code_host/preview", json=ASKED)
    assert (without.status_code, "not connected" in without.json()["error"]) == (503, True)


def test_a_checker_that_cannot_run_is_not_a_yes(portal, monkeypatch, committed):
    monkeypatch.setattr("portal_server.checks.sys.executable", "/nowhere/python")
    client = portal()
    assert "cannot be checked" in client.post("/api/code_host/preview", json=ASKED).json()["problems"][0]
    assert client.post("/api/code_host/propose", json=ASKED).status_code == 422
    assert branches(committed) == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:3000"},
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/x-www-form-urlencoded"},
    ],
)
def test_another_web_page_cannot_propose(portal, committed, headers):
    client = portal()
    sent = {"Content-Type": "application/json", **headers}
    answer = client.post("/api/code_host/propose", content=json.dumps(ASKED), headers=sent)
    assert answer.status_code == 403
    assert branches(committed) == []


def test_the_page_itself_can(portal):
    answer = portal().post("/api/code_host/preview", json=ASKED, headers={"Origin": "http://localhost"})
    assert answer.status_code == 200


def test_git_that_is_away_is_said(portal, monkeypatch):
    def away(*_):
        raise AwayError("Git is away.")

    monkeypatch.setattr(git.LocalGit, "base", away)
    answer = portal().post("/api/code_host/preview", json=ASKED)
    assert (answer.status_code, answer.json()["error"]) == (503, "Git is away.")
