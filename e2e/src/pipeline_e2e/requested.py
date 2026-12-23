"""Tables that somebody asks for in the data portal: sent as its pages do, and compared when they are made.

scripts/kind-e2e.sh starts the server on a copy of the repository, which the cluster mounts, and merges the
branches that the server makes. So nothing here writes a pipeline or a definition.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol

import requests

from pipeline_e2e.columns import ColumnLake, compare_columns
from pipeline_e2e.datasets import Dataset, key_differences
from pipeline_e2e.gold_check import GoldTable, Key, Rows, compare_gold, utc
from pipeline_e2e.lake_check import Lake, SourceDatabases
from pipeline_e2e.portal_check import TIMEOUT_SECONDS, Json, source_id, table_id

# One of PostgreSQL with personal columns, and two of MySQL, one of which leads to the other. No pipeline of
# this repository reads them.
TABLES = (
    Dataset("addresses", "commerce", "crm.addresses", "address_id"),
    Dataset("purchase_orders", "operations", "purchase_orders", "po_id"),
    Dataset("suppliers", "operations", "suppliers", "supplier_id"),
)
LEFT_OUT = {
    "addresses": {"recipient_name"},
    "suppliers": {"contact_name", "contact_email", "phone", "tax_id"},
}
"""What a person would not bring in. It must be nowhere in the lake."""
NOT_PERSONAL = {"address_id", "supplier_id", "supplier_code", "country_code", "name"}
"""The names of some sound personal. A gold table can only be split by a column that is not."""


def purchases_per_country(rows: Rows) -> dict[Key, dict[str, Any]]:
    """Each purchase order once, in the month that it was sent and the country of its supplier. A draft has no
    date, and the portal leaves such rows out."""
    countries = {row["supplier_id"]: row["country_code"] for row in rows["suppliers"]}
    found: dict[Key, dict[str, Any]] = {}
    for order in rows["purchase_orders"]:
        if order["ordered_at"] is None:
            continue
        month = utc(order["ordered_at"]).date().replace(day=1)
        key = (month, order["currency"], countries[order["supplier_id"]])
        measures = found.setdefault(key, {"number_of_purchase_orders": 0, "total_total_amount": 0})
        measures["number_of_purchase_orders"] += 1
        measures["total_total_amount"] += order["total_amount"]
    return found


GOLD = GoldTable(
    "purchases_per_country",
    ("ordered_at_month", "currency", "country_code"),
    ("purchase_orders", "suppliers"),
    purchases_per_country,
)


# ------------------------------------------------------------------ asking
def bring_in(dataset: Dataset, source_table: Json) -> Json:
    """What the page "Bring data in" sends after a person went through its steps."""
    out = LEFT_OUT.get(dataset.name, set())
    return {
        "version": 1,
        "kind": "bring-in",
        "source": source_table["id"],
        "domain": "commerce",
        "name": dataset.name,
        "meaning": f"One row of {dataset.table}",
        "owner": "data-team",
        "refresh": "Every day",
        "readyBy": "06:00",
        "columns": [
            {
                "name": column["name"],
                "keep": "leave out" if column["name"] in out else "keep",
                "personal": bool(column.get("soundsPersonal")) and column["name"] not in NOT_PERSONAL,
            }
            for column in source_table["columns"]
        ],
        "rules": [{"kind": kind, "column": dataset.key} for kind in ("unique", "filled")],
    }


def build_gold() -> Json:
    """The same for "Combine tables"."""
    orders, suppliers = table_id("silver", "purchase_orders"), table_id("silver", "suppliers")
    return {
        "version": 1,
        "kind": "build-gold",
        "domain": "commerce",
        "name": GOLD.name,
        "owner": "data-team",
        "meaning": "Purchase orders and their amount, per month, currency and country of the supplier.",
        "recipe": {
            "base": orders,
            "measures": [{"operation": "count"}, {"operation": "sum", "column": f"{orders}.total_amount"}],
            "groups": [
                {"column": f"{orders}.ordered_at", "by": "month"},
                {"column": f"{orders}.currency"},
                {"column": f"{suppliers}.country_code"},
            ],
            "filters": [],
        },
    }


class Refused(SystemExit):
    """Ends the command with one line."""

    def __init__(self, name: str, why: str) -> None:
        super().__init__(f"the portal does not take the request for {name}: {why}")


class RequestPortal:
    """The server of the data portal, asked from its own page."""

    def __init__(self, port: int) -> None:
        self._address = f"http://127.0.0.1:{port}"

    def catalog(self) -> Json:
        content: Json = requests.get(f"{self._address}/api/catalog", timeout=TIMEOUT_SECONDS).json()
        return content

    def propose(self, asked: Json) -> str:
        """The branch with the files."""
        address, origin = f"{self._address}/api/code_host/propose", {"Origin": self._address}
        answer = requests.post(address, json=asked, headers=origin, timeout=TIMEOUT_SECONDS)
        if not answer.ok:
            raise Refused(asked["name"], answer.text)
        branch: str = answer.json()["where"]
        return branch


def _portal() -> RequestPortal:
    return RequestPortal(int(os.environ["REQUESTS_PORT"]))


def request_tables() -> None:
    """Print the branch of each request."""
    portal = _portal()
    found = {table["id"]: table for table in portal.catalog().get("sourceTables", [])}
    for dataset in TABLES:
        if source_id(dataset) not in found:
            raise Refused(dataset.table, f"not offered. The portal offers {sorted(found)}")
        print(portal.propose(bring_in(dataset, found[source_id(dataset)])))


def request_gold() -> None:
    """Needs the tables of `request_tables` on the main branch: the portal only combines tables that exist."""
    print(_portal().propose(build_gold()))


# ------------------------------------------------------------------ checking
class RequestedLake(ColumnLake, Protocol):
    def keys(self, layer: str, dataset: Dataset) -> list[Any]: ...


class RequestedSource(Protocol):
    def keys(self, dataset: Dataset, condition: str) -> list[Any]: ...


def row_problems(source: RequestedSource, lake: RequestedLake) -> Iterator[str]:
    """Raw and clean must hold every source row once."""
    for dataset in TABLES:
        wanted = source.keys(dataset, "TRUE")
        for layer in ("bronze", "silver"):
            try:
                problem = key_differences(wanted, lake.keys(layer, dataset))
            except FileNotFoundError as error:
                problem = f"no dataset in the lake: {error}"
            if problem:
                yield f"{layer}/{dataset.name}: {problem}"


def left_out_problems(lake: ColumnLake) -> Iterator[str]:
    """A column that somebody left out must not even be in the raw copy."""
    for name, columns in LEFT_OUT.items():
        for layer in ("bronze", "silver"):
            if found := sorted(columns & {column for column, _ in lake.columns(layer, name)}):
                yield f"{layer}/{name} has {', '.join(found)}"


def definition_problems(lake: ColumnLake, definitions: Path) -> Iterator[str]:
    tables = {"silver": [dataset.name for dataset in TABLES], "gold": [GOLD.name]}
    for layer, names in tables.items():
        for name, _, problem in compare_columns(lake, layer, names, definitions):
            if problem:
                yield f"{layer}/{name}: {problem}"


def proposal_problems(catalog: Mapping[str, Any], names: Collection[str]) -> Iterator[str]:
    """Merged requests are accepted, their tables are in the catalog, and nobody can ask for them again."""
    states = [proposal["state"] for proposal in catalog.get("proposals", [])]
    if states != ["accepted"] * len(names):
        yield f"expected {len(names)} accepted requests, the portal says {states}"
    if missing := set(names) - {table["id"] for table in catalog["tables"]}:
        yield f"not in the catalog: {sorted(missing)}"
    offered = {table["id"] for table in catalog.get("sourceTables", [])}
    if again := sorted(offered & {source_id(dataset) for dataset in TABLES}):
        yield f"still offered as new: {again}"


def check_requests() -> bool:
    """Print one line per subject; True when the tables hold what was asked for."""
    source, lake = SourceDatabases(os.environ, TABLES), Lake(os.environ)
    names = [*(table_id("silver", dataset.name) for dataset in TABLES), table_id("gold", GOLD.name)]
    gold = (f"{name}: {problem}" for name, _, problem in compare_gold(source, lake, (GOLD,)) if problem)
    checks = {
        "rows": row_problems(source, lake),
        "left out": left_out_problems(lake),
        "numbers": gold,
        "definitions": definition_problems(lake, Path(os.environ["REQUESTS_REPOSITORY"], "analytics/tables")),
        "portal": proposal_problems(_portal().catalog(), names),
    }
    correct = True
    for name, problems in checks.items():
        found = list(problems)
        correct = correct and not found
        print(f"requests/{name}: {'; '.join(found[:5]) or 'ok'}")
    return correct
