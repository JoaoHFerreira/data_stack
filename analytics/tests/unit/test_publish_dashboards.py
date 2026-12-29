"""The publishing without Metabase: what is refused, and what a card becomes."""

import copy
import json
import re

import pytest

import publish_dashboards
from lake import ANALYTICS, git_dashboards, git_definitions, git_metrics
from publish_dashboards import METRIC, DefinitionError, check_dashboards, main, metric_mistakes, with_formulas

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


def without(part, key):
    dashboard = copy.deepcopy(DASHBOARD)
    place = {"dashboard": dashboard, "filter": dashboard["filter"], "card": dashboard["cards"][0]}[part]
    del place[key]
    return {"shop/sales": dashboard}


def test_the_dashboards_in_git_are_accepted():
    check_dashboards(git_dashboards())


METRICS = {"shop/share": {"table": "gold/shop/t", "formula": "sum(a) / nullif(sum(b), 0)"}}


def test_a_metric_is_replaced_by_its_formula_in_brackets():
    dashboards = changed(sql="SELECT 1 - metric( share ) AS late FROM gold_shop.t")
    sql = with_formulas(dashboards, METRICS)["shop/sales"]["cards"][0]["sql"]
    assert sql == "SELECT 1 - (sum(a) / nullif(sum(b), 0)) AS late FROM gold_shop.t"
    assert "metric" in dashboards["shop/sales"]["cards"][0]["sql"], "the input is left as it was"


def test_lineage_finds_a_metric_with_the_same_pattern():
    """The job runs in a plain Python image, so the two cannot share the code."""
    lineage = (ANALYTICS.parent / "lineage/src/stack_lineage/dashboards.py").read_text()
    assert re.findall(r'^_METRIC = re.compile\(r"(.+?)"\)', lineage, re.M) == [METRIC.pattern]


def test_a_filter_is_always_one_value():
    """tools/check_metrics.py counts `currency = {{currency}}` as one currency because of these settings."""
    dashboard = git_dashboards()["commerce/sales_and_deliveries"]
    choice = publish_dashboards._parameter(dashboard["filter"])
    assert (choice["isMultiSelect"], choice["required"]) == (False, True)
    card = publish_dashboards._card(dashboard["cards"][0], choice, database=1, collection=1)
    assert card["dataset_query"]["native"]["template-tags"]["currency"]["required"] is True


def test_no_metric_is_left_in_the_published_cards_of_git():
    published = with_formulas(git_dashboards(), git_metrics())
    check_dashboards(published)
    assert "metric(" not in json.dumps(published)


KNOWN = {"share": {"table": "gold/shop/t", "formula": "sum(a)"}}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT metric(share) FROM gold_shop.t",
        "SELECT town, metric(share) AS s\nFROM gold_shop.t\nWHERE town = {{town}}\nGROUP BY 1\nORDER BY 2\n",
        "SELECT EXTRACT(year FROM day), 1 - metric(share) FROM gold_shop.t GROUP BY 1",
        "select date_trunc('month', day), metric(share) from gold_shop.t where x = 'from (a, b' limit 3",
    ],
)
def test_a_metric_from_its_own_table_is_right(sql):
    assert metric_mistakes(sql, KNOWN) == []


@pytest.mark.parametrize(
    "source",
    [
        "gold_shop.t, gold_shop.other",
        "gold_shop.t\n  , gold_shop.other",
        "gold_shop.t JOIN gold_shop.t b ON true",
        "gold_shop.t CROSS JOIN gold_shop.other",
        "gold_shop.t b",
        "(gold_shop.t)",
        "gold_shop.t WHERE a IN (SELECT a FROM gold_shop.other)",
        "gold_shop.t UNION ALL SELECT 1 FROM gold_shop.t",
        "gold_shop.t -- , gold_shop.other",
        "gold_shop.t WHERE EXISTS (TABLE gold_shop.t)",
        "gold_shop.other",
    ],
)
def test_a_metric_with_any_other_source_is_refused(source):
    (mistake,) = metric_mistakes(f"SELECT metric(share) FROM {source}", KNOWN)
    assert mistake.startswith("metric share needs FROM gold_shop.t and nothing else")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT metric(shar) FROM gold_shop.t", "Total: there is no metric shar"),
        ("SELECT metric(share) FROM gold_shop.other", "Total: metric share needs FROM gold_shop.t and"),
    ],
)
def test_a_wrong_metric_stops_the_publishing(sql, message, monkeypatch, capsys, tmp_path):
    for name, content in (("dashboards", changed(sql=sql)), ("metrics", METRICS)):
        (tmp_path / f"{name}.json").write_text(json.dumps(content))
    files = [str(tmp_path / f"{name}.json") for name in ("dashboards", "metrics")]
    monkeypatch.setattr("sys.argv", ["publish_dashboards.py", *files])
    assert main() == 2
    assert message in json.loads(capsys.readouterr().out)["error"]


def test_the_cards_in_git_read_only_defined_tables():
    defined = {re.sub(r"(\w+)/(\w+)/(\w+)", r"\1_\2.\3", path) for path in git_definitions()}
    cards = [card for dashboard in git_dashboards().values() for card in dashboard["cards"]]
    # Programs find the dashboards of a table in the same way (README.md).
    read = [set(re.findall(r"(?i)\b(?:FROM|JOIN)\s+(\S+)", card["sql"])) for card in cards]
    assert all(read), "a card without a table"
    shown = set().union(*read)
    assert shown <= defined, "a card reads something that is not a gold table"
    # A table that somebody asked for in the data portal has no dashboard yet.
    ours = {f"gold_commerce.{name}" for name in ("daily_sales", "delivery_performance", "product_sales")}
    assert ours <= shown, "every gold table of lake_daily is shown"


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
        (changed(position={"row": 0, "col": -1, "width": 6, "height": 3}), "does not fit"),
        (changed(position={"row": 0, "col": 0, "width": 6, "height": 0}), "does not fit"),
        (
            {"shop/sales": DASHBOARD | {"filter": {**DASHBOARD["filter"], "default": "USD"}}},
            "Currency: the default is not one of the values",
        ),
        (without("dashboard", "description"), "shop/sales: KeyError 'description'"),
        (without("filter", "default"), "shop/sales: KeyError 'default'"),
        (without("card", "display"), "shop/sales: KeyError 'display'"),
        (without("card", "description"), "shop/sales: KeyError 'description'"),
        (changed(sql="SELECT {{country}}"), r"no filter sets \['country'\]"),
        (changed(name="Sales"), r"names used twice: \['Sales'\]"),
        (without("dashboard", "cards"), "shop/sales: KeyError 'cards'"),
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
    metrics = tmp_path / "metrics.json"
    metrics.write_text("{}")
    monkeypatch.setattr("sys.argv", ["publish_dashboards.py", str(file), str(metrics)])
    assert main() == 2
    missing = "not set: METABASE_URL, METABASE_ADMIN_EMAIL, METABASE_ADMIN_PASSWORD, TRINO_HOST"
    assert json.loads(capsys.readouterr().out) == {"status": "invalid", "error": missing}
