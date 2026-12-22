"""End-to-end behaviour of each step on small local datasets (in-process, one shared JVM)."""

import datetime as dt
import hashlib
import json
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from helpers import SOURCE, T0, bronze, job, read, rows, run

pytestmark = pytest.mark.integration

UTC = dt.UTC
T1 = T0 + dt.timedelta(hours=1)


def invariant(result):
    assert result["rows_in"] == (
        result["rows_filtered"] + result["rows_deduplicated"] + result["rows_rejected"] + result["rows_out"]
    )


@pytest.fixture
def lake(tmp_path):
    return tmp_path / "bronze", tmp_path / "silver", tmp_path / "quarantine"


def test_select_rename_snake_case_and_column_order(lake):
    src, dst, _ = lake
    bronze(src, {"OrderID": ["1"], "customerName": ["a"], "Junk": ["x"]})
    code, result = run(
        job(src, dst, transform={"exclude": ["Junk"], "rename": {"OrderID": "id"}, "snake_case": True})
    )
    assert code == 0, result
    table = read(dst)
    assert table.column_names == ["id", "customer_name", "_ingested_at", "_source", "_silver_processed_at"]
    assert table.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    invariant(result)


def test_cleaning_steps(lake):
    src, dst, _ = lake
    bronze(src, {"a": ["  x  ", "", "N/A", "\tMiXed\u00a0"], "b": [" keep ", "", "N/A", "Up"]})
    spec = {
        "trim": ["a"],
        "empty_to_null": True,
        "null_values": ["N/A"],
        "lowercase": ["a"],
        "uppercase": ["b"],
    }
    code, result = run(job(src, dst, transform=spec))
    assert code == 0, result
    assert [(r["a"], r["b"]) for r in rows(dst)] == [
        ("x", " KEEP "),
        (None, None),
        (None, None),
        ("mixed", "UP"),
    ]


def test_cast_failures_quarantined_and_bypass_filters(lake):
    src, dst, qdir = lake
    bronze(src, {"id": ["1", "2", "x", "4"], "status": ["ok", "test", "test", "ok"]})
    code, result = run(
        job(
            src,
            dst,
            transform={"cast": {"id": "int"}, "filters": ["status <> 'test'"]},
            quality={"on_cast_error": "quarantine", "quarantine": {"path": str(qdir)}},
        )
    )
    assert code == 0, result
    assert [r["id"] for r in rows(dst, ["id"])] == [1, 4]
    assert result["rows_filtered"] == 1 and result["rows_quarantined"] == 1
    quarantined = rows(qdir)
    assert quarantined[0]["id"] is None and quarantined[0]["_rejection_reason"] == "cast_failed:id"
    assert result["quality"] == [{"rule": "cast_failed:id", "action": "quarantine", "violations": 1}]
    invariant(result)


def test_cast_failure_default_policy_fails(lake):
    src, dst, _ = lake
    bronze(src, {"id": ["1", "x"]})
    code, result = run(job(src, dst, transform={"cast": {"id": "int"}}))
    assert code == 1 and result["status"] == "failed"
    assert "cast_failed:id" in result["error"]
    assert not dst.exists()


def test_null_policy_and_defaults(lake):
    src, dst, _ = lake
    bronze(src, {"n": ["5", "x", None]})
    code, result = run(
        job(
            src,
            dst,
            transform={"cast": {"n": "int"}, "defaults": {"n": 0}},
            quality={"on_cast_error": "null"},
        )
    )
    assert code == 0, result
    assert sorted(r["n"] for r in rows(dst)) == [0, 0, 5]
    assert result["quality"][0] == {"rule": "cast_failed:n", "action": "null", "violations": 1}


def test_defaults_do_not_hide_cast_failures(lake):
    src, dst, qdir = lake
    bronze(src, {"n": ["x"]})
    code, _result = run(
        job(
            src,
            dst,
            transform={"cast": {"n": "int"}, "defaults": {"n": 0}},
            quality={"on_cast_error": "quarantine", "quarantine": {"path": str(qdir)}},
        )
    )
    assert code == 0 and rows(qdir)[0]["n"] is None


