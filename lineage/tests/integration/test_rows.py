"""The row answers, compared with what the engines really wrote.

``LINEAGE_ENGINES`` (default ``duckdb``) lists the silver engines; the others need their command in
``SPARK_SILVER_CMD`` or ``RUST_SILVER_CMD``.
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest

from stack_lineage.cli import main
from stack_lineage.errors import LineageError
from stack_lineage.replay import SilverEngine
from stack_lineage.rows import Outcome, RowAnswer, RowStory, SilverRows
from stack_lineage.specs import SilverJob, parse_job

from .conftest import Clients, Stack, run_engine, silver_command

ENGINES = os.environ.get("LINEAGE_ENGINES", "duckdb").split(",")

Json = dict[str, Any]
Follow = Callable[[Json], SilverRows]


@pytest.fixture(scope="session", autouse=True)
def engine_command() -> None:
    """The tool finds the engine as a user gives it: by its variable."""
    os.environ.setdefault("DUCKDB_SILVER_CMD", " ".join(silver_command()))


def rows_of_job(job: Json, folder: Path, engine: str = "duckdb") -> SilverRows:
    parsed = parse_job(job)
    assert isinstance(parsed, SilverJob)
    return SilverRows(parsed, SilverEngine.find(engine), folder)


@pytest.fixture
def follow(tmp_path: Path) -> Follow:
    return lambda job: rows_of_job(job, tmp_path / "replay")


def one(answer: RowAnswer) -> RowStory:
    (story,) = answer.stories
    return story


# What `InternalNote` says about each row of crm.clients (source.sql), as an outcome with its reasons.
FATES = {
    "kept": (Outcome.KEPT, ()),
    "older version": (Outcome.DEDUPLICATED, ()),
    "kept, newer version": (Outcome.KEPT, ()),
    "dropped: no e-mail": (Outcome.DROPPED, ("not_null:e_mail (drop)",)),
    "quarantined: limit": (Outcome.QUARANTINED, ("range:credit_limit (quarantine)",)),
    "quarantined: date": (Outcome.QUARANTINED, ("cast_failed:signup_date (quarantine)",)),
    "filtered": (Outcome.FILTERED, ("country <> 'TEST'",)),
    "quarantined: not unique": (Outcome.QUARANTINED, ("unique:e_mail (quarantine)",)),
    "not read by silver": (
        Outcome.NOT_READ,
        ("source.where: UpdatedAt >= TIMESTAMP '2026-01-01 00:00:00'",),
    ),
}


@pytest.mark.parametrize("engine", ENGINES)
def test_every_row_has_the_fate_that_its_note_says(clients: Clients, tmp_path: Path, engine: str) -> None:
    """The engine writes silver and is then asked about it: the lake must confirm every answer."""
    job = copy.deepcopy(clients.silver_job)
    job["target"]["path"] = str(tmp_path / "silver")
    job["quality"]["quarantine"]["path"] = str(tmp_path / "quarantine")
    result = run_engine(list(SilverEngine.find(engine).command), job)
    rows = rows_of_job(job, tmp_path / "replay", engine)
    stories = [story for note in FATES for story in rows.follow_bronze({"InternalNote": note}).stories]
    assert len(stories) == 10
    for story in stories:
        fate = (story.verdict.outcome, story.verdict.reasons)
        assert (fate, story.doubt) == (FATES[story.row.values["InternalNote"]], None)
    found_in_lake = [story.verdict.outcome for story in stories if story.stored is not None]
    assert found_in_lake.count(Outcome.KEPT) == result["rows_out"]
    assert found_in_lake.count(Outcome.QUARANTINED) == result["rows_quarantined"]


def test_a_silver_key_finds_every_version_of_the_row(clients: Clients, follow: Follow) -> None:
    """Bronze has '2' and '2 ' as text; silver has the number 2."""
    lost, kept = follow(clients.silver_job).follow_silver({"client_id": "2"}).stories
    assert (lost.row.values["ClientID"], kept.row.values["ClientID"]) == ("2", "2 ")
    assert lost.verdict.outcome is Outcome.DEDUPLICATED
    assert lost.winner is not None
    assert (lost.winner.row.id, lost.winner.verdict.outcome) == (kept.row.id, Outcome.KEPT)
    ((name, ours, theirs),) = lost.winner.order
    assert name == "updated_at" and ours < theirs
    assert kept.stored is not None
    assert (kept.stored.values["name"], kept.stored.file.path) == (
        "Bia B.",
        clients.silver_result["files"][0],
    )


def test_a_key_that_is_nowhere(clients: Clients, follow: Follow) -> None:
    rows = follow(clients.silver_job)
    answer = rows.follow_silver({"client_id": "77"})
    assert (answer.stories, answer.without_bronze) == ([], [])
    assert len(answer.bronze_runs) == 1
    with pytest.raises(LineageError, match="'abc' is not a value of client_id"):
        rows.follow_silver({"client_id": "abc"})
    with pytest.raises(LineageError, match="there is no column ClientID"):
        rows.follow_silver({"ClientID": "1"})


@pytest.fixture
def shop(tmp_path: Path) -> tuple[Stack, Json, Json]:
    """A small table of its own, so that a test can change the source and run the engines again."""
    stack = Stack(tmp_path)
    run_sql(stack, "CREATE SCHEMA public; CREATE TABLE public.items (id BIGINT, name VARCHAR, price BIGINT)")
    run_sql(stack, "INSERT INTO public.items VALUES (1, 'ink', 5), (2, 'pen', -1), (3, 'cap', 7)")
    source = {"type": "postgres", "host": "db.test", "database": "shop", "user": "reader", "table": "items"}
    bronze = {"version": 1, "source": source, "target": {"path": stack.path("bronze/shop/items")}}
    silver = {
        "version": 1,
        "source": {"path": stack.path("bronze/shop/items")},
        "quality": {
            "rules": [{"type": "range", "column": "price", "min": 0, "action": "quarantine"}],
            "quarantine": {"path": stack.path("quarantine/shop/items")},
        },
        "target": {"path": stack.path("silver/shop/items")},
    }
    return stack, bronze, silver


def run_sql(stack: Stack, statement: str) -> None:
    with duckdb.connect(str(stack.source_file)) as con:
        con.execute(statement)


def test_silver_of_an_earlier_bronze_run_is_not_explained(
    shop: tuple[Stack, Json, Json], follow: Follow
) -> None:
    """Bronze was replaced and silver did not run again: its rows come from files that are gone."""
    stack, bronze, silver = shop
    stack.bronze(bronze)
    stack.silver(silver)
    run_sql(stack, "UPDATE public.items SET price = 6 WHERE id = 1")
    stack.bronze(bronze)
    answer = follow(silver).follow_silver({"id": "1"})
    story = one(answer)
    assert story.doubt is not None and story.doubt.startswith("silver was made from the bronze run of")
    (row,) = answer.without_bronze
    assert row.values["price"] == 5
    assert row.values["_ingested_at"] not in answer.bronze_runs


def test_a_rejection_of_an_earlier_run_is_shown_as_such(
    shop: tuple[Stack, Json, Json], follow: Follow
) -> None:
    """The quarantine is in ``append`` mode here, so it is the only place with rows of older runs."""
    stack, bronze, silver = shop
    stack.bronze(bronze)
    stack.silver(silver)
    run_sql(stack, "UPDATE public.items SET price = 2 WHERE id = 2")
    stack.bronze(bronze)
    stack.silver(silver)
    answer = follow(silver).follow_silver({"id": "2"})
    assert (one(answer).verdict.outcome, one(answer).doubt) == (Outcome.KEPT, None)
    (earlier,) = answer.earlier_rejections
    assert earlier.values["_rejection_reason"] == "range:price"


def test_a_failed_quality_gate_is_the_reason(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    silver["quality"]["rules"][0]["action"] = "fail"
    stack.bronze(bronze)
    rows = follow(silver)
    guilty, innocent = (one(rows.follow_silver({"id": key})) for key in ("2", "1"))
    assert (guilty.verdict.outcome, guilty.doubt) == (Outcome.FAILED, None)
    assert innocent.doubt is not None
    assert "silver has no files; the job fails on these bronze rows: " in innocent.doubt
    assert "range:price" in innocent.doubt


def test_a_limit_that_stopped_the_job_is_the_reason(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    silver["quality"]["max_rejected_rows"] = 0
    stack.bronze(bronze)
    story = one(follow(silver).follow_silver({"id": "2"}))
    assert story.verdict.outcome is Outcome.QUARANTINED
    assert story.doubt is not None and "max_rejected_rows" in story.doubt


def test_a_job_that_changed_since_is_noticed(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    """The rule is new: silver holds a row that the job of today would drop."""
    stack, bronze, silver = shop
    stack.bronze(bronze)
    stack.silver(silver)
    changed = copy.deepcopy(silver)
    changed["quality"]["rules"].append(
        {"type": "accepted_values", "column": "name", "values": ["ink"], "action": "drop"}
    )
    answer = follow(changed).follow_silver({"id": "3"})
    assert one(answer).verdict.outcome is Outcome.DROPPED
    assert one(answer).doubt is not None and "one of them changed" in str(one(answer).doubt)
    assert len(answer.without_bronze) == 1


def test_a_job_with_other_columns_is_noticed(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    stack.bronze(bronze)
    stack.silver(silver)
    story = one(follow({**silver, "transform": {"exclude": ["name"]}}).follow_silver({"id": "1"}))
    assert story.doubt is not None and "has other columns than the job gives" in story.doubt


def test_merge_keeps_the_rows_of_earlier_runs(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    silver["deduplicate"] = {"keys": ["id"]}
    silver["target"]["mode"] = "merge"
    stack.bronze(bronze)
    stack.silver(silver)
    run_sql(stack, "DELETE FROM public.items WHERE id = 1")
    stack.bronze(bronze)
    stack.silver(silver)
    rows = follow(silver)
    gone = rows.follow_silver({"id": "1"})
    assert gone.stories == [] and len(gone.without_bronze) == 1
    assert gone.without_bronze[0].values["_ingested_at"] not in gone.bronze_runs
    assert (
        one(rows.follow_silver({"id": "3"})).doubt,
        len(rows.follow_silver({"id": "3"}).without_bronze),
    ) == (None, 0)
    assert one(rows.follow_silver({"id": "2"})).doubt is None


def test_merge_with_an_order_that_prefers_an_older_run(
    shop: tuple[Stack, Json, Json], follow: Follow
) -> None:
    """The job keeps the row of today, and merge then prefers the stored one: no answer is proven."""
    stack, bronze, silver = shop
    silver["deduplicate"] = {"keys": ["id"], "order_by": ["price"]}
    silver["target"]["mode"] = "merge"
    stack.bronze(bronze)
    stack.silver(silver)
    run_sql(stack, "UPDATE public.items SET price = 1 WHERE id = 3")
    stack.bronze(bronze)
    stack.silver(silver)
    story = one(follow(silver).follow_silver({"id": "3"}))
    assert story.verdict.outcome is Outcome.KEPT
    assert story.doubt is not None and "merge also compares rows of earlier runs" in story.doubt


def test_append_twice_shows_the_row_of_the_last_run(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    """The second row is the same bronze row again, not one of unknown origin."""
    stack, bronze, silver = shop
    silver["target"]["mode"] = "append"
    stack.bronze(bronze)
    stack.silver(silver)
    last = stack.silver(silver)
    rows = follow(silver)
    kept, rejected = (rows.follow_silver({"id": key}) for key in ("1", "2"))
    assert (one(kept).doubt, kept.without_bronze) == (None, [])
    stored = one(kept).stored
    assert stored is not None and stored.file.path == last["files"][0]
    assert (one(rejected).doubt, rejected.earlier_rejections) == (None, [])


def test_partitions_and_no_metadata(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    """Partition columns are text in the folder names; without `_ingested_at` the whole table is the proof."""
    stack, bronze, silver = shop
    bronze["target"] |= {"partition_by": ["name"], "add_metadata_columns": False}
    silver["target"]["partition_by"] = ["price", "name"]
    stack.bronze(bronze)
    stack.silver(silver)
    rows = follow(silver)
    kept, rejected = (one(rows.follow_silver({"id": key})) for key in ("1", "2"))
    assert (kept.verdict.outcome, kept.doubt, rejected.doubt) == (Outcome.KEPT, None, None)
    assert kept.stored is not None and kept.stored.file.partitions == {"price": "5", "name": "ink"}
    assert kept.row.file.partitions == {"name": "ink"}
    assert rejected.stored is not None


def test_two_equal_rows_are_both_kept(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    run_sql(stack, "INSERT INTO public.items VALUES (1, 'ink', 5)")
    stack.bronze(bronze)
    stack.silver(silver)
    stories = follow(silver).follow_silver({"id": "1"}).stories
    assert [(story.verdict.outcome, story.doubt) for story in stories] == [(Outcome.KEPT, None)] * 2


def test_a_job_that_reads_source_is_refused(shop: tuple[Stack, Json, Json], follow: Follow) -> None:
    stack, bronze, silver = shop
    stack.bronze(bronze)
    silver["transform"] = {"filters": ["_source <> 'x'"]}
    with pytest.raises(LineageError, match="the job uses `_source`"):
        follow(silver)


def test_the_command_follows_a_row_of_the_real_pipeline(
    lake_daily_orders: tuple[Stack, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """From the source table to the quarantine, with the jobs of ``commerce__lake_daily``."""
    _, arguments = lake_daily_orders
    jobs = [argument for argument in arguments if argument != "--read-lake"]
    code = main(["row", "commerce.sales.orders", "order_id=42", "--engine", "duckdb", *jobs])
    output = capsys.readouterr()
    lines = [line.strip() for line in output.out.splitlines()]
    assert (code, output.err) == (0, "")
    assert lines[1:3] == ["not in silver: in the quarantine", "range:grand_total (quarantine)"]
    assert lines[3].startswith("quarantine: file/")
    assert lines[4].startswith("bronze: file/") and "row 41 of part-00000-" in lines[4]
    source = "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders"
    assert lines[5].startswith(f"source: {source}  order_id = 42")


def test_the_command_names_the_run_record(
    shop: tuple[Stack, Json, Json], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stack, bronze, silver = shop
    bronze["run_log"] = {"path": str(tmp_path / "runs")}
    result = stack.bronze(bronze)
    stack.silver(silver)
    job = tmp_path / "silver.json"
    job.write_text(json.dumps(silver))
    arguments = ["--record", str(tmp_path / "runs"), "--job", str(job), "--engine", "duckdb"]
    assert main(["row", "silver.shop.items", "id=1", *arguments]) == 0
    assert f"run record {tmp_path}/runs/{result['run_id']}.json" in capsys.readouterr().out


def test_the_record_of_a_silver_run_is_enough_for_every_column(
    shop: tuple[Stack, Json, Json], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No bronze job and no look at the lake: the engine wrote down where each column came from."""
    stack, bronze, silver = shop
    stack.bronze(bronze)
    silver["run_log"] = {"path": str(tmp_path / "runs")}
    result = stack.silver(silver)
    assert main(["events", "--record", str(tmp_path / "runs")]) == 0
    event = json.loads(capsys.readouterr().out)
    fields = event["outputs"][0]["facets"]["columnLineage"]["fields"]
    assert [*fields] == [column["name"] for column in result["columns"]]
    for column in result["columns"]:
        if column["source"] is not None:
            assert [i["field"] for i in fields[column["name"]]["inputFields"]] == [column["source"]]
    assert event["run"]["runId"] == result["run_id"]
    assert "dataStack_lineageGaps" not in event["outputs"][0]["facets"]


