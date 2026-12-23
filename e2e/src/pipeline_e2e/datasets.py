"""The tables of the pipeline and which of their rows must reach each layer."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Hashable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Dataset:
    """A source table and its copies in the lake (`<layer>/commerce/<name>`)."""

    name: str
    database: str
    table: str
    key: str
    # Rows silver keeps, in SQL on the source: the complement of the pipeline's rules that reject
    # rows (`action: drop` or `quarantine`).
    kept_in_silver: str = "TRUE"
    # The columns that are equal in two rows of one thing that arrived twice; silver keeps the row
    # with the lowest key. Empty when the pipeline deduplicates by the primary key: bronze is one
    # snapshot, so that removes nothing.
    same_when_equal: tuple[str, ...] = ()

    @property
    def silver_condition(self) -> str:
        """Which source rows silver must hold: no fewer and no more."""
        if not self.same_when_equal:
            return self.kept_in_silver
        return (
            f"{self.key} IN (SELECT MIN({self.key}) FROM {self.table} "
            f"WHERE {self.kept_in_silver} GROUP BY {', '.join(self.same_when_equal)})"
        )

    @property
    def rejects_rows(self) -> bool:
        return self.kept_in_silver != "TRUE"


DATASETS = (
    Dataset("products", "commerce", "sales.products", "product_id"),
    Dataset("warehouses", "operations", "warehouses", "warehouse_id"),
    Dataset(
        "orders",
        "commerce",
        "sales.orders",
        "order_id",
        # The range rule accepts NULL (SILVER_JOB_SPEC.md, Quality).
        kept_in_silver="grand_total IS NULL OR grand_total >= 0",
    ),
    Dataset(
        "shipment_events",
        "operations",
        "shipment_events",
        "event_id",
        kept_in_silver="event_id IS NOT NULL AND shipment_id IS NOT NULL AND event_type IS NOT NULL "
        "AND event_time IS NOT NULL",
        same_when_equal=("shipment_id", "event_type", "event_time"),
    ),
    Dataset("categories", "commerce", "sales.categories", "category_id"),
    Dataset(
        "order_items",
        "commerce",
        "sales.order_items",
        "order_item_id",
        kept_in_silver="order_item_id IS NOT NULL AND order_id IS NOT NULL AND product_id IS NOT NULL "
        "AND quantity IS NOT NULL AND unit_price IS NOT NULL AND discount_amount IS NOT NULL",
    ),
    Dataset(
        "refunds",
        "commerce",
        "sales.refunds",
        "refund_id",
        kept_in_silver="refund_id IS NOT NULL AND order_id IS NOT NULL AND amount IS NOT NULL "
        "AND status IS NOT NULL AND (status <> 'processed' OR processed_at IS NOT NULL)",
    ),
    Dataset(
        "shipments",
        "operations",
        "shipments",
        "shipment_id",
        kept_in_silver="shipment_id IS NOT NULL AND warehouse_id IS NOT NULL AND carrier IS NOT NULL",
    ),
)


def results_problem(layer: str, expected: Collection[str], rows: Iterable[Mapping[str, str]]) -> str | None:
    """Why the stored quality results (`quality/<layer>`) are not those of good DAG runs, or None.

    `expected` has the tables of the layer that the pipeline writes."""
    results = list(rows)
    if {row["status"] for row in results} != {"ok"}:
        return "a job is stored with another status than ok, or there are no results"
    tables_by_run: dict[str, set[str]] = {}
    for row in results:
        tables_by_run.setdefault(row["run_id"], set()).add(row["target"].rsplit("/", 1)[-1])
    # Every job of a DAG run stores its id: a job without it stores a uuid of its own, which would
    # look like a run with one table.
    for run_id, tables in tables_by_run.items():
        if tables != set(expected):
            return f"run {run_id} has results of {sorted(tables)}, expected one per {layer} job"
    return None


def records_problem(layer: str, records: Iterable[Mapping[str, Any]]) -> str | None:
    """Why the run records (`_runs/<layer>`) are not one good run per table, or None.

    An engine that cannot write its record only warns, so the DAG run does not show it."""
    good = [record["job"] for record in records if _is_complete(record["result"])]
    recorded = {job["target"]["path"].rsplit("/", 1)[-1] for job in good}
    missing = sorted({dataset.name for dataset in DATASETS} - recorded)
    return f"no record of a good {layer} run of {missing}" if missing else None


def report_problem(reports: Iterable[Mapping[str, Any]]) -> str | None:
    """Why the column reports (`quality/columns`) do not say that every column is described, or None.

    The sources have no column that analytics/tables does not know, so any finding is a mistake: of a
    definition, or of the check. A table that the report leaves out would hide a new column."""
    expected = {f"{layer}.commerce.{dataset.name}" for layer in ("bronze", "silver") for dataset in DATASETS}
    found = list(reports)
    if not found:
        return "there is no column report"
    for report in found:
        states = {table["table"]: table["status"] for table in report["tables"]}
        if wrong := sorted(name for name in expected if states.get(name) != "described"):
            return f"run {report['run']}: not described, or not in the report: {wrong}"
    return None


def _is_complete(result: Mapping[str, Any]) -> bool:
    return result["status"] == "ok" and bool(result["columns"])


def key_differences(expected: Iterable[Hashable], actual: Iterable[Hashable]) -> str | None:
    """Why the keys of a dataset are not exactly the expected ones, or None when they are."""
    wanted, found = Counter(expected), Counter(actual)
    if not wanted:
        return "the source has no rows, so nothing was tested"
    if wanted == found:
        return None
    missing, unexpected = wanted - found, found - wanted
    return (
        f"expected {wanted.total()} rows, found {found.total()}: "
        f"{missing.total()} missing {_sample(missing)}, "
        f"{unexpected.total()} unexpected or repeated {_sample(unexpected)}"
    )


def _sample(keys: Counter[Hashable]) -> list[Hashable]:
    return list(keys)[:5]