def test_rules_actions_and_reasons(lake):
    src, dst, qdir = lake
    bronze(
        src,
        {
            "id": [1, 2, 3, 4, 5, 6],
            "status": ["new", "bad", "new", "new", "new", "new"],
            "amount": [10, 10, -1, 100, 10, 10],
            "email": ["a@x.com", "b@x.com", "c@x.com", "nope", None, "f@x.com"],
        },
    )
    rules = [
        {"type": "accepted_values", "column": "status", "values": ["new", "paid"], "action": "drop"},
        {
            "type": "range",
            "column": "amount",
            "min": 0,
            "max": 100,
            "inclusive": False,
            "action": "quarantine",
        },
        {"type": "regex", "column": "email", "pattern": "^[^@]+@[a-z]+[.]com$", "action": "quarantine"},
        {"type": "expression", "name": "big", "expression": "amount < 50", "action": "warn"},
    ]
    code, result = run(job(src, dst, quality={"rules": rules, "quarantine": {"path": str(qdir)}}))
    assert code == 0, result
    assert [r["id"] for r in rows(dst, ["id"])] == [1, 5, 6]
    reasons = {r["id"]: r["_rejection_reason"] for r in rows(qdir)}
    assert reasons == {3: "range:amount", 4: "range:amount; regex:email; big"}
    assert [e["violations"] for e in result["quality"]] == [1, 2, 1, 1]
    assert result["rows_rejected"] == 3 and result["rows_quarantined"] == 2
    invariant(result)


def test_fail_rule_reports_every_rule(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, None, 3, 3]})
    rules = [{"type": "not_null", "columns": ["id"]}, {"type": "unique", "columns": ["id"], "action": "warn"}]
    code, result = run(job(src, dst, quality={"rules": rules}))
    assert code == 1 and result["status"] == "failed"
    assert result["quality"] == [
        {"rule": "not_null:id", "action": "fail", "violations": 1},
        {"rule": "unique:id", "action": "warn", "violations": 2},
    ]


def test_unique_drop_removes_whole_group(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, 2, 3], "email": ["a", "a", None]})
    code, result = run(
        job(src, dst, quality={"rules": [{"type": "unique", "columns": ["email"], "action": "drop"}]})
    )
    assert code == 0 and [r["id"] for r in rows(dst)] == [3]
    invariant(result)


def test_thresholds(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, None, None, 4]})
    quality = {
        "rules": [{"type": "not_null", "columns": ["id"], "action": "drop"}],
        "max_rejected_ratio": 0.25,
    }
    code, result = run(job(src, dst, quality=quality))
    assert code == 1 and "max_rejected_ratio" in result["error"]
    quality = {"rules": quality["rules"], "max_rejected_rows": 2}
    assert run(job(src, dst, quality=quality))[0] == 0


def test_dedup_latest_earliest_and_ties(lake):
    src, dst, _ = lake
    bronze(
        src,
        {
            "k": [1, 1, 1, 2, 2],
            "v": ["old", "new", "nullts", "b", "a"],
            "updated": pa.array([1, 2, None, 5, 5], pa.int64()),
        },
        ingested=[T0, T0, T1, T0, T0],
    )
    code, result = run(job(src, dst, deduplicate={"keys": ["k"], "order_by": ["updated"]}))
    assert code == 0 and result["rows_deduplicated"] == 3
    assert [(r["k"], r["v"]) for r in rows(dst, ["k"])] == [(1, "new"), (2, "b")]
    run(job(src, dst, deduplicate={"keys": ["k"], "order_by": ["updated"], "keep": "earliest"}))
    assert [(r["k"], r["v"]) for r in rows(dst, ["k"])] == [(1, "nullts"), (2, "a")]
    run(job(src, dst, deduplicate={"keys": ["k"]}))  # default _ingested_at
    assert [(r["k"], r["v"]) for r in rows(dst, ["k"])] == [(1, "nullts"), (2, "b")]


