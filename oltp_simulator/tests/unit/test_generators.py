"""Generated data: determinism, shapes, keys and cross-database consistency."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest

from oltp_simulator import checks
from oltp_simulator.generators.logistics import AllocItem, allocate
from oltp_simulator.generators.messy import email_variant
from oltp_simulator.rng import Rand, derive_seed
from oltp_simulator.schema.tables import ALL_TABLES
from oltp_simulator.seed.plan import SeedPlan
from tests.unit.conftest import REFERENCE, generate

Tables = dict[str, list[dict[str, Any]]]

PINNED_DIGESTS = {
    "sales.categories": "52ebd7b9c46e209f",
    "sales.products": "91687f2f9afb4501",
    "sales.product_prices": "02c845ef952e1611",
    "crm.customers": "d55bfd3dee7e8ea6",
    "crm.addresses": "4bba57755c0695d4",
    "warehouses": "f1604a1726d3eaf6",
    "suppliers": "62ec912ca14bea06",
    "supplier_products": "e91404084d35c5c1",
    "stock_movements": "7b63de26f9ea7f41",
    "purchase_orders": "ff11104d2a62fa53",
    "purchase_order_lines": "ada6012ba1bd6c7f",
    "sales.orders": "e49bcca2e459782b",
    "sales.order_items": "275cff9c017bd83c",
    "sales.payments": "cc217814dc7f67f0",
    "sales.refunds": "cc5ee9b56b53e4a8",
    "shipments": "4176f79b1e0231c2",
    "shipment_events": "0e5753d6f73d4a1a",
    "inventory": "f4af93422256bad1",
}


def test_derive_seed_is_stable_across_processes() -> None:
    # pinned value: a change here means every dataset changes
    assert derive_seed(42, "order", 1) == 0x1DDB55730286892A
    assert Rand(1, "x").random() == Rand(1, "x").random()
    assert Rand(1, "x").random() != Rand(1, "y").random()


def test_same_seed_same_data(dataset: Tables) -> None:
    again = generate()
    assert again.keys() == dataset.keys()
    for table in dataset:
        assert again[table] == dataset[table], table


def table_digest(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256("\n".join(map(repr, rows)).encode()).hexdigest()[:16]


def test_seed_output_is_pinned(dataset: Tables) -> None:
    # A refactor must not change these. After an intended change to the generated data (or a
    # Faker upgrade), copy the new digests from the assertion diff and say so in the PR.
    assert {table: table_digest(rows) for table, rows in dataset.items()} == PINNED_DIGESTS


def test_different_seed_different_data(dataset: Tables) -> None:
    other = generate(seed=43)
    assert other["crm.customers"] != dataset["crm.customers"]
    assert other["sales.orders"] != dataset["sales.orders"]


def test_every_table_is_generated(dataset: Tables) -> None:
    assert set(dataset) == {t.name for t in ALL_TABLES}
    assert all(dataset[t.name] for t in ALL_TABLES)


def test_primary_keys_unique_and_positive(dataset: Tables) -> None:
    for t in ALL_TABLES:
        ids = [r[t.pk] for r in dataset[t.name]]
        assert len(ids) == len(set(ids)) and min(ids) >= 1, t.name


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("sales.products", "sku"),
        ("crm.customers", "email"),
        ("crm.customers", "customer_uuid"),
        ("sales.orders", "order_number"),
        ("sales.payments", "payment_uuid"),
        ("shipments", "shipment_number"),
        ("purchase_orders", "po_number"),
        ("suppliers", "supplier_code"),
        ("sales.categories", "slug"),
    ],
)
def test_unique_business_keys(dataset: Tables, table: str, column: str) -> None:
    values = [r[column] for r in dataset[table]]
    assert len(values) == len(set(values))


def test_row_counts_follow_the_scale() -> None:
    small, big = SeedPlan.from_scale(1), SeedPlan.from_scale(10)
    assert big.orders == 10 * small.orders and big.customers == 10 * small.customers
    assert 4 <= small.warehouses <= big.warehouses <= 12
    assert SeedPlan.from_scale(0.01).orders >= 60  # minimums keep tiny scales consistent


def test_scale_one_is_thousands_of_rows() -> None:
    tables = generate(scale=1)
    total = sum(len(v) for v in tables.values())
    assert 30_000 < total < 100_000
    assert len(tables["sales.orders"]) == 3000


def test_cross_database_invariants_hold(dataset: Tables) -> None:
    results = checks.run_checks(checks.from_rows(dataset))
    assert [r.name for r in results if not r.ok] == [], [r.problems[:3] for r in results if not r.ok]


def test_invariant_checks_detect_breakage(dataset: Tables) -> None:
    broken = {k: [dict(r) for r in v] for k, v in dataset.items()}
    broken["inventory"][0]["quantity_on_hand"] += 1
    broken["shipments"][0]["order_number"] = "ORD-0000-00000000"
    broken["stock_movements"].append(dict(broken["stock_movements"][0], sku="ZZZ-999999"))
    failed = {r.name for r in checks.run_checks(checks.from_rows(broken)) if not r.ok}
    assert {"inventory_matches_ledger", "shipment_orders_exist", "skus_exist"} <= failed


def test_cross_db_keys_have_the_documented_format(dataset: Tables) -> None:
    assert all(re.fullmatch(r"[A-Z]{3}-\d{6}", r["sku"]) for r in dataset["sales.products"])
    assert all(re.fullmatch(r"ORD-\d{4}-\d{8}", r["order_number"]) for r in dataset["sales.orders"])
    orders = {r["order_id"]: r for r in dataset["sales.orders"]}
    for s in dataset["shipments"]:
        assert orders[s["order_id"]]["order_number"] == s["order_number"]


def test_money_arithmetic_matches_the_check_constraints(dataset: Tables) -> None:
    for o in dataset["sales.orders"]:
        assert o["grand_total"] == o["subtotal"] - o["discount_total"] + o["shipping_total"] + o["tax_total"]
    for i in dataset["sales.order_items"]:
        assert i["line_total"] == i["quantity"] * i["unit_price"] - i["discount_amount"]
        assert i["line_total"].as_tuple().exponent == -2
    for p in dataset["sales.payments"]:
        assert Decimal("0") <= p["refunded_amount"] <= p["amount"]


def test_timestamps_are_consistent(dataset: Tables) -> None:
    for t in ALL_TABLES:
        for r in dataset[t.name]:
            assert r["created_at"] <= r["updated_at"] <= REFERENCE, (t.name, r[t.pk])


def test_one_current_price_per_product_and_currency(dataset: Tables) -> None:
    current = Counter(
        (p["product_id"], p["currency"]) for p in dataset["sales.product_prices"] if p["valid_to"] is None
    )
    assert set(current.values()) == {1}
    assert len(current) == 2 * len(dataset["sales.products"])


def test_status_mix_is_realistic() -> None:
    orders = generate(scale=1)["sales.orders"]
    status = Counter(o["status"] for o in orders)
    assert status["delivered"] / len(orders) > 0.8
    assert 0.01 < status["cancelled"] / len(orders) < 0.1
    assert status["refunded"] > 0


def test_both_locales_are_present(dataset: Tables) -> None:
    assert {c["locale"] for c in dataset["crm.customers"]} == {"pt_BR", "en_US"}
    assert {o["currency"] for o in dataset["sales.orders"]} == {"BRL", "USD"}


def test_messiness_is_present_and_controlled() -> None:
    clean = generate(messiness=0.0)
    assert not any(c["email"] != c["email"].strip() for c in clean["crm.customers"])
    messy = generate(scale=0.5, messiness=0.2)
    emails = [c["email"] for c in messy["crm.customers"]]
    odd = sum(e != e.strip().lower() for e in emails)
    assert 0 < odd < 0.5 * len(emails)
    soft_deleted = [c for c in messy["crm.customers"] if c["deleted_at"] is not None]
    assert soft_deleted
    # business keys are never messed up
    inventory_skus = [s["sku"] for s in messy["inventory"]]
    assert all(sku == sku.strip().upper() for sku in inventory_skus)


def test_email_variant_differs_only_by_case_or_space() -> None:
    rng = Rand(1, "t")
    for e in ("ana.souza@gmail.com", "JOHN@X.COM", "a@b.c"):
        v = email_variant(rng, e)
        assert v != e and v.strip().lower() == e.lower()


def test_allocation_splits_and_prefers_coverage() -> None:
    items = [AllocItem(1, "A", 1), AllocItem(2, "B", 2), AllocItem(3, "C", 1)]
    carried = {(10, "A"), (20, "A"), (20, "B"), (30, "C")}
    plan = allocate(items, [10, 20, 30], lambda w, s: (w, s) in carried)
    assert [(wh, [i.sku for i in its]) for wh, its in plan] == [(20, ["A", "B"]), (30, ["C"])]
    orphan = allocate([AllocItem(1, "Z", 1)], [10, 20], lambda w, s: False)
    assert orphan == [(10, [AllocItem(1, "Z", 1)])]
