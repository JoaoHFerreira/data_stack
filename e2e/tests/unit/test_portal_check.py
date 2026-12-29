"""Each check of the data portal passes for a right answer, and names what is wrong in the others."""

import copy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyarrow.fs
import pytest
import requests

from pipeline_e2e import portal_rights
from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.pipeline import PIPELINE_FILE
from pipeline_e2e.portal_check import (
    CONNECTED,
    ORDERS,
    PIPELINE,
    SALES,
    Truth,
    connection_problems,
    hidden_columns,
    lake_problems,
    lineage_problems,
    link_problems,
    number_problems,
    preview_problems,
    quality_problems,
    run_problems,
    source_id,
    source_problems,
    table_id,
)

STARTED = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
LINK = "http://127.0.0.1:3000/dashboard/2"
PRODUCTS, ORDERS_SOURCE = table_id("silver", "products"), "source-commerce-sales-orders"
BATCH = [(layer, dataset.name) for layer in ("bronze", "silver") for dataset in DATASETS]
BATCH += [("gold", table.name) for table in GOLD_TABLES]


def truth():
    rows = {table_id(layer, name): 40 for layer, name in BATCH} | {ORDERS: 39}
    rejected = {table_id("silver", dataset.name): 0 for dataset in DATASETS} | {ORDERS: 1}
    columns = {source_id(dataset): {dataset.key, "note"} for dataset in DATASETS}
    return Truth(rows, rejected, {"BRL": (3, Decimal("10.50"))}, columns)


def batch_table(layer, name):
    aside = {"text": "a rule", "failed": 0, "aside": True}
    return {
        "id": table_id(layer, name),
        "layer": layer,
        "madeBy": {"pipeline": PIPELINE},
        "columns": [{"name": "a", "from": []}],
        "lake": {"rows": truth().rows[table_id(layer, name)], "bytes": 10},
        "age": 0,
        "step": {"state": "done"},
        "checks": [aside, {"text": "another rule", "failed": 0}] if layer == "silver" else [],
        "lastRun": {
            "rowsIn": 40 if layer == "silver" else None,
            "rejected": 0,
            "rowsOut": 40,
            "stopped": False,
        },
    }


AWAY = {"kind": "orchestrator", "title": "Airflow", "state": "away", "why": "Airflow does not answer."}


def right_answer():
    """What the server says when everything is right, with only the keys that are read."""
    tables = {table_id(layer, name): batch_table(layer, name) for layer, name in BATCH}
    for dataset in DATASETS:
        columns = [{"name": name, "stored": "text", "from": []} for name in (dataset.key, "note")]
        tables[source_id(dataset)] = {"id": source_id(dataset), "layer": "source", "columns": columns}
        silver = tables[table_id("silver", dataset.name)]
        silver["columns"][0]["from"] = [f"{source_id(dataset)}.{dataset.key}"]
    for gold in GOLD_TABLES:
        tables[table_id("gold", gold.name)]["columns"][0]["from"] = [
            f"{table_id('silver', name)}.a" for name in gold.sources
        ]
    ended = (STARTED + timedelta(minutes=5)).isoformat()
    tables[PRODUCTS]["columns"].append({"name": "_record_hash", "from": [], "fromRun": ended})
    tables[ORDERS]["lastRun"] |= {"rejected": 1, "rowsOut": 39}
    tables[ORDERS]["checks"][0]["failed"] = 1
    tables[SALES]["dashboards"] = [{"name": "Sales and deliveries", "link": LINK}]
    run = {"state": "done", "started": STARTED.isoformat()}
    return {
        "connections": [{"kind": kind, "title": kind, "state": "connected"} for kind in CONNECTED],
        "problems": [],
        "databases": [{"system": "PostgreSQL, database commerce"}],
        "sourceTables": [{"id": "source-commerce-crm-addresses"}],
        "pipelines": [{"id": PIPELINE, "run": run}],
        "tables": tables,
    }


