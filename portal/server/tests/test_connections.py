from __future__ import annotations

import time

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from conftest import answered, away
from portal_server.app import create_app
from portal_server.catalog import read_catalog
from portal_server.connections import Additions, AwayError, add_connections


class Tool:
    """A tool that answers what the test tells it."""

    def __init__(self, kind, answer):
        self.kind, self.title, self.answer = kind, kind.title(), answer

    def read(self, _tables):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer() if callable(self.answer) else self.answer

    def routes(self):
        router = APIRouter()
        router.get("/more")(lambda: {"asked": self.kind})
        return router


@pytest.fixture
def content(repository):
    return read_catalog(repository)


def table(content, table_id="silver-shop-orders"):
    return next(table for table in content["tables"] if table["id"] == table_id)


def test_a_tool_adds_to_tables_and_columns_and_changes_nothing_else(content):
    before = table(content)
    news = {"age": 3, "columns": {"town": {"from": ["a.b"]}, "new_one": {"type": "number"}}}
    lake = Tool("lake", Additions({"silver-shop-orders": news, "unknown": {"age": 1}}, {"rows": 5}))
    result = add_connections(content, [lake])
    after = table(result)
    assert (answered(result), away(result), result["rows"]) == (["files", "lake"], {}, 5)
    assert (after["age"], after["meaning"]) == (3, before["meaning"])
    town, new = after["columns"][1:]
    assert (town["from"], town["personal"], town["meaning"]) == (["a.b"], True, "Where it goes")
    assert (new["title"], new["type"], new["meaning"]) == ("New one", "number", "")
    assert len(result["tables"]) == len(content["tables"])
    assert before["age"] is None, "the catalog of the files is not changed"


def test_two_tools_add_to_the_same_table(content):
    tools = [Tool("lake", Additions({"silver-shop-orders": {"age": 3}}))]
    tools.append(Tool("lineage", Additions({"silver-shop-orders": {"columns": {"town": {"from": ["a.b"]}}}})))
    after = table(add_connections(content, tools))
    assert after["age"] == 3
    assert after["columns"][1]["from"] == ["a.b"]


def test_a_tool_that_reads_the_others_is_asked_after_them(content):
    class Reader:
        kind = title = "lineage"
        after_others = True

        def read(self, tables):
            assert table({"tables": tables})["age"] == 3
            return Additions({"silver-shop-orders": {"columns": {"new_one": {"from": ["a.b"]}}}})

    lake = Tool("lake", Additions({"silver-shop-orders": {"age": 3, "columns": {"new_one": {}}}}))
    result = add_connections(content, [Reader(), lake, Tool("query_engine", AwayError("Away."))])
    assert (answered(result), away(result)) == (["files", "lake", "lineage"], {"query_engine": "Away."})
    assert table(result)["columns"][-1]["from"] == ["a.b"]


def test_a_tool_that_is_away_says_why_and_the_others_go_on(content):
    tools = [
        Tool("orchestrator", AwayError("Airflow does not answer.")),
        Tool("monitoring", KeyError("password=secret")),
        Tool("lake", Additions({"silver-shop-orders": {"age": 3}})),
    ]
    result = add_connections(content, tools)
    assert answered(result) == ["files", "lake"]
    assert away(result)["orchestrator"] == "Airflow does not answer."
    assert "secret" not in away(result)["monitoring"]
    assert table(result)["age"] == 3


def test_a_slow_tool_does_not_hold_the_page(content):
    start = time.monotonic()
    result = add_connections(content, [Tool("query_engine", lambda: time.sleep(2))], limit=0.1)
    assert time.monotonic() - start < 1
    assert away(result) == {"query_engine": "It does not answer in time."}


def test_the_server_offers_the_questions_of_a_tool(repository):
    app = create_app(repository, repository / "page", ["localhost"], [Tool("lake", Additions())])
    client = TestClient(app, base_url="http://localhost")
    assert answered(client.get("/api/catalog").json()) == ["files", "lake"]
    assert client.get("/api/lake/more").json() == {"asked": "lake"}
