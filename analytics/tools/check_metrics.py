"""Find the mistakes in the metrics of analytics/metrics: one file per number that people share.

    check_metrics.py [--json] [--metrics FOLDER] [--tables FOLDER] [--pipelines FOLDER] [--rules FILE]
                     [--dashboards FOLDER]

One line per mistake, all of them at once, as check_tables.py does. It also looks at the cards of
analytics/dashboards that name a metric. It needs no Docker and no network.
It finds formulas that would give a wrong number without an error: an average added up, whole numbers
that divide to 0, a division by nothing, two currencies in one total, a card that splits a number by a
column that its file does not name. Whether a formula means the right
thing is for docs/business-rules.md and the owner.
Exit codes: 0 no mistake, 1 mistakes, 2 there is nothing to check.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from check_tables import (
    PIPELINES,
    REPOSITORY,
    TABLES,
    Mistake,
    is_text,
    keys_of,
    meant,
    read_owners,
    read_yaml,
    table_files,
)
from publish_dashboards import METRIC, metric_mistakes

METRICS = REPOSITORY / "analytics/metrics"
DASHBOARDS = REPOSITORY / "analytics/dashboards"
RULES = REPOSITORY / "docs/business-rules.md"
RULES_LINK = "docs/business-rules.md#"
KEYS = ("title", "description", "owner", "table", "formula", "unit", "split_by", "rule")
SHARE, COUNT, AMOUNT = "share", "count", "amount"
UNITS = (SHARE, COUNT, AMOUNT)
CURRENCY = "currency"  # part of the key of every table with money: docs/business-rules.md
PLACE = re.compile(r"[a-z][a-z0-9_]*/[a-z][a-z0-9_]*")
DIALECT = "trino"  # as the dashboards
VARIABLE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
# What a formula may consist of. Everything else, such as avg() or a second table, is refused.
PARTS = (
    exp.Sum,
    exp.Add,
    exp.Sub,
    exp.Div,
    exp.Paren,
    exp.Nullif,
    exp.Cast,
    exp.DataType,
    exp.Column,
    exp.Identifier,
    exp.Literal,
)
TOTALS = (exp.Rollup, exp.Cube, exp.GroupingSets)  # they add up what they split
# What may stand around a metric in a card: arithmetic, a name, an order or a comparison of the result.
AROUND = (
    exp.Alias,
    exp.Paren,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Neg,
    exp.Literal,
    exp.Order,
    exp.Ordered,
    exp.Having,
    exp.And,
    exp.Predicate,
)
WHOLE = ("integer", "bigint")
MEASURES = ("double", "decimal")  # nobody splits a number by these types

Columns = Mapping[str, str]  # name -> type
Found = Iterator[str]


def _headings(markdown: str) -> set[str]:
    """The anchors of a page, as GitHub makes them (ci/scripts/check_docs.py does it for the links)."""
    found = re.findall(r"^#{1,6} (.+)$", markdown, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-") for heading in found}


def _read_table(tables: Path, path: Any) -> dict[str, Any] | None:
    """The definition of a gold table. None: there is none that can be read; check_tables.py says why."""
    names = {file.relative_to(tables).with_suffix("").as_posix(): file for file in table_files(tables)}
    if not isinstance(path, str) or not path.startswith("gold/") or path not in names:
        return None
    try:
        content = read_yaml(names[path])[1]
        return {
            "keys": list(content["keys"]),
            "columns": {str(column["name"]): str(column["type"]) for column in content["columns"]},
        }
    except (KeyError, TypeError, ValueError):
        return None


def _parse(formula: str) -> exp.Expression | None:
    try:
        parsed = sqlglot.parse(formula, read=DIALECT)
    except SqlglotError:
        return None
    return parsed[0] if len(parsed) == 1 and isinstance(parsed[0], exp.Expression) else None


def _column_mistakes(formula: exp.Expression, columns: Columns) -> Found:
    for name in dict.fromkeys(column.name for column in formula.find_all(exp.Column)):
        kind = columns.get(name)
        if kind is None:
            yield f"formula: column {name} does not exist{meant(name, columns)}"
        elif kind not in WHOLE and not kind.startswith("decimal"):
            yield f"formula: column {name} is {kind}. Only whole numbers and decimals can be added up"
    outside = [column.name for column in formula.find_all(exp.Column) if not column.find_ancestor(exp.Sum)]
    for name in dict.fromkeys(outside):
        yield f"formula: column {name} must be inside sum(), so that it is right for every split"


def _part_mistakes(formula: exp.Expression) -> Found:
    """The parts that are allowed only in one form."""
    for cast in formula.find_all(exp.Cast):
        if isinstance(cast, exp.TryCast) or cast.to.this != exp.DataType.Type.DOUBLE:
            yield f"formula: {cast.sql(DIALECT)} is not allowed; only CAST(... AS double) is"
    for nullif in formula.find_all(exp.Nullif):
        if nullif.expression != exp.Literal.number(0):
            yield f"formula: {nullif.sql(DIALECT)} is not allowed; the second value of nullif() is always 0"
    numbers = [number.parent for number in formula.find_all(exp.Literal)]
    if not all(isinstance(place, (exp.Nullif, exp.DataTypeParam)) for place in numbers):
        yield "formula: a fixed number is not allowed: it counts once per group. Only the 0 of nullif() is"
    if any(inner.find_ancestor(exp.Sum) for inner in formula.find_all(exp.Sum)):
        yield "formula: a sum() cannot be inside another sum()"
    for column in formula.find_all(exp.Column):
        if column.table:
            yield f"formula: {column.sql(DIALECT)} names a table; write only the column"


def _division_mistakes(formula: exp.Expression, columns: Columns) -> Found:
    for division in formula.find_all(exp.Div):
        if division.find_ancestor(exp.Sum):
            yield "formula: divide the sums, do not add up the results of a division"
            continue
        if not isinstance(division.expression.unnest(), exp.Nullif):
            yield "formula: divide by nullif(..., 0), so that nothing to divide by gives an empty number"
        upper = division.this.unnest()
        kinds = {columns.get(column.name, "") for column in upper.find_all(exp.Column)}
        if not isinstance(upper, exp.Cast) and kinds <= set(WHOLE):
            yield "formula: whole numbers divide to 0; write CAST(... AS double) above the line"


def _formula_mistakes(text: Any, columns: Columns | None) -> Found:
    formula = _parse(text) if is_text(text) else None
    if formula is None:
        yield "formula must be one calculation in SQL, such as sum(orders)"
        return
    if other := next((node for node in formula.walk() if not isinstance(node, PARTS)), None):
        yield f"formula: {other.sql(DIALECT)} is not allowed; use sum(), +, -, / with nullif() and CAST"
        return
    if not formula.find(exp.Sum):
        yield "formula must add something up with sum()"
        return
    yield from _part_mistakes(formula)
    if columns is not None:
        yield from _column_mistakes(formula, columns)
        yield from _division_mistakes(formula, columns)


def _used(text: Any) -> set[str]:
    """The columns of a formula. None are known when it cannot be read, which is a mistake of its own."""
    formula = _parse(text) if is_text(text) else None
    return {column.name for column in formula.find_all(exp.Column)} if formula else set()


def _split_mistakes(splits: Any, columns: Columns | None, used: set[str]) -> Found:
    if not isinstance(splits, list) or not splits or not all(is_text(name) for name in splits):
        yield "split_by must be a list of column names, such as [month, carrier]"
        return
    for name in sorted({name for name in splits if splits.count(name) > 1}):
        yield f"split_by names {name} twice"
    for name in dict.fromkeys(splits):
        if columns is not None and name not in columns:
            yield f"split_by: column {name} does not exist{meant(name, columns)}"
        elif name in used or name.startswith("_") or (columns or {}).get(name, "").startswith(MEASURES):
            yield f"split_by: {name} is a measure or a technical column, not something to split by"


def _unit_mistakes(unit: Any) -> Found:
    if unit not in UNITS:
        yield f'unit "{unit}" is not known{meant(str(unit), UNITS)}; the units are {", ".join(UNITS)}'


def _is_money(content: Mapping[Any, Any], columns: Columns, used: set[str]) -> bool:
    return content.get("unit") == AMOUNT or any(columns.get(name, "").startswith("decimal") for name in used)


def _money_mistakes(
    content: Mapping[Any, Any], keys: Sequence[str], columns: Columns, used: set[str]
) -> Found:
    """The unit alone is no guard, because a person can get it wrong: the columns count too.

    A decimal column in a table with a currency is taken for money. All of them are, today.
    """
    if CURRENCY not in keys:
        if content.get("unit") == AMOUNT:
            yield f"an amount needs a table with {CURRENCY} in its keys: two currencies are never added up"
        return
    if (
        _is_money(content, columns, used)
        and isinstance(content.get("split_by"), list)
        and CURRENCY not in content["split_by"]
    ):
        yield f"money must have {CURRENCY} in split_by: two currencies are never added up"


def _rule_mistakes(rule: Any, headings: set[str]) -> Found:
    if not isinstance(rule, str) or not rule.startswith(RULES_LINK):
        yield f"rule must be a link to the heading that defines the number: {RULES_LINK}<heading>"
    elif (heading := rule.removeprefix(RULES_LINK)) not in headings:
        yield f"rule: there is no heading {heading}{meant(heading, headings)}"


def _word_mistakes(content: dict[Any, Any], owners: set[str], headings: set[str]) -> Found:
    yield from keys_of(content, KEYS, ())
    for key in ("title", "description"):
        if key in content and not is_text(content[key]):
            yield f"{key} must say in words what the number is"
    owner = content.get("owner")
    if "owner" in content and not (isinstance(owner, str) and owner in owners):
        yield f'owner "{owner}" is not known{meant(str(owner), owners)}'
    if "unit" in content:
        yield from _unit_mistakes(content["unit"])
    if "rule" in content:
        yield from _rule_mistakes(content["rule"], headings)


def _metric_mistakes(content: Any, tables: Path, owners: set[str], headings: set[str]) -> Found:
    if not isinstance(content, dict):
        yield f"the file must have the keys {', '.join(KEYS)}"
        return
    yield from _word_mistakes(content, owners, headings)
    table = _read_table(tables, content.get("table"))
    if "table" in content and table is None:
        yield f'table "{content["table"]}" is not a described gold table, such as gold/commerce/daily_sales'
    columns = table["columns"] if table else None
    used = _used(content.get("formula"))
    if "formula" in content:
        yield from _formula_mistakes(content["formula"], columns)
    if "split_by" in content:
        yield from _split_mistakes(content["split_by"], columns, used)
    if table:
        yield from _money_mistakes(content, table["keys"], table["columns"], used)


def _name_mistakes(name: str, content: Any, tables: Path) -> Found:
    table = _read_table(tables, content.get("table")) if isinstance(content, dict) else None
    if table and name in table["columns"]:
        yield f"{name} is also a column of the table: give the number a name of its own"


def _repeated(values: Iterable[tuple[str, str]], what: str) -> Iterator[Mistake]:
    """``values`` are (file, value): dashboards and people find a number by its name or its title."""
    first: dict[str, str] = {}
    for file, value in values:
        if value in first:
            yield Mistake(file, None, f'the {what} "{value}" is also that of {first[value]}')
        first.setdefault(value, file)


def check(metrics: Path, tables: Path, pipelines: Path, rules: Path) -> list[Mistake]:
    owners, mistakes = read_owners(pipelines)
    headings = _headings(rules.read_text(encoding="utf-8"))
    names, titles = [], []
    for path in table_files(metrics):
        file = path.relative_to(metrics).as_posix()
        if path.suffix != ".yaml" or not PLACE.fullmatch(file.removesuffix(".yaml")):
            mistakes.append(Mistake(file, None, "a metric is <domain>/<name>.yaml, in lower case"))
            continue
        names.append((file, path.stem))
        try:
            content = read_yaml(path)[1]
        except ValueError as error:
            mistakes.append(Mistake(file, None, str(error)))
            continue
        found = [
            *_metric_mistakes(content, tables, owners, headings),
            *_name_mistakes(path.stem, content, tables),
        ]
        mistakes += [Mistake(file, None, message) for message in found]
        if isinstance(content, dict) and is_text(content.get("title")):
            titles.append((file, content["title"]))
    return [*mistakes, *_repeated(names, "name"), *_repeated(titles, "title")]


def _card_mistakes(sql: str, metrics: Mapping[str, Any], tables: Path) -> Found:
    """How a card splits and filters the metrics that it names. What cannot be followed is refused."""
    named = [metrics[name] for name in dict.fromkeys(METRIC.findall(sql)) if name in metrics]
    # A metric with a mistake here has a line of its own.
    named = [metric for metric in named if isinstance(metric.get("split_by"), list)]
    if not named:
        return
    # Metabase puts one value there.
    select = _parse(VARIABLE.sub(r"'\1'", sql))
    if not isinstance(select, exp.Select):
        yield "its SQL cannot be followed, so nobody can tell how it splits the metric"
        return
    yield from _unclear(select)
    outside = _columns_beside(select)
    one_currency = _has_one_currency(select) or _shows_each_currency(select)
    for metric in named:
        if wrong := [name for name in outside if name not in metric["split_by"]]:
            allowed, refused = ", ".join(map(str, metric["split_by"])), ", ".join(wrong)
            yield f"{metric.get('title')} can be split and filtered only by {allowed}, not by {refused}"
        if not one_currency and _has_money(metric, tables):
            yield (
                f"{metric.get('title')} is money: filter with {CURRENCY} = one value, "
                f"or group by {CURRENCY} and show it"
            )


def _is_metric(node: Any) -> bool:
    return isinstance(node, exp.Anonymous) and node.name.lower() == "metric"


def _around(node: Any, select: exp.Select) -> Iterator[Any]:
    while node.parent is not None and node.parent is not select:
        node = node.parent
        yield node


def _unclear(select: exp.Select) -> Found:
    if select.find(exp.Window):
        yield "OVER is not allowed beside a metric: it adds up results, also those of two currencies"
    around = [node for metric in filter(_is_metric, select.walk()) for node in _around(metric, select)]
    if not all(isinstance(node, AROUND) for node in around):
        yield "a metric cannot be inside a function: only +, -, * and / may be used on it"
    if select.find(exp.Star):
        yield "* is not allowed beside a metric: name the columns"
    group = select.args.get("group")
    if group and (
        group.find(*TOTALS) or any(value for key, value in group.args.items() if key != "expressions")
    ):
        yield "GROUP BY can only name columns: ROLLUP, CUBE and the like add up what they split"


def _has_money(metric: Mapping[str, Any], tables: Path) -> bool:
    table = _read_table(tables, metric.get("table"))
    if table is None or CURRENCY not in table["keys"]:
        return False
    return _is_money(metric, table["columns"], _used(metric.get("formula")))


def _all_mistakes(sql: str, metrics: Mapping[str, Any], tables: Path) -> list[str]:
    return [*metric_mistakes(sql, metrics), *_card_mistakes(sql, metrics, tables)]


def _columns_beside(select: exp.Select) -> list[str]:
    """The columns of the card outside metric(...). ORDER BY can also name a result, which was looked at."""
    results = {item.alias.lower() for item in select.expressions if item.alias}
    found = []
    for column in select.find_all(exp.Column):
        name = column.name.lower()
        if _is_metric(column.parent) or (name in results and column.find_ancestor(exp.Order)):
            continue
        found.append(name)
    return list(dict.fromkeys(found))


def _is_currency(node: Any) -> bool:
    return isinstance(node, exp.Column) and node.name.lower() == CURRENCY


def _has_one_currency(select: exp.Select) -> bool:
    """`currency = 'BRL'`, joined to the rest only by AND."""
    where = select.args.get("where")
    waiting = [where.this] if where else []
    while waiting:
        node = waiting.pop().unnest()
        if isinstance(node, exp.And):
            waiting += [node.this, node.expression]
        elif isinstance(node, exp.EQ):
            sides = (node.this.unnest(), node.expression.unnest())
            if any(map(_is_currency, sides)) and any(isinstance(side, exp.Literal) for side in sides):
                return True
    return False


def _shows_each_currency(select: exp.Select) -> bool:
    shown = {str(place) for place, item in enumerate(select.expressions, 1) if _is_currency(item.unalias())}
    group = select.args.get("group")
    if not shown or not group:
        return False
    return any(_is_currency(item) or item.name in shown for item in group.expressions)


def check_dashboards(dashboards: Path, metrics: Path, tables: Path = TABLES) -> list[Mistake]:
    """The cards that name a metric. The rest of a dashboard is checked by publish_dashboards.py."""
    known = {}
    for path in table_files(metrics):
        with contextlib.suppress(ValueError):  # the metric has a line of its own
            known[path.stem] = read_yaml(path)[1]
    mistakes = []
    for path in sorted(dashboards.rglob("*.yaml")):
        file = f"dashboards/{path.relative_to(dashboards).as_posix()}"
        try:
            cards = [(str(card["name"]), str(card["sql"])) for card in read_yaml(path)[1]["cards"]]
            found = [(name, text) for name, sql in cards for text in _all_mistakes(sql, known, tables)]
        except (KeyError, TypeError, ValueError) as error:
            mistakes.append(Mistake(file, None, f"cannot be read: {type(error).__name__} {error}"))
            continue
        mistakes += [Mistake(file, None, f"card {name}: {text}") for name, text in found]
    return mistakes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_metrics.py", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--json", action="store_true", help="one JSON object instead of lines")
    parser.add_argument("--metrics", type=Path, default=METRICS, help="default: analytics/metrics")
    parser.add_argument("--tables", type=Path, default=TABLES, help="default: analytics/tables")
    parser.add_argument("--pipelines", type=Path, default=PIPELINES, help="default: airflow/dags/domains")
    parser.add_argument("--rules", type=Path, default=RULES, help="default: docs/business-rules.md")
    parser.add_argument("--dashboards", type=Path, default=DASHBOARDS, help="default: analytics/dashboards")
    options = parser.parse_args(argv)
    files = len(table_files(options.metrics))
    if not files:
        print(f"there are no metrics in {options.metrics}", file=sys.stderr)
        return 2
    mistakes = check(options.metrics, options.tables, options.pipelines, options.rules)
    mistakes += check_dashboards(options.dashboards, options.metrics, options.tables)
    if options.json:
        print(json.dumps({"version": 1, "files": files, "mistakes": [asdict(item) for item in mistakes]}))
    else:
        for mistake in mistakes:
            print(mistake)
        if not mistakes:
            print(f"{files} metrics: no mistake")
    return 1 if mistakes else 0


if __name__ == "__main__":
    sys.exit(main())
