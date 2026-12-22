"""The tables of the pipeline and which of their rows must reach each layer."""

from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Dataset:
    """A source table and its copies in the lake (`<layer>/commerce/<name>`)."""

    name: str
    database: str
    table: str
    key: str
    # Rows silver keeps, in SQL on the source: the complement of the pipeline's rules that reject
    # rows (`action: drop` or `quarantine`). Its deduplication keys are the tables' primary keys
    # and bronze is one snapshot, so deduplicating removes nothing.
    kept_in_silver: str = "TRUE"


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
        kept_in_silver="event_id IS NOT NULL AND shipment_id IS NOT NULL AND event_time IS NOT NULL",
    ),
)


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
