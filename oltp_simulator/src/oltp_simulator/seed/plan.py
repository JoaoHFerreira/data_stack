"""Row-count plan for a scale factor.

``scale 1`` is a laptop-sized dataset (~55k rows over both databases, thousands per
table); counts grow linearly, so ``scale 10`` is ~550k rows. Warehouses grow with
sqrt(scale) and categories are fixed.
"""

from __future__ import annotations

from dataclasses import dataclass

from oltp_simulator.generators.operations import warehouse_count

BASE = {"customers": 1000, "products": 300, "orders": 3000, "suppliers": 30, "purchase_orders": 150}
MINIMUM = {"customers": 40, "products": 30, "orders": 60, "suppliers": 4, "purchase_orders": 6}


@dataclass(frozen=True)
class SeedPlan:
    scale: float
    customers: int
    products: int
    orders: int
    suppliers: int
    purchase_orders: int
    warehouses: int

    @classmethod
    def from_scale(cls, scale: float) -> SeedPlan:
        counts = {k: max(MINIMUM[k], round(v * scale)) for k, v in BASE.items()}
        return cls(scale=scale, warehouses=warehouse_count(scale), **counts)
