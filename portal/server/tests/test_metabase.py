"""Metabase, with a copy of its answers: the search of dashboards, as the portal asks it."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from conftest import answered, away
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.dataviz import Dataviz
from portal_server.connectors import metabase

INTERNAL = "http://metabase.internal:3000"
BROWSER = "https://metabase.example.org"
KEY = "mb_portal_test_key_1"
NAME = "Sales and deliveries"
SHOP = """
name: Sales and deliveries
cards:
  - name: Orders
    sql: SELECT orders FROM silver_shop.orders
"""


def item(number: int, name: str = NAME, collection: str | None = "From Git", archived: bool = False) -> dict:
    found = {"id": number, "name": name, "model": "dashboard", "archived": archived}
    return {**found, "collection": {"name": collection} if collection else None}


class Metabase:
    """Stands for Metabase's search: keeps what it was asked and the key that came with it."""

    def __init__(self, items=(), failure=None, status=200, body=None):
        self.items, self.failure, self.status, self.body = list(items), failure, status, body
        self.asked: list[str] = []
        self.keys: list[str | None] = []

    def __call__(self, request, timeout):
        assert timeout <= metabase.TIMEOUT
        self.asked.append(request.full_url)
        self.keys.append(request.get_header("X-api-key"))
        if self.failure:
            raise self.failure
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "refused", {}, None)
        if self.body is not None:
            return io.BytesIO(self.body)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        found = [dashboard for dashboard in self.items if query["q"][0] in dashboard["name"]]
        return io.BytesIO(json.dumps({"data": found}).encode())


@pytest.fixture
def repository(repository):
    folder = repository / "analytics/dashboards/shop"
    folder.mkdir(parents=True)
    (folder / "sales.yaml").write_text(SHOP)
    return repository


def look(repository, monkeypatch, answers: Metabase, **settings) -> dict:
    monkeypatch.setattr(metabase, "_open", answers)
    base = {"PORTAL_METABASE_URL": INTERNAL, "PORTAL_METABASE_API_KEY": KEY}
    found = Dataviz(metabase.connect({**base, **settings}))
    result = add_connections(read_catalog(repository), [found])
    result["byId"] = {table["id"]: table for table in result["tables"]}
    return result


def test_without_an_address_nothing_is_connected():
    assert metabase.connect({"PORTAL_METABASE_API_KEY": KEY}) is None


@pytest.mark.parametrize(
    "settings",
    [
        {"PORTAL_METABASE_URL": "ftp://metabase.internal"},
        {"PORTAL_METABASE_URL": "http://user:secret@metabase.internal"},
        {"PORTAL_METABASE_URL": "http://"},
        {"PORTAL_METABASE_URL": INTERNAL, "PORTAL_METABASE_BROWSER_URL": "javascript:alert(1)"},
        {"PORTAL_METABASE_URL": INTERNAL, "PORTAL_METABASE_BROWSER_URL": "https://a:b@metabase.example.org"},
    ],
)
def test_only_web_addresses_are_used(settings):
    assert metabase.connect(settings) is None


def test_the_dashboard_is_linked_by_its_id_in_from_git(repository, monkeypatch):
    answers = Metabase(
        [
            item(2, collection=None),  # same name, in the root collection: not the one from Git
            item(7),
            item(9, name="Sales and deliveries (old)", archived=False),
        ]
    )
    result = look(repository, monkeypatch, answers, PORTAL_METABASE_BROWSER_URL=BROWSER)
    assert answered(result) == ["files", "dataviz"]
    assert result["byId"]["silver-shop-orders"]["dashboards"] == [
        {"name": NAME, "link": f"{BROWSER}/dashboard/7"}
    ]
    assert away(result) == {}


def test_the_search_goes_to_the_server_address_with_the_key_in_a_header(repository, monkeypatch):
    answers = Metabase([item(7)])
    look(repository, monkeypatch, answers)
    assert answers.asked == [f"{INTERNAL}/api/search?models=dashboard&q=Sales+and+deliveries"]
    assert answers.keys == [KEY]
    assert all(KEY not in address for address in answers.asked)


def test_the_browser_address_is_the_server_address_when_not_given(repository, monkeypatch):
    result = look(repository, monkeypatch, Metabase([item(7)]))
    assert result["byId"]["silver-shop-orders"]["dashboards"] == [
        {"name": NAME, "link": f"{INTERNAL}/dashboard/7"}
    ]


@pytest.mark.parametrize(
    "items",
    [
        [item(2, collection=None)],
        [item(3, collection="Someone else")],
        [item(4, archived=True)],
        [item(5, name="Sales")],
        [],
    ],
)
def test_a_dashboard_not_in_from_git_has_no_link_and_no_guess(repository, monkeypatch, items):
    result = look(repository, monkeypatch, Metabase(items))
    assert result["byId"]["silver-shop-orders"]["dashboards"] == [{"name": NAME, "link": None}]
    assert answered(result) == ["files", "dataviz"]


def test_without_a_key_nothing_is_asked_and_it_is_said(repository, monkeypatch):
    answers = Metabase([item(7)])
    result = look(repository, monkeypatch, answers, PORTAL_METABASE_API_KEY="")
    assert answers.asked == []
    assert away(result) == {"dataviz": "The portal has no key for Metabase."}
    assert result["byId"]["silver-shop-orders"]["dashboards"] == [{"name": NAME}]


@pytest.mark.parametrize(
    ("failure", "status", "said"),
    [
        (None, 401, "Metabase refuses the key of the portal."),
        (None, 403, "Metabase refuses the key of the portal."),
        (None, 500, "Metabase answers with an error (500)."),
        (OSError("connection refused"), 200, "Metabase does not answer."),
        (None, 200, "The answer of Metabase cannot be read."),
    ],
)
def test_a_failing_metabase_is_said_without_a_link_or_an_address(
    repository, monkeypatch, failure, status, said
):
    body = b'{"not": "a search"}' if failure is None and status == 200 else None
    answers = Metabase([item(7)], failure=failure, status=status, body=body)
    result = look(repository, monkeypatch, answers)
    assert away(result) == {"dataviz": said}
    assert result["byId"]["silver-shop-orders"]["dashboards"] == [{"name": NAME}]
    shown = json.dumps(result)
    assert KEY not in shown and INTERNAL not in shown


def test_a_table_without_dashboards_gets_no_link(repository, monkeypatch):
    result = look(repository, monkeypatch, Metabase([item(7)]))
    assert result["byId"]["silver-live-orders"]["dashboards"] == []


def test_the_key_never_follows_a_redirect(repository):
    keys: list[str | None] = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            keys.append(self.headers["x-api-key"])
            self.send_response(302)
            self.send_header("Location", "/somewhere-else")
            self.end_headers()

        def log_message(self, *_):
            """Quiet."""

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        settings = {
            "PORTAL_METABASE_URL": f"http://127.0.0.1:{server.server_port}",
            "PORTAL_METABASE_API_KEY": KEY,
        }
        connection = Dataviz(metabase.connect(settings))
        result = add_connections(read_catalog(repository), [connection])
        server.shutdown()
    assert keys == [KEY]
    assert away(result)["dataviz"] == "Metabase answers with an error (302)."
