"""Ask the server of the data portal what a person would see, and compare it with the sources.

The server runs next to the cluster with the keys, users and passwords that the charts made
(scripts/kind-e2e.sh, `check_portal`). Its own tests start each tool alone; this is about the installed ones:
a wrong right or a missing user of a chart shows here. What must be refused is in portal_rights.py.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import requests
import yaml

from pipeline_e2e.columns import DEFINITIONS
from pipeline_e2e.datasets import DATASETS, Dataset
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.lake_check import SourceDatabases
from pipeline_e2e.metabase_check import CENT, DASHBOARD, Dashboard
from pipeline_e2e.portal_rights import allowed_too_much
from pipeline_e2e.trino_check import Totals, expected_totals

Json = dict[str, Any]
Tables = Mapping[str, Json]

PIPELINE = "commerce__lake_daily"
CONNECTED = ("files", "oltp", "orchestrator", "lineage", "lake", "quality", "dataviz", "query_engine")
"""The kinds of tools, as portal/src/types.ts calls them."""
# Prometheus is not in this cluster (e2e/observability has it).
TRIES = 3
"""Visits while a tool is away: its first answer after a start can be too slow for the page."""
TIMEOUT_SECONDS = 60
PREVIEW = 20
"""The most rows that the page shows of a table."""
FRESH_HOURS = 1
"""The run ended a few minutes ago; the portal counts whole hours."""
UNSURE = "if it is text"
"""The portal says it when the files do not prove the type of a raw column. Right after a run they do,
but only when the engine that wrote them, DuckDB, Spark or Rust, keeps the statistics of `_ingested_at`."""


def table_id(layer: str, name: str) -> str:
    return f"{layer}-commerce-{name}".replace("_", "-")


def source_id(dataset: Dataset) -> str:
    return f"source-{dataset.database}-{dataset.table}".replace("_", "-").replace(".", "-")


ORDERS, SALES = table_id("silver", "orders"), table_id("gold", "daily_sales")
PRODUCTS = table_id("silver", "products")


class Portal:
    """The HTTP API of portal/server, asked as the page does."""

    def __init__(self, port: int) -> None:
        self._url = f"http://127.0.0.1:{port}/api"

    def catalog(self) -> Json:
        for _ in range(TRIES):
            answer = self._read(requests.get(f"{self._url}/catalog", timeout=TIMEOUT_SECONDS))
            if all(tool["state"] == "connected" for tool in answer["connections"]):
                break
        return answer

    def rows(self, table: str) -> Json:
        return self._read(requests.get(f"{self._url}/lake/rows/{table}", timeout=TIMEOUT_SECONDS))

    def totals(self) -> Json:
        """Orders and net amount per currency, as a person chooses them in "Ask this table"."""
        recipe = {
            "base": SALES,
            "measures": [
                {"operation": "sum", "column": f"{SALES}.{name}"} for name in ("orders", "net_amount")
            ],
            "groups": [{"column": f"{SALES}.currency"}],
            "filters": [],
        }
        address = f"{self._url}/query_engine/ask"
        return self._read(requests.post(address, json=recipe, timeout=TIMEOUT_SECONDS))

    @staticmethod
    def _read(answer: requests.Response) -> Json:
        """An error of the portal is a JSON answer too: {"error": "a sentence"}."""
        content: Json = answer.json()
        return content


@dataclass(frozen=True)
class Truth:
    """What the sources say, without the portal."""

    rows: Mapping[str, int]
    """Table -> rows it must have, for every table that the pipeline writes."""
    rejected: Mapping[str, int]
    totals: Totals
    columns: Mapping[str, set[str]]
    """Source table -> its columns."""


def read_truth(source: SourceDatabases) -> Truth:
    rows, rejected = {}, {}
    for dataset in DATASETS:
        silver = table_id("silver", dataset.name)
        rows[table_id("bronze", dataset.name)] = len(source.keys(dataset, "TRUE"))
        rows[silver] = len(source.keys(dataset, dataset.silver_condition))
        rejected[silver] = len(source.keys(dataset, f"NOT ({dataset.kept_in_silver})"))
    for table in GOLD_TABLES:
        expected = table.expected({name: source.rows(name) for name in table.sources})
        rows[table_id("gold", table.name)] = len(expected)
    columns = {source_id(dataset): source.columns(dataset) for dataset in DATASETS}
    return Truth(rows, rejected, expected_totals(source), columns)


def connection_problems(catalog: Json) -> Iterator[str]:
    """A wrong key, user, password or address of a tool."""
    tools = {tool["kind"]: tool for tool in catalog["connections"]}
    for kind in CONNECTED:
        if kind not in tools:
            yield f"{kind}: not connected"
        elif tools[kind]["state"] != "connected":
            yield f"{kind}: {tools[kind]['why']}"
    yield from (database["away"] for database in catalog.get("databases", []) if "away" in database)
    yield from catalog["problems"]


def lake_problems(tables: Tables, expected: Mapping[str, int]) -> Iterator[str]:
    """A table that the key may not read, or whose files are not the ones of the last run."""
    for name, rows in expected.items():
        table = tables[name]
        stored = table.get("lake")
        if stored is None:
            yield f"{name}: {table.get('unread', 'nothing is known of its files')}"
        elif stored["rows"] != rows:
            yield f"{name}: expected {rows} rows, the portal says {stored['rows']}"
        elif not stored["bytes"] or table["age"] is None or table["age"] > FRESH_HOURS:
            yield f"{name}: {stored['bytes']} bytes, {table['age']} hours old"


def hidden_columns(name: str) -> set[str]:
    """The personal columns of a table, and the hash that is made of them."""
    layer, domain, table = name.split("-", 2)
    path = DEFINITIONS / layer / domain / f"{table.replace('-', '_')}.yaml"
    columns = yaml.safe_load(path.read_text())["columns"]
    return {column["name"] for column in columns if column.get("personal")} | {"_record_hash"}


def preview_problems(name: str, answer: Json, rows: int) -> Iterator[str]:
    """No rows, or rows with a column that is about a person."""
    shown = answer.get("rows", [])
    if len(shown) != min(rows, PREVIEW):
        yield f"{name}: {len(shown)} rows shown. {answer.get('error') or answer.get('why', '')}"
    if personal := sorted(hidden_columns(name) & {column for row in shown for column in row}):
        yield f"{name}: the rows show {', '.join(personal)}"


def quality_problems(tables: Tables, truth: Truth) -> Iterator[str]:
    """A check without its result, or the result of another run than the last one, which rejected a row."""
    if not any(truth.rejected.values()):
        yield "no source row breaks a rule, so the last run cannot be told from an earlier one"
    for name, rejected in truth.rejected.items():
        run = tables[name].get("lastRun") or {}
        wanted = (truth.rows[name.replace("silver", "bronze", 1)], rejected, truth.rows[name])
        found = (run.get("rowsIn"), run.get("rejected"), run.get("rowsOut"))
        if found != wanted:
            yield f"{name}: expected rows in, rejected and out {wanted}, the portal says {found}"
        if bool(rejected) != any(check.get("aside") and check["failed"] for check in tables[name]["checks"]):
            yield f"{name}: {rejected} rows rejected, and the checks say something else"
    for name in truth.rows:
        yield from _check_results(name, tables[name])


def _check_results(name: str, table: Json) -> Iterator[str]:
    if table["layer"] == "bronze":
        return
    run = table.get("lastRun") or {"stopped": True}
    if run["stopped"]:
        yield f"{name}: its last run was stopped, or has no result"
    for check in table["checks"]:
        if "failed" not in check:
            yield f"{name}: no result of the check: {check['text']}"


def run_problems(catalog: Json, tables: Tables, started: float) -> Iterator[str]:
    """Another run than the last one of Airflow (`started`, in seconds), or a step that is not done."""
    pipelines = {pipeline["id"]: pipeline for pipeline in catalog.get("pipelines", [])}
    run = pipelines.get(PIPELINE, {}).get("run") or {}
    if run.get("state") != "done":
        yield f"the last run of {PIPELINE} is {run.get('state', 'not known')}"
    elif abs(datetime.fromisoformat(run["started"]).timestamp() - started) > 1:
        yield f"the run of {run['started']} is not the last one of {PIPELINE}"
    for name, table in tables.items():
        state = table.get("step", {}).get("state")
        if table.get("madeBy", {}).get("pipeline") == PIPELINE and state != "done":
            yield f"{name}: its step is {state or 'not known'}"


def number_problems(answer: Json, expected: Totals) -> Iterator[str]:
    """Trino refuses the user `portal`, or a sum is not the one of the source rows."""
    if "rows" not in answer:
        yield answer.get("error", "no answer")
        return
    found = {
        currency: (orders, Decimal(str(amount)).quantize(CENT)) for currency, orders, amount in answer["rows"]
    }
    if found != expected or not expected:
        yield f"expected {expected}, the portal says {found}"


def link_problems(tables: Tables, link: str) -> Iterator[str]:
    """The key does not see the collection, or the dashboard was not published."""
    found = {dashboard["name"]: dashboard.get("link") for dashboard in tables[SALES]["dashboards"]}
    if found.get(DASHBOARD) != link:
        yield f"{SALES}: expected the link {link}, the portal says {found}"


def source_problems(catalog: Json, tables: Tables, expected: Mapping[str, set[str]]) -> Iterator[str]:
    """`catalog_reader` was not made, or may not see the columns."""
    for name, columns in expected.items():
        # Lineage adds the columns that a job names, without a type.
        found = {column["name"] for column in tables[name]["columns"] if "stored" in column}
        if found != columns:
            yield f"{name}: {len(columns)} columns, the portal differs in {sorted(found ^ columns)}"
    # With pipelines that the portal proposed, somebody can have brought in all of them.
    raw = [table.get("madeBy", {}).get("pipeline") for table in tables.values() if table["layer"] == "bronze"]
    if not catalog.get("sourceTables") and set(raw) <= {PIPELINE}:
        yield "no table that nobody has brought in yet"


def _doubt(column: Json) -> str | None:
    if "unknown" in column:
        return f"{column['name']}: we cannot tell, because {column['unknown']}"
    return f"{column['name']}: {column['how']}" if UNSURE in column.get("how", "") else None


def lineage_problems(tables: Tables, names: Mapping[str, int], started: float) -> Iterator[str]:
    """A column with "we cannot tell" or "maybe", or a gold table that does not lead to its sources."""
    for name in names:
        yield from (f"{name}.{doubt}" for doubt in map(_doubt, tables[name]["columns"]) if doubt)
    for table in GOLD_TABLES:
        wanted = {source_id(dataset) for dataset in DATASETS if dataset.name in table.sources}
        if (found := origins(tables, table_id("gold", table.name))) != wanted:
            yield f"{table.name}: made from {sorted(wanted)}, the portal says {sorted(found)}"
    # Bronze copies the products whole: only the record of the run names every column of this hash.
    read = [c.get("fromRun") for c in tables[PRODUCTS]["columns"] if c["name"] == "_record_hash"]
    if not (read and read[0] and datetime.fromisoformat(read[0]).timestamp() >= started):
        yield f"{PRODUCTS}._record_hash: not answered from the record of the last run"


def origins(tables: Tables, name: str) -> set[str]:
    """The source tables that the columns of a table are made of."""
    columns = {
        f"{table}.{column['name']}": column["from"]
        for table, content in tables.items()
        for column in content["columns"]
    }
    waiting = [reference for reference in columns if reference.startswith(f"{name}.")]
    seen = set(waiting)
    while waiting:
        parents = set(columns.get(waiting.pop(), [])) - seen
        seen |= parents
        waiting += parents
    owners = {reference.partition(".")[0] for reference in seen}
    return {owner for owner in owners if owner.startswith("source-")}


def check_portal() -> bool:
    """Print one line per subject; True when the portal shows what the sources say."""
    truth, dashboard = read_truth(SourceDatabases(os.environ)), Dashboard(os.environ)
    started = float(os.environ["LAST_RUN_STARTED"])
    portal = Portal(int(os.environ["PORTAL_PORT"]))
    catalog = portal.catalog()
    tables = {table["id"]: table for table in catalog["tables"]}
    checks = {
        "connections": connection_problems(catalog),
        "lake": lake_problems(tables, truth.rows),
        "clean rows": preview_problems(ORDERS, portal.rows(ORDERS), truth.rows[ORDERS]),
        "gold rows": preview_problems(SALES, portal.rows(SALES), truth.rows[SALES]),
        "quality": quality_problems(tables, truth),
        "airflow": run_problems(catalog, tables, started),
        "trino": number_problems(portal.totals(), truth.totals),
        "metabase": link_problems(tables, dashboard.link),
        "source databases": source_problems(catalog, tables, truth.columns),
        "lineage": lineage_problems(tables, truth.rows, started),
        "rights": allowed_too_much(os.environ, dashboard),
    }
    correct = True
    for name, problems in checks.items():
        found = list(problems)
        correct = correct and not found
        print(f"portal/{name}: {'; '.join(found[:5]) or 'ok'}")
    return correct
