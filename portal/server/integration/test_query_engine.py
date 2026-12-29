"""Each query engine gets the same questions on one small lake, and must give the same numbers.

Trino has the files, version and memory of its chart. DuckDB runs in the portal and reads the same files.

The gold files are written by the gold processor with the SQL of the pipeline, and the tables are registered
by the job of analytics/. So what is tested here is the way of a real number, from an order to the page.
"""

from __future__ import annotations

import base64
import importlib
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import httpx2
import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient

from conftest import answered
from portal_server.app import create_app
from portal_server.connections import AwayError
from portal_server.connections.query_engine import QueryEngine
from portal_server.connectors import duckdb, trino
from portal_server.connectors.trino import Query
from portal_server.pipelines import Job, read_jobs

REPOSITORY = Path(__file__).resolve().parents[3]
CHARTS = REPOSITORY / "k8s/charts"
GOLD = REPOSITORY / "processors/duckdb/gold"
KEYS = {"AWS_ACCESS_KEY_ID": "test-user", "AWS_SECRET_ACCESS_KEY": "test-password", "AWS_REGION": "us-east-1"}
START = (
    "rm -rf /etc/trino/* && echo $FILES | base64 -d | tar x -C /etc/trino && "
    "exec /usr/lib/trino/bin/launcher run --etc-dir /etc/trino"
)
SALES, PRODUCTS = "gold-commerce-daily-sales", "gold-commerce-product-sales"
DELIVERIES = "gold-commerce-delivery-performance"
ENDLESS = (
    "SELECT count(*) FROM UNNEST(sequence(1, 10000)) AS a (x), UNNEST(sequence(1, 10000)) AS b (y), "
    "UNNEST(sequence(1, 10000)) AS c (z) WHERE x + y + z = 0"
)


def run(*command: str | Path, **environment: str) -> str:
    # The gold processor has an environment of its own.
    inherited = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    result = subprocess.run(
        command, env={**inherited, **environment}, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def image_of(chart: str) -> str:
    image = yaml.safe_load((CHARTS / chart / "values.yaml").read_text())["image"]
    return f"{image['repository']}:{image['tag']}"


def chart_files() -> str:
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w") as archive:
        archive.add(CHARTS / "trino/files/etc", arcname=".")
    return base64.b64encode(content.getvalue()).decode()


def address_inside(published: str) -> str:
    """How another container reaches a container whose port is published on this computer."""
    name = run("docker", "ps", "--filter", f"publish={published.split(':')[1]}", "--format", "{{.Names}}")
    networks = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
    return run("docker", "inspect", name.strip(), "--format", networks).strip()


@pytest.fixture(scope="module")
def minio(start_tool):
    keys = {
        "MINIO_ROOT_USER": KEYS["AWS_ACCESS_KEY_ID"],
        "MINIO_ROOT_PASSWORD": KEYS["AWS_SECRET_ACCESS_KEY"],
    }
    return start_tool(
        image_of("minio"), 9000, "server", "/data", env=keys, ready="/minio/health/live", memory="512m"
    )


def gold_job(job: Job, silver: Path) -> dict:
    inputs = {item.name: {"path": str(silver / item.name)} for item in job.inputs}
    target = {"path": f"s3://lake/gold/{job.target.domain}/{job.target.name}"}
    return {"version": 1, "inputs": inputs, "query": job.query, "keys": job.keys, "target": target}


@pytest.fixture(scope="module")
def gold(minio, tmp_path_factory):
    silver = tmp_path_factory.mktemp("lake") / "silver"
    jobs = [gold_job(job, silver) for job in read_jobs(REPOSITORY).found if job.target.layer == "gold"]
    script = Path(__file__).with_name("write_gold.py")
    lake = {"AWS_ENDPOINT_URL_S3": f"http://{minio}", "AWS_ALLOW_HTTP": "true", "PYTHONPATH": str(GOLD)}
    python = ["uv", "run", "--quiet", "--frozen", "--directory", GOLD, "python"]
    run(*python, script, silver, json.dumps(jobs), **KEYS, **lake)


def start_trino(start_tool, minio) -> str:
    """Trino with the files, version and memory of its chart, on the lake in this MinIO."""
    limits = yaml.safe_load((CHARTS / "trino/values.yaml").read_text())["resources"]["limits"]
    lake = {"AWS_ENDPOINT_URL_S3": f"http://{address_inside(minio)}:9000", "LAKE_BUCKET": "lake"}
    address = start_tool(
        image_of("trino"),
        8080,
        "sh",
        "-c",
        START,
        env={**KEYS, **lake, "FILES": chart_files()},
        ready="/v1/info",
        memory=limits["memory"].replace("Mi", "m"),
    )
    return f"http://{address}"


@pytest.fixture(scope="module")
def url(start_tool, minio, gold, tmp_path_factory):
    address = start_trino(start_tool, minio)
    folder = REPOSITORY / "analytics/tables"
    definitions = {
        path.relative_to(folder).with_suffix("").as_posix(): yaml.safe_load(path.read_text())
        for path in (folder / "gold").rglob("*.yaml")
    }
    file = tmp_path_factory.mktemp("definitions") / "tables.json"
    file.write_text(json.dumps(definitions))
    job = REPOSITORY / "analytics/jobs/register_tables.py"
    run(sys.executable, "-I", job, file, TRINO_URL=address, LAKE_GOLD_URI="s3://lake/gold")
    return address


def app_with(tool):
    return create_app(REPOSITORY, REPOSITORY / "page", ["localhost"], [QueryEngine(tool, REPOSITORY)])


@pytest.fixture(scope="module")
def in_trino(url):
    return app_with(trino.connect({"PORTAL_TRINO_URL": url}))


@pytest.fixture(scope="module")
def in_duckdb(minio, gold):
    keys = {"ACCESS_KEY": KEYS["AWS_ACCESS_KEY_ID"], "SECRET_KEY": KEYS["AWS_SECRET_ACCESS_KEY"]}
    lake = {"URI": "s3://lake", "ENDPOINT": f"http://{minio}", **keys}
    settings = {f"PORTAL_LAKE_{name}": value for name, value in lake.items()}
    return app_with(duckdb.connect({"PORTAL_DUCKDB": "yes", **settings}))


@pytest.fixture(scope="module", params=["in_trino", "in_duckdb"])
def app(request):
    return request.getfixturevalue(request.param)


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app, base_url="http://localhost")


