"""What an application sees: the rows, the words of each refusal, and who may ask at all."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode

import pytest
from conftest import REPOSITORY
from fastapi.testclient import TestClient
from portal_server import line
from portal_server.api_checks import read_apis
from portal_server.api_files import Version
from portal_server.catalog import read_catalog
from portal_server.connectors import AwayError
from portal_server.give_data import plan
from portal_server.requests import GiveData, Platform

from data_api import app as app_module
from data_api.app import create_app

SALES = "/data/commerce/sales/v1"
NUMBERS = ["net_sales", "number_of_orders", "order_value"]


def test_an_answer_has_exact_money_whole_counts_and_nothing_as_null(client, engine):
    engine.rows = [
        ["2026-06-01", "web", Decimal("1234.50"), 3, 3.6666666666666665],
        ["2026-05-01", None, None, 0, None],
    ]
    answer = client.get(f"{SALES}?numbers={','.join(NUMBERS)}&split=day:month,channel&currency=BRL")
    assert answer.status_code == 200
    assert answer.json() == {
        "api": "commerce/sales",
        "version": 1,
        "data_from": "2026-06-30T02:31:00Z",
        "rows": [
            {
                "day": "2026-06",
                "channel": "web",
                "net_sales": "1234.50",
                "number_of_orders": 3,
                "order_value": "3.67",
            },
            {
                "day": "2026-05",
                "channel": None,
                "net_sales": None,
                "number_of_orders": 0,
                "order_value": None,
            },
        ],
        "more": False,
    }
    assert not {"deprecation", "sunset"} & set(answer.headers)
    assert answer.headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in answer.headers


def test_the_choice_becomes_the_sql_of_the_portal(client, engine):
    question = (
        "numbers=net_sales&split=day:month,channel&currency=BRL&channel=x'y&from=2026-01-01&to=2026-06-30"
    )
    assert client.get(f"{SALES}?{question}").status_code == 200
    _, sql = engine.asked
    assert sql == (
        'SELECT\n  date_trunc(\'month\', "day") AS "day_month",\n  "channel" AS "channel",\n'
        '  (sum(net_amount)) AS "net_sales"\nFROM "lake"."gold_commerce"."daily_sales"\n'
        "WHERE \"currency\" = 'BRL'\n  AND \"channel\" = 'x''y'\n  AND \"day\" >= DATE '2026-01-01'\n"
        "  AND \"day\" <= DATE '2026-06-30'\nGROUP BY 1, 2\nORDER BY 1 DESC, 2\nLIMIT 1001"
    )


def test_only_the_first_thousand_rows_and_it_says_that_there_are_more(client, engine):
    engine.rows = [[str(number), 1] for number in range(1001)]
    answer = client.get(f"{SALES}?numbers=number_of_orders&split=channel").json()
    assert (len(answer["rows"]), answer["more"]) == (1000, True)


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("", "numbers is missing: net_sales, number_of_orders, order_value"),
        ("numbers=net_amount&currency=BRL", "'net_amount' is not known. Allowed: net_sales, number"),
        ("numbers=net_sales,&currency=BRL", "'' is not known"),
        ("numbers=net_sales,net_sales&currency=BRL", "'net_sales' is twice in numbers"),
        ("numbers=net_sales", "money in two currencies cannot be added up"),
        ("numbers=net_sales&split=day", "money in two currencies cannot be added up"),
        ("numbers=number_of_orders&split=country", "'country' is not known. Allowed: day, currency, channel"),
        ("numbers=number_of_orders&country=BR", "Allowed: numbers, split, from, to, currency, channel"),
        ("numbers=number_of_orders&day=2026-01-01", "'day' is not known here"),
        ("numbers=number_of_orders&split=day,day:month", "'day' is twice in split"),
        ("numbers=number_of_orders&split=day:year", "'year' is not known. Allowed: day, week, month"),
        ("numbers=number_of_orders&split=day:", "'' is not known. Allowed: day, week, month"),
        ("numbers=number_of_orders&split=channel:month", "channel is not a date"),
        ("numbers=number_of_orders&channel=web&channel=app", "'channel' is twice in the address"),
        ("numbers=number_of_orders&channel=", "channel needs a value"),
        ("numbers=number_of_orders&channel=a%00b", "channel needs a value"),
        (f"numbers=number_of_orders&channel={'x' * 201}", "channel needs a value"),
        ("numbers=number_of_orders&from=20260101", "year-month-day"),
        ("numbers=number_of_orders&to=2026-02-30", "year-month-day"),
        ("numbers=number_of_orders&from=2026-02-02&to=2026-02-01", "from is after to"),
        ("numbers=number_of_orders&sql=SELECT+1", "'sql' is not known here"),
        ("numbers=number_of_orders)+FROM+x--", "is not known"),
    ],
)
def test_a_wrong_question_is_a_400_that_says_why_and_never_reaches_the_engine(client, engine, question, why):
    answer = client.get(f"{SALES}?{question}")
    assert answer.status_code == 400
    assert why in answer.json()["error"]
    assert engine.asked == []


@pytest.mark.parametrize(
    "path",
    [
        "/data/commerce/sales/v2",
        "/data/commerce/sales/v01",
        "/data/commerce/other/v1",
        "/data/commerce/sales",
        "/",
    ]
    + [f"/data/commerce/sales/v{'9' * 5000}", "/data/commerce/sales/v1/", "/docs", "/openapi.json"],
)
def test_another_address_is_a_404(client, path):
    answer = client.get(f"{path}?numbers=number_of_orders")
    assert answer.status_code == 404
    assert set(answer.json()) == {"error"}


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def test_only_get(client, engine, method):
    assert client.request(method, f"{SALES}?numbers=number_of_orders").status_code == 405
    assert engine.asked == []


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "http://localhost:8200"}, 403),
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Host": "other.example"}, 400),
        ({"Sec-Fetch-Site": "none"}, 200),
    ],
)
def test_no_other_web_page_and_no_other_name(client, engine, headers, status):
    engine.rows = [[1]]
    assert client.get(f"{SALES}?numbers=number_of_orders", headers=headers).status_code == status
    assert bool(engine.asked) == (status == 200)


def test_an_engine_that_is_away_is_a_503_and_never_an_empty_answer(client, engine):
    engine.error = AwayError("The query engine does not answer.")
    answer = client.get(f"{SALES}?numbers=number_of_orders")
    assert (answer.status_code, answer.json()) == (503, {"error": "The query engine does not answer."})


@pytest.mark.parametrize("written", [None, "2026-06-30T02:31:00", "2026-06-30T04:31:00+02:00"])
def test_when_the_table_was_written(client, engine, written):
    engine.written = written
    answer = client.get(f"{SALES}?numbers=number_of_orders").json()
    assert answer["data_from"] == (written and "2026-06-30T02:31:00Z")


@pytest.fixture
def two_versions(apis, engine):
    sales = apis["commerce/sales"]
    (first,) = sales.file.versions
    old = first.model_copy(update={"old_since": date(2026, 7, 1), "last_day": date(2026, 9, 30)})
    new = Version(version=2, numbers=("number_of_orders",), split_by=("day",))
    changed = sales.file.model_copy(update={"versions": (old, new)})
    found = {"commerce/sales": type(sales)(sales.name, changed, sales.table, sales.tells_when)}
    return TestClient(create_app(found, engine), base_url="http://localhost")


def test_an_old_version_says_so_until_its_last_day_and_then_names_the_new_one(
    two_versions, engine, monkeypatch
):
    engine.rows = [[1]]
    monkeypatch.setattr(app_module, "_today", lambda: date(2026, 9, 30))
    answer = two_versions.get(f"{SALES}?numbers=number_of_orders")
    assert answer.status_code == 200
    # 1782864000 is 2026-07-01T00:00:00Z.
    assert answer.headers["deprecation"] == "@1782864000"
    assert answer.headers["sunset"] == "Thu, 01 Oct 2026 00:00:00 GMT"
    monkeypatch.setattr(app_module, "_today", lambda: date(2026, 10, 1))
    answer = two_versions.get(f"{SALES}?numbers=number_of_orders")
    assert answer.status_code == 410
    assert "/data/commerce/sales/v2" in answer.json()["error"]
    new = two_versions.get("/data/commerce/sales/v2?numbers=number_of_orders")
    assert (new.status_code, new.json()["version"]) == (200, 2)
    assert two_versions.get("/data/commerce/sales/v2?numbers=net_sales&currency=BRL").status_code == 400


def test_a_stopped_api_says_why_and_the_others_go_on(apis, engine, monkeypatch):
    engine.rows = [[1]]
    sales = apis["commerce/sales"]
    (first,) = sales.file.versions
    old = first.model_copy(update={"old_since": date(2026, 7, 1), "last_day": date(2026, 9, 30)})
    new = first.model_copy(update={"version": 2})
    file = sales.file.model_copy(update={"versions": (old, new), "stopped": "The refunds are missing."})
    found = {sales.name: replace(sales, file=file), "commerce/orders": replace(sales, name="commerce/orders")}
    client = TestClient(create_app(found, engine), base_url="http://localhost")
    why = "This API is stopped for now. Its owner is data-team. Why: The refunds are missing."
    monkeypatch.setattr(app_module, "_today", lambda: date(2026, 9, 30))
    for address in (f"{SALES}?numbers=number_of_orders", f"{SALES}?wrong=1", "/data/commerce/sales/v2"):
        answer = client.get(address)
        assert (answer.status_code, answer.json()) == (503, {"error": why})
    assert "sunset" in client.get(SALES).headers, "the end that was announced still counts"
    assert engine.asked == []
    assert client.get("/data/commerce/orders/v1?numbers=number_of_orders").status_code == 200
    monkeypatch.setattr(app_module, "_today", lambda: date(2026, 10, 1))
    assert client.get(SALES).status_code == 410
    assert client.get("/data/commerce/sales/v2").status_code == 503


def test_a_second_question_waits_and_the_pages_of_the_portal_keep_their_places(client, engine, monkeypatch):
    monkeypatch.setattr(line, "IN_LINE_SECONDS", 0.3)
    engine.rows = [[1]]
    arrived, go_on = threading.Event(), threading.Event()
    start = engine.start

    def slow(sql):
        arrived.set()
        assert go_on.wait(10)
        return start(sql)

    monkeypatch.setattr(engine, "start", slow)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(client.get, f"{SALES}?numbers=number_of_orders")
        assert arrived.wait(10)
        second = client.get(f"{SALES}?numbers=number_of_orders")
        go_on.set()
        assert first.result().status_code == 200
    assert second.status_code == 503


@pytest.fixture
def ending(apis, engine):
    """`ending(instead)`: an API that ends on 30 September, one that ended before it, one that goes on."""
    engine.rows = [[1]]

    def make(instead=None):
        sales = apis["commerce/sales"]
        (first,) = sales.file.versions

        def ends(day):
            return first.model_copy(update={"old_since": date(2026, 6, 1), "last_day": day})

        def api(name, *versions, **more):
            return replace(
                sales, name=name, file=sales.file.model_copy(update={"versions": versions, **more})
            )

        found = [
            api("commerce/sales", ends(date(2026, 9, 30)), instead=instead),
            replace(api("commerce/older", ends(date(2026, 9, 1)), instead="commerce/orders"), gold=None),
            api("commerce/orders", first.model_copy(update={"version": 3})),
        ]
        app = create_app({each.name: each for each in found}, engine)
        return TestClient(app, base_url="http://localhost")

    return make


@pytest.mark.parametrize(
    ("instead", "after"),
    [
        (None, "Nothing replaces it. Its owner is data-team."),
        ("commerce/orders", "Use /data/commerce/orders/v3"),
        ("commerce/older", "Use /data/commerce/older/v1"),
    ],
)
def test_an_api_ends_at_midnight_in_utc_and_says_what_comes_next(ending, engine, monkeypatch, instead, after):
    client, question = ending(instead), f"{SALES}?numbers=number_of_orders"

    def at(moment):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                # Without a time zone: a computer that is far ahead.
                return moment.astimezone(tz or timezone(timedelta(hours=14)))

        monkeypatch.setattr(app_module, "datetime", Clock)

    at(datetime(2026, 9, 30, 23, 59, 59, tzinfo=UTC))
    answer = client.get(question)
    assert (answer.status_code, answer.json()["rows"]) == (200, [{"number_of_orders": 1}])
    assert answer.headers["sunset"] == "Thu, 01 Oct 2026 00:00:00 GMT"
    asked = len(engine.asked)
    at(datetime(2026, 10, 1, tzinfo=UTC))
    answer = client.get(question)
    assert (answer.status_code, answer.json()) == (410, {"error": f"This API ended on 2026-09-30. {after}"})
    # One that ended before the start has no table to ask.
    older = client.get("/data/commerce/older/v1")
    assert (older.status_code, len(engine.asked)) == (410, asked)
    assert older.json() == {"error": "This API ended on 2026-09-01. Use /data/commerce/orders/v3"}
    assert client.get("/data/commerce/orders/v3?numbers=number_of_orders").status_code == 200


def test_the_example_on_the_page_of_the_portal_works(client, engine):
    """portal_server/apis.py writes it, and does not know the rules of this program."""
    engine.rows = []
    shown = read_catalog(REPOSITORY)["apis"]
    assert shown
    for api in shown:
        # As it is written, and as the libraries of the example send it: with %3A and %2C.
        place, _, question = api["example"].partition("?")
        for address in (api["example"], f"{place}?{urlencode(parse_qsl(question))}"):
            answer = client.get(address)
            assert (answer.status_code, answer.json()["rows"]) == (200, []), address


def test_an_api_that_somebody_asks_for_in_the_portal_answers(real, engine):
    """portal_server/give_data.py writes the file, and this program answers the example of its page."""
    asked = GiveData.model_validate(
        {
            "version": 1,
            "kind": "give-data",
            "domain": "commerce",
            "name": "sales_per_country",
            "title": "Sales: per country",
            "meaning": "What was sold.",
            "owner": "data-team",
            "table": "gold-commerce-daily-sales",
            "numbers": ["net_sales", "order_value"],
            "splitBy": ["day", "currency", "country"],
            "purpose": "To try",
        }
    )
    known = read_catalog(real)
    (file,) = plan(
        asked, Platform(real, known["tables"], known["owners"], known["domains"], list, None)
    ).files
    (real / file.path).write_text(file.content)
    apis, mistakes = read_apis(real, date(2027, 1, 4))
    assert mistakes == []
    program = TestClient(create_app(apis, engine), base_url="http://localhost")
    (shown,) = [api for api in read_catalog(real)["apis"] if api["name"] == "commerce/sales_per_country"]
    engine.rows = [["2026-06-01", "EUR", "10.00", "5.00"]]
    answer = program.get(shown["example"])
    assert (answer.status_code, len(answer.json()["rows"])) == (200, 1), answer.text
    assert program.get("/data/commerce/sales_per_country/v1?numbers=number_of_orders").status_code == 400
