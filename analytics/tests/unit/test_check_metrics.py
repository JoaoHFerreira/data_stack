"""One bad metric per kind of mistake: each gives exactly one line."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from check_metrics import DASHBOARDS, METRICS, RULES, check, check_dashboards, main
from check_tables import PIPELINES, TABLES, read_yaml
from lake import git_dashboards
from publish_dashboards import METRIC as METRIC_NAMES

METRIC = """\
title: Share on time
description: Of the parcels that arrived, the share that was on time.
owner: data-team
table: gold/shop/parcels
formula: CAST(sum(on_time) AS double) / nullif(sum(on_time) + sum(late), 0)
unit: share
split_by: [month, carrier]
rule: docs/business-rules.md#parcels-one-row-per-month
"""
AMOUNT = """\
title: Net sales
description: Sales without discounts.
owner: data-team
table: gold/shop/sales
formula: sum(gross - discount)
unit: amount
split_by: [day, currency]
rule: docs/business-rules.md#3-days-are-utc
"""


def table(keys: str, **columns: str) -> str:
    listed = "".join(f"  - name: {name}\n    type: {kind}\n" for name, kind in columns.items())
    return f"keys: [{keys}]\ncolumns:\n{listed}"


FILES = {
    "tables/gold/shop/parcels.yaml": table(
        "month, carrier",
        month="date",
        carrier="varchar",
        on_time="bigint",
        late="bigint",
        days_avg="double",
        _made_at="timestamp",
    ),
    "tables/gold/shop/sales.yaml": table(
        "day, currency", day="date", currency="varchar", gross="decimal(12,2)", discount="decimal(12,2)"
    ),
    "tables/silver/shop/orders.yaml": table("order_id", order_id="bigint"),
    "domains/shop/_defaults.yaml": "default_args:\n  owner: data-team\n",
    "rules.md": "# Rules\n\n### 3. Days are UTC\n\n### `parcels`: one row per month\n",
}


def folders(tmp_path: Path, metrics: dict[str, str]) -> list[Path]:
    for name, text in {**FILES, **{f"metrics/{name}": text for name, text in metrics.items()}}.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return [tmp_path / name for name in ("metrics", "tables", "domains", "rules.md")]


def messages(tmp_path: Path, text: str) -> list[str]:
    return [item.message for item in check(*folders(tmp_path, {"shop/number.yaml": text}))]


def changed(text: str, old: str, new: str) -> str:
    assert old in text
    return text.replace(old, new, 1)


@pytest.mark.parametrize("text", [METRIC, AMOUNT])
def test_a_right_file_has_no_mistake(tmp_path, text):
    assert messages(tmp_path, text) == []


def test_the_metrics_of_the_repository_have_no_mistake():
    assert [str(mistake) for mistake in check(METRICS, TABLES, PIPELINES, RULES)] == []


FORMULA = "CAST(sum(on_time) AS double) / nullif(sum(on_time) + sum(late), 0)"


@pytest.mark.parametrize(
    ("old", "new", "line"),
    [
        ("sum(late)", "sum(lat)", "column lat does not exist, did you mean late?"),
        ("sum(late)", "sum(days_avg)", "column days_avg is double. Only whole numbers and decimals"),
        ("sum(late)", "late", "column late must be inside sum()"),
        ("sum(late)", "avg(late)", "AVG(late) is not allowed"),
        ("CAST(sum(on_time) AS double)", "sum(on_time)", "whole numbers divide to 0"),
        ("nullif(sum(on_time) + sum(late), 0)", "(sum(on_time) + sum(late))", "divide by nullif(..., 0)"),
        (FORMULA, "sum(CAST(on_time AS double) / nullif(late, 0))", "divide the sums"),
        (FORMULA, "(SELECT sum(on_time) FROM other)", "is not allowed"),
        (FORMULA, "CAST(on_time AS double)", "must add something up with sum()"),
        (FORMULA, "sum(on_time", "formula must be one calculation in SQL"),
        (FORMULA, "sum(on_time); DROP TABLE x", "formula must be one calculation in SQL"),
        ("owner: data-team", "owner: dta-team", 'owner "dta-team" is not known, did you mean data-team?'),
        ("owner: data-team\n", "", "owner is missing"),
        ("rule: ", "rul: ", 'unknown key "rul", did you mean rule?'),
        ("gold/shop/parcels", "gold/shop/parcel", 'table "gold/shop/parcel" is not a described gold table'),
        ("gold/shop/parcels", "silver/shop/orders", 'table "silver/shop/orders" is not a described gold'),
        ("unit: share", "unit: shre", 'unit "shre" is not known, did you mean share?'),
        ("[month, carrier]", "[month, carier]", "column carier does not exist, did you mean carrier?"),
        ("[month, carrier]", "[month, month]", "split_by names month twice"),
        ("[month, carrier]", "month", "split_by must be a list"),
        ("#parcels-one", "#parcel-one", "there is no heading parcel-one-row-per-month, did you mean"),
        ("docs/business-rules.md#", "README.md#", "rule must be a link to the heading"),
        ("title: Share on time", "title: ''", "title must say in words"),
        ("unit: share", "unit: amount", "an amount needs a table with currency in its keys"),
        (
            "AS double",
            "AS integer",
            "CAST(SUM(on_time) AS INTEGER) is not allowed; only CAST(... AS double) is",
        ),
        ("AS double", "AS varchar", "CAST(SUM(on_time) AS VARCHAR) is not allowed"),
        ("CAST(", "TRY_CAST(", "TRY_CAST(SUM(on_time) AS DOUBLE) is not allowed"),
        (", 0)", ", 5)", "the second value of nullif() is always 0"),
        (FORMULA, "sum(on_time) + 1", "a fixed number is not allowed"),
        (FORMULA, "sum(1)", "a fixed number is not allowed"),
        ("sum(late)", "sum(sum(late))", "a sum() cannot be inside another sum()"),
        ("sum(late)", "sum(x.late)", "x.late names a table"),
        ("[month, carrier]", "[month, late]", "split_by: late is a measure or a technical column"),
        ("[month, carrier]", "[month, days_avg]", "split_by: days_avg is a measure or a technical column"),
        ("[month, carrier]", "[month, _made_at]", "split_by: _made_at is a measure or a technical column"),
        ("owner: data-team", "owner: [data-team]", "owner \"['data-team']\" is not known"),
    ],
)
def test_each_mistake_is_one_line(tmp_path, old, new, line):
    found = messages(tmp_path, changed(METRIC, old, new))
    assert len(found) == 1, found
    assert line in found[0]


SHARE_OF_MONEY = "sum(discount) / nullif(sum(gross), 0)"


@pytest.mark.parametrize("unit", ["amount", "count", "share"])
@pytest.mark.parametrize("formula", ["sum(gross - discount)", SHARE_OF_MONEY])
def test_money_is_always_split_by_currency_whatever_the_unit_says(tmp_path, unit, formula):
    text = AMOUNT.replace("sum(gross - discount)", formula).replace("unit: amount", f"unit: {unit}")
    assert messages(tmp_path, text) == []
    found = messages(tmp_path, changed(text, "[day, currency]", "[day]"))
    assert found == ["money must have currency in split_by: two currencies are never added up"]


def test_a_name_and_a_title_are_used_once(tmp_path):
    files = {"a/share.yaml": METRIC, "b/share.yaml": METRIC}
    assert [str(item) for item in check(*folders(tmp_path, files))] == [
        'b/share.yaml: the name "share" is also that of a/share.yaml',
        'b/share.yaml: the title "Share on time" is also that of a/share.yaml',
    ]


@pytest.mark.parametrize("name", ["on_time.yaml", "shop/on_time.yml", "shop/On_time.yaml"])
def test_a_wrong_place_is_named(tmp_path, name):
    found = check(*folders(tmp_path, {name: METRIC}))
    assert [str(item) for item in found] == [f"{name}: a metric is <domain>/<name>.yaml, in lower case"]


def test_the_command_in_words_and_in_json(tmp_path, capsys):
    paths = folders(tmp_path, {"shop/number.yaml": changed(METRIC, "unit: share", "unit: x")})
    options = [
        text
        for name, path in zip(("metrics", "tables", "pipelines", "rules"), paths, strict=True)
        for text in (f"--{name}", str(path))
    ]
    options += ["--dashboards", str(tmp_path / "none")]
    assert main(options) == 1
    assert capsys.readouterr().out.startswith('shop/number.yaml: unit "x" is not known')
    assert main([*options, "--json"]) == 1
    answer = json.loads(capsys.readouterr().out)
    assert (answer["version"], answer["files"], len(answer["mistakes"])) == (1, 1, 1)


def test_a_folder_without_files_does_not_pass(tmp_path):
    assert main(["--metrics", str(tmp_path)]) == 2


def test_the_dashboards_take_the_number_by_its_name_and_hold_no_copy():
    assert check_dashboards(DASHBOARDS, METRICS) == []
    cards = [card["sql"] for dashboard in git_dashboards().values() for card in dashboard["cards"]]
    names = Counter(name for sql in cards for name in METRIC_NAMES.findall(sql))
    assert names == {"on_time_share": 2, "net_sales": 3, "number_of_orders": 1, "order_value": 1}
    for path in METRICS.glob("*/*.yaml"):
        assert not [sql for sql in cards if read_yaml(path)[1]["formula"] in sql]


@pytest.mark.parametrize(
    ("sql", "line"),
    [
        ("SELECT metric(on_tim) FROM gold_shop.parcels", "there is no metric on_tim"),
        ("SELECT metric(on_time) FROM gold_shop.sales", "metric on_time needs FROM gold_shop.parcels and"),
        ("SELECT metric('on_time') FROM gold_shop.parcels", "a metric is written as metric(name)"),
        (
            "SELECT metric(on_time) FROM gold_shop.parcels JOIN gold_shop.sales ON true",
            "metric on_time needs FROM gold_shop.parcels and nothing else",
        ),
    ],
)
def test_a_card_with_a_wrong_metric_is_one_line(tmp_path, sql, line):
    metrics = folders(tmp_path, {"shop/on_time.yaml": METRIC})[0]
    dashboards = tmp_path / "dashboards"
    dashboards.mkdir()
    (dashboards / "a.yaml").write_text(json.dumps({"cards": [{"name": "Card", "sql": sql}]}))
    found = [str(item) for item in check_dashboards(dashboards, metrics)]
    assert len(found) == 1, found
    assert found[0].startswith("dashboards/a.yaml: card Card: ") and line in found[0]


def test_a_metric_cannot_have_the_name_of_a_column(tmp_path):
    paths = folders(tmp_path, {"shop/late.yaml": METRIC})
    found = [str(item) for item in check(*paths)]
    assert found == ["shop/late.yaml: late is also a column of the table: give the number a name of its own"]


def card_lines(tmp_path, sql):
    """What is said about one card, with a share on `parcels` and an amount on `sales`."""
    metrics, tables = folders(tmp_path, {"shop/share.yaml": METRIC, "shop/net.yaml": AMOUNT})[:2]
    dashboards = tmp_path / "dashboards"
    dashboards.mkdir()
    (dashboards / "a.yaml").write_text(json.dumps({"cards": [{"name": "Card", "sql": sql}]}))
    return [
        str(item).removeprefix("dashboards/a.yaml: card Card: ")
        for item in check_dashboards(dashboards, metrics, tables)
    ]


PARCELS, SHOP_SALES = "FROM gold_shop.parcels", "FROM gold_shop.sales"
ONE, OTHER = "currency = {{currency}}", "currency = 'BRL'"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT metric(share) {PARCELS}",
        f"SELECT carrier, metric(share) AS s {PARCELS} GROUP BY 1 ORDER BY 2 DESC",
        f"SELECT carrier AS who, metric(share) AS s {PARCELS} GROUP BY carrier ORDER BY s, who LIMIT 3",
        f"SELECT 1 - metric(share) AS late, 100 * (metric(share)) {PARCELS}",
        f"SELECT metric(share) {PARCELS} GROUP BY 1 HAVING metric(share) > 0 ORDER BY -metric(share)",
        f"SELECT date_trunc('month', month) AS m, metric(share) {PARCELS} GROUP BY 1 ORDER BY 1",
        f"SELECT metric(net) {SHOP_SALES} WHERE {ONE}",
        f"SELECT metric(net) {SHOP_SALES} WHERE ({OTHER}) AND (day > DATE '2026-01-01' OR day IS NULL)",
        f"SELECT metric(net) {SHOP_SALES} WHERE day IS NOT NULL AND 'BRL' = currency",
        f"SELECT day, currency, metric(net) {SHOP_SALES} GROUP BY 1, 2",
        f"SELECT currency AS money, metric(net) {SHOP_SALES} GROUP BY currency",
    ],
)
def test_a_card_that_splits_and_filters_as_the_metric_allows(tmp_path, sql):
    assert card_lines(tmp_path, sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT late, metric(share) {PARCELS} GROUP BY 1",
        f"SELECT metric(share) {PARCELS} WHERE late > 0",
        f"SELECT metric(share) {PARCELS} GROUP BY late",
        f"SELECT metric(share) {PARCELS} GROUP BY carrier ORDER BY max(late)",
        f"SELECT date_trunc('month', late), metric(share) {PARCELS} GROUP BY 1",
        f"SELECT sum(late) AS late, metric(share) {PARCELS}",
        f"SELECT metric(share) {PARCELS} HAVING sum(late) > 1",
    ],
)
def test_a_column_that_is_not_in_split_by_is_refused_everywhere(tmp_path, sql):
    assert card_lines(tmp_path, sql) == [
        "Share on time can be split and filtered only by month, carrier, not by late"
    ]


@pytest.mark.parametrize(
    "rest",
    [
        "",
        "WHERE currency IN ('BRL', 'USD')",
        "WHERE currency <> 'BRL'",
        "WHERE NOT currency = 'BRL'",
        "WHERE currency = 'BRL' OR currency = 'USD'",
        "WHERE currency = 'BRL' OR day IS NULL",
        "WHERE currency = currency",
        "WHERE currency > 'BRL'",
        "WHERE upper(currency) = 'BRL'",
        "GROUP BY currency",
        "HAVING max(currency) = 'BRL'",
    ],
)
def test_money_without_one_currency_is_refused(tmp_path, rest):
    assert card_lines(tmp_path, f"SELECT metric(net) {SHOP_SALES} {rest}") == [
        "Net sales is money: filter with currency = one value, or group by currency and show it"
    ]


def test_a_currency_that_is_shown_but_not_split_is_refused(tmp_path):
    (line,) = card_lines(tmp_path, f"SELECT max(currency) AS currency, metric(net) {SHOP_SALES}")
    assert line.startswith("Net sales is money")


@pytest.mark.parametrize(
    ("sql", "start"),
    [
        (f"SELECT currency, metric(net) {SHOP_SALES} GROUP BY ROLLUP (currency)", "GROUP BY can only name"),
        (f"SELECT currency, metric(net) {SHOP_SALES} GROUP BY CUBE (currency)", "GROUP BY can only name"),
        (
            f"SELECT currency, metric(net) {SHOP_SALES} GROUP BY GROUPING SETS ((currency), ())",
            "GROUP BY can only name",
        ),
        (f"SELECT *, metric(share) {PARCELS}", "* is not allowed"),
        (f"SELECT metric(net) {SHOP_SALES} WHERE day IS NULL [[AND {ONE}]]", "its SQL cannot be followed"),
        (f"SELECT metric(share) {PARCELS} WHERE EXISTS (TABLE gold_shop.parcels)", "metric share needs FROM"),
    ],
)
def test_what_cannot_be_followed_is_refused(tmp_path, sql, start):
    lines = card_lines(tmp_path, sql)
    assert any(line.startswith(start) for line in lines), lines


OVER = "OVER is not allowed beside a metric"
INSIDE = "a metric cannot be inside a function"


@pytest.mark.parametrize(
    ("sql", "start"),
    [
        (f"SELECT currency, sum(metric(net)) OVER () {SHOP_SALES} GROUP BY currency", OVER),
        (f"SELECT currency, sum(metric(net)) OVER (ORDER BY currency) {SHOP_SALES} GROUP BY currency", OVER),
        (f"SELECT currency, metric(net) OVER (PARTITION BY day) {SHOP_SALES} GROUP BY currency", OVER),
        (f"SELECT carrier, sum(metric(share)) OVER () {PARCELS} GROUP BY carrier", OVER),
        (f"SELECT carrier, metric(share), rank() OVER (ORDER BY carrier) {PARCELS} GROUP BY 1", OVER),
        (f"SELECT max(metric(net)) {SHOP_SALES} WHERE {ONE}", INSIDE),
        (f"SELECT max(1 - metric(net)) {SHOP_SALES} WHERE {ONE}", INSIDE),
        (f"SELECT array_agg(metric(net)) {SHOP_SALES} WHERE {ONE}", INSIDE),
        (f"SELECT my_total(metric(net)) {SHOP_SALES} WHERE {ONE}", INSIDE),
        (f"SELECT metric(net) FILTER (WHERE day IS NULL) {SHOP_SALES} WHERE {ONE}", INSIDE),
        # Nothing to divide by would look like 0%.
        (f"SELECT coalesce(metric(share), 0) {PARCELS}", INSIDE),
    ],
)
def test_nothing_may_add_up_or_hide_a_metric(tmp_path, sql, start):
    lines = card_lines(tmp_path, sql)
    assert any(line.startswith(start) for line in lines), lines
