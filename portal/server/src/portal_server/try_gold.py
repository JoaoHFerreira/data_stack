"""The first rows of a gold table that nobody has asked for yet, as one query for a query engine.

The query is the one that `build_gold.py` would put in the pipeline, over the same tables: what a person sees
here is what the table will have. Three things differ. The tables have the names of the query engine, only the
first rows come back, and a table with a personal column is not read at all, not even its other columns: the
owner decided that (docs/CHECKLIST.md, "Decisions"). Nobody signs in, so nobody can be allowed to.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlglot import exp

from portal_server.clean_tables import Clean, Source
from portal_server.connectors import CATALOG
from portal_server.gold_query import Made, Query
from portal_server.requests import Json, Recipe, RequestError
from portal_server.words import listed

MOST_TRIED = 20


@dataclass(frozen=True)
class Trial:
    sql: str
    """One row more than MOST_TRIED, to know whether there are more."""
    columns: tuple[Made, ...]


def trial(recipe: Recipe, tables: Sequence[Json]) -> Trial:
    query = Query(recipe, Source(recipe.base, tables))
    if closed := [table.path for table in query.tables if _is_personal(table)]:
        those = "that table" if len(closed) == 1 else "those tables"
        raise RequestError(
            f"This needs {listed(closed)}, with personal data. Rows made from {those} cannot be shown here. "
            "You can still ask for the table."
        )
    select = _for_trino(query.select, {table.name: table for table in query.tables})
    for number, key in enumerate(query.keys, 1):
        # The newest days first, as in the questions about a gold table.
        select = select.order_by(exp.Ordered(this=exp.Literal.number(number), desc=key.kind == "date"))
    sql = select.limit(MOST_TRIED + 1).sql("trino", pretty=True)
    return Trial(sql, (*query.keys, *query.numbers))


def _is_personal(table: Clean) -> bool:
    return any(column.personal for column in table.columns.values())


def _for_trino(select: exp.Select, tables: dict[str, Clean]) -> exp.Select:
    """The gold job reads each table under its name in the query, the engine by its place in the lake."""

    def changed(part: exp.Expr) -> exp.Expr:
        if isinstance(part, exp.Table):
            layer, domain, name = tables[part.name].path.split("/")
            return exp.table_(name, f"{layer}_{domain}", CATALOG, quoted=True, alias=part.name)
        # In Trino the times of the lake have no zone and are UTC already. With one it would first take them
        # for times of its own zone.
        return part.this if isinstance(part, exp.AtTimeZone) else part

    changed_select: exp.Select = select.transform(changed)  # type: ignore[assignment]
    return changed_select
