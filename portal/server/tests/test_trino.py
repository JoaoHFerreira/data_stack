"""The Trino connection against a small server that speaks its protocol with answers that Trino gave."""

from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from textwrap import dedent

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient

from conftest import answered, away
from portal_server import line
from portal_server.app import create_app
from portal_server.connections import query_engine
from portal_server.connections.known import connections
from portal_server.connectors import trino

SALES = "gold-shop-orders-per-town"
SQL = """
    SELECT town, currency, count(*) AS orders, CAST(sum(paid) AS DECIMAL(18, 2)) AS paid,
           CAST(sum(refund) AS DECIMAL(18, 2)) AS refund,
           CAST(sum(paid) - sum(refund) AS DECIMAL(18, 2)) AS net
    FROM orders GROUP BY town, currency
"""
DEFINITION = """
    description: Orders per town
    owner: sales-team
    keys: [town, currency]
    columns:
      - {name: town, type: varchar, description: Where}
      - {name: currency, type: varchar, description: Of the money}
      - {name: orders, type: bigint, description: Orders}
      - {name: paid, type: "decimal(18,2)", description: Paid}
      - {name: refund, type: "decimal(18,2)", description: Given back}
      - {name: net, type: "decimal(18,2)", description: What is left}
"""
COLUMNS = ("town", "currency", "orders", "paid", "refund", "net")
QUESTION = {
    "base": SALES,
    "measures": [{"operation": "sum", "column": f"{SALES}.net"}],
    "groups": [{"column": f"{SALES}.currency"}],
    "filters": [],
}


def page(kinds, *rows):
    return {"columns": [{"name": "x", "type": kind} for kind in kinds], "data": [list(row) for row in rows]}


def failure(name):
    return {"error": {"errorName": name, "message": "at 10.0.0.7: password=secret"}}


REGISTERED = page(["varchar"] * 3, *(("gold_shop", "orders_per_town", name) for name in COLUMNS))