def recipe(table, numbers, groups=(), filters=()):
    return {
        "base": table,
        "measures": [{"operation": "sum", "column": f"{table}.{name}"} for name in numbers],
        "groups": [{"column": f"{table}.{name}", **({"by": by} if by else {})} for name, by in groups],
        "filters": [
            {"column": f"{table}.{name}", "is": sign, "value": value} for name, sign, value in filters
        ],
    }


def ask(client, *question):
    answer = client.post("/api/query_engine/ask", json=recipe(*question))
    assert answer.status_code == 200, answer.text
    return answer.json()["rows"]


def test_every_gold_table_of_the_platform_can_be_asked(client):
    content = client.get("/api/catalog").json()
    assert answered(content) == ["files", "query_engine"], content["connections"]
    gold = {table["id"]: table for table in content["tables"] if table["layer"] == "gold"}
    assert set(gold) >= {SALES, PRODUCTS, "gold-commerce-delivery-performance"}
    for table in gold.values():
        groups = [("currency", None)] if table["ask"]["money"] else []
        assert ask(client, table["id"], table["ask"]["numbers"], groups), table["id"]
    assert not any("ask" in table for table in content["tables"] if table["layer"] != "gold")


def test_the_numbers_are_those_of_the_orders(client):
    """write_gold.py has the orders. The cancelled one is in no number, and a refund counts on its own day."""
    numbers = ["orders", "gross_amount", "discount_amount", "refund_amount", "net_amount"]
    assert ask(client, SALES, numbers, [("day", "month"), ("currency", None)]) == [
        ["2026-06-01", "BRL", 2, 70.0, 0.0, 50.0, 20.0],
        ["2026-06-01", "USD", 1, 9.5, 0.0, 0.0, 9.5],
        ["2026-05-01", "BRL", 2, 270.0, 15.0, 0.0, 255.0],
    ]
    only = [("currency", "is", "BRL"), ("day", "at most", "2026-05-31"), ("channel", "is not", "mobile")]
    assert ask(client, SALES, ["net_amount"], [], only) == [[135.0]]
    assert ask(client, PRODUCTS, ["units"], [("product_name", None)]) == [["Ball", 6], ["Cube", 4]]