def problems(catalog):
    """What each check that reads the catalog says of it."""
    tables, expected, started = catalog["tables"], truth(), STARTED.timestamp()
    found = {
        "connections": connection_problems(catalog),
        "lake": lake_problems(tables, expected.rows),
        "quality": quality_problems(tables, expected),
        "airflow": run_problems(catalog, tables, started),
        "metabase": link_problems(tables, LINK),
        "sources": source_problems(catalog, tables, expected.columns),
        "lineage": lineage_problems(tables, expected.rows, started),
    }
    return {name: text for name, texts in found.items() if (text := "; ".join(texts))}


def test_a_right_answer_has_no_problem():
    assert problems(right_answer()) == {}


def change(path, value=None):
    """A right answer with another value at a path; without a value, the key is taken away."""
    catalog = copy.deepcopy(right_answer())
    *steps, last = path
    place = catalog
    for step in steps:
        place = place[step]
    if value is None:
        del place[last]
    else:
        place[last] = value
    return catalog


@pytest.mark.parametrize(
    ("path", "value", "check", "text"),
    [
        (("connections",), [], "connections", "query_engine: not connected"),
        (("connections", 2), AWAY, "connections", "orchestrator: Airflow does not answer."),
        (("databases", 0, "away"), "It does not answer.", "connections", "It does not answer."),
        (("problems",), ["a file cannot be read"], "connections", "a file cannot be read"),
        (("tables", SALES, "lake"), None, "lake", "nothing is known of its files"),
        (("tables", SALES, "lake", "rows"), 41, "lake", "expected 40 rows, the portal says 41"),
        (("tables", SALES, "age"), 24, "lake", "24 hours old"),
        (("tables", SALES, "lake", "bytes"), 0, "lake", "0 bytes"),
        (("tables", PRODUCTS, "lastRun"), None, "quality", "has no result"),
        (("tables", SALES, "lastRun", "stopped"), True, "quality", "was stopped"),
        # The results of the first run, before a row was broken.
        (("tables", ORDERS, "lastRun", "rejected"), 0, "quality", "the portal says (40, 0, 39)"),
        (("tables", ORDERS, "checks", 0, "failed"), 0, "quality", "the checks say something else"),
        (("tables", PRODUCTS, "checks", 1, "failed"), None, "quality", "no result of the check: another"),
        (("pipelines",), [], "airflow", "is not known"),
        (("pipelines", 0, "run", "state"), "failed", "airflow", "is failed"),
        (("pipelines", 0, "run", "started"), "2026-12-22T10:00:00+00:00", "airflow", "is not the last one"),
        (("tables", SALES, "step", "state"), "waiting", "airflow", f"{SALES}: its step is waiting"),
        (("tables", SALES, "dashboards", 0, "link"), None, "metabase", "expected the link"),
        (("tables", ORDERS_SOURCE, "columns", 1, "stored"), None, "sources", "differs in ['note']"),
        (("sourceTables",), [], "sources", "nobody has brought in"),
        (("tables", SALES, "columns", 0, "unknown"), "nobody knows", "lineage", "because nobody knows"),
        (("tables", PRODUCTS, "columns", 0, "how"), "if it is text: trim", "lineage", "a: if it is text"),
        (("tables", SALES, "columns", 0, "from"), [f"{ORDERS}.a"], "lineage", "daily_sales: made from"),
        (("tables", PRODUCTS, "columns", 1, "fromRun"), None, "lineage", "not answered from the record"),
        (
            ("tables", PRODUCTS, "columns", 1, "fromRun"),
            "2026-12-22T10:00:00+00:00",
            "lineage",
            "not answered from the record",
        ),
    ],
)
def test_what_is_wrong_is_named_by_its_check(path, value, check, text):
    found = problems(change(path, value))
    assert text in found.pop(check)
    assert found == {}, "one mistake is one failed check"