class FakeTrino:
    """Answers each statement with the pages of the test; `None` is a page without news, repeated for ever."""

    def __init__(self):
        self.pages, self.asked, self.cancelled = {"information_schema": [REGISTERED]}, [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                sql = self.rfile.read(int(self.headers["Content-Length"])).decode()
                fake.asked.append((dict(self.headers), sql))
                self._send({"nextUri": f"http://trino.inside:8080/v1/statement/{len(fake.asked) - 1}/0"})

            def do_GET(self):  # noqa: N802
                query, number = map(int, self.path.split("/")[-2:])
                pages = next(p for part, p in fake.pages.items() if part in fake.asked[query][1])
                answer = pages[min(number, len(pages) - 1)]
                if answer and "status" in answer:
                    pages[number] = {}  # asked again, it works
                    self.send_error(answer["status"])
                    return
                if answer is None:
                    time.sleep(0.05)
                if answer is None or number + 1 < len(pages):
                    uri = f"http://trino.inside:8080/v1/statement/{query}/{number + 1}"
                    answer = {**(answer or {}), "nextUri": uri}
                self._send(answer)

            def do_DELETE(self):  # noqa: N802
                fake.cancelled.append(self.path)
                self.send_response(204)
                self.end_headers()

            def _send(self, answer):
                body = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def fake():
    fake = FakeTrino()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def shop(repository):
    (repository / "analytics/tables/gold/shop").mkdir(parents=True)
    (repository / "analytics/tables/gold/shop/orders_per_town.yaml").write_text(dedent(DEFINITION))
    (repository / "airflow/dags/domains/shop/gold/orders_per_town.sql").write_text(SQL)
    return repository


@pytest.fixture
def app(shop, fake):
    found = connections({"PORTAL_TRINO_URL": f"{fake.url}/"}, shop)
    return create_app(shop, shop / "portal/dist/index.html", ["localhost"], found)


@pytest.fixture
def client(app):
    return TestClient(app, base_url="http://localhost")


def catalog(client):
    content = client.get("/api/catalog").json()
    return content, next(table for table in content["tables"] if table["id"] == SALES)


def explain(client, labels=("BRL",)):
    return client.post("/api/query_engine/explain", json={"recipe": QUESTION, "labels": list(labels)})


def test_without_an_address_it_is_not_connected():
    assert trino.connect({}) is None


def test_the_catalog_says_what_may_be_asked(client, fake):
    content, table = catalog(client)
    assert answered(content) == ["files", "query_engine", "lineage"]
    numbers = ["orders", "paid", "refund", "net"]
    assert table["ask"] == {
        "numbers": numbers,
        "splits": ["town", "currency"],
        "money": sorted(numbers[1:]),
    }
    headers, _ = fake.asked[0]
    assert headers["X-Trino-User"] == "portal"
    assert "ask" not in next(t for t in content["tables"] if t["id"] == "silver-shop-orders")


@pytest.mark.parametrize(
    ("there", "reason"),
    [((), "does not have this table yet"), (COLUMNS[:-1], "older version")],
)
def test_a_table_that_trino_does_not_have_says_so(client, fake, there, reason):
    fake.pages["information_schema"] = [
        page(["varchar"] * 3, *(("gold_shop", "orders_per_town", name) for name in there))
    ]
    _, table = catalog(client)
    assert reason in table["noAsk"]
    assert "ask" not in table


def test_a_table_that_nobody_described_shows_no_numbers(client, shop):
    (shop / "analytics/tables/gold/shop/orders_per_town.yaml").unlink()
    _, table = catalog(client)
    assert "Nobody has written down" in table["noAsk"]
    assert client.post("/api/query_engine/ask", json=QUESTION).status_code == 422


def test_the_answer_comes_in_pages(client, fake):
    kinds = ["varchar", "decimal(38, 2)"]
    fake.pages["GROUP BY"] = [
        {},
        {"status": 503},
        page(kinds, ["BRL", "1234.50"]),
        page(kinds, [None, None]),
        {},
    ]
    answer = client.post("/api/query_engine/ask", json=QUESTION).json()
    assert answer["rows"] == [["BRL", 1234.5], [None, None]]
    assert not answer["more"]
    assert answer["sql"] == fake.asked[-1][1]
    assert fake.cancelled == []


def test_more_rows_than_a_person_can_read_are_left_out(client, fake, monkeypatch):
    monkeypatch.setattr(query_engine, "MOST_RESULTS", 2)
    fake.pages["GROUP BY"] = [page(["varchar", "bigint"], *[["BRL", 1]] * 3), None]
    answer = client.post("/api/query_engine/ask", json=QUESTION).json()
    assert (len(answer["rows"]), answer["more"]) == (2, True)
    assert len(fake.cancelled) == 1, "the rest is not fetched"


def test_one_number_is_explained(client, fake):
    fake.pages["count(*)"] = [page(["bigint", *["decimal(38,2)"] * 3], [2, "75.00", "100.00", "25.00"])]
    fake.pages["ORDER BY"] = [page(["varchar"], ["Olinda"], ["Recife"])]
    answer = explain(client).json()
    assert answer["count"] == 2
    assert answer["numbers"] == [
        {
            "column": "net",
            "value": 75.0,
            "parts": [
                {"sign": 1, "column": "paid", "value": 100.0},
                {"sign": -1, "column": "refund", "value": 25.0},
            ],
        }
    ]
    assert answer["columns"] == list(COLUMNS)
    assert answer["rows"] == [["Olinda"], ["Recife"]]


@pytest.mark.parametrize("refund", ["24.99", None])
def test_a_sum_that_does_not_fit_is_not_shown_as_an_explanation(client, fake, refund):
    fake.pages["count(*)"] = [page(["bigint", *["decimal(38,2)"] * 3], [2, "75.00", "100.00", refund])]
    fake.pages["ORDER BY"] = [page(["varchar"], ["Olinda"])]
    assert explain(client).json()["numbers"] == [{"column": "net", "value": 75.0, "parts": []}]


def test_the_names_for_a_filter(client, fake):
    fake.pages["DISTINCT"] = [page(["varchar"], ["Olinda"], ["Recife"])]
    answer = client.get(f"/api/query_engine/values/{SALES}/town").json()
    assert answer == {"values": ["Olinda", "Recife"], "more": False}
    assert client.get(f"/api/query_engine/values/{SALES}/net").status_code == 422


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("EXCEEDED_TIME_LIMIT", "takes too long"),
        ("EXCEEDED_SCAN_LIMIT", "too much data"),
        ("QUERY_QUEUE_FULL", "Many people"),
        ("SERVER_STARTING_UP", "still starting"),
        ("PERMISSION_DENIED", "The log of the portal says why"),
    ],
)
def test_the_reason_is_in_words_and_without_secrets(client, fake, name, text, caplog):
    fake.pages["GROUP BY"] = [failure(name)]
    with caplog.at_level(logging.WARNING):
        answer = client.post("/api/query_engine/ask", json=QUESTION)
    assert answer.status_code == 503
    assert text in answer.json()["error"]
    assert "secret" not in answer.text
    assert name in caplog.text