def test_dedup_keeps_latest_valid_row(lake):
    src, dst, _ = lake
    bronze(src, {"k": [1, 1], "n": ["5", "bad"]}, ingested=[T0, T1])
    code, _ = run(
        job(
            src,
            dst,
            transform={"cast": {"n": "int"}},
            deduplicate={"keys": ["k"]},
            quality={"on_cast_error": "drop"},
        )
    )
    assert code == 0 and rows(dst)[0]["n"] == 5


def test_source_where_and_hive_partitions_are_strings(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1]}, name="day=01/part-0.parquet")
    bronze(src, {"id": [2]}, name="day=02/part-0.parquet")
    bronze(src, {"id": [3]}, name="day=__HIVE_DEFAULT_PARTITION__/part-0.parquet")
    code, result = run(job(src, dst, source={"where": "day = '02' OR day IS NULL"}))
    assert code == 0 and result["rows_in"] == 2
    table = read(dst)
    assert table.schema.field("day").type == pa.string()
    assert sorted(table.column("id").to_pylist()) == [2, 3]


def test_schema_union_across_files(lake):
    src, dst, _ = lake
    bronze(src, {"b": [1], "a": [1]}, name="part-0.parquet")
    bronze(src, {"b": [2], "z": ["z"], "c": ["c"], "a": [2]}, name="part-1.parquet")
    code, _ = run(job(src, dst))
    assert code == 0
    table = read(dst, ["b"])
    assert table.column_names[:4] == ["b", "a", "c", "z"]
    assert table.column("c").to_pylist() == [None, "c"]


def test_partitioned_output_and_escaping(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, 2, 3, 4], "city": ["São Paulo", "a/b", None, ""], "d": ["2026-01-01"] * 4})
    code, result = run(
        job(src, dst, transform={"cast": {"d": "date"}}, target={"partition_by": ["d", "city"]})
    )
    assert code == 0, result
    dirs = sorted({f.rsplit("/", 1)[0] for f in result["files"]})
    assert dirs == sorted(
        [
            "d=2026-01-01/city=__HIVE_DEFAULT_PARTITION__",
            "d=2026-01-01/city=S\u00e3o Paulo",
            "d=2026-01-01/city=a%2Fb",
        ]
    )
    assert all(f.split("/")[-1].startswith("part-") for f in result["files"])


def test_modes_overwrite_append_error_if_exists(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, 2]})
    assert run(job(src, dst))[0] == 0
    first = sorted(p.name for p in dst.rglob("*.parquet"))
    assert run(job(src, dst))[0] == 0
    second = sorted(p.name for p in dst.rglob("*.parquet"))
    assert len(second) == 1 and second != first
    assert run(job(src, dst, target={"mode": "append"}))[0] == 0
    assert read(dst).num_rows == 4
    code, result = run(job(src, dst, target={"mode": "error_if_exists"}))
    assert code == 1 and "already holds" in result["error"]


def test_overwrite_partitions(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, 2], "p": ["a", "b"]})
    run(job(src, dst, target={"partition_by": ["p"]}))
    bronze(src, {"id": [3], "p": ["b"]})
    code, _ = run(job(src, dst, target={"partition_by": ["p"], "mode": "overwrite_partitions"}))
    assert code == 0
    assert sorted((r["p"], r["id"]) for r in rows(dst)) == [("a", 1), ("b", 3)]


