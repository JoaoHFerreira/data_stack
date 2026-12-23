"""What is sent to the data portal, and what check-requests refuses."""

from datetime import datetime
from decimal import Decimal

import pytest
import yaml

from pipeline_e2e.pipeline import PIPELINE_FILE
from pipeline_e2e.portal_check import source_id, table_id
from pipeline_e2e.requested import (
    GOLD,
    LEFT_OUT,
    TABLES,
    bring_in,
    build_gold,
    left_out_problems,
    proposal_problems,
    purchases_per_country,
    row_problems,
)

NAMES = [table_id("silver", table.name) for table in TABLES] + [table_id("gold", GOLD.name)]


class Source:
    def keys(self, dataset, condition):
        return [1, 2, 3]


class Lake:
    """Every table is right, except for what a test changes."""

    def __init__(self, keys=None, columns=()):
        self.changed, self.more = keys or {}, columns

    def keys(self, layer, dataset):
        found = self.changed.get((layer, dataset.name), [3, 2, 1])
        if found is None:
            raise FileNotFoundError(dataset.name)
        return found

    def columns(self, layer, name):
        return [("a", "bigint"), *((column, "varchar") for column in self.more)]


def catalog(**changes):
    states = [{"state": "accepted"}] * len(NAMES)
    return {"proposals": states, "tables": [{"id": name} for name in NAMES], "sourceTables": []} | changes


def test_no_pipeline_of_the_repository_makes_these_tables():
    """Otherwise the portal would not offer them, and the test would compare the work of another pipeline."""
    tasks = {task["task_id"] for task in yaml.safe_load(PIPELINE_FILE.read_text())["tasks"]}
    assert not tasks & {f"bronze_{table.name}" for table in TABLES}


def test_a_request_answers_for_every_column():
    addresses = next(table for table in TABLES if table.name == "addresses")
    columns = [
        {"name": "address_id", "soundsPersonal": True},
        {"name": "street", "soundsPersonal": True},
        {"name": "recipient_name", "soundsPersonal": True},
        {"name": "city"},
    ]
    asked = bring_in(addresses, {"id": source_id(addresses), "columns": columns})
    assert asked["source"] == "source-commerce-crm-addresses"
    assert [(column["name"], column["keep"], column["personal"]) for column in asked["columns"]] == [
        ("address_id", "keep", False),
        ("street", "keep", True),
        ("recipient_name", "leave out", True),
        ("city", "keep", False),
    ]


def test_the_gold_request_has_the_key_of_the_expected_table():
    groups = [group["column"].rpartition(".")[2] for group in build_gold()["recipe"]["groups"]]
    assert groups == [key.removesuffix("_month") for key in GOLD.keys]


def test_the_purchases_by_hand():
    def order(supplier, amount, at):
        return {"supplier_id": supplier, "currency": "BRL", "total_amount": Decimal(amount), "ordered_at": at}

    suppliers = [{"supplier_id": 1, "country_code": "BR"}, {"supplier_id": 2, "country_code": "US"}]
    may, june = datetime(2026, 5, 31, 23, 59), datetime(2026, 6, 1)
    orders = [order(1, "10.00", may), order(1, "2.50", may), order(1, "1.00", june), order(2, "4.00", may)]
    draft = order(2, "99.00", None)
    found = purchases_per_country({"suppliers": suppliers, "purchase_orders": [*orders, draft]})
    assert {(key[0].month, key[2]): tuple(measures.values()) for key, measures in found.items()} == {
        (5, "BR"): (2, Decimal("12.50")),
        (6, "BR"): (1, Decimal("1.00")),
        (5, "US"): (1, Decimal("4.00")),
    }


def test_right_tables_have_no_problem():
    assert list(row_problems(Source(), Lake())) == []
    assert list(left_out_problems(Lake())) == []
    assert list(proposal_problems(catalog(), NAMES)) == []


def test_a_lost_row_and_a_table_that_is_not_there():
    lake = Lake({("silver", "addresses"): [1, 2], ("bronze", "suppliers"): None})
    lost, missing = row_problems(Source(), lake)
    assert lost.startswith("silver/addresses: expected 3 rows, found 2")
    assert missing.startswith("bronze/suppliers: no dataset in the lake")


def test_a_column_that_was_left_out_is_found_in_the_raw_copy_too():
    assert list(left_out_problems(Lake(columns=["recipient_name"]))) == [
        "bronze/addresses has recipient_name",
        "silver/addresses has recipient_name",
    ]
    assert LEFT_OUT.keys() <= {table.name for table in TABLES}


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"proposals": [{"state": "waiting"}]}, "expected 4 accepted requests"),
        ({"tables": []}, "not in the catalog"),
        ({"sourceTables": [{"id": source_id(TABLES[0])}]}, "still offered as new"),
    ],
)
def test_what_the_portal_says_after_the_merge(changes, text):
    (problem,) = proposal_problems(catalog(**changes), NAMES)
    assert text in problem