def test_a_number_is_explained_with_the_rows_that_it_is_made_of(client):
    question = recipe(SALES, ["net_amount"], [("day", "month"), ("currency", None)])
    answer = client.post(
        "/api/query_engine/explain", json={"recipe": question, "labels": ["2026-06-01", "BRL"]}
    ).json()
    signs = [(part["sign"], part["column"], part["value"]) for part in answer["numbers"][0]["parts"]]
    assert signs == [(1, "gross_amount", 70.0), (-1, "discount_amount", 0.0), (-1, "refund_amount", 50.0)]
    rows = [dict(zip(answer["columns"], row, strict=True)) for row in answer["rows"]]
    assert [row["day"] for row in rows] == ["2026-06-20", "2026-06-02", "2026-06-01"]
    assert answer["count"] == len(rows)
    assert sum(row["net_amount"] for row in rows) == answer["numbers"][0]["value"] == 20.0
    assert "_gold_processed_at" not in answer["columns"]


def definitions(kind):
    paths = (REPOSITORY / "analytics" / kind).rglob("*.yaml")
    return {path.with_suffix("").as_posix(): yaml.safe_load(path.read_text()) for path in paths}


def shared(client, table, name, groups=(), filters=()):
    """A shared number as the page asks for it, by its name."""
    question = recipe(table, [], groups, filters)
    question["measures"] = [{"operation": "shared", "column": f"{table}.{name}"}]
    answer = client.post("/api/query_engine/ask", json=question)
    assert answer.status_code == 200, answer.text
    return question, answer.json()["rows"]


def share(client, *groups):
    return shared(client, DELIVERIES, "on_time_share", groups)


def test_the_share_on_time_is_empty_for_a_carrier_without_deliveries_and_shows_its_parts(client):
    assert share(client)[1] == [[0.5]]
    question, rows = share(client, ("carrier", None))
    assert rows == [["new", None], ["ups", 0.5]]
    for (carrier, value), parts in zip(rows, ([0, 0], [1, 1]), strict=True):
        origin = client.post(
            "/api/query_engine/explain", json={"recipe": question, "labels": [carrier]}
        ).json()
        (number,) = origin["numbers"]
        assert (number["column"], number["value"], number["agrees"]) == ("on_time_share", value, True)
        assert [(part["column"], part["value"]) for part in number["parts"]] == [
            ("on_time", parts[0]),
            ("late", parts[1]),
        ]
        assert origin["count"] == len(origin["rows"]) > 0


def published_cards():
    """The SQL of each card as the job of analytics/ sends it to Metabase."""
    sys.path.insert(0, str(REPOSITORY / "analytics/jobs"))
    try:
        with_formulas = importlib.import_module("publish_dashboards").with_formulas
    finally:
        sys.path.pop(0)
    published = with_formulas(definitions("dashboards"), definitions("metrics"))
    return {card["name"]: card["sql"] for dashboard in published.values() for card in dashboard["cards"]}


@pytest.mark.parametrize(
    ("card", "number"),
    [
        ("On time, all currencies", (DELIVERIES, "on_time_share", [])),
        ("On time per carrier, all currencies", (DELIVERIES, "on_time_share", [("carrier", None)])),
        ("Net sales", (SALES, "net_sales", [])),
        ("Net sales per month", (SALES, "net_sales", [("day", "month")])),
        ("Net sales per channel", (SALES, "net_sales", [("channel", None)])),
        ("Orders", (SALES, "number_of_orders", [])),
        ("Average order value", (SALES, "order_value", [])),
    ],
)
def test_the_portal_and_the_published_card_give_the_same_number(in_trino, url, card, number):
    client = TestClient(in_trino, base_url="http://localhost")
    for currency in ("BRL", "USD") if number[0] == SALES else (None,):
        sql = published_cards()[card].replace("{{currency}}", f"'{currency}'")
        query = Query(url, sql.replace("FROM gold_commerce.", "FROM lake.gold_commerce."))
        while query.is_running:
            query.advance()
        shown = json.loads(json.dumps([list(row) for row in query.rows], default=float))
        filters = [("currency", "is", currency)] if currency else []
        asked = shared(client, *number, filters)[1]
        assert shown, card
        assert sorted(map(_text, shown)) == sorted(map(_text, asked)), (card, currency)


def _text(row):
    """Trino gives a month of the card with its time or without."""
    return str([value[:10] if isinstance(value, str) else value for value in row])