def test_merge_upsert(lake):
    src, dst, _ = lake
    bronze(src, {"k": [1, 2], "v": ["a", "b"]})
    spec = dict(deduplicate={"keys": ["k"]}, target={"mode": "merge", "partition_by": ["k"]})
    code, result = run(job(src, dst, **spec))
    assert code == 0 and result["rows_total"] == 2
    old_processed = {r["k"]: r["_silver_processed_at"] for r in read(dst).to_pylist()}
    bronze(src, {"k": [2, 3], "v": ["B", "c"]}, ingested=T1)
    code, result = run(job(src, dst, **spec))
    assert code == 0 and result["rows_total"] == 3 and result["rows_out"] == 2
    merged = {int(r["k"]): r for r in read(dst).to_pylist()}
    assert {k: r["v"] for k, r in merged.items()} == {1: "a", 2: "B", 3: "c"}
    assert merged[1]["_silver_processed_at"] == old_processed[1]
    assert len(list(dst.rglob("*.parquet"))) == 3


def test_merge_older_batch_does_not_win(lake):
    src, dst, _ = lake
    bronze(src, {"k": [1], "v": ["new"]}, ingested=T1)
    spec = dict(deduplicate={"keys": ["k"]}, target={"mode": "merge"})
    run(job(src, dst, **spec))
    bronze(src, {"k": [1], "v": ["old"]}, ingested=T0)
    run(job(src, dst, **spec))
    assert rows(dst)[0]["v"] == "new"


def test_merge_schema_mismatch(lake):
    src, dst, _ = lake
    bronze(src, {"k": [1]})
    run(job(src, dst, deduplicate={"keys": ["k"]}, target={"mode": "merge"}))
    bronze(src, {"k": [2], "extra": ["x"]})
    code, result = run(job(src, dst, deduplicate={"keys": ["k"]}, target={"mode": "merge"}))
    assert code == 1 and "differ" in result["error"]


def test_record_hash_matches_reference(lake):
    src, dst, _ = lake
    bronze(
        src,
        {
            "s": ["a", None],
            "i": [1, 2],
            "d": pa.array([Decimal("1.50"), None], pa.decimal128(5, 2)),
            "f": [0.1, 150.0],
            "b": [True, False],
        },
    )
    code, _ = run(job(src, dst, audit={"record_hash": True}))
    assert code == 0
    got = {r["i"]: r["_record_hash"] for r in rows(dst)}
    sep, null = "\x1f", "\x1e"
    expected = {
        1: sep.join(["a", "1", "1.50", "1e-1", "true"]),
        2: sep.join([null, "2", null, "1.5e2", "false"]),
    }
    assert got == {k: hashlib.sha256(v.encode()).hexdigest() for k, v in expected.items()}


def test_empty_result_writes_empty_file(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1]})
    code, result = run(job(src, dst, transform={"filters": ["id > 5"]}))
    assert code == 0 and result["rows_out"] == 0 and len(result["files"]) == 1
    assert pq.read_table(dst / result["files"][0]).num_rows == 0


def test_quarantine_overwrite_clears_previous(lake):
    src, dst, qdir = lake
    bronze(src, {"id": [None]})
    quality = {
        "rules": [{"type": "not_null", "columns": ["id"], "action": "quarantine"}],
        "quarantine": {"path": str(qdir), "mode": "overwrite"},
    }
    run(job(src, dst, quality=quality))
    assert len(list(qdir.rglob("*.parquet"))) == 1
    bronze(src, {"id": [1]})
    run(job(src, dst, quality=quality))
    assert list(qdir.rglob("*.parquet")) == []


@pytest.mark.parametrize(
    "spec, message",
    [
        ({"transform": {"select": ["nope"]}}, "not found"),
        ({"transform": {"cast": {"f": "string"}}}, "cannot cast"),
        ({"transform": {"trim": ["i"]}}, "not strings"),
        ({"transform": {"filters": ["no_such_col > 1"]}}, "Spark"),
        ({"target": {"partition_by": ["f"]}}, "partition by"),
        ({"deduplicate": {"keys": ["i"], "order_by": ["zz"]}}, "not found"),
        ({"transform": {"defaults": {"i": "x"}}}, "not an integer"),
    ],
)
def test_runtime_errors(lake, spec, message):
    src, dst, _ = lake
    bronze(src, {"i": [1], "f": [1.5]})
    code, result = run(job(src, dst, **spec))
    assert code == 1 and result["status"] == "error" and message in result["error"], result


