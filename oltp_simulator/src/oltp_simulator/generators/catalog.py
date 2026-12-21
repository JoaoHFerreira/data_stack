"""Categories, products and their price history (``sales`` schema)."""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.rng import Rand, money, zipf_weights

Row = dict[str, Any]
CURRENCIES = ("BRL", "USD")
FEATURES = (
    "built to last",
    "designed for everyday use",
    "with a 2-year warranty",
    "now with recycled materials",
    "loved by our customers",
    "easy to clean",
    "lightweight and durable",
    "great value for money",
)
MODEL_SUFFIXES = ("X200", "Gen 3", "2026 Edition", "Plus", "Lite", "S", "Mk II", "Series 5")


def sku_for(code: str, product_id: int) -> str:
    """The cross-database product key: ``ELE-000123``."""
    return f"{code}-{product_id:06d}"


def round_price(value: float, currency: str) -> Decimal:
    """Psychological pricing: USD x.99, BRL x.90 (never below 0.99 / 0.90)."""
    cents = Decimal("0.99") if currency == "USD" else Decimal("0.90")
    whole = max(0, math.floor(value))
    return Decimal(whole) + cents


@dataclass
class PricePeriod:
    valid_from: datetime
    valid_to: datetime | None
    list_price: Decimal
    sale_price: Decimal | None

    @property
    def price(self) -> Decimal:
        return self.sale_price if self.sale_price is not None else self.list_price


@dataclass
class ProductInfo:
    """What the order generator needs to know about a product."""

    product_id: int
    sku: str
    name: str
    category_code: str
    weight_kg: Decimal
    launched_at: datetime
    deleted_at: datetime | None
    prices: dict[str, list[PricePeriod]] = field(default_factory=dict)

    def available_at(self, t: datetime) -> bool:
        return self.launched_at <= t and (self.deleted_at is None or t < self.deleted_at)

    def price_at(self, currency: str, t: datetime) -> PricePeriod | None:
        periods = self.prices[currency]
        starts = [p.valid_from for p in periods]
        i = bisect_right(starts, t) - 1
        if i < 0:
            return None
        p = periods[i]
        return p if p.valid_to is None or t < p.valid_to else None


@dataclass(frozen=True)
class CategoryRef:
    category_id: int
    top: ref.TopCategory
    sub: ref.SubCategory | None


def category_rows(created_at: datetime) -> tuple[list[Row], list[CategoryRef]]:
    """The fixed two-level tree. Returns (rows, leaf categories)."""
    rows: list[Row] = []
    leaves: list[CategoryRef] = []
    next_id = len(ref.CATEGORIES) + 1
    for i, top in enumerate(ref.CATEGORIES, start=1):
        rows.append(
            {
                "category_id": i,
                "parent_category_id": None,
                "code": top.code,
                "name": top.name,
                "slug": _slug(top.name),
                "is_active": True,
                "sort_order": i,
                "created_at": created_at,
                "updated_at": created_at,
            }
        )
    for i, top in enumerate(ref.CATEGORIES, start=1):
        for j, sub in enumerate(top.children, start=1):
            rows.append(
                {
                    "category_id": next_id,
                    "parent_category_id": i,
                    "code": top.code,
                    "name": sub.name,
                    "slug": f"{_slug(top.name)}-{_slug(sub.name)}",
                    "is_active": True,
                    "sort_order": j,
                    "created_at": created_at,
                    "updated_at": created_at,
                }
            )
            leaves.append(CategoryRef(next_id, top, sub))
            next_id += 1
    return rows, leaves


def _slug(text: str) -> str:
    out = []
    for ch in text.lower().replace("&", "and"):
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")


