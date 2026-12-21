"""Shared mutable state of a seed run: id sequences, unique codes, row buffers, stock ledger."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

Row = dict[str, Any]
StockKey = tuple[int, str]

ONE_SECOND = timedelta(seconds=1)


@dataclass
class Batch:
    table: str
    rows: list[Row]


class IdSequence:
    """Per-name 1-based counters, so ids depend only on generation order."""

    def __init__(self) -> None:
        self._last: dict[str, int] = {}

    def next(self, name: str) -> int:
        self._last[name] = self._last.get(name, 0) + 1
        return self._last[name]

    def advance_to(self, name: str, value: int) -> None:
        self._last[name] = value


class UniqueCodes:
    def __init__(self) -> None:
        self._used: set[str] = set()

    def claim(self, make_code: Callable[[], str]) -> str:
        code = make_code()
        while code in self._used:
            code = make_code()
        self._used.add(code)
        return code


@dataclass
class RowBuffer:
    tables: dict[str, list[Row]] = field(default_factory=dict)

    def add(self, table: str, row: Row) -> None:
        self.tables.setdefault(table, []).append(row)

    def drain(self, table_order: tuple[str, ...]) -> Iterator[Batch]:
        for table in table_order:
            rows = self.tables.pop(table, None)
            if rows:
                yield Batch(table, rows)


@dataclass(frozen=True)
class StockMove:
    warehouse_id: int
    sku: str
    quantity: int
    movement_type: str
    reference_type: str
    reference_code: str | None
    occurred_at: datetime
    note: str | None = None


class StockLedger:
    """Stock movements plus the balances they imply; inventory rows are derived from it."""

    def __init__(self, ids: IdSequence, buffer: RowBuffer) -> None:
        self._ids = ids
        self._buffer = buffer
        self.carried: set[StockKey] = set()
        self.balance: dict[StockKey, int] = {}
        self.reserved: dict[StockKey, int] = {}
        self.last_move: dict[StockKey, datetime] = {}

    def record(self, move: StockMove) -> None:
        key = (move.warehouse_id, move.sku)
        self.balance[key] = self.balance.get(key, 0) + move.quantity
        if move.occurred_at > self.last_move.get(key, move.occurred_at - ONE_SECOND):
            self.last_move[key] = move.occurred_at
        self._buffer.add(
            "stock_movements",
            {
                "movement_id": self._ids.next("movement"),
                "warehouse_id": move.warehouse_id,
                "sku": move.sku,
                "movement_type": move.movement_type,
                "quantity": move.quantity,
                "reference_type": move.reference_type,
                "reference_code": move.reference_code,
                "note": move.note,
                "occurred_at": move.occurred_at,
                "created_at": move.occurred_at,
                "updated_at": move.occurred_at,
            },
        )

    def reserve(self, key: StockKey, quantity: int) -> None:
        self.reserved[key] = self.reserved.get(key, 0) + quantity
        self.balance.setdefault(key, 0)

    def on_hand(self, key: StockKey) -> int:
        return self.balance.get(key, 0)

    def is_carried(self, warehouse_id: int, sku: str) -> bool:
        return (warehouse_id, sku) in self.carried

    def known_keys(self) -> list[StockKey]:
        return sorted(self.carried | set(self.balance))
