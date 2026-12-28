"""The files of quality/ as dbt allows them, and a mistake in one of them."""

from __future__ import annotations

import pytest

from portal_server.catalog import read_catalog

TABLES = "quality/tables/live.yml"
NOT_NULL = "not_null, {unique"


def with_test(repository, test: str) -> dict:
    path = repository / TABLES
    text = path.read_text()
    assert NOT_NULL in text
    path.write_text(text.replace(NOT_NULL, f"{test}, {{unique"))
    content = read_catalog(repository)
    return content | {"tables": {table["id"]: table for table in content["tables"]}}


@pytest.mark.parametrize(
    "settings",
    [
        "{values: [1, 2]}",
        "{arguments: {values: [1, 2]}}",
        "{name: known, values: [1, 2], config: {severity: error}}",
    ],
)
def test_arguments_may_be_written_with_or_without_their_heading(repository, settings):
    content = with_test(repository, f"{{accepted_values: {settings}}}")
    assert content["problems"] == []
    assert content["tables"]["silver-live-orders"]["checks"][0]["text"] == "order_id: one of 1, 2"


@pytest.mark.parametrize("test", ["{accepted_values: {}}", "{accepted_values: }", "{}", "7"])
def test_a_rule_without_what_it_needs_is_a_problem_and_hides_no_table(repository, test):
    before = {table["id"] for table in read_catalog(repository)["tables"]}
    content = with_test(repository, test)
    (problem,) = content["problems"]
    assert problem.startswith(f"{TABLES}: ")
    assert set(content["tables"]) == before
    unread = {name for name, table in content["tables"].items() if table.get("checksUnread")}
    assert unread == {"silver-live-orders", "silver-live-stock"}
    assert content["tables"]["silver-live-orders"]["checks"] == []
