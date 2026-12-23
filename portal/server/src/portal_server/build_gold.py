"""A gold table that a person described, as the files that make it (processors/GOLD_JOB_SPEC.md).

The request has names and values, never SQL. A name is used only when the catalog has it, and a value becomes
a text, a number or a date, so nobody can write a query of their own here. What would give a wrong number is
a `RequestError`:

- Rows are only combined over the key of the other table, so each row of the first table counts once.
- An amount needs its currency: a split by it, or one that is chosen. docs/business-rules.md.
- A personal column is never in a gold table.

`gold_sql.py` reads the query back, so the portal answers questions about the new table as about any other.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

import yaml

from portal_server.clean_tables import Source, as_written
from portal_server.connectors import FileChange, PipelineSpec, PipelineStep
from portal_server.gold_query import Made, Query
from portal_server.requests import BuildGold, Json, Plan, Platform
from portal_server.words import listed, title_of

PROCESSED_AT = {
    "name": "_gold_processed_at",
    "type": "timestamp",
    "description": "Start of the run that wrote the table (UTC)",
}


def plan(asked: BuildGold, platform: Platform) -> Plan:
    """The pipeline and the description of the table. Nothing is written or checked here."""
    platform.check_place(asked, ("gold",))
    query = Query(asked.recipe, Source(asked.recipe.base, platform.tables))
    path = f"gold/{asked.domain}/{asked.name}"
    definition = FileChange(path=f"analytics/tables/{path}.yaml", content=_definition(asked, query))
    return Plan(
        title=f"New gold table: {title_of(asked.name)}",
        body=_body(asked, query, path),
        files=(*platform.writer.write(_pipeline(asked, query, path)), definition),
    )


def _pipeline(asked: BuildGold, query: Query, path: str) -> PipelineSpec:
    # `gold_`: a pipeline that brings a table of the same name in can be in the same folder.
    name = f"gold_{asked.name}"
    step = PipelineStep(name=name, image="duckdb-gold", job=_job(asked, query))
    return PipelineSpec(
        domain=asked.domain,
        name=name,
        description=f"Builds {path} when the tables that it reads are new",
        owner=asked.owner,
        after_tables=tuple(table.path for table in query.tables),
        steps=(step,),
    )


def _job(asked: BuildGold, query: Query) -> Json:
    paths = {table.name: table.path.replace("silver/", "${lake.silver}/", 1) for table in query.tables}
    return {
        "version": 1,
        "inputs": {name: {"path": path} for name, path in paths.items()},
        "query": query.sql,
        "keys": [key.name for key in query.keys],
        "quality": {"results": {"path": "${lake.quality}/gold", "run_id": "${run.id}"}},
        "target": {"path": f"${{lake.gold}}/{asked.domain}/{asked.name}"},
    }


def _definition(asked: BuildGold, query: Query) -> str:
    table = f"gold_{asked.domain}.{asked.name}"
    head = f"# Table {table}, files in gold/{asked.domain}/{asked.name}. Format: analytics/README.md.\n"
    columns = [
        {"name": item.name, "type": item.kind, "description": item.meaning}
        for item in (*query.keys, *query.numbers)
    ]
    # Who asks for a number of this table later has to know what is not in it.
    only = "; ".join(_filters(asked, query)).replace("`", "")
    meaning = " ".join(asked.meaning.split())
    content = {
        "description": f"{meaning.rstrip('.')}. Only: {only}" if only else meaning,
        "owner": asked.owner,
        "keys": [key.name for key in query.keys],
        "columns": [*columns, dict(PROCESSED_AT)],
    }
    return head + yaml.safe_dump(content, sort_keys=False, allow_unicode=True, width=110)


# ------------------------------------------------------------------ for the person who looks at it
BODY = """## What

A new table `{path}`, asked for in the data portal. Its meaning: {meaning}

**Numbers**

{numbers}

**One row for each**

{keys}

**Only these rows**

{filters}

It is built when {tables} new. A new pipeline starts paused: somebody turns it on once.

The query, which is one line in the job:

{query}

**Look at this before you accept it**

- **The business rules are not in it.** The portal adds up the rows as they are. For example, it does not
  leave out cancelled orders or take off refunds, unless a filter above says so. Compare the numbers with
  `docs/business-rules.md`. A rule there changes only with its owner.
- The names and the meanings of the columns: other people will read them.
- When no row passes the filters, the run stops and the table stays as it was.

## Why

{owner} wants these numbers in one table. The portal wrote the query from the choices above.

## Reference docs

- `docs/business-rules.md`: what counts as a sale, and who decides it.
- `processors/GOLD_JOB_SPEC.md`: the job.
- `analytics/README.md`: the description of the table.
- `airflow/README.md`, "Waiting for tables": when it runs.
"""


def _body(asked: BuildGold, query: Query, path: str) -> str:
    tables = listed([f"`{table.path}`" for table in query.tables])
    # A text of a person is in the query: it cannot end the block.
    fence = "`" * max([3, *(len(ticks) + 1 for ticks in re.findall("`+", query.sql))])
    return BODY.format(
        path=path,
        meaning=as_written(asked.meaning),
        owner=as_written(asked.owner),
        numbers=_columns(query.numbers),
        keys=_columns(query.keys),
        filters="\n".join(f"- {text}" for text in _filters(asked, query)) or "- every row",
        query=f"{fence}sql\n{query.sql}\n{fence}",
        tables=f"{tables} is" if len(query.tables) == 1 else f"{tables} are",
    )


def _filters(asked: BuildGold, query: Query) -> Iterator[str]:
    for item in asked.recipe.filters:
        name = item.column.partition(".")[2]
        yield f"`{name}` {item.is_} {as_written(item.value) if item.value else 'empty'}"
    for column in query.dates:
        yield f"rows with a `{column.name}`"


def _columns(columns: Sequence[Made]) -> str:
    return "\n".join(f"- {column.meaning} (`{column.name}`)" for column in columns)
