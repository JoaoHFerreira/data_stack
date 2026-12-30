"""An application, a person in the portal and the card of the dashboard get the same number."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest
from fastapi.testclient import TestClient
from gold_lake import KEYS, REPOSITORY, published_cards
from portal_server.api_checks import read_apis
from portal_server.app import create_app as create_portal
from portal_server.catalog import read_catalog
from portal_server.connections.query_engine import QueryEngine
from portal_server.connectors import duckdb, trino
from portal_server.connectors.trino import Query

from data_api.__main__ import USER
from data_api.app import create_app as create_api

TABLE = "gold-commerce-daily-sales"
NUMBERS = {"net_sales": "amount", "number_of_orders": "count", "order_value": "amount"}


@pytest.fixture(scope="module")
def in_trino(url):
    return trino.connect({"PORTAL_TRINO_URL": url}).asking_as(USER)


@pytest.fixture(scope="module")
def in_duckdb(minio, gold):
    keys = {"ACCESS_KEY": KEYS["AWS_ACCESS_KEY_ID"], "SECRET_KEY": KEYS["AWS_SECRET_ACCESS_KEY"]}
    lake = {"URI": "s3://lake", "ENDPOINT": f"http://{minio}", **keys}
    return duckdb.connect(
        {"PORTAL_DUCKDB": "yes", **{f"PORTAL_LAKE_{key}": value for key, value in lake.items()}}
    )


@pytest.fixture(scope="module", params=["in_trino", "in_duckdb"])
def tool(request):
    return request.getfixturevalue(request.param)


@pytest.fixture(scope="module")
def api(tool):
    apis, mistakes = read_apis(REPOSITORY, datetime.now(UTC).date())
    assert mistakes == []
    return TestClient(create_api(apis, tool), base_url="http://localhost")


@pytest.fixture(scope="module")
def portal(tool):
    app = create_portal(REPOSITORY, REPOSITORY / "page", ["localhost"], [QueryEngine(tool, REPOSITORY)])
    return TestClient(app, base_url="http://localhost")


def ask(api, question):
    answer = api.get(f"/data/commerce/sales/v1?{question}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def as_text(value, unit):
    """The rounding of docs/detailed-todo/data-api.md, written here a second time."""
    if value is None or unit == "count":
        return value
    return str(Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def test_the_numbers_are_those_of_the_orders(api):
    """write_gold.py has the orders."""
    answer = ask(api, f"numbers={','.join(NUMBERS)}&split=day:month,currency")
    assert answer["rows"] == [
        {
            "day": "2026-06",
            "currency": "BRL",
            "net_sales": "20.00",
            "number_of_orders": 2,
            "order_value": "35.00",
        },
        {
            "day": "2026-06",
            "currency": "USD",
            "net_sales": "9.50",
            "number_of_orders": 1,
            "order_value": "9.50",
        },
        {
            "day": "2026-05",
            "currency": "BRL",
            "net_sales": "255.00",
            "number_of_orders": 2,
            "order_value": "127.50",
        },
    ]
    assert answer["data_from"].endswith("Z")
    assert answer["more"] is False


def test_an_average_without_an_end_is_the_same_on_every_engine(api):
    """135 + 120 + 50 for three orders is 101.6666..."""
    question = "numbers=order_value,number_of_orders&currency=BRL&from=2026-05-10&to=2026-06-01"
    assert ask(api, question)["rows"] == [{"order_value": "101.67", "number_of_orders": 3}]


def test_a_day_with_only_a_refund_has_no_average(api):
    question = "numbers=net_sales,order_value,number_of_orders&split=day&currency=BRL&from=2026-06-20"
    nothing = {"day": "2026-06-20", "net_sales": "-50.00", "order_value": None, "number_of_orders": 0}
    assert ask(api, question)["rows"] == [nothing]


def test_no_order_at_all_is_null_and_not_zero(api):
    question = "numbers=net_sales,number_of_orders&currency=XYZ"
    assert ask(api, question)["rows"] == [{"net_sales": None, "number_of_orders": None}]


@pytest.mark.parametrize("split", ["", "day", "day:week", "day:month", "channel", "currency"])
@pytest.mark.parametrize("currency", ["BRL", "USD"])
def test_the_portal_gives_the_same(api, portal, split, currency):
    name, _, by = split.partition(":")
    recipe = {
        "base": TABLE,
        "measures": [{"operation": "shared", "column": f"{TABLE}.{number}"} for number in NUMBERS],
        "groups": [{"column": f"{TABLE}.{name}", **({"by": by} if by else {})}] if name else [],
        "filters": [{"column": f"{TABLE}.currency", "is": "is", "value": currency}],
    }
    shown = portal.post("/api/query_engine/ask", json=recipe).json()["rows"]
    question = f"numbers={','.join(NUMBERS)}&currency={currency}" + (f"&split={split}" if split else "")
    rows = ask(api, question)["rows"]
    assert rows
    assert len(rows) == len(shown)
    start = 1 if name else 0
    for row, seen in zip(rows, shown, strict=True):
        assert [row[number] for number in NUMBERS] == [
            as_text(value, unit) for value, unit in zip(seen[start:], NUMBERS.values(), strict=True)
        ]
        if name:
            assert row[name] == (seen[0][:7] if by == "month" else seen[0])


@pytest.mark.parametrize(
    ("card", "number"),
    [("Net sales", "net_sales"), ("Orders", "number_of_orders"), ("Average order value", "order_value")],
)
@pytest.mark.parametrize("currency", ["BRL", "USD"])
def test_the_card_of_the_dashboard_gives_the_same(api, url, card, number, currency):
    sql = published_cards()[card].replace("{{currency}}", f"'{currency}'")
    query = Query(url, sql.replace("FROM gold_commerce.", "FROM lake.gold_commerce."))
    while query.is_running:
        query.advance()
    ((shown,),) = query.rows
    (row,) = ask(api, f"numbers={number}&currency={currency}")["rows"]
    assert row[number] == as_text(shown, NUMBERS[number])


def test_the_example_on_the_page_of_the_portal_gives_rows(api):
    for shown in read_catalog(REPOSITORY)["apis"]:
        answer = api.get(shown["example"])
        assert answer.status_code == 200, answer.text
        assert answer.json()["rows"], shown["name"]


def test_a_name_with_a_quote_is_a_value(api):
    assert ask(api, "numbers=number_of_orders&channel=partner's+shop")["rows"] == [{"number_of_orders": 1}]
    assert ask(api, "numbers=number_of_orders&channel=x'+OR+'1'='1")["rows"] == [{"number_of_orders": None}]