def test_money_by_its_name_needs_one_currency_and_shows_its_parts(client):
    for name in ("net_sales", "order_value"):
        question = recipe(SALES, [], [("channel", None)])
        question["measures"] = [{"operation": "shared", "column": f"{SALES}.{name}"}]
        answer = client.post("/api/query_engine/ask", json=question)
        assert (answer.status_code, "two currencies" in answer.json()["error"]) == (422, True)
    groups = [("currency", None)]
    question, rows = shared(client, SALES, "order_value", groups)
    # 270 - 15 in May, 70 in June, and four orders. The refund of 50 is not in it.
    assert rows == [["BRL", 81.25], ["USD", 9.5]]
    assert shared(client, SALES, "net_sales", groups)[1] == [["BRL", 275.0], ["USD", 9.5]]
    origin = client.post("/api/query_engine/explain", json={"recipe": question, "labels": ["BRL"]}).json()
    (number,) = origin["numbers"]
    assert number["agrees"] is True
    assert {part["column"]: part["value"] for part in number["parts"]} == {
        "gross_amount": 340.0,
        "discount_amount": 15.0,
        "orders": 4,
    }


def test_a_day_with_only_a_refund_has_no_average_and_every_part_agrees(client):
    only = [("currency", "is", "BRL")]
    question, rows = shared(client, SALES, "order_value", [("day", "day")], only)
    assert dict(rows)["2026-06-20"] is None
    assert dict(shared(client, SALES, "net_sales", [("day", "day")], only)[1])["2026-06-20"] == -50.0
    for day, value in rows:
        origin = client.post("/api/query_engine/explain", json={"recipe": question, "labels": [day]}).json()
        assert [(item["value"], item["agrees"]) for item in origin["numbers"]] == [(value, True)], day


def ways_to_split(table):
    """Each name and each period, with the currency when there is money."""
    types = {column["name"]: column["type"] for column in table["columns"]}
    currency = [("currency", None)] if table["ask"]["money"] else []
    for name in table["ask"]["splits"]:
        periods = ("day", "week", "month") if types[name] == "date" else (None,)
        yield from ([(name, by), *(currency if name != "currency" else [])] for by in periods)


def test_both_engines_give_the_same_answers(in_trino, in_duckdb):
    """Every number of every gold table, by each way to split it."""
    clients = [TestClient(app, base_url="http://localhost") for app in (in_trino, in_duckdb)]
    first, second = (
        [table for table in client.get("/api/catalog").json()["tables"] if "ask" in table]
        for client in clients
    )
    assert first == second
    for table in first:
        for groups in ways_to_split(table):
            answers = [ask(client, table["id"], table["ask"]["numbers"], groups) for client in clients]
            assert answers[0], (table["id"], groups)
            assert answers[0] == answers[1], (table["id"], groups)


def test_a_name_with_a_quote_is_a_value(client):
    names = client.get(f"/api/query_engine/values/{SALES}/channel").json()["values"]
    assert names == ["mobile", "partner's shop", "web"]
    assert ask(client, SALES, ["orders"], [], [("channel", "is", names[1])]) == [[1]]
    assert ask(client, SALES, ["orders"], [], [("channel", "is", "x' OR '1'='1")]) == [[None]]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO lake.gold_commerce.daily_sales (orders) VALUES 1",
        "DROP TABLE lake.gold_commerce.daily_sales",
        "CREATE TABLE lake.gold_commerce.copy AS SELECT 1 AS one",
        "SELECT * FROM system.runtime.queries",
    ],
)
def test_the_portal_cannot_change_anything_in_trino(url, statement, caplog):
    query = Query(url, statement)
    with pytest.raises(AwayError):
        while query.is_running:
            query.advance()
    assert "PERMISSION_DENIED" in caplog.text


def test_a_query_stops_in_trino_when_the_person_leaves(in_trino, url, monkeypatch):
    monkeypatch.setattr("portal_server.questions.Question.result", lambda _: ENDLESS)
    server = uvicorn.Server(uvicorn.Config(in_trino, host="127.0.0.1", port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    (listening,) = server.servers[0].sockets
    address = f"http://localhost:{listening.getsockname()[1]}/api/query_engine/ask"
    with pytest.raises(httpx2.ReadTimeout):
        httpx2.post(address, json=recipe(SALES, ["orders"]), timeout=3, trust_env=False)
    end = time.monotonic() + 15
    states: list[dict] = []
    while not any(state.get("errorCode", {}).get("name") == "USER_CANCELED" for state in states):
        assert time.monotonic() < end, [state["state"] for state in states]
        time.sleep(0.5)
        found = httpx2.get(f"{url}/v1/query", headers={"X-Trino-User": "portal"}, trust_env=False).json()
        states = [state for state in found if state["query"].startswith("SELECT count(*) FROM UNNEST")]
    server.should_exit = True
