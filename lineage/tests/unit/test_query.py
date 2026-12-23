"""Bronze ``source.query``: what the text proves, and above all what it does not."""

from __future__ import annotations

import pytest

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import Dataset
from stack_lineage.query import QueryLineage, resolve_query


def resolve(sql: str, dialect: str = "postgres") -> QueryLineage:
    return resolve_query(sql, dialect, lambda schema, table: Dataset("db", f"{schema or 'public'}.{table}"))


def inputs(sql: str, column: str, dialect: str = "postgres") -> list[str]:
    found = resolve(sql, dialect).column(column)
    assert found.unknown is None, found.unknown
    return [f"{i.dataset.name}.{i.column} {i.how.subtype}" for i in found.inputs]


def rows(sql: str) -> list[str]:
    relation = resolve(sql).relation
    assert not relation.row_unknowns
    return [f"{i.dataset.name}.{i.column} {i.how.subtype}" for i in relation.row_inputs]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT x FROM sales.t", ["sales.t.x IDENTITY"]),
        ("SELECT y AS x FROM t", ["public.t.y IDENTITY"]),
        ("SELECT Y AS X FROM t", ["public.t.y IDENTITY"]),  # PostgreSQL folds unquoted names
        ('SELECT "Y" AS x FROM t', ["public.t.Y IDENTITY"]),
        ("SELECT upper(y) AS x FROM t", ["public.t.y TRANSFORMATION"]),
        ("SELECT y::int AS x FROM t", ["public.t.y TRANSFORMATION"]),
        ("SELECT y->>'a' AS x FROM t", ["public.t.y TRANSFORMATION"]),
        (
            "SELECT a.y || b.z AS x FROM a JOIN b ON a.i = b.i",
            ["public.a.y TRANSFORMATION", "public.b.z TRANSFORMATION"],
        ),
        ("SELECT sum(y) + 1 AS x FROM t", ["public.t.y AGGREGATION"]),
        ("SELECT count(*) AS x FROM t", []),
        ("SELECT now() AS x FROM t", []),
        ("SELECT current_user AS x FROM t", []),
        (
            "SELECT CASE WHEN a THEN b ELSE 0 END AS x FROM t",
            ["public.t.a CONDITIONAL", "public.t.b TRANSFORMATION"],
        ),
        (
            "SELECT row_number() OVER (PARTITION BY a ORDER BY b) AS x FROM t",
            ["public.t.a WINDOW", "public.t.b WINDOW"],
        ),
        ("SELECT sum(a) FILTER (WHERE b) AS x FROM t", ["public.t.a AGGREGATION", "public.t.b CONDITIONAL"]),
        ("SELECT a.x FROM a JOIN b USING (id)", ["public.a.x IDENTITY"]),
        ("SELECT s.x FROM (SELECT y AS x FROM t) s", ["public.t.y IDENTITY"]),
        ("SELECT s.x FROM (SELECT y FROM t) AS s(x)", ["public.t.y IDENTITY"]),
        ("WITH c AS (SELECT max(y) AS x FROM t) SELECT x FROM c", ["public.t.y AGGREGATION"]),
        ("SELECT y AS x FROM a UNION ALL SELECT z FROM b", ["public.a.y IDENTITY", "public.b.z IDENTITY"]),
        (
            "SELECT (SELECT q.y FROM q WHERE q.i = t.i) AS x FROM t",
            ["public.q.y TRANSFORMATION", "public.q.i FILTER", "public.t.i FILTER"],
        ),
        ("SELECT * FROM t", ["public.t.x IDENTITY"]),
        ("WITH c AS (SELECT * FROM t) SELECT *, 1 AS one FROM c", ["public.t.x IDENTITY"]),
        ("SELECT a.*, b.y AS z FROM a JOIN b ON a.i = b.i", ["public.a.x IDENTITY"]),
    ],
)
def test_inputs_of_a_column(sql: str, expected: list[str]) -> None:
    assert inputs(sql, "x") == expected


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT x FROM a JOIN b ON a.i = b.i", "can belong to more than one table"),
        ("SELECT upper(x) AS x FROM a, b", "can belong to more than one table"),
        ("SELECT * FROM a, b", "more than one table"),
        ("SELECT x FROM a JOIN b USING (x)", "merged from two tables"),
        ("SELECT my_function(y) AS x FROM t", "a function the parser does not know"),
        ("SELECT x FROM t AS x", "the whole row"),
        ("SELECT (address).x AS x FROM t", "not supported"),
        ("SELECT y AS x, z AS x FROM t", "two columns are named"),
        ("SELECT upper(y) FROM t", "without alias"),
        ("SELECT * FROM a UNION ALL SELECT * FROM b", "by position"),
        ("WITH RECURSIVE x AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM x) SELECT x.x FROM x", "recursive"),
        ("SELECT y FROM t", "no column `x`"),
        ("SELECT sum(y) OVER w AS x FROM t WINDOW w AS (ORDER BY z)", None),
    ],
)
def test_unknown_column(sql: str, reason: str | None) -> None:
    if reason is None:
        with pytest.raises(UnresolvedError):
            resolve(sql)
        return
    assert reason in (resolve(sql).column("x").unknown or "")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT x FROM",
        "SELECT x FROM t; DELETE FROM t",
        "DELETE FROM t RETURNING x",
        "SELECT x FROM generate_series(1, 2) AS x",
        "SELECT x FROM t TABLESAMPLE SYSTEM (10)",
        "SELECT x FROM a NATURAL JOIN b",
        "SELECT x FROM a, LATERAL (SELECT a.x) l",
        "SELECT x FROM a AS t, b AS t",
        "VALUES (1)",
    ],
)
def test_unknown_query(sql: str) -> None:
    with pytest.raises(UnresolvedError):
        resolve(sql)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT x FROM t", []),
        ("SELECT x FROM t WHERE y > 1", ["public.t.y FILTER"]),
        ("SELECT a.x FROM a JOIN b ON a.i = b.j", ["public.a.i JOIN", "public.b.j JOIN"]),
        ("SELECT a.x FROM a JOIN b USING (i)", ["public.a.i JOIN", "public.b.i JOIN"]),
        (
            "SELECT x, count(*) AS n FROM t GROUP BY 1 HAVING max(y) > 1",
            ["public.t.y FILTER", "public.t.x GROUP_BY"],
        ),
        ("SELECT DISTINCT x FROM t", ["public.t.x GROUP_BY"]),
        (
            "SELECT DISTINCT ON (x) x, z FROM t ORDER BY x, y",
            ["public.t.x GROUP_BY", "public.t.x SORT", "public.t.y SORT"],
        ),
        ("SELECT x FROM t ORDER BY y", []),
        ("SELECT x FROM t ORDER BY y LIMIT 1", ["public.t.y SORT"]),
        ("SELECT s.x FROM (SELECT x FROM t WHERE y) s", ["public.t.y FILTER"]),
        ("SELECT x FROM a UNION SELECT y FROM b", ["public.a.x GROUP_BY", "public.b.y GROUP_BY"]),
        ("SELECT x FROM a EXCEPT SELECT y FROM b", ["public.a.x FILTER", "public.b.y FILTER"]),
        (
            "SELECT x FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.i = t.i)",
            ["public.u.i FILTER", "public.t.i FILTER"],
        ),
    ],
)
def test_columns_that_decide_the_rows(sql: str, expected: list[str]) -> None:
    assert rows(sql) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.x FROM a JOIN b ON a.i = b.i WHERE y",
        "SELECT a.x FROM a WHERE a.i IN (SELECT i FROM b)",  # `i` may be a column of `a`
        "SELECT DISTINCT * FROM t",
        "SELECT x AS y, y AS z FROM t ORDER BY y LIMIT 1",  # output or source column?
    ],
)
def test_unknown_rows(sql: str) -> None:
    assert resolve(sql).row_gaps()


