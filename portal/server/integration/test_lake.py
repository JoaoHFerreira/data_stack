"""The lake and the quality results against MinIO, read with the key that the chart gives the portal.

The files are written by the engines themselves: silver and gold Parquet and their quality results by
duckdb-silver and duckdb-gold, and a Delta table by the library of cdc-applier, with a merge, a delete and
a compaction.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest
from deltalake import DeltaTable, write_deltalake
from fastapi.testclient import TestClient

from conftest import answered, away
from portal_server.app import create_app
from portal_server.connections import AwayError, add_connections
from portal_server.connections.known import connections
from portal_server.connections.lake import WITHOUT_DELETED
from portal_server.connectors.object_store import Store

ROOT = Path(__file__).resolve().parents[3]
CHART = ROOT / "k8s/charts/minio"
SERVER = "pgsty/minio:RELEASE.2026-08-04T00-00-00Z"
CLIENT = "pgsty/mc:RELEASE.2026-12-16T00-00-00Z"
ADMIN = ("minioadmin", "minioadmin-dev-only")
READER = ("lake-reader", "portal-test-only-reader")

JOB = {
    "version": 1,
    "source": {"path": "s3://lake/bronze/shop/orders"},
    "transform": {"cast": {"total": "decimal(12,2)"}},
    "deduplicate": {"keys": ["order_id"]},
    "quality": {
        "on_cast_error": "quarantine",
        "rules": [
            {"type": "not_null", "columns": ["order_id"], "action": "quarantine"},
            {"type": "accepted_values", "column": "status", "values": ["new", "paid"], "action": "warn"},
        ],
        "quarantine": {"path": "s3://lake/quarantine/shop/orders", "mode": "overwrite"},
        "results": {"path": "s3://lake/quality/silver", "run_id": "today"},
    },
    "target": {"path": "s3://lake/silver/shop/orders"},
}
GOLD_JOB = {
    "version": 1,
    "inputs": {"orders": {"path": "s3://lake/silver/shop/orders"}},
    "query": "SELECT status, count(*) AS orders FROM orders GROUP BY status",
    "keys": ["status"],
    "quality": {
        "rules": [{"type": "range", "column": "orders", "max": 1}],
        "results": {"path": "s3://lake/quality/gold", "run_id": "today"},
    },
    "target": {"path": "s3://lake/gold/shop/orders_per_status"},
}
APPLIER = """
jobs:
  shop:
    spec:
      tables:
        - {topic: cdc.live.shop_pg.sales.items, target: {path: s3://lake/silver/live/items}}
        - {topic: cdc.live.shop_pg.sales.people, target: {path: s3://lake/silver/live/people}}
        - {topic: cdc.live.shop_pg.sales.nothing, target: {path: s3://lake/silver/live/nothing}}
"""


def definition(*columns: str) -> str:
    listed = "".join(
        f"  - {{name: {name}, type: {kind}, description: A column{extra}}}\n"
        for name, kind, extra in (column.split(":", 2) for column in columns)
    )
    return f"description: Rows\nowner: shop-team\nkeys: [{columns[0].split(':')[0]}]\ncolumns:\n{listed}"


def repository(folder: Path) -> Path:
    pipeline = {
        "schedule": "17 2 * * *",
        "tasks": [
            {
                "task_id": f"{layer}_orders",
                "operator": "kubernetes_pod",
                "image": f"duckdb-{layer}:dev",
                "arguments": ["--job-json", json.dumps(job)],
            }
            for layer, job in (("silver", JOB), ("gold", GOLD_JOB))
        ],
    }
    files = {
        "airflow/dags/domains/shop/daily.yaml": json.dumps(pipeline),
        "analytics/tables/silver/shop/orders.yaml": definition(
            "order_id:bigint:",
            "email:varchar:, personal: true",
            "status:varchar:",
            "total:decimal(12,2):",
            "gone:varchar:",
        ),
        "analytics/tables/silver/live/items.yaml": definition(
            "item_id:bigint:", "note:varchar:", "buyer:varchar:, personal: true"
        )
        + "live: true\n",
        "analytics/tables/silver/live/people.yaml": definition(
            "person_id:bigint:", "note:varchar:", "_cdc_op:varchar:", "_deleted:boolean:"
        )
        + "live: true\n",
        "k8s/charts/cdc-applier/values.yaml": APPLIER,
        "cdc/connectors/instances/live/shop.env": "TEMPLATE=postgres\nDOMAIN=live\n"
        "SOURCE_NAME=shop_pg\nDB_NAME=shop\n",
    }
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return folder


def mc(address: str, script: str) -> None:
    name = f"portal-test-mc-{uuid.uuid4().hex[:8]}"
    login = f"mc alias set lake http://{address} {ADMIN[0]} {ADMIN[1]}\n"
    options = ["--rm", "--name", name, "--memory", "256m", "--network", "host", "--entrypoint", "/bin/sh"]
    command = ["docker", "run", *options, CLIENT, "-ec", login + script]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def filesystem(address: str, key: tuple[str, str]) -> pafs.S3FileSystem:
    return pafs.S3FileSystem(
        access_key=key[0], secret_key=key[1], endpoint_override=address, scheme="http", region="us-east-1"
    )


def delta_options(address: str, key: tuple[str, str]) -> dict[str, str]:
    return {
        "AWS_ENDPOINT_URL": f"http://{address}",
        "AWS_ALLOW_HTTP": "true",
        "AWS_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": key[0],
        "AWS_SECRET_ACCESS_KEY": key[1],
    }


def bronze(address: str) -> None:
    """Four rows: one without an id, one with a total that is no number, one with an unknown status."""
    table = pa.table(
        {
            "order_id": pa.array([1, 2, None, 4], pa.int64()),
            "email": ["ana@example.org", "bo@example.org", "cy@example.org", "di@example.org"],
            "status": ["new", "paid", "new", "lost"],
            "total": ["10.50", "20.00", "1.00", "many"],
            "_ingested_at": pa.array([datetime.now(UTC)] * 4, pa.timestamp("us", tz="UTC")),
        }
    )
    pq.write_table(table, "lake/bronze/shop/orders/part-0.parquet", filesystem=filesystem(address, ADMIN))


def run_engine(address: str, layer: str, job: dict) -> tuple[int, dict]:
    """Run duckdb-silver or duckdb-gold: its exit code and its result line."""
    env = {
        **{key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
        "AWS_ACCESS_KEY_ID": ADMIN[0],
        "AWS_SECRET_ACCESS_KEY": ADMIN[1],
        "AWS_ENDPOINT_URL_S3": f"http://{address}",
        "AWS_ALLOW_HTTP": "true",
    }
    folder = str(ROOT / "processors/duckdb" / layer)
    engine = ["uv", "run", "--quiet", "--directory", folder, f"duckdb-{layer}"]
    result = subprocess.run(
        [*engine, "--job-json", json.dumps(job)], env=env, capture_output=True, text=True, check=False
    )
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout.splitlines()[-1])


def delta(address: str) -> None:
    """Items 1 to 3; then 2 is changed, 3 is deleted and the files are compacted. Old files stay."""
    options = delta_options(address, ADMIN)
    uri = "s3://lake/silver/live/items"
    first = pa.table({"item_id": [1, 2, 3], "note": ["a", "b", "deleted-note"], "buyer": ["Ana", "Bo", "Cy"]})
    write_deltalake(uri, first, storage_options=options)
    change = pa.table({"item_id": [2, 3], "note": ["changed", None], "buyer": ["Bo", None], "op": ["u", "d"]})
    table = DeltaTable(uri, storage_options=options)
    merge = table.merge(change, "t.item_id = s.item_id", source_alias="s", target_alias="t")
    merge = merge.when_matched_delete("s.op = 'd'")
    merge.when_matched_update({"note": "s.note"}, predicate="s.op = 'u'").execute()
    write_deltalake(uri, first.slice(0, 0), mode="append", storage_options=options)
    DeltaTable(uri, storage_options=options).optimize.compact()


@pytest.fixture(scope="module")
def lake(start_tool):
    env = {"MINIO_ROOT_USER": ADMIN[0], "MINIO_ROOT_PASSWORD": ADMIN[1]}
    address = start_tool(SERVER, 9000, "server", "/data", env=env, ready="/minio/health/ready")
    policy = (CHART / "files/read-only-policy.json").read_text().replace("__BUCKET__", "lake")
    mc(
        address,
        f"""mc mb lake/lake
mc admin user add lake {READER[0]} {READER[1]}
cat > /tmp/policy.json <<'POLICY'
{policy}
POLICY
mc admin policy create lake read-only-lake /tmp/policy.json
mc admin policy attach lake read-only-lake --user {READER[0]}
""",
    )
    bronze(address)
    for layer, job in (("silver", JOB), ("gold", GOLD_JOB)):
        code, result = run_engine(address, layer, job)
        assert code == 0, result
    delta(address)
    return address


def settings(address: str, key: tuple[str, str] = READER) -> dict[str, str]:
    return {
        "PORTAL_LAKE_URI": "s3://lake",
        "PORTAL_LAKE_ENDPOINT": f"http://{address}",
        "PORTAL_LAKE_ACCESS_KEY": key[0],
        "PORTAL_LAKE_SECRET_KEY": key[1],
    }


@pytest.fixture(scope="module")
def portal(lake, tmp_path_factory):
    root = repository(tmp_path_factory.mktemp("repository"))
    app = create_app(root, root / "page", ["localhost"], connections(settings(lake), root))
    return TestClient(app, base_url="http://localhost")


def tables(portal) -> dict:
    content = portal.get("/api/catalog").json()
    # Only the lake and quality: other connections are always there, or not set here.
    assert {"lake", "quality"} <= set(answered(content))
    assert not {"lake", "quality"} & set(away(content))
    return {table["id"]: table for table in content["tables"]}


def test_the_catalog_says_what_is_in_the_lake(portal):
    found = tables(portal)
    orders = found["silver-shop-orders"]
    assert (orders["lake"]["format"], orders["lake"]["rows"], orders["age"]) == ("parquet", 2, 0)
    assert orders["lake"]["bytes"] > 0
    columns = {column["name"]: column for column in orders["columns"]}
    assert (columns["total"]["stored"], columns["total"]["type"]) == ("decimal(12,2)", "number")
    assert columns["gone"]["missing"] is True
    assert columns["_silver_processed_at"]["stored"] == "timestamp"
    assert found["source-shop-sales-items"].get("lake") is None


def test_a_delta_table_is_read_through_its_log(portal, lake):
    folder = filesystem(lake, ADMIN).get_file_info(
        pafs.FileSelector("lake/silver/live/items", recursive=True)
    )
    in_folder = sum(
        pq.read_metadata(info.path, filesystem=filesystem(lake, ADMIN)).num_rows
        for info in folder
        if info.path.endswith(".parquet") and "_delta_log" not in info.path
    )
    assert in_folder > 2, "the folder must hold old rows, or this test proves nothing"
    items = tables(portal)["silver-live-items"]
    assert (items["lake"]["format"], items["lake"]["rows"], items["age"]) == ("delta", 2, 0)
    assert items["changesOnly"] is True
    stored = Store(settings(lake), "s3://lake").table("silver/live/items", live=True)
    rows = stored.dataset().to_table(columns=["item_id", "note"]).to_pylist()
    assert sorted((row["item_id"], row["note"]) for row in rows) == [(1, "a"), (2, "changed")]
    assert tables(portal)["silver-live-nothing"]["unread"] == "Nothing in the lake yet."


def test_the_rows_of_a_live_table_are_those_that_the_source_has_now(portal):
    answer = portal.get("/api/lake/rows/silver-live-items")
    body = answer.json()
    assert sorted((row["item_id"], row["note"]) for row in body["rows"]) == [(1, "a"), (2, "changed")]
    assert [column["name"] for column in body["columns"]] == ["item_id", "note"]
    assert "Ana" not in answer.text and "deleted-note" not in answer.text
    assert (body["hidden"], body["note"]) == (1, "")


def test_a_row_that_a_live_table_keeps_after_its_deletion_is_not_shown(portal, lake):
    """As cdc-applier writes a table with `delete_mode: soft`."""
    uri = "s3://lake/silver/live/people"
    kept = {"person_id": [1, 2], "note": ["here", "gone-note"], "_deleted": [False, True]}
    write_deltalake(
        uri, pa.table({**kept, "_cdc_op": ["c", "d"]}), storage_options=delta_options(lake, ADMIN)
    )
    answer = portal.get("/api/lake/rows/silver-live-people")
    body = answer.json()
    assert body["rows"] == [{"person_id": 1, "note": "here"}]
    assert (body["hidden"], body["note"]) == (2, WITHOUT_DELETED)
    assert "gone-note" not in answer.text


def test_rows_never_have_personal_columns(portal):
    answer = portal.get("/api/lake/rows/silver-shop-orders")
    rows = answer.json()
    assert sorted(row["order_id"] for row in rows["rows"]) == [1, 2]
    assert [column["name"] for column in rows["columns"]][:2] == ["order_id", "status"]
    assert "example.org" not in answer.text and "email" not in answer.text
    bronze_rows = portal.get("/api/lake/rows/source-shop-sales-items")
    assert bronze_rows.json()["rows"] == []
    assert portal.get("/api/lake/rows/no-such-table").status_code == 404


def test_the_key_of_the_portal_cannot_write_or_read_rejected_rows(lake):
    reader = filesystem(lake, READER)
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        pq.write_table(pa.table({"a": [1]}), "lake/silver/shop/orders/x.parquet", filesystem=reader)
    part = next(
        info.path
        for info in reader.get_file_info(pafs.FileSelector("lake/silver/shop/orders"))
        if info.path.endswith(".parquet")
    )
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        reader.delete_file(part)
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        reader.create_dir("another-bucket")
    with pytest.raises(Exception, match="AccessDenied"):
        write_deltalake(
            "s3://lake/silver/live/items",
            pa.table({"item_id": [9], "note": ["x"], "buyer": ["y"]}),
            mode="append",
            storage_options=delta_options(lake, READER),
        )
    listed = filesystem(lake, ADMIN).get_file_info(pafs.FileSelector("lake/quarantine/shop/orders"))
    with pytest.raises(OSError, match="ACCESS_DENIED"):
        pq.read_table(listed[0].path, filesystem=reader, partitioning=None)
    assert reader.get_file_info(part).type == pafs.FileType.File


@pytest.mark.parametrize(
    ("key", "reason"),
    [((READER[0], "not-the-password"), "refuses the key"), (("nobody", "nothing-at-all"), "refuses the key")],
)
def test_a_wrong_key_says_so_without_the_key(lake, tmp_path, key, reason):
    root = repository(tmp_path)
    content = add_connections({"tables": []}, connections(settings(lake, key), root))
    assert reason in away(content)["lake"] and reason in away(content)["quality"]
    assert key[1] not in json.dumps(content) and lake not in json.dumps(content)


def test_a_lake_that_is_away(tmp_path):
    root = repository(tmp_path)
    found = connections(settings("127.0.0.1:1"), root)
    content = add_connections({"tables": []}, found)
    assert not {"lake", "quality"} & set(answered(content))
    assert away(content)["lake"] == away(content)["quality"] == "The lake does not answer."
    with pytest.raises(AwayError):
        next(tool for tool in found if tool.kind == "lake").read([])
    client = TestClient(create_app(root, root / "page", ["localhost"], found), base_url="http://localhost")
    answer = client.get("/api/lake/rows/silver-shop-orders")
    assert (answer.status_code, answer.json()) == (503, {"error": "The lake does not answer."})
