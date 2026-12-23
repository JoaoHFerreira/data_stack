"""The answers for the SQL of a card against Trino itself, as `test_gold.py` does it with DuckDB.

Needs `LINEAGE_TRINO_URL`: a Trino with the catalog `memory`, which the image has. `make test-integration`
starts one (run.sh). Without one these tests fail and are never skipped: nothing else proves these answers.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from collections import Counter
from collections.abc import Iterator, Mapping
from typing import Any

import pyarrow as pa
import pytest

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import Column, Dataset
from stack_lineage.query import TRINO, QueryLineage, resolve_query

from .test_gold import SMALL, Tables, Values, assert_nothing_is_missing, observed, used_tables

URL = os.environ.get("LINEAGE_TRINO_URL", "")
pytestmark = pytest.mark.usefixtures("trino")

# Columns that the queries also use as output names, or that are a word of SQL elsewhere.
MORE = {"t": {"g": [6, 5, 4, 3], "user": ["ann", "bob", "cid", "ann"]}, "u": {"g": [2, 2, 3, 3]}}
QUERIES = [
    "SELECT sum(x), 1 AS one, x % 2 FROM t GROUP BY 3",
    "SELECT T.X, Y AS Big FROM t",
    'SELECT "X" AS "a b", "user" FROM (SELECT x, s AS "user" FROM t)',
    "SELECT * FROM t",
    "SELECT t.*, z FROM t JOIN u ON t.id = u.id",
    "SELECT x AS a, y AS a FROM t",
    "WITH a AS (SELECT id, x AS g FROM t), b AS (SELECT id, g AS w FROM a) SELECT w AS h FROM b",
    "WITH a AS (SELECT id, y AS x, x AS y FROM t) SELECT y AS x, x AS y FROM a",
    "WITH a AS (SELECT *, x + 1 AS kind FROM t) SELECT kind, y FROM a",
    # joins
    "SELECT t.x, u.x AS g, t.id FROM t JOIN u ON t.id = u.id",
    "SELECT y, z FROM t, u WHERE t.id = u.id",
    "SELECT a.y, b.y AS h FROM t a JOIN t b ON a.x = b.x",
    "SELECT id, z FROM t JOIN u USING (id)",
    "SELECT id, t.x, z FROM t LEFT JOIN u USING (id)",
    "SELECT id, t.x, z FROM t RIGHT JOIN u USING (id)",
    "SELECT id, t.x, z FROM t FULL JOIN u USING (id)",
    "SELECT id, k FROM t LEFT JOIN u USING (id) LEFT JOIN v USING (id)",
    "SELECT y, z, k FROM t JOIN u ON t.id = u.id JOIN v ON v.k = u.id",
    "SELECT t.y, q.a FROM t LEFT JOIN (SELECT id, sum(z) AS a FROM u GROUP BY id) q ON q.id = t.id",
    # output names: ORDER BY finds them first, also inside an expression; no other clause knows them
    "SELECT -y AS x FROM t ORDER BY x LIMIT 2",
    "SELECT -y AS x FROM t ORDER BY x + 0 LIMIT 2",
    "SELECT -y AS w FROM t ORDER BY abs(w) DESC LIMIT 2",
    "SELECT u.x FROM t JOIN u ON t.id = u.id ORDER BY x, z LIMIT 1",
    "SELECT y FROM t ORDER BY x DESC, id FETCH FIRST 2 ROWS ONLY",
    "SELECT -x AS x, count(*) FROM t GROUP BY x",
    "SELECT -x AS y FROM t WHERE y > 15",
    "SELECT s, sum(y) AS y FROM t GROUP BY s HAVING sum(y) > 25",
    "SELECT s, sum(x) AS x FROM t GROUP BY s ORDER BY x DESC LIMIT 1",
    # unions and duplicates
    "SELECT x AS a, y AS b FROM t UNION ALL SELECT z, id FROM u",
    "SELECT x AS a, x AS a, y AS b, id AS c FROM t UNION ALL SELECT x, z, id, id FROM u",
    "SELECT x FROM t UNION SELECT x FROM u",
    "SELECT x FROM t EXCEPT SELECT x FROM u",
    "SELECT DISTINCT x, s FROM t",
    # aggregates, conditions, windows
    "SELECT count(*) AS n, count(DISTINCT x) AS d, count_if(y > 15) AS c, approx_distinct(s) AS a FROM t",
    "SELECT s, sum(x) FILTER (WHERE y > 15) AS a FROM t GROUP BY s",
    "SELECT s, max_by(x, y) AS a, listagg(s, ',') WITHIN GROUP (ORDER BY id) AS b FROM t GROUP BY s",
    "SELECT CASE WHEN x > 3 THEN y ELSE id END AS a, if(x > 3, y) AS b FROM t",
    "SELECT coalesce(nullif(x, 5), id) AS a, coalesce(s || ' ' || CAST(y AS varchar), 'none') AS b FROM t",
    "SELECT CAST(sum(x) AS double) / nullif(sum(x) + sum(y), 0) AS share FROM t",
    "SELECT row_number() OVER (PARTITION BY s ORDER BY y) AS n, sum(x) OVER (ORDER BY id) AS r FROM t",
    "SELECT lag(y, 1, x) OVER (ORDER BY id) AS a, y FROM t",
    "SELECT date_add('day', x, DATE '2026-01-01') AS a FROM t",
    "SELECT date_trunc('month', from_unixtime(y * 1000000)) AS a FROM t",
    # subqueries
    "SELECT y FROM t WHERE x > (SELECT min(x) FROM u)",
    "SELECT y FROM t WHERE id IN (SELECT u.id FROM u WHERE u.z > 150)",
    "SELECT y FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.id = t.id AND z > 150)",
    "SELECT y, (SELECT max(z) FROM u WHERE u.id = t.id) AS a FROM t",
]


def ask(sql: str, schema: str = "default") -> tuple[list[str], list[list[Any]]]:
    """The names of the columns and the rows. Raises ValueError when Trino refuses the query."""
    headers = {"X-Trino-User": "test", "X-Trino-Catalog": "memory", "X-Trino-Schema": schema}
    request = urllib.request.Request(f"{URL}/v1/statement", sql.encode(), headers)
    names: list[str] = []
    rows: list[list[Any]] = []
    while True:
        with urllib.request.urlopen(request, timeout=60) as response:
            page = json.load(response)
        if "error" in page:
            raise ValueError(page["error"]["message"])
        names = [column["name"] for column in page.get("columns", [])] or names
        rows += page.get("data", [])
        if "nextUri" not in page:
            return names, rows
        request = urllib.request.Request(page["nextUri"], headers={"X-Trino-User": "test"})


@pytest.fixture(scope="module")
def trino() -> None:
    """Waits until Trino runs a query. It answers HTTP before it can."""
    if not URL:
        pytest.fail("LINEAGE_TRINO_URL is not set: run `make test-integration`, which starts a Trino")
    end = time.monotonic() + 180
    while True:
        try:
            ask("SELECT * FROM system.runtime.nodes")
        except (OSError, ValueError) as error:
            if time.monotonic() > end:
                pytest.fail(f"the Trino at {URL} did not answer a query: {error}")
            time.sleep(1)
        else:
            return


class Copies:
    """One schema per content of the tables. A view with the values in it is made faster than a table."""

    def __init__(self) -> None:
        self._schemas: dict[str, str] = {}

    def schema(self, tables: Tables) -> str:
        content = {name: self._values(columns) for name, columns in {**SMALL, **tables}.items()}
        key = json.dumps(content)
        if key not in self._schemas:
            # The workers of pytest-xdist share one Trino: each needs schemas of its own.
            name = f"lineage_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}_{len(self._schemas)}"
            ask(f"DROP SCHEMA IF EXISTS {name} CASCADE")
            ask(f"CREATE SCHEMA {name}")
            for table, values in content.items():
                ask(f"CREATE VIEW {table} AS {values}", name)
            self._schemas[key] = name
        return self._schemas[key]

    @staticmethod
    def _values(columns: Mapping[str, Any]) -> str:
        lists = [c.to_pylist() if isinstance(c, pa.Array) else c for c in columns.values()]
        rows = [", ".join("NULL" if v is None else repr(v) for v in row) for row in zip(*lists, strict=True)]
        types = ["varchar" if any(isinstance(v, str) for v in values) else "bigint" for values in lists]
        casts = ", ".join(
            f'CAST("{name}" AS {kind}) AS "{name}"' for name, kind in zip(columns, types, strict=True)
        )
        names = ", ".join(f'"{name}"' for name in columns)
        return f"SELECT {casts} FROM (VALUES {', '.join(f'({row})' for row in rows)}) AS a ({names})"


@pytest.fixture(scope="module")
def copies(trino: None) -> Iterator[Copies]:
    copies = Copies()
    yield copies
    for name in copies._schemas.values():
        ask(f"DROP SCHEMA {name} CASCADE")


def resolve(sql: str, tables: Tables | None) -> QueryLineage:
    def read(dataset: Dataset) -> list[Column] | None:
        return None if tables is None else [Column(name) for name in tables[dataset.name]]

    return resolve_query(sql, TRINO, lambda _, name: Dataset("lake", name), read)


@pytest.mark.parametrize("sql", QUERIES)
def test_every_change_was_named(sql: str, copies: Copies) -> None:
    def run(sql: str, tables: Tables) -> Values | None:
        """By place, because two columns can have the same name."""
        try:
            names, rows = ask(sql, copies.schema(tables))
        except ValueError:
            return None
        return {place(i): Counter(repr(row[i]) for row in rows) for i in range(len(names))}

    few = used_tables(sql, SMALL)
    many = {name: columns | MORE.get(name, {}) for name, columns in few.items()}
    # With more columns a name can become ambiguous, and Trino refuses the query.
    tables = next((tables for tables in (many, few) if run(sql, tables) is not None), None)
    assert tables is not None, "Trino refuses the query"
    changes = observed(sql, tables, run)
    query = by_place(resolve(sql, tables))
    assert not query.relation.row_unknowns
    assert not any(column.unknown for column in query.relation.columns.values())
    assert_nothing_is_missing(query, changes)
    try:
        without_columns = resolve(sql, None)
    except UnresolvedError:
        return
    if without_columns.relation.is_closed:
        assert_nothing_is_missing(by_place(without_columns), changes)


def place(position: int) -> str:
    return f"column {position}"


def by_place(query: QueryLineage) -> QueryLineage:
    columns = {place(i): column for i, column in enumerate(query.relation.columns.values())}
    query.relation.columns.clear()
    query.relation.columns.update(columns)
    return query


def test_no_function_of_trino_loses_an_argument() -> None:
    """The parser drops the unit of some functions: then the answer must be unknown, never "no column"."""
    _, functions = ask("SHOW FUNCTIONS")
    answered = 0
    for name, _, types, kind, *_ in functions:
        depth, count = 0, bool(types)
        for character in types:
            depth += {"(": 1, ")": -1}.get(character, 0)
            count += character == "," and depth == 0
        arguments = [f"a{index}" for index in range(count)]
        # `normalize(text, NFC)`: the second argument is a word, never a column.
        if name == "normalize":
            continue
        try:
            sql = f"SELECT {name}({', '.join(arguments)}) AS r FROM t"
            found = resolve(sql, None).column("r")
        except UnresolvedError:
            continue
        if found.unknown is None:
            answered += 1
            assert {i.column for i in found.inputs} == {*arguments}, f"{sql} ({kind})"
    assert answered > len(functions) / 4