def test_missing_source_and_invalid_job(lake, tmp_path):
    src, dst, _ = lake
    code, result = run(job(src, dst))
    assert code == 1 and "no parquet files" in result["error"]
    code, result = run({"version": 1})
    assert code == 2 and result["status"] == "invalid"


def test_ignores_hidden_files_and_lineage_values(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1]})
    (src / "_SUCCESS").write_text("")
    bronze(src, {"id": [99]}, name=".tmp/part-x.parquet")
    code, result = run(job(src, dst))
    assert code == 0 and result["rows_in"] == 1
    assert rows(dst)[0]["_source"] == SOURCE


def test_outputs_are_nullable_and_staging_is_removed(lake):
    src, dst, _ = lake
    bronze(src, {"id": [1, 2], "name": [None, "b"]})
    code, result = run(
        job(src, dst, transform={"defaults": {"name": "unknown"}}, audit={"record_hash": True})
    )
    assert code == 0, result
    schema = pq.read_schema(dst / result["files"][0])
    assert all(field.nullable for field in schema), schema
    assert sorted(p.name for p in dst.iterdir()) == [p.split("/")[-1] for p in sorted(result["files"])]
    assert not list(dst.rglob("*.crc"))


def test_engine_options_output_files_and_max_rows(lake):
    src, dst, _ = lake
    bronze(src, {"id": list(range(10))})
    spec = job(src, dst)
    spec["engine_options"]["spark"].update(output_files=2, max_rows_per_file=3)
    code, result = run(spec)
    assert code == 0, result
    assert len(result["files"]) >= 4 and read(dst).num_rows == 10
    assert [f.split("-")[1] for f in sorted(result["files"])] == [
        f"{i:05d}" for i in range(len(result["files"]))
    ]


def test_case_sensitive_names_and_backslash_literals(lake):
    src, dst, _ = lake
    bronze(src, {"Name": ["a\\b", "x"], "name": ["1", "2"]})
    code, result = run(job(src, dst, transform={"rename": {"Name": "raw"}, "filters": ["raw = 'a\\b'"]}))
    assert code == 0, result
    assert [(r["raw"], r["name"]) for r in rows(dst)] == [("a\\b", "1")]


def test_nanosecond_timestamps_read_as_micros_utc(lake):
    src, dst, _ = lake
    ns = [0, -1000, None, 1766138400123456789, 1999, -1999, 1500, -1500, 1499]
    bronze(
        src,
        {
            "id": pa.array(range(9), pa.int32()),
            "tsn": pa.array(ns, pa.timestamp("ns", tz="America/Sao_Paulo")),
            "naive": pa.array(ns, pa.timestamp("ns")),
        },
    )
    code, result = run(job(src, dst))
    assert code == 0, result
    table = read(dst, sort=["id"])
    assert table.schema.field("tsn").type == pa.timestamp("us", tz="UTC")
    assert table.schema.field("naive").type == pa.timestamp("us", tz="UTC")
    micros = [0, -1, None, 1766138400123457, 2, -2, 2, -2, 1]  # nearest, halves away from zero (DuckDB)
    assert table.column("tsn").cast(pa.int64()).to_pylist() == micros
    assert table.column("naive").cast(pa.int64()).to_pylist() == micros