def test_trino_that_is_away_says_so_and_the_tables_stay(client, fake):
    fake.server.shutdown()
    fake.server.server_close()
    content, table = catalog(client)
    assert away(content) == {"query_engine": "The query engine does not answer."}
    assert table["meaning"] == "Orders per town"
    for answer in (client.post("/api/query_engine/ask", json=QUESTION), explain(client)):
        assert answer.status_code == 503
        assert "127.0.0.1" not in answer.text


def test_trino_that_never_ends_is_given_up_and_cancelled(client, fake, monkeypatch):
    monkeypatch.setattr(line, "QUESTION_SECONDS", 0.2)
    monkeypatch.setattr(query_engine, "VISIT_SECONDS", 0.2)
    fake.pages = {"": [None]}
    assert "takes too long" in client.post("/api/query_engine/ask", json=QUESTION).json()["error"]
    assert "in time" in away(catalog(client)[0])["query_engine"]
    assert len(fake.cancelled) == 2


@pytest.fixture
def address(app):
    """The real web server: a person who leaves is only seen on a real connection."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    (listening,) = server.servers[0].sockets
    yield f"http://localhost:{listening.getsockname()[1]}"
    server.should_exit = True


def leave(address, seconds=0.5):
    with pytest.raises(httpx2.ReadTimeout):
        httpx2.post(f"{address}/api/query_engine/ask", json=QUESTION, timeout=seconds, trust_env=False)


def test_the_query_stops_when_the_person_leaves(address, fake):
    fake.pages["GROUP BY"] = [None]
    leave(address)
    end = time.monotonic() + 5
    while not fake.cancelled and time.monotonic() < end:
        time.sleep(0.05)
    assert len(fake.cancelled) == 1


def test_a_fourth_question_waits_in_line(address, fake, monkeypatch):
    monkeypatch.setattr(line, "IN_LINE_SECONDS", 0.3)
    fake.pages["GROUP BY"] = [None]
    others = [threading.Thread(target=leave, args=(address, 2)) for _ in range(3)]
    for other in others:
        other.start()
    while len(fake.asked) < 3:
        time.sleep(0.02)
    answer = httpx2.post(f"{address}/api/query_engine/ask", json=QUESTION, trust_env=False)
    assert (answer.status_code, len(fake.asked)) == (503, 3)
    assert "Many people" in answer.json()["error"]
    for other in others:
        other.join()
    end = time.monotonic() + 5
    while len(fake.cancelled) < 3 and time.monotonic() < end:
        time.sleep(0.05)
    fake.pages["GROUP BY"] = [page(["varchar", "bigint"], ["BRL", 1])]
    monkeypatch.setattr(line, "IN_LINE_SECONDS", 5)
    answer = httpx2.post(f"{address}/api/query_engine/ask", json=QUESTION, trust_env=False)
    assert answer.json()["rows"] == [["BRL", 1]], "the places are free again"
