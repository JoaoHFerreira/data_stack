"""What the query engine gave, as an application gets it: exact, and the same from every engine."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

CENT = Decimal("0.01")
MONTH = len("2026-06")
AMOUNT, COUNT = "amount", "count"


def number(value: Any, unit: str) -> str | int | float | None:
    """Money is a text with two decimals, rounded as gold does it. Nothing stays nothing, never 0."""
    if value is None:
        return None
    if unit == AMOUNT:
        # DuckDB divides to a float: through its text, so that 2.675 is not 2.67499999.
        return str(Decimal(str(value)).quantize(CENT, ROUND_HALF_UP))
    return int(value) if unit == COUNT else float(value)


def label(value: Any, period: str | None) -> Any:
    return value[:MONTH] if period == "month" and value is not None else value


def written(value: Any) -> str | None:
    """The time of the run that wrote the table. Each engine writes a time in its own way; all are UTC."""
    if value is None:
        return None
    time = datetime.fromisoformat(str(value).removesuffix(" UTC"))
    time = time.replace(tzinfo=UTC) if time.tzinfo is None else time.astimezone(UTC)
    return time.isoformat(timespec="seconds").replace("+00:00", "Z")