@pytest.mark.parametrize(
    "name", ["commerce.sales.orders", "bronze.commerce.orders", "silver.commerce.orders"]
)
def test_the_command_gives_a_row_as_data(
    lake_daily_orders: tuple[Stack, list[str]], name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A row asked for by the source, bronze and silver: the same answer as the text."""
    _, arguments = lake_daily_orders
    jobs = [argument for argument in arguments if argument != "--read-lake"]
    command = ["row", name, "order_id=42", "--engine", "duckdb", *jobs]
    assert main(command) == 0
    text = capsys.readouterr().out
    assert main([*command, "--json"]) == 0
    output = capsys.readouterr()
    assert output.err == "" and output.out.count("\n") == 1
    answer = json.loads(output.out)
    assert (answer["command"], answer["key"]) == ("row", {"order_id": "42"})
    (batch,) = answer["answers"]
    (row,) = batch["rows"]
    assert (batch["kind"], row["outcome"]) == ("batch", "quarantined")
    assert f"  {row['answer']}\n" in text
    assert row["reasons"] == ["range:grand_total (quarantine)"]
    for place in (row["quarantine"], row["bronze"]):
        assert f"row {place['row']} of {place['file']}" in text
    assert row["source"]["key"] == [{"column": "order_id", "type": "integer", "value": 42}]


def test_a_misspelled_key_gets_a_name(
    lake_daily_orders: tuple[Stack, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    _, arguments = lake_daily_orders
    jobs = [argument for argument in arguments if argument != "--read-lake"]
    command = ["row", "silver.commerce.orders", "order_di=42", "--engine", "duckdb", *jobs, "--json"]
    assert main(command) == 1
    output = capsys.readouterr()
    assert output.out == ""
    error = json.loads(output.err)["error"]
    assert error["didYouMean"] == ["order_id"] and error["message"].endswith("Did you mean order_id?")


def test_a_wide_decimal_of_a_batch_row_keeps_every_digit(
    shop: tuple[Stack, Json, Json], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """More than the 28 digits that Python calculates with, as the key and as the order of a copy."""
    stack, bronze, silver = shop
    wide = "1234567890123456789012345678901234567"
    run_sql(stack, "ALTER TABLE public.items ALTER id TYPE DECIMAL(38,0)")
    run_sql(stack, f"INSERT INTO public.items VALUES ({wide}, 'old', 1), ({wide}, 'new', 2)")
    silver["deduplicate"] = {"keys": ["id"], "order_by": ["id", "price"]}
    stack.bronze(bronze)
    stack.silver(silver)
    job = tmp_path / "silver.json"
    job.write_text(json.dumps(silver))
    bronze_job = tmp_path / "bronze.json"
    bronze_job.write_text(json.dumps(bronze))
    arguments = ["--job", str(bronze_job), "--job", str(job), "--engine", "duckdb", "--json"]
    assert main(["row", "silver.shop.items", f"id={wide}", *arguments]) == 0
    (batch,) = json.loads(capsys.readouterr().out)["answers"]
    lost, kept = sorted(batch["rows"], key=lambda row: row["outcome"] != "deduplicated")
    assert (lost["outcome"], kept["outcome"]) == ("deduplicated", "kept")
    exact = {"column": "id", "type": "decimal", "value": wide}
    assert lost["source"]["key"] == kept["source"]["key"] == [exact]
    assert lost["keptInstead"]["order"][0] == {
        "column": "id",
        "this": {"type": "decimal", "value": wide},
        "kept": {"type": "decimal", "value": wide},
    }