class CatalogFactory:
    def __init__(
        self, seed: int, messiness: float, reference_time: datetime, history_start: datetime
    ) -> None:
        self.rng = Rand(seed, "catalog")
        self.mess = Messifier(Rand(seed, "catalog-mess"), messiness)
        self.reference_time = reference_time
        self.history_start = history_start

    def build(
        self, n_products: int, leaves: list[CategoryRef]
    ) -> tuple[list[Row], list[Row], list[ProductInfo], list[float]]:
        """Returns (product rows, price rows, product infos, popularity weights)."""
        rng = self.rng
        products: list[Row] = []
        prices: list[Row] = []
        infos: list[ProductInfo] = []
        price_id = 1
        for product_id in range(1, n_products + 1):
            leaf = leaves[rng.randrange(len(leaves))]
            assert leaf.sub is not None
            row, info, base_usd = self._product(product_id, leaf)
            products.append(row)
            for currency in CURRENCIES:
                periods = self._price_history(info, base_usd, currency)
                info.prices[currency] = periods
                for p in periods:
                    prices.append(
                        {
                            "price_id": price_id,
                            "product_id": product_id,
                            "currency": currency,
                            "list_price": p.list_price,
                            "sale_price": p.sale_price,
                            "valid_from": p.valid_from,
                            "valid_to": p.valid_to,
                            "created_at": p.valid_from,
                            "updated_at": p.valid_to or p.valid_from,
                        }
                    )
                    price_id += 1
            infos.append(info)
        # popularity: Zipf over a seeded permutation, so hot SKUs are spread over categories
        order = list(range(n_products))
        rng.shuffle(order)
        z = zipf_weights(n_products)
        popularity = [0.0] * n_products
        for rank, idx in enumerate(order):
            popularity[idx] = z[rank]
        return products, prices, infos, popularity

    def _launch_time(self) -> datetime:
        rng = self.rng
        if rng.chance(0.75):
            launched_on = (self.history_start - timedelta(days=rng.randrange(1, 900))).date()
        else:
            launched_on = rng.between(self.history_start, self.reference_time - timedelta(days=15)).date()
        return datetime.combine(launched_on, time(9, 0), UTC)

    def _deletion_time(self, launched_at: datetime) -> datetime | None:
        if not self.rng.chance(0.03):
            return None
        earliest = launched_at + timedelta(days=60)
        latest = self.reference_time - timedelta(days=1)
        return self.rng.between(earliest, latest) if earliest < latest else None

    def _attributes(self, top_code: str) -> dict[str, Any]:
        rng = self.rng
        attributes: dict[str, Any] = {"color": rng.pick(ref.COLORS)}
        if rng.chance(0.6):
            attributes["material"] = rng.pick(ref.MATERIALS)
        if top_code == "FAS":
            attributes["size"] = rng.pick(ref.SIZES)
        return attributes

    def _product(self, product_id: int, leaf: CategoryRef) -> tuple[Row, ProductInfo, float]:
        rng, mess = self.rng, self.mess
        sub = leaf.sub
        assert sub is not None
        brand = rng.pick(ref.BRANDS) if rng.chance(0.94) else None
        adjective = rng.pick(leaf.top.adjectives)
        noun = rng.pick(sub.nouns)
        name = f"{brand} {adjective} {noun}" if brand else f"{adjective} {noun}"
        if rng.chance(0.5):
            name = f"{name} {rng.pick(MODEL_SUFFIXES)}"
        lo, hi = sub.price_usd
        base_usd = math.exp(rng.uniform(math.log(lo), math.log(hi)))
        wlo, whi = sub.weight_kg
        weight = max(Decimal("0.010"), Decimal(str(round(rng.uniform(wlo, whi), 3))))
        launched_at = self._launch_time()
        created_at = launched_at - timedelta(days=rng.randrange(1, 21), minutes=rng.randrange(600))
        deleted_at = self._deletion_time(launched_at)
        updated_at = deleted_at or rng.between(
            created_at, min(self.reference_time, created_at + timedelta(days=400))
        )
        attributes = self._attributes(leaf.top.code)
        sku = sku_for(leaf.top.code, product_id)
        row = {
            "product_id": product_id,
            "sku": sku,
            "category_id": leaf.category_id,
            "name": mess.text(name, 0.5),
            "description": f"{adjective} {noun.lower()} by {brand or 'Lumen'}, {rng.pick(FEATURES)}."
            if rng.chance(0.8)
            else None,
            "brand": mess.text(brand) if brand else None,
            "unit_weight_kg": weight,
            "dimensions_cm": {
                "length": round(rng.uniform(5, 120), 1),
                "width": round(rng.uniform(3, 80), 1),
                "height": round(rng.uniform(1, 60), 1),
            }
            if rng.chance(0.85)
            else None,
            "attributes": attributes,
            "tags": sorted({rng.pick(ref.PRODUCT_TAGS) for _ in range(rng.randrange(0, 3))}),
            "is_active": deleted_at is None,
            "launched_on": launched_at.date(),
            "deleted_at": deleted_at,
            "created_at": created_at,
            "updated_at": updated_at,
        }
        info = ProductInfo(product_id, sku, name, leaf.top.code, weight, launched_at, deleted_at)
        return row, info, base_usd

    def _price_history(self, info: ProductInfo, base_usd: float, currency: str) -> list[PricePeriod]:
        rng = self.rng
        k = rng.pick([1, 2, 3, 4], [50, 30, 15, 5])
        start = info.launched_at
        end = self.reference_time - timedelta(days=1)
        cuts: list[datetime] = []
        if end > start + timedelta(days=14):
            cuts = sorted(
                {rng.between(start + timedelta(days=7), end).replace(microsecond=0) for _ in range(k - 1)}
            )
        bounds = [start, *cuts]
        fx = 1.0 if currency == "USD" else ref.FX_BRL_PER_USD * rng.uniform(0.95, 1.1)
        factor = 1.0
        periods: list[PricePeriod] = []
        for i, valid_from in enumerate(bounds):
            factor *= rng.uniform(0.9, 1.12) if i else 1.0
            list_price = round_price(base_usd * fx * factor, currency)
            sale = None
            if rng.chance(0.15):
                candidate = round_price(float(list_price) * rng.uniform(0.7, 0.93), currency)
                if Decimal("0") < candidate < list_price:
                    sale = candidate
            valid_to = bounds[i + 1] if i + 1 < len(bounds) else None
            periods.append(PricePeriod(valid_from, valid_to, money(list_price), sale))
        return periods
