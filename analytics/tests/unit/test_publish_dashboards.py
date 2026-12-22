"""The publishing without Metabase: what is refused, and what a card becomes."""

import copy
import json
import re

import pytest

from lake import git_dashboards, git_definitions
from publish_dashboards import DefinitionError, check_dashboards, main

DASHBOARD = {
    "name": "Sales",
    "description": "d",
    "filter": {"name": "Currency", "variable": "currency", "values": ["BRL"], "default": "BRL"},
    "cards": [
        {
            "name": "Total",
            "description": "d",
            "display": "scalar",
            "position": {"row": 0, "col": 18, "width": 6, "height": 3},
            "sql": "SELECT 1 FROM t WHERE currency = {{ currency }}",
        }
    ],
}


def changed(**card):
    dashboard = copy.deepcopy(DASHBOARD)
    dashboard["cards"][0] |= card
    return {"shop/sales": dashboard}


def test_the_dashboards_in_git_are_accepted():
    check_dashboards(git_dashboards())


def test_the_cards_in_git_read_only_defined_tables():
    defined = {re.sub(r"(\w+)/(\w+)/(\w+)", r"\1_\2.\3", path) for path in git_definitions()}
    cards = [card for dashboard in git_dashboards().values() for card in dashboard["cards"]]
    read = {name for card in cards for name in re.findall(r"\b(?:FROM|JOIN)\s+(\S+)", card["sql"])}
    assert read == defined, "every gold table is shown, and nothing else is read"


def test_money_is_always_of_one_currency():
    for dashboard in git_dashboards().values():
        for card in dashboard["cards"]:
            if re.search(r"daily_sales|product_sales", card["sql"]):
                assert "WHERE currency = {{currency}}" in card["sql"], card["name"]


@pytest.mark.parametrize(
    ("dashboards", "message"),
    [
        ({}, "there are no dashboards"),
        (changed(position={"row": 0, "col": 20, "width": 6, "height": 3}), "does not fit"),
        (changed(sql="SELECT {{country}}"), r"no filter sets \['country'\]"),
        (changed(name="Sales"), r"names used twice: \['Sales'\]"),
        ({"shop/sales": {"name": "Sales"}}, "shop/sales: KeyError 'cards'"),
        ({"shop/sales": None}, "shop/sales: TypeError"),
    ],
)
def test_wrong_dashboards_are_refused(dashboards, message):
    with pytest.raises(DefinitionError, match=message):
        check_dashboards(dashboards)


def test_missing_settings_end_with_2(monkeypatch, capsys, tmp_path):
    for name in ("METABASE_URL", "METABASE_ADMIN_EMAIL", "METABASE_ADMIN_PASSWORD", "TRINO_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRINO_PORT", "8080")
    file = tmp_path / "dashboards.json"
    file.write_text(json.dumps(changed()))
    monkeypatch.setattr("sys.argv", ["publish_dashboards.py", str(file)])
    assert main() == 2
    missing = "not set: METABASE_URL, METABASE_ADMIN_EMAIL, METABASE_ADMIN_PASSWORD, TRINO_HOST"
    assert json.loads(capsys.readouterr().out) == {"status": "invalid", "error": missing}
