"""CDC tables: which table is behind a topic, and above all when that is not proven."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cdc import CdcLineage
from stack_lineage.cli import main
from stack_lineage.connectors import Connector, TopicTables, read_connectors
from stack_lineage.delta import DeltaSnapshot
from stack_lineage.errors import LineageError
from stack_lineage.follow import RowFollower
from stack_lineage.lake import LakeDataset
from stack_lineage.model import Column, OutputLineage
from stack_lineage.sources import read_cdc_jobs
from stack_lineage.specs import CdcTable, lake_dataset, parse_cdc_job

ROOT = Path(__file__).parents[3]
APPLIER_VALUES = ROOT / "k8s/charts/cdc-applier/values.yaml"
KAFKA_VALUES = ROOT / "k8s/charts/kafka/values.yaml"
INSTANCES = sorted((ROOT / "cdc/connectors/instances").rglob("*.env"))
PIPELINE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"

TOPIC = "cdc.sales.app.sales.order_items"
CONFIG = {
    "connector.class": "io.debezium.connector.postgresql.PostgresConnector",
    "topic.prefix": "cdc.sales.app",
    "table.include.list": r"sales.orders, sales\.order_items,crm\..*",
    "database.hostname": "h",
    "database.dbname": "app",
}
COLUMNS = (Column("id", "bigint"), Column("Name", "string"), Column("_source", "string"), Column("_cdc_op"))


def connector(**changes: str | None) -> Connector:
    config = CONFIG | {name.replace("__", "."): value for name, value in changes.items()}
    return Connector.parse({"name": "c", "config": {k: v for k, v in config.items() if v is not None}})


def cdc_job(topic: str = TOPIC, **table: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "source": {"connector": "postgres"},
        "kafka": {"bootstrap_servers": "k:9092", "group_id": "g"},
        "tables": [{"name": "t", "topic": topic, "target": {"path": "s3://lake/silver/s/t"}, **table}],
    }


def lineage(
    job: dict[str, Any], *connectors: Connector, columns: tuple[Column, ...] | None = None
) -> list[OutputLineage]:
    (table,) = parse_cdc_job(job, TopicTables(connectors))
    return list(CdcLineage(table, columns).resolve().outputs)


def test_every_column_is_a_copy_or_added_by_the_applier() -> None:
    (output,) = lineage(cdc_job(), connector(), columns=COLUMNS)
    assert output.is_complete and output.row_inputs == ()
    (found,) = output.columns["Name"]
    assert (str(found.dataset), found.column) == ("postgres://h:5432/app.sales.order_items", "Name")
    assert (found.how.type, found.how.subtype) == ("DIRECT", "IDENTITY")
    assert output.columns["_source"] == output.columns["_cdc_op"] == ()
    assert list(output.columns) == ["id", "Name", "_source", "_cdc_op"]


def test_without_the_delta_table_only_the_columns_that_the_job_names_are_known() -> None:
    job = cdc_job(primary_key=["id"], delete_mode="soft")
    (output,) = lineage(job, connector())
    assert output.schema is None
    assert {name for name, inputs in output.columns.items() if inputs} == {"id"}
    assert "_deleted" in output.columns
    assert [(i.column, i.how.subtype) for i in output.row_inputs] == [("id", "WINDOW")]
    (gap,) = output.gaps
    assert gap.column is None and "--read-lake" in gap.reason
    (hard,) = lineage(cdc_job(), connector())
    assert "_deleted" not in hard.columns
    assert hard.other_column is not None
    assert [found.column for found in hard.other_column("name") or ()] == ["name"]
    assert hard.other_column("_deleted") == ()  # from a time with soft deletes: the applier made it


@pytest.mark.parametrize(
    ("connectors", "topic", "reason"),
    [
        ([], TOPIC, "its connector is not given"),
        ([connector()], "cdc.sales.application.sales.orders", "its connector is not given"),
        ([connector(), connector(database__hostname="other")], TOPIC, "more than one"),
        ([connector()], "cdc.sales.app.crm.customers", "does not list the table"),  # a regular expression
        ([connector()], "cdc.sales.app.sales.refunds", "does not list the table"),
        ([connector(database__hostname="${env:HOST}")], TOPIC, "does not tell its database.hostname"),
        ([connector(database__dbname=None)], TOPIC, "does not tell its database.dbname"),
        ([connector(transforms="route")], TOPIC, "transforms, which may change"),
        ([connector(column__mask__hash__v2="x")], TOPIC, "column.mask.hash.v2, which may change"),
        ([connector(column__exclude__list="sales.*.note")], TOPIC, "sales.*.note, which is not one column"),
        ([connector(connector__class="io.debezium.connector.mysql.MySqlConnector")], TOPIC, "for postgres"),
    ],
)
def test_a_table_that_is_not_proven_is_unknown(connectors: list[Connector], topic: str, reason: str) -> None:
    (output,) = lineage(cdc_job(topic), *connectors, columns=COLUMNS)
    assert set(output.columns) == {"_source", "_cdc_op"}
    assert {gap.column for gap in output.gaps if reason in gap.reason} == {"id", "Name"}


def test_a_column_that_the_connector_leaves_out_does_not_come_from_the_source() -> None:
    """In the table it can still be there, with values from before."""
    leaves_out = connector(column__exclude__list=r"sales\.order_items\.Name, sales.orders.id")
    (output, log) = lineage(cdc_job(changelog={"path": "s3://lake/b"}), leaves_out, columns=COLUMNS)
    assert output.columns["id"] and "Name" not in output.columns
    (gap,) = output.gaps
    assert gap.column == "Name" and "does not send this column" in gap.reason
    assert [found.column for found in log.columns["value"]] == ["id"]
    (unread,) = lineage(cdc_job(), leaves_out)
    assert unread.other_column is not None and unread.other_column("Name") is None


def test_an_unused_personal_column_reaches_no_live_table(capsys: pytest.CaptureFixture[str]) -> None:
    files = ("--cdc", str(APPLIER_VALUES), "--connectors", str(KAFKA_VALUES))
    assert main(["uses", "commerce.crm.customers", "segment", *files]) == 0
    assert "    value: segment" in capsys.readouterr().out
    assert main(["uses", "commerce.crm.customers", "email", *files]) == 0
    answer = capsys.readouterr().out
    assert "    value: " not in answer and "The connector leaves out email, first_name" in answer


def test_a_mysql_topic_names_its_database() -> None:
    mysql = connector(
        connector__class="io.debezium.connector.mysql.MySqlConnector",
        table__include__list="shop.orders",
        database__dbname=None,
    )
    job = cdc_job("cdc.sales.app.shop.orders") | {"source": {"connector": "mysql"}}
    (output,) = lineage(job, mysql, columns=COLUMNS)
    assert str(output.columns["id"][0].dataset) == "mysql://h:3306/shop.orders"


def test_rows_that_the_topic_may_not_hold_are_a_gap() -> None:
    job = cdc_job()
    job["kafka"]["auto_offset_reset"] = "latest"
    (output,) = lineage(job, connector(snapshot__mode="no_data", skipped__operations="d,t"), columns=COLUMNS)
    assert output.columns["id"]
    assert [gap.reason.split(":")[0] for gap in output.gaps if gap.scope == "rows"] == [
        "snapshot.mode no_data",
        "skipped.operations d,t",
        "auto_offset_reset latest",
    ]


def test_the_change_log_holds_the_whole_row() -> None:
    job = cdc_job(changelog={"path": "s3://lake/bronze/cdc/s/t"})
    (_, log) = lineage(job, connector(), columns=COLUMNS)
    assert [i.column for i in log.columns["value"]] == ["id", "Name"]
    assert log.columns["_offset"] == ()
    assert [gap.column for gap in log.gaps] == ["key"]
    for connectors in ([], [connector()]):  # the table is unknown, or only its columns are
        (_, log) = lineage(job, *connectors)
        assert {gap.column for gap in log.gaps} == {"key", "value"}


@pytest.mark.parametrize(
    "job",
    [
        None,
        {"version": 1},
        cdc_job() | {"transform": {}},
        cdc_job(mask=["id"]),
        cdc_job(target={"path": "s3://lake/t", "rename": {"id": "x"}}),
        cdc_job() | {"source": {"connector": "oracle"}},
    ],
)
def test_a_job_that_would_be_misread_is_refused(job: Any) -> None:
    with pytest.raises(LineageError):
        parse_cdc_job(job, TopicTables())


# The files of this repository.


def test_every_table_of_the_chart_is_followed_to_the_source_of_the_batch_pipeline() -> None:
    runs = read_cdc_jobs(APPLIER_VALUES, read_connectors(KAFKA_VALUES))
    tables = {run.job.name: run.job.source for run in runs if isinstance(run.job, CdcTable)}
    postgres = "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce"
    mysql = "mysql://operations-mysql.sources.svc.cluster.local:3306/operations"
    assert {name: str(source.table) for name, source in tables.items()} == {
        "silver.sales.orders": f"{postgres}.sales.orders",
        "silver.sales.order_items": f"{postgres}.sales.order_items",
        "silver.sales.payments": f"{postgres}.sales.payments",
        "silver.sales.customers": f"{postgres}.crm.customers",
        "silver.operations.inventory": f"{mysql}.inventory",
        "silver.operations.stock_movements": f"{mysql}.stock_movements",
        "silver.operations.shipments": f"{mysql}.shipments",
        "silver.operations.shipment_events": f"{mysql}.shipment_events",
    }
    assert all(source.missing_rows == () for source in tables.values())


def cdcctl() -> Any:
    spec = importlib.util.spec_from_file_location("cdcctl", ROOT / "cdc/connectors/cdcctl.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("instance", INSTANCES, ids=lambda path: path.stem)
def test_an_instance_file_is_rendered_as_cdcctl_does(instance: Path, tmp_path: Path) -> None:
    rendered = cdcctl().render(instance)
    from_json = tmp_path / "connector.json"
    from_json.write_text(json.dumps([{"name": rendered["name"], "config": rendered["config"]}]))
    assert read_connectors(instance) == read_connectors(from_json)
    assert INSTANCES


def test_overrides_of_the_chart_win(tmp_path: Path) -> None:
    values = yaml.safe_load(KAFKA_VALUES.read_text())
    values["connectors"]["items"][0]["config"] = {"snapshot.mode": "no_data"}
    (tmp_path / "files").symlink_to(KAFKA_VALUES.parent / "files")
    (tmp_path / "values.yaml").write_text(json.dumps(values))
    config = dict(read_connectors(tmp_path / "values.yaml")[0].config)
    assert config["database.hostname"] == "commerce-postgres.sources.svc.cluster.local"
    assert config["publication.name"] == "dbz_commerce"
    assert config["snapshot.mode"] == "no_data"
    assert config["heartbeat.action.query"].startswith("INSERT INTO public.debezium_heartbeat")


@pytest.mark.parametrize("path", [KAFKA_VALUES, *INSTANCES], ids=lambda path: path.stem)
def test_every_property_of_the_templates_is_known(path: Path) -> None:
    """A property added to a template needs a decision: can it change a table or a column?"""
    for found in read_connectors(path):
        kind = "mysql" if "MySql" in dict(found.config)["connector.class"] else "postgres"
        found._refuse_what_is_not_known(kind)


def test_events_and_columns_need_no_lake(capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["--cdc", str(APPLIER_VALUES), "--connectors", str(KAFKA_VALUES)]
    assert main(["events", *arguments]) == 0
    event = json.loads(capsys.readouterr().out.splitlines()[0])
    assert event["inputs"][0]["name"] == "commerce.sales.orders"
    assert event["job"]["facets"]["jobType"]["processingType"] == "STREAMING"
    assert main(["columns", "silver.sales.orders", "_cdc_op", *arguments]) == 0
    assert "from no column" in capsys.readouterr().out


def test_wrong_files_are_refused(tmp_path: Path) -> None:
    with pytest.raises(LineageError, match="neither a job of the CDC applier"):
        read_cdc_jobs(KAFKA_VALUES)
    with pytest.raises(LineageError, match="not a connector"):
        read_connectors(APPLIER_VALUES)
    empty = tmp_path / "instances/x/a.env"
    empty.parent.mkdir(parents=True)
    empty.write_text("# nothing\n")
    with pytest.raises(LineageError, match="no TEMPLATE"):
        read_connectors(empty)
    values = tmp_path / "values.yaml"
    for item in ("{name: x}", "live/x.env"):
        values.write_text(f"connectors: {{items: [{item}]}}")
        with pytest.raises(LineageError, match="without `instance`"):
            read_connectors(values)
    values.write_text("jobs: {sales: null}")
    assert [run.job for run in read_cdc_jobs(values)] == [None]


def test_rows_of_a_cdc_or_gold_table_have_no_silver_job(capsys: pytest.CaptureFixture[str]) -> None:
    catalog = LineageCatalog(read_cdc_jobs(APPLIER_VALUES))
    with pytest.raises(LineageError, match="written by CDC"):
        list(RowFollower(catalog, "duckdb").follow("silver.sales.orders", {"order_id": "1"}))
    arguments = ["--cdc", str(APPLIER_VALUES), "--pipeline", str(PIPELINE), "--engine", "duckdb"]
    assert main(["row", "gold.commerce.daily_sales", "currency=BRL", *arguments]) == 1
    assert "whose rows are not rows of silver" in capsys.readouterr().err


# The Delta log.

FIELDS = [
    {"name": "id", "type": "long"},
    {"name": "price", "type": "decimal(10, 2)"},
    {"name": "tags", "type": {"type": "array", "elementType": "string"}},
    {"name": "at", "type": "timestamp_ntz"},
]


def meta_data(*fields: dict[str, Any]) -> dict[str, Any]:
    return {"metaData": {"id": "x", "schemaString": json.dumps({"type": "struct", "fields": list(fields)})}}


def write_log(folder: Path, commits: dict[int, list[dict[str, Any]]]) -> Path:
    log = folder / "_delta_log"
    log.mkdir(parents=True, exist_ok=True)
    for version, actions in commits.items():
        (log / f"{version:020d}.json").write_text("\n".join(json.dumps(action) for action in actions))
    return log


def delta_columns(folder: Path) -> tuple[Column, ...] | None:
    return LakeDataset(lake_dataset(str(folder))).columns()


def test_the_latest_schema_of_the_log_wins(tmp_path: Path) -> None:
    old, add = meta_data(FIELDS[0], {"name": "gone", "type": "string"}), {"add": {"path": "x.parquet"}}
    write_log(tmp_path, {8: [old], 9: [meta_data(*FIELDS), add], 10: [add]})
    pq.write_table(pa.table({"gone": ["a file of an old version"]}), tmp_path / "x.parquet")
    assert delta_columns(tmp_path) == (
        Column("id", "bigint"),
        Column("price", "decimal(10,2)"),
        Column("tags", "other"),
        Column("at", "timestamp"),
    )


def test_a_checkpoint_replaces_the_commits_before_it(tmp_path: Path) -> None:
    log = write_log(tmp_path, {11: [{"commitInfo": {}}]})
    rows = [{"metaData": None}, copy.deepcopy(meta_data(*FIELDS))]
    schema = pa.schema({"metaData": pa.struct({"id": pa.string(), "schemaString": pa.string()})})
    pq.write_table(
        pa.Table.from_pylist(rows[:1], schema), log / f"{10:020d}.checkpoint.{1:010d}.{2:010d}.parquet"
    )
    with pytest.raises(LineageError, match="no schema that this tool can read"):  # one part is missing
        delta_columns(tmp_path)
    pq.write_table(
        pa.Table.from_pylist(rows, schema), log / f"{10:020d}.checkpoint.{2:010d}.{2:010d}.parquet"
    )
    assert [column.name for column in delta_columns(tmp_path) or ()] == ["id", "price", "tags", "at"]


def snapshot(folder: Path) -> DeltaSnapshot:
    return LakeDataset(lake_dataset(str(folder))).delta_log.snapshot()


@pytest.mark.parametrize(
    ("action", "feature"),
    [
        ({"protocol": {"readerFeatures": ["timestampNtz", "deletionVectors"]}}, "deletionVectors"),
        ({"metaData": {"configuration": {"delta.columnMapping.mode": "name"}}}, "columnMapping"),
    ],
)
def test_rows_that_the_log_can_hide_are_refused(tmp_path: Path, action: dict[str, Any], feature: str) -> None:
    """Reading the files of such a table as they are would show rows that it no longer has."""
    schema = meta_data(FIELDS[0])["metaData"]
    write_log(tmp_path, {0: [{"metaData": schema}, {"protocol": {"readerFeatures": ["timestampNtz"]}}]})
    assert list(snapshot(tmp_path).types) == ["id"]
    if "metaData" in action:
        action = {"metaData": schema | action["metaData"]}
    write_log(tmp_path, {1: [action]})
    with pytest.raises(LineageError, match=f"uses {feature}, which this tool does not read"):
        snapshot(tmp_path)


def test_a_version_that_is_missing_is_not_skipped(tmp_path: Path) -> None:
    write_log(tmp_path, {0: [meta_data(FIELDS[0])], 2: [{"add": {"path": "x.parquet"}}]})
    with pytest.raises(LineageError, match="has no version 1"):
        snapshot(tmp_path)


def test_a_log_that_cannot_be_read_gives_no_answer(tmp_path: Path) -> None:
    write_log(tmp_path / "silver/s/t", {3: [{"commitInfo": {}}]})
    job = cdc_job(target={"path": str(tmp_path / "silver/s/t")})
    path = tmp_path / "job.yaml"
    path.write_text(json.dumps(job))
    catalog = LineageCatalog(
        read_cdc_jobs(path, [connector()]), lambda dataset, _: LakeDataset(dataset).columns()
    )
    trace = catalog.trace(catalog.find_dataset("silver.s.t"), "id")
    assert "Delta log" in (trace.unknown or "")