def test_every_table_can_be_brought_in_by_a_pipeline_of_somebody_else():
    other = {"bronze-commerce-addresses": {"layer": "bronze", "madeBy": {"pipeline": "commerce__addresses"}}}
    assert list(source_problems({"sourceTables": []}, other, {})) == []


def test_a_run_that_rejected_nothing_cannot_be_told_from_an_earlier_one():
    nothing = Truth({}, {}, {}, {})
    assert "cannot be told" in " ".join(quality_problems({}, nothing))


def test_no_rows_or_a_personal_column_is_a_problem():
    row = {"order_id": 1, "status": "paid"}
    assert list(preview_problems(ORDERS, {"rows": [row] * 20}, rows=39)) == []
    refused = {"error": "The lake refuses the key of the portal."}
    assert "refuses the key" in " ".join(preview_problems(ORDERS, refused, rows=39))
    personal = {"rows": [row | {"customer_id": 7}] * 20}
    assert "the rows show customer_id" in " ".join(preview_problems(ORDERS, personal, rows=39))


def test_a_clean_table_with_personal_columns_is_looked_at():
    assert hidden_columns(ORDERS) == {"customer_id", "_record_hash"}


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        ({"rows": [["BRL", 3, 10.5]]}, ""),
        ({"rows": [["BRL", 3, 10.51]]}, "10.51"),
        ({"rows": []}, "says {}"),
        ({"error": "The query engine does not have this table yet."}, "does not have this table"),
    ],
)
def test_the_totals_are_those_of_the_sources(answer, text):
    found = " ".join(number_problems(answer, truth().totals))
    assert bool(found) == bool(text) and text in found


def test_the_pipeline_has_this_name():
    assert f"{PIPELINE_FILE.parent.name}__{PIPELINE_FILE.stem}" == PIPELINE


# ------------------------------------------------------------------ what must be refused
def fails(error):
    def attempt():
        raise error

    return attempt


def test_only_a_missing_right_is_a_refusal():
    refused = OSError("AWS Error ACCESS_DENIED during PutObject")
    assert portal_rights.why_not_refused(fails(refused), "ACCESS_DENIED") is None
    assert portal_rights.why_not_refused(lambda: None, "ACCESS_DENIED") == "is allowed"
    wrong_key = OSError("AWS Error SIGNATURE_DOES_NOT_MATCH")
    assert "for another reason" in portal_rights.why_not_refused(fails(wrong_key), "ACCESS_DENIED")


def test_a_folder_without_files_proves_nothing(tmp_path):
    files = pyarrow.fs.LocalFileSystem()
    problem = portal_rights.why_not_refused(
        lambda: portal_rights._read_first(files, str(tmp_path)), "ACCESS_DENIED"
    )
    assert "for another reason" in problem
    (tmp_path / "row.parquet").touch()
    assert portal_rights._read_first(files, str(tmp_path)) is None


DUPLICATE_GROUP = "400 A group with that name already exists."
DUPLICATE_KEY = "400 Name is already in use."


