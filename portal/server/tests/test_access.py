"""Who gets what: every address with every role, and a catalog in which a hidden table leaves no name.

The files are the ones of this repository. Its live tables are in the domains `sales` and `operations`, and
the nightly ones in `commerce`, all from the same two databases.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlglot import parse_one
from starlette.datastructures import URL
from starlette.requests import Request

from portal_server import checks
from portal_server import visible as part
from portal_server.access import ACCESS, EVERYTHING, Need, Rights, domain_of
from portal_server.app import create_app
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections, known
from portal_server.connections.code_host import CodeHost
from portal_server.connections.people import People
from portal_server.connections.query_engine import QueryEngine
from portal_server.connectors import AwayError
from portal_server.people_store import Known, LeftError
from portal_server.requests import Plan, RequestError
from portal_server.visible import visible

ROOT = Path(__file__).resolve().parents[3]
TYPES = ROOT / "portal/src/types.ts"
GOLD, LIVE, NIGHTLY = "gold-commerce-daily-sales", "silver-sales-orders", "silver-commerce-orders"
SUM = {
    "base": GOLD,
    "measures": [{"operation": "sum", "column": f"{GOLD}.orders"}],
    "groups": [],
    "filters": [],
}


class Someone:
    """The sign-in and the store of a test: the header `Roles` says who asks, such as `reader sales`."""

    def who(self, request):
        return Known(1, request.headers["roles"]) if "roles" in request.headers else None

    def forget(self, request):
        self.forgotten = True

    async def ask(self, work, *values):
        return work(*values)

    def about(self, asker):
        if asker.id in ("left", "away"):
            raise LeftError if asker.id == "left" else AwayError("It is away.")
        return {
            "roles": [
                dict(zip(("role", "domain"), one.split(), strict=True)) for one in asker.id.split(",") if one
            ]
        }

    def list_roles(self, _):
        return []

    list_without_role = list_roles

    def give(self, *_):
        pass

    take = left = give


class Engine:
    title, dialect = "The engine", "trino"

    def registered(self):
        return self.start("")

    def start(self, sql):
        class Query:
            is_running, rows = False, [[1] * len(parse_one(sql).selects) if sql else [1]]

            def cancel(self):
                pass

        found = Query()
        found.sql = sql
        return found


class Host:
    title = "The host"

    def proposals(self):
        return []

    def base(self, copy):
        for name in ("airflow", "analytics", "docs", "k8s", "quality", "cdc"):
            (copy / name).symlink_to(ROOT / name)
        return "abc"


def plan(asked, platform):
    raise RequestError(f"planned with {sorted(table['id'] for table in platform.tables)}, {platform.domains}")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    someone = Someone()
    found = known.connections({"PORTAL_LAKE_URI": tmp_path_factory.mktemp("lake").as_uri()}, ROOT)
    found += [
        QueryEngine(Engine(), ROOT),
        CodeHost(Host(), None, {"build-gold": plan, "bring-in": plan, "give-data": plan}, None),
        People(someone, someone, ROOT),
    ]
    return create_app(ROOT, ROOT / "README.md", ["localhost"], found)


@pytest.fixture
def ask(app):
    browser = TestClient(app, base_url="http://localhost")

    def send(roles, method, address, body=None):
        headers = {} if roles is None else {"Roles": roles}
        return browser.request(method, address, json=body, headers=headers)

    return send


def paths_of(app):
    for route in app.routes:
        router = getattr(route, "original_router", None)
        inside = getattr(getattr(route, "include_context", None), "prefix", "")
        for one in router.routes if router else [route]:
            for method in one.methods - {"HEAD"}:
                yield method, f"{inside}{one.path}"


def test_every_address_of_the_server_is_in_the_list_and_the_list_has_no_other(app):
    sign_in = {address for address in ACCESS if "/sign_in/" in address[1]}
    assert set(paths_of(app)) == set(ACCESS) - sign_in
    # test_sign_in.py has those four: they need a provider.
    assert len(sign_in) == 4 and all(ACCESS[address] is Need.NOTHING for address in sign_in)


NEW = {"version": 1, "domain": "commerce", "name": "new", "meaning": "One", "owner": "data-team"}
RECIPE = {"base": NIGHTLY, "measures": [{"operation": "count"}]}
BUILD = {**NEW, "kind": "build-gold", "recipe": RECIPE}
EXAMPLES = {
    ("GET", "/api/catalog"): None,
    ("GET", "/api/lake/rows/{table_id}"): None,
    ("POST", "/api/query_engine/ask"): SUM,
    ("POST", "/api/query_engine/explain"): {"recipe": SUM, "labels": []},
    ("GET", "/api/query_engine/values/{table}/{column}"): None,
    ("POST", "/api/query_engine/try"): RECIPE,
    ("POST", "/api/code_host/preview"): BUILD,
    ("POST", "/api/code_host/propose"): BUILD,
    ("GET", "/api/people/roles"): None,
    ("GET", "/api/people/without_role"): None,
    ("POST", "/api/people/give"): {"person": 1, "role": "reader", "domain": "sales"},
    ("POST", "/api/people/take"): {"grant": 1},
    ("POST", "/api/people/left"): {"person": 1},
}
FILLED = {"{table_id}": NIGHTLY, "{table}": GOLD, "{column}": "channel"}
MAY = {
    Need.READER: ("reader", "builder", "approver"),
    Need.BUILDER: ("builder",),
    Need.ADMIN: ("admin",),
}


def fill(path):
    for name, value in FILLED.items():
        path = path.replace(name, value)
    return path


@pytest.mark.parametrize("address", [one for one, need in ACCESS.items() if need is not Need.NOTHING])
def test_every_address_asks_for_its_role(ask, address):
    method, path = address
    body, path = EXAMPLES[address], fill(path)
    assert ask(None, method, path, body).status_code == 401
    assert ask("left", method, path, body).status_code == 401
    assert ask("away", method, path, body).status_code == 503
    assert ask("", method, path, body).status_code == 403
    for role in ("reader", "builder", "approver", "admin"):
        status = ask(f"{role} {'*' if role == 'admin' else 'commerce'}", method, path, body).status_code
        assert (status not in (401, 403, 503)) == (role in MAY[ACCESS[address]]), (role, status)


ELSEWHERE = [address for address, need in ACCESS.items() if need in (Need.READER, Need.BUILDER)]


@pytest.mark.parametrize("address", [one for one in ELSEWHERE if one[1] != "/api/catalog"])
def test_a_role_in_another_domain_does_not_open_a_table(ask, address):
    method, path = address
    there = ask("builder sales", method, fill(path), EXAMPLES[address])
    here = ask("builder commerce", method, fill(path), EXAMPLES[address])
    everywhere = ask("builder *", method, fill(path), EXAMPLES[address])
    assert there.status_code in (403, 404, 422)
    assert there.text != here.text
    assert here.status_code == everywhere.status_code


def test_a_hidden_table_looks_like_one_that_does_not_exist(ask):
    answers = [ask("reader sales", "GET", f"/api/lake/rows/{name}") for name in (NIGHTLY, "silver-no-such")]
    assert [(answer.status_code, answer.text) for answer in answers] == [
        (404, '{"error":"This table does not exist."}')
    ] * 2


def test_a_plan_only_knows_the_tables_that_the_builder_may_see(ask):
    """It can take a table on the way that the question does not name."""
    answer = ask("builder commerce,reader sales", "POST", "/api/code_host/preview", BUILD).json()["error"]
    assert NIGHTLY in answer and LIVE in answer and "operations" not in answer
    refused = ask(
        "builder commerce,reader sales", "POST", "/api/code_host/preview", {**BUILD, "domain": "sales"}
    )
    assert (refused.status_code, refused.json()["error"]) == (
        403,
        "You are not a builder in the domain sales.",
    )


@pytest.mark.parametrize(
    "path", ["/api/catalog/", "/api//catalog", "/API/catalog", "/api/other", "/docs", "/openapi.json"]
)
def test_an_address_that_is_not_in_the_list_is_closed_for_everybody(ask, path):
    assert ask(None, "GET", path).status_code == 401
    assert ask("admin *,builder *", "GET", path).status_code == 403


def test_the_gate_reads_the_same_path_as_the_router(ask, monkeypatch):
    """The library makes `request.url` with the name of the host. This version refuses a false name."""
    monkeypatch.setattr(Request, "url", URL("http://localhost/api/health?x=/api/catalog"))
    assert ask(None, "GET", "/api/catalog").status_code == 401


def test_what_needs_no_role_is_open(ask):
    for path in ("/", "/api/health"):
        assert ask(None, "GET", path).status_code == ask("away", "GET", path).status_code == 200


def test_an_admin_does_not_read_data_and_a_reader_gives_no_roles():
    assert not Rights(frozenset({("admin", "*")})).reads("commerce")
    reader = Rights(frozenset({("reader", "*")}))
    assert reader.reads("commerce") and not reader.builds()


# ------------------------------------------------------------------ the catalog
@pytest.fixture(scope="module")
def everything():
    return add_connections(read_catalog(ROOT), known.connections({}, ROOT))


def rights(*roles):
    return Rights(frozenset(tuple(role.split()) for role in roles))


def names_in(text, tables):
    found = []
    for table in tables:
        layer, domain, name = table["path"].split("/")
        for word in (table["id"], table["path"], f"{layer}_{domain}.{name}"):
            found += re.findall(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text)
    return found


@pytest.mark.parametrize("domain", ["commerce", "sales", "operations"])
def test_no_name_of_a_hidden_table_is_anywhere_in_the_answer(everything, domain):
    seen = visible(everything, rights(f"reader {domain}"))
    with_path = [table for table in everything["tables"] if table.get("path")]
    hidden = [table for table in with_path if domain_of(table) != domain]
    assert hidden and names_in(json.dumps(everything), hidden)
    assert names_in(json.dumps(seen), hidden) == []
    ids = {table["id"] for table in seen["tables"]}
    assert {table["id"] for table in with_path if domain_of(table) == domain} <= ids
    sources = {table["id"] for table in seen["tables"] if table["layer"] == "source"}
    used = {one for table in seen["tables"] for one in table["inputs"] if one.startswith("source-")}
    assert sources == used
    assert seen["domains"] == [name for name in everything["domains"] if name == domain]


def test_nothing_of_a_hidden_api_is_anywhere_in_the_answer(everything):
    (api,) = [one for one in everything["apis"] if one["name"] == "commerce/sales"]
    stopped = {**everything, "apis": [{**api, "stopped": "A sentence that others must not read."}]}
    words = [api[key] for key in ("id", "name", "file", "meaning", "example")] + ["must not read"]
    for roles in (["reader sales"], ["builder sales", "approver operations"], ["admin *"], []):
        text = json.dumps(visible(stopped, rights(*roles)))
        assert [word for word in words if word in text] == [], roles
    text = json.dumps(visible(stopped, rights("reader commerce")))
    assert [word for word in words if word not in text] == []


def test_with_a_role_in_every_domain_every_table_is_there(everything):
    seen = visible(everything, rights("reader *"))
    before = {table["id"]: table for table in everything["tables"]}
    for table in seen["tables"]:
        missing = set(before[table["id"]]) - set(table)
        assert missing == set(), table["id"]
        assert not {"alsoFrom", "alsoUsedBy"} & set(table)
        assert table == before[table["id"]]
    assert len(seen["tables"]) + len(unused(everything)) == len(before)
    assert visible(everything, EVERYTHING) is everything


def unused(content):
    """Tables of the source databases that no table is made from."""
    used = {one for table in content["tables"] for one in table["inputs"]}
    return [table for table in content["tables"] if table["layer"] == "source" and table["id"] not in used]


def test_every_key_of_a_table_is_either_shown_or_left_out_on_purpose():
    """A new key in types.ts is not shown to somebody with a role until it is in one of the lists."""
    made = {"inputs", "columns", "dashboards", "rowDeciders", "rowsUnknown", "sql", "alsoFrom", "alsoUsedBy"}
    of_the_sample = {"readyBy", "restricted", "requested", "rules", "recipe", "uploaded"}
    assert keys_of("Table") == set(part.TABLE) | made | of_the_sample
    assert keys_of("Column") == set(part.COLUMN) | {"from", "cards"}
    assert keys_of("PublishedApi") == set(part.API) | {"instead", "insteadHidden"}
    assert keys_of("Catalog") == {
        *part.FOR_EVERYBODY,
        "databases",
        "sourceTables",
        "connections",
        "tables",
        "apis",
    } | {*("domains", "problems", "pipelines", "monitoring", "proposals")}


def keys_of(interface):
    text = re.search(rf"^export interface {interface} {{\n(.*?)^}}", TYPES.read_text(), re.S | re.M)[1]
    return set(re.findall(r"^  (\w+)\??:", text, re.M))


def table(table_id, path=None, **more):
    layer = path.split("/")[0] if path else "source"
    return {"id": table_id, "path": path, "layer": layer, "inputs": [], "columns": [], **more}


def column(name, *refs, **more):
    return {"name": name, "from": list(refs), **more}


SMALL = {
    "version": "abc",
    "terms": [],
    "owners": ["team"],
    "domains": ["mine", "other"],
    "later": "a tool that nobody thought of",
    "databases": [{"system": "shop"}],
    "sourceTables": [table("source-shop-secret")],
    "connections": [{"kind": "oltp", "why": "The database shop does not answer."}],
    "problems": [
        "airflow/dags/domains/mine/a.yaml: wrong",
        "airflow/dags/domains/other/b.yaml: wrong",
        "airflow/dags/domains/mine/c.yaml: silver/other/hidden is written by two jobs",
        "something without a place",
    ],
    "tables": [
        table("source-shop-a"),
        table("source-shop-b"),
        table(
            "silver-mine-seen",
            "silver/mine/seen",
            inputs=["source-shop-a", "silver-other-hidden"],
            sql="SELECT * FROM hidden",
            madeBy={"pipeline": "both", "task": "make_seen"},
            columns=[
                column("both", "source-shop-a.x", "silver-other-hidden.y", how="added up"),
                column("hidden", "silver-other-hidden.y"),
                column("why", unknown="the job of silver/other/hidden cannot be read"),
                column(
                    "own",
                    "source-shop-a.x",
                    cards=[{"dashboard": "Theirs", "name": "Secret", "use": "shows"}],
                ),
            ],
            rowDeciders=[{"column": "silver-other-hidden.y", "why": "a filter"}],
            dashboards=[{"name": "Mine"}, {"name": "Theirs"}],
            later="a key that nobody thought of",
        ),
        table("gold-mine-alone", "gold/mine/alone", inputs=["silver-mine-seen"], sql="SELECT 1"),
        table(
            "silver-other-hidden",
            "silver/other/hidden",
            inputs=["source-shop-b", "silver-mine-seen"],
            madeBy={"pipeline": "both", "task": "make_hidden"},
            dashboards=[{"name": "Theirs"}],
        ),
    ],
    "apis": [
        {
            "id": "api-mine-seen",
            "name": "mine/seen",
            "path": "gold/mine/alone",
            "instead": "other/new",
            "meaning": "The same as mine/old.",
            "later": "a key that nobody thought of",
        },
        {"id": "api-mine-old", "name": "mine/old", "path": "gold/mine/gone", "instead": "mine/seen"},
        # In the folder of one domain, and on a table of another: the table decides.
        {"id": "api-mine-alone", "name": "mine/alone", "path": "silver/other/hidden"},
        {"id": "api-mine-told", "name": "mine/told", "path": "gold/mine/alone", "stopped": "See mine/alone."},
        {"id": "api-other-new", "name": "other/new", "path": "silver/other/hidden"},
    ],
    "pipelines": [
        {"id": "both", "failed": ["make_hidden", "make_seen"], "retrying": ["make_hidden"]},
        {"id": "theirs"},
    ],
    "monitoring": {
        "alerts": [
            {"id": "1", "tables": ["silver-mine-seen"]},
            {"id": "2", "tables": ["silver-mine-seen", "silver-other-hidden"]},
            {"id": "3", "tables": []},
        ],
        "unknown": ["no data about the runs of theirs"],
        "dashboards": {"title": "All", "link": "x"},
    },
    "proposals": [
        {"id": "1", "files": ["analytics/tables/silver/mine/new.yaml", "airflow/dags/domains/mine/new.yaml"]},
        {
            "id": "2",
            "files": ["analytics/tables/silver/mine/new.yaml", "airflow/dags/domains/other/new.yaml"],
        },
        {"id": "3", "files": []},
    ],
}


def test_an_api_is_there_for_whoever_may_see_its_table():
    seen = visible(SMALL, rights("reader mine"))
    text = "this is about something that you may not see"
    assert seen["apis"] == [
        {
            "id": "api-mine-seen",
            "name": "mine/seen",
            "path": "gold/mine/alone",
            "insteadHidden": True,
            "meaning": "The same as mine/old.",
        },
        {"id": "api-mine-old", "name": "mine/old", "path": "gold/mine/gone", "instead": "mine/seen"},
        {"id": "api-mine-told", "name": "mine/told", "path": "gold/mine/alone", "stopped": text},
    ]
    assert "gold/mine/alone" in [one["path"] for one in seen["tables"]], "the table has the name of an API"
    assert [one["name"] for one in visible(SMALL, rights("reader other"))["apis"]] == [
        "mine/alone",
        "other/new",
    ]
    assert len(visible(SMALL, rights("reader *"))["apis"]) == len(SMALL["apis"])
    assert visible(SMALL, rights("admin *"))["apis"] == []


def test_every_part_says_that_something_is_missing_and_not_what():
    seen = visible(SMALL, rights("reader mine"))
    text = json.dumps(seen)
    for word in (
        "hidden is",
        "other-hidden",
        "Secret",
        "Theirs",
        "source-shop-b",
        "later",
        "theirs",
        "shop does",
    ):
        assert word not in text, word
    assert [one["id"] for one in seen["tables"]] == ["source-shop-a", "silver-mine-seen", "gold-mine-alone"]
    _, mine, alone = seen["tables"]
    assert (mine["alsoFrom"], mine["alsoUsedBy"], "sql" in mine) == (True, True, False)
    assert mine["dashboards"] == [{"name": "Mine"}]
    assert mine["columns"] == [
        column("both", "source-shop-a.x", how=f"added up; {part.ALSO_FROM_HIDDEN}"),
        column("hidden", unknown=part.MADE_FROM_HIDDEN),
        column("why", unknown=part.NOT_SHOWN),
        column("own", "source-shop-a.x", cards=[part.HIDDEN_CARD]),
    ]
    assert (mine["rowDeciders"], mine["rowsUnknown"]) == ([], [part.ROWS_FROM_HIDDEN])
    assert alone["sql"] == "SELECT 1" and not {"alsoFrom", "alsoUsedBy"} & set(alone)
    assert seen["problems"] == ["airflow/dags/domains/mine/a.yaml: wrong", part.HIDDEN_FILES]
    assert seen["pipelines"] == [{"id": "both", "failed": ["make_seen"]}]
    assert seen["monitoring"] == {
        "alerts": [{"id": "1", "tables": ["silver-mine-seen"]}],
        "unknown": [],
        "onlyYours": True,
    }
    assert [one["id"] for one in seen["proposals"]] == ["1"]
    assert seen["domains"] == ["mine"]


def test_a_sentence_about_a_request_names_no_hidden_table():
    found = ["silver/mine/seen is there twice", "silver_other.hidden is there twice"]
    after = part.without_hidden_names(found, SMALL, rights("builder mine"))
    assert after == [found[0], part.NOT_SHOWN]
    assert part.without_hidden_names(found, SMALL, EVERYTHING) == found
    apis = ["other/new is an API", "analytics/apis/other/new.yaml: a mistake", "mine/seen is an API"]
    assert part.without_hidden_names(apis, SMALL, rights("builder mine")) == [part.NOT_SHOWN] * 2 + apis[2:]


GIVE = {
    **NEW,
    "kind": "give-data",
    "table": GOLD,
    "title": "New",
    "purpose": "To try",
    "numbers": ["number_of_orders"],
    "splitBy": ["day"],
}


@pytest.mark.parametrize("path", ["/api/code_host/preview", "/api/code_host/propose"])
def test_only_a_builder_of_its_domain_can_ask_for_an_api(ask, path):
    for roles in (
        "reader commerce",
        "approver commerce",
        "admin *",
        "builder sales",
        "builder sales,reader *",
    ):
        assert ask(roles, "POST", path, GIVE).status_code == 403, roles
    # Under a domain of their own the plan does not know the table, so it says that there is no such table.
    elsewhere = ask("builder sales", "POST", path, {**GIVE, "domain": "sales"})
    assert (elsewhere.status_code, GOLD in elsewhere.json()["error"]) == (422, False)
    here = ask("builder commerce", "POST", path, GIVE)
    assert (here.status_code, GOLD in here.json()["error"]) == (422, True)


def test_a_mistake_in_the_files_of_a_request_names_no_hidden_table(monkeypatch):
    monkeypatch.setattr(checks, "problems", lambda *_: ["silver_sales.orders is there twice"])
    someone = Someone()
    host = CodeHost(Host(), None, {"build-gold": lambda *_: Plan("New", "Why", ())}, None)
    small = create_app(ROOT, ROOT / "README.md", ["localhost"], [host, People(someone, someone, ROOT)])
    browser = TestClient(small, base_url="http://localhost")
    for roles, told in (
        ("builder commerce", part.NOT_SHOWN),
        ("builder *", "silver_sales.orders is there twice"),
    ):
        answer = browser.post("/api/code_host/preview", json=BUILD, headers={"Roles": roles})
        assert answer.json()["problems"] == [told]


def test_what_is_in_no_domain_is_for_a_role_in_every_domain():
    seen = visible(SMALL, rights("reader *"))
    for key in ("problems", "pipelines", "monitoring", "proposals"):
        assert seen[key] == SMALL[key]
    assert not {"databases", "sourceTables", "later"} & set(seen)


def test_only_a_builder_sees_the_source_databases():
    seen = visible(SMALL, rights("builder mine"))
    assert (seen["databases"], seen["sourceTables"]) == (SMALL["databases"], SMALL["sourceTables"])
    assert seen["connections"] == SMALL["connections"]
    assert "source-shop-b" in [one["id"] for one in seen["tables"]]
    assert "other-hidden" not in json.dumps(seen)