def test_mysql_reads_its_own_quotes() -> None:
    assert inputs('SELECT `Y` AS x, "lit" AS l FROM t', "x", "mysql") == ["public.t.Y IDENTITY"]
    assert inputs('SELECT "lit" AS x FROM t', "x", "mysql") == []


def test_named_columns_and_tables() -> None:
    query = resolve("SELECT a.x, a.x + 1, b.* FROM s.a a JOIN b ON a.i = b.i")
    assert query.named_columns == ("x",)
    assert not query.names_all_columns
    assert [table.name for table in query.tables] == ["s.a", "public.b"]
    assert resolve("SELECT x, y AS z FROM t").names_all_columns


# PostgreSQL pairs the parts by position: `b`, the third output, is made of `t.b` and `u.f`, never of `u.e`.
_REPEATED = "(SELECT a, a, b, c FROM t UNION ALL SELECT d, e, f, f FROM u) s"


def test_a_union_pairs_by_position_although_a_name_is_there_twice() -> None:
    assert inputs(f"SELECT s.c AS x FROM {_REPEATED}", "x") == ["public.t.c IDENTITY", "public.u.f IDENTITY"]
    # `b` is paired with the first `f`, which cannot be read by its name.
    paired_with_a_repeated_one = resolve(f"SELECT s.b AS x FROM {_REPEATED}").column("x")
    assert "two columns are named `f`" in str(paired_with_a_repeated_one.unknown)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        # `AS s(w, x)` renames by position: `x` is the second `a`, not `b`.
        ("SELECT s.x FROM (SELECT a, a, b FROM t) AS s(w, x)", "public.t.a"),
        ("SELECT s.x FROM (SELECT a, a, b FROM t) AS s(w, v, x)", "public.t.b"),
        ("SELECT s.x FROM (SELECT * FROM (SELECT a, a, b FROM t) r) AS s(w, v, x)", "public.t.b"),
    ],
)
def test_columns_renamed_by_position_after_a_name_that_is_there_twice(sql: str, expected: str) -> None:
    assert inputs(sql, "x") == [f"{expected} IDENTITY"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a, a, b, c FROM t GROUP BY 3",
        "SELECT a, a, b, c FROM t ORDER BY 3 LIMIT 1",
    ],
)
def test_the_number_of_an_output_counts_a_name_that_is_there_twice(sql: str) -> None:
    assert [f"{i.dataset.name}.{i.column}" for i in resolve(sql).relation.row_inputs] == ["public.t.b"]


def test_a_new_name_that_an_old_column_has_is_not_read_as_the_old_one() -> None:
    found = resolve("SELECT s.c AS x FROM (SELECT a, b, c FROM t) AS s(c)").column("x")
    assert "two columns are named `c`" in (found.unknown or "")
    assert inputs("SELECT s.c AS x FROM (SELECT a, b, c FROM t) AS s(c)", "x", "duckdb") == [
        "public.t.a IDENTITY"
    ]