def test_unsigned_columns_keep_their_type(lake):
    src, dst, _ = lake
    bronze(
        src,
        {
            "u8": pa.array([0, 255, None], pa.uint8()),
            "u16": pa.array([0, 65535, None], pa.uint16()),
            "u32": pa.array([0, 4294967295, None], pa.uint32()),
            "u64": pa.array([0, 2**64 - 1, None], pa.uint64()),
            "cast_me": pa.array([1, 2, 3], pa.uint8()),
        },
    )
    spec = dict(transform={"cast": {"cast_me": "bigint"}}, target={"partition_by": ["u8"]})
    code, result = run(job(src, dst, **spec))
    assert code == 0, result
    table = read(dst, sort=["cast_me"])
    types = {f.name: f.type for f in table.schema}
    assert (types["u16"], types["u32"], types["u64"]) == (pa.uint16(), pa.uint32(), pa.uint64())
    assert types["cast_me"] == pa.int64()
    assert table.column("u64").to_pylist() == [0, 2**64 - 1, None]
    file_types = pq.read_schema(next(dst.rglob("*.parquet")))
    assert file_types.field("u16").type == pa.uint16()


def results_job(lake, results, **quality):
    src, dst, quarantine = lake
    rules = [
        {"type": "not_null", "columns": ["id"], "action": "quarantine"},
        {"type": "regex", "column": "code", "pattern": "^[A-Z]+$", "action": "warn"},
    ]
    block = {"rules": rules, "quarantine": {"path": str(quarantine)}, "results": results, **quality}
    return job(src, dst, quality=block)


@pytest.fixture
def results_lake(lake):
    """4 rows: one NULL id (quarantined), two codes outside `[A-Z]+` (warn)."""
    bronze(lake[0], {"id": [1, 2, None, 4], "code": ["A", "b", "C", "d"]})
    return lake, lake[1].parent / "results"


def test_results_keep_a_row_per_rule_and_a_retry_replaces_them(results_lake):
    lake, where = results_lake
    dst = lake[1]
    code, result = run(results_job(lake, {"path": str(where), "run_id": "day-1"}))
    assert code == 0, result
    started_at = read(dst).column("_silver_processed_at")[0].as_py()
    common = {"run_id": "day-1", "started_at": started_at, "engine": "spark", "target": str(dst)}
    common |= {"status": "ok", "error": None, "rows_in": 4, "rows_filtered": 0, "rows_deduplicated": 0}
    common |= {"rows_rejected": 1, "rows_quarantined": 1, "rows_out": 3}
    assert rows(where, ["rule"]) == [
        {**common, "rule": "not_null:id", "action": "quarantine", "violations": 1},
        {**common, "rule": "regex:code", "action": "warn", "violations": 2},
    ]
    digest = hashlib.sha256(f"{dst}\x1fday-1".encode()).hexdigest()
    assert [f.name for f in where.glob("*.parquet")] == [f"result-{digest[:32]}.parquet"]

    # the first attempt of day-2 fails its gate, the retry passes: one result for the run
    day_2 = {"path": str(where), "run_id": "day-2"}
    code, result = run(results_job(lake, day_2, max_rejected_rows=0))
    assert (code, result["status"]) == (1, "failed")
    failed = [r for r in rows(where) if r["run_id"] == "day-2"]
    assert [(r["status"], r["error"]) for r in failed] == [("failed", result["error"])] * 2
    assert run(results_job(lake, day_2))[0] == 0
    stored = rows(where)
    assert len(stored) == 4 and {r["status"] for r in stored} == {"ok"}


def test_results_without_run_id_or_without_rules(results_lake):
    lake, where = results_lake
    for _ in range(2):  # every process is its own run
        assert run(results_job(lake, {"path": str(where)}))[0] == 0
    assert len(list(where.glob("*.parquet"))) == 2
    # an error (not a gate) and a job that checks nothing store nothing
    unknown = [{"type": "not_null", "columns": ["nope"]}]
    code, result = run(results_job(lake, {"path": str(where)}, rules=unknown))
    assert (code, result["status"]) == (1, "error")
    assert run(job(lake[0], lake[1], quality={"results": {"path": str(where)}}))[0] == 0
    assert len(list(where.glob("*.parquet"))) == 2