class FakeMetabase:
    """Metabase as far as the key is made: the groups, the graph of the collections and the API keys.

    Like Metabase, a second group or key of the same name is refused. A regenerated key replaces the old one.
    """

    collection = 5
    state: dict = {}

    def __init__(self, environment):
        self.saved = environment

    def call(self, method, path, body=None):
        self.state["calls"].append(f"{method} {path}")
        routes = {
            ("GET", "/api/permissions/group"): lambda: list(self.state["groups"]),
            ("POST", "/api/permissions/group"): lambda: self._create_group(body["name"]),
            ("GET", "/api/collection/graph"): self._graph,
            ("PUT", "/api/collection/graph"): lambda: self._save_graph(body),
            ("GET", "/api/api-key"): self._list_keys,
            ("POST", "/api/api-key"): lambda: self._create_key(body["name"], body["group_id"]),
        }
        if method == "PUT" and path.endswith("/regenerate"):
            return self._regenerate(path)
        if (method, path) not in routes:
            pytest.fail(f"not asked for by the key: {method} {path}")
        return routes[(method, path)]()

    def _graph(self):
        graph = self.state["graph"]
        return {"revision": graph["revision"], "groups": copy.deepcopy(graph["groups"])}

    def _save_graph(self, body):
        self.state["graph"].update(body)
        return body

    def _list_keys(self):
        return [
            {"id": key["id"], "name": key["name"], "group_id": key["group_id"]} for key in self.state["keys"]
        ]

    def _create_group(self, name):
        state = self.state
        if name in [group["name"] for group in state["groups"]]:
            raise requests.HTTPError(DUPLICATE_GROUP)
        state["groups"].append({"id": 9, "name": name})
        return state["groups"][-1]

    def _create_key(self, name, group_id):
        state = self.state
        if name in [key["name"] for key in state["keys"]]:
            raise requests.HTTPError(DUPLICATE_KEY)
        state["count"] = state.get("count", 0) + 1
        key = {"id": state["count"], "name": name, "group_id": group_id, "unmasked": f"key-{state['count']}"}
        state["keys"].append(key)
        return {"id": key["id"], "unmasked_key": key["unmasked"]}

    def _regenerate(self, path):
        state = self.state
        (key,) = [key for key in state["keys"] if path == f"/api/api-key/{key['id']}/regenerate"]
        state["count"] = state.get("count", 0) + 1
        key["unmasked"] = f"key-{state['count']}"
        return {"id": key["id"], "unmasked_key": key["unmasked"]}


@pytest.fixture
def metabase(monkeypatch):
    """A Metabase with the groups of All Users and Administrators, and the collection of Git."""
    state = {
        "groups": [{"id": 1, "name": "All Users"}, {"id": 2, "name": "Administrators"}],
        "graph": {"revision": 1, "groups": {"1": {"root": "write"}}},
        "keys": [],
        "calls": [],
    }
    FakeMetabase.state = state
    monkeypatch.setattr(portal_rights, "Dashboard", FakeMetabase)
    return state


def test_the_key_of_metabase_can_only_view(metabase):
    saved = {}
    assert portal_rights.make_metabase_key(saved) == "key-1"
    # In a new Metabase the group of all users can change everything, and the key is in it too.
    assert metabase["graph"]["groups"] == {"1": {"root": "write", "5": "read"}, "9": {"5": "read"}}
    assert metabase["keys"] == [{"id": 1, "name": "Data portal", "group_id": 9, "unmasked": "key-1"}]


def test_a_second_run_uses_the_group_and_the_rights_that_are_there(metabase):
    portal_rights.make_metabase_key({})
    first = copy.deepcopy(metabase["graph"])
    metabase["calls"].clear()
    key = portal_rights.make_metabase_key({})
    # The group is found, not made again; the rights are the same; the key is new and the old one is gone.
    assert "POST /api/permissions/group" not in metabase["calls"]
    assert metabase["graph"] == first
    assert key == "key-2"
    assert metabase["keys"] == [{"id": 1, "name": "Data portal", "group_id": 9, "unmasked": "key-2"}]


def test_a_group_with_more_rights_than_the_collection_of_git_is_refused(metabase):
    metabase["groups"].append({"id": 9, "name": "Data portal"})
    metabase["graph"]["groups"]["9"] = {"root": "write"}
    with pytest.raises(SystemExit, match="rights beyond the collection of Git"):
        portal_rights.make_metabase_key({})
    assert metabase["keys"] == [] and metabase["graph"]["groups"]["9"] == {"root": "write"}


def test_a_key_of_the_same_name_for_another_group_is_refused(metabase):
    metabase["groups"].append({"id": 9, "name": "Data portal"})
    metabase["keys"].append({"id": 7, "name": "Data portal", "group_id": 2, "unmasked": "old"})
    with pytest.raises(SystemExit, match="belongs to another group"):
        portal_rights.make_metabase_key({})
    assert metabase["keys"][0]["unmasked"] == "old"