def test_results_that_cannot_be_stored(results_lake):
    lake, where = results_lake
    _, dst, quarantine = lake
    assert run(results_job(lake, None))[0] == 0
    before = sorted([*dst.rglob("*.parquet"), *quarantine.rglob("*.parquet")])

    # the results directory is a file: the job fails and leaves the lake as it was
    where.write_text("in the way")
    code, result = run(results_job(lake, {"path": str(where)}))
    assert (code, result["status"]) == (1, "error"), result
    assert "result-" in result["error"]
    assert sorted([*dst.rglob("*.parquet"), *quarantine.rglob("*.parquet")]) == before

    # a failed gate stays a failed gate, and says that its result is lost
    code, result = run(results_job(lake, {"path": str(where)}, max_rejected_rows=0))
    assert (code, result["status"]) == (1, "failed")
    assert result["error"].startswith("quality gate failed: 1 rejected row(s)")
    assert "its result could not be stored" in result["error"]
    assert len(result["quality"]) == 2


def test_result_names_the_run_and_its_columns(lake):
    src, dst, _ = lake
    bronze(
        src / "region=N", {"NumPedido": ["1", "2"], "raw": pa.array([1, 2], pa.uint8()), "Junk": ["x"] * 2}
    )
    transform = {"exclude": ["Junk"], "rename": {"NumPedido": "id"}, "cast": {"id": "decimal(9,2)"}}
    spec = {"transform": transform, "audit": {"record_hash": True}}
    code, result = run(job(src, dst, target={"partition_by": ["region"]}, **spec))
    assert code == 0, result
    assert [f"{c['name']} {c['type']} {c['source']}" for c in result["columns"]] == [
        "id decimal(9,2) NumPedido",
        "raw utinyint raw",
        "region string region",
        "_ingested_at timestamp _ingested_at",
        "_source string _source",
        "_silver_processed_at timestamp None",
        "_record_hash string None",
    ]
    assert result["files"] == [f"region=N/part-00000-{result['run_id']}.parquet"]
    stamp = read(dst).column("_silver_processed_at")[0].as_py()
    assert result["processed_at"] == stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    code, result = run(job(src, dst, audit={"processed_at": False}))
    assert code == 0 and result["processed_at"] is None
    assert "_silver_processed_at" not in [c["name"] for c in result["columns"]]
    code, result = run(job(src, dst, transform={"select": ["nope"]}))
    assert (code, result["status"], len(result["run_id"])) == (1, "error", 36)
    assert "columns" not in result


def records(where):
    return {path.stem: json.loads(path.read_text()) for path in where.glob("*.json")}


def test_run_log_keeps_a_record_of_each_good_or_failed_run(results_lake):
    lake, where = results_lake
    given = {**results_job(lake, None), "run_log": {"path": str(where)}}
    given["target"]["partition_by"] = ["code"]
    _, good = run(given)
    del good["files"], good["quarantine"]["files"]  # a partition folder holds a value of a row
    gated = {**results_job(lake, None, max_rejected_rows=0), "run_log": {"path": str(where)}}
    code, failed = run(gated)
    assert (code, failed["status"]) == (1, "failed")
    expected = {good["run_id"]: {"job": given, "result": good}}
    expected[failed["run_id"]] = {"job": gated, "result": failed}
    assert records(where) == expected

    # the text of any other error can quote a row
    code, result = run({**given, "transform": {"select": ["nope"]}})
    assert (code, result["status"]) == (1, "error")
    assert records(where) == expected


def test_run_log_that_cannot_be_written_is_only_a_warning(results_lake, caplog):
    lake, where = results_lake
    where.write_text("in the way")
    code, result = run({**results_job(lake, None), "run_log": {"path": str(where)}})
    assert (code, result["status"]) == (0, "ok")
    assert "the run record could not be written" in caplog.text
    gated = {**results_job(lake, None, max_rejected_rows=0), "run_log": {"path": str(where)}}
    code, result = run(gated)
    assert result["error"].endswith("max_rejected_rows 0")
