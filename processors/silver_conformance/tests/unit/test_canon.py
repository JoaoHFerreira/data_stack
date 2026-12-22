import datetime as dt
import hashlib
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from silver_conformance import canon


@pytest.mark.parametrize(
    ("v", "text"),
    [
        (0.1, "1e-1"),
        (150.0, "1.5e2"),
        (-0.0, "0e0"),
        (0.0, "0e0"),
        (float("nan"), "NaN"),
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
        (1.0 / 3, "3.333333333333333e-1"),
        (-12345.678, "-1.2345678e4"),
        (1e300, "1e300"),
        (5e-324, "4.94065645841247e-324"),
        (1e-310, "9.99999999999997e-311"),
        (-2.5e-320, "-2.49997216795671e-320"),
        (2.2250738585072014e-308, "2.2250738585072014e-308"),
        (123456789012345680.0, "1.2345678901234568e17"),
    ],
)
def test_double_text(v: float, text: str) -> None:
    assert canon.double_text(v) == text


UTC = dt.UTC


@pytest.mark.parametrize(
    ("v", "typ", "text"),
    [
        (None, pa.int32(), None),
        (-42, pa.int64(), "-42"),
        (255, pa.uint8(), "255"),
        (True, pa.bool_(), "true"),
        (False, pa.bool_(), "false"),
        (Decimal("12.5"), pa.decimal128(5, 2), "12.50"),
        (Decimal("-0.50"), pa.decimal128(5, 2), "-0.50"),
        (Decimal("0E-8"), pa.decimal128(38, 8), "0.00000000"),
        (Decimal("9" * 30 + ".12345678"), pa.decimal128(38, 8), "9" * 30 + ".12345678"),
        (dt.date(1, 1, 1), pa.date32(), "0001-01-01"),
        (dt.datetime(1, 1, 1, tzinfo=UTC), pa.timestamp("us", tz="UTC"), "0001-01-01T00:00:00.000000Z"),
        (dt.datetime(2026, 12, 19, 8, 30, 15, 5), pa.timestamp("us"), "2026-12-19T08:30:15.000005Z"),
        (
            dt.datetime(2026, 12, 19, 5, 30, tzinfo=dt.timezone(dt.timedelta(hours=-3))),
            pa.timestamp("us", tz="-03:00"),
            "2026-12-19T08:30:00.000000Z",
        ),
        (b"\x00\xff", pa.binary(), "00ff"),
        ("ção", pa.string(), "ção"),
        (1.5, pa.float32(), "1.5e0"),
    ],
)
def test_canonical(v: object, typ: pa.DataType, text: str | None) -> None:
    assert canon.canonical(v, typ) == text


def test_canonical_rejects_nested() -> None:
    with pytest.raises(TypeError):
        canon.canonical([1], pa.list_(pa.int32()))


def test_record_hash_matches_spec_definition() -> None:
    want = hashlib.sha256(b"1\x1f\x1e\x1f12.50").hexdigest()
    assert canon.record_hash(["1", None, "12.50"]) == want
    assert canon.record_hash([""]) != canon.record_hash([None])


def test_type_name_unifies_utc() -> None:
    assert canon.type_name(pa.timestamp("us", tz="+00:00")) == canon.type_name(pa.timestamp("us", tz="UTC"))
    assert canon.type_name(pa.timestamp("us", tz="Etc/UTC")) == "timestamp[us, tz=UTC]"
    assert canon.type_name(pa.timestamp("ms")) == "timestamp[ms]"
    assert canon.type_name(pa.decimal128(12, 2)) == "decimal128(12, 2)"


def _write(path, name, table):
    p = path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, p)


def test_read_dataset_partitions_markers_and_processed_at(tmp_path) -> None:
    t1 = dt.datetime(2026, 1, 1, tzinfo=UTC)
    t2 = dt.datetime(2026, 1, 2, tzinfo=UTC)
    ts = pa.timestamp("us", tz="UTC")
    _write(
        tmp_path,
        "k=a%2Fb/part-00000-x.parquet",
        pa.table({"v": [2, 1], "_silver_processed_at": pa.array([t2, t1], ts)}),
    )
    _write(
        tmp_path,
        "k=__HIVE_DEFAULT_PARTITION__/part-00001-x.parquet",
        pa.table({"v": [3], "_silver_processed_at": pa.array([t1], ts)}),
    )
    _write(tmp_path, "_tmp/part-0.parquet", pa.table({"zzz": [1]}))
    _write(tmp_path, ".hidden.parquet", pa.table({"zzz": [1]}))
    (tmp_path / "_SUCCESS").write_text("")
    ds = canon.read_dataset(str(tmp_path))
    assert ds is not None
    assert ds["schema"] == [["v", "int64", True], ["_silver_processed_at", "timestamp[us, tz=UTC]", True]]
    assert ds["partition_by"] == ["k"]
    assert ds["rows"] == [
        {"v": "3", "_silver_processed_at": "p0", "k": None},
        {"v": "1", "_silver_processed_at": "p0", "k": "a/b"},
        {"v": "2", "_silver_processed_at": "p1", "k": "a/b"},
    ]
    assert "schema_mismatch_files" not in ds


def test_read_dataset_flags_schema_mismatch_and_missing(tmp_path) -> None:
    assert canon.read_dataset(str(tmp_path / "nope")) is None
    assert canon.read_dataset(str(tmp_path)) is None
    _write(tmp_path, "a.parquet", pa.table({"v": pa.array([1], pa.int32())}))
    _write(tmp_path, "b.parquet", pa.table({"v": pa.array([1], pa.int64())}))
    ds = canon.read_dataset(str(tmp_path))
    assert ds is not None and ds["schema_mismatch_files"] == 1


def test_row_order_is_null_first_and_stable() -> None:
    rows = [{"a": "b"}, {"a": None}, {"a": "a"}]
    assert sorted(rows, key=canon.row_key) == [{"a": None}, {"a": "a"}, {"a": "b"}]


def test_normalise_result() -> None:
    res = {
        "status": "failed",
        "engine": "spark",
        "layer": "silver",
        "error": "quality gate failed: unique:b (fail)",
        "started_at": "x",
        "finished_at": "y",
        "files": ["part-00000-u.parquet"],
        "source": "/l/b",
        "target": "/l/s",
        "quarantine": {"path": "/l/q/", "files": []},
        "rows_in": 3,
    }
    out = canon.normalise_result(res, {"Q": "/l/q"})
    assert out == {
        "status": "failed",
        "layer": "silver",
        "error_prefix": "quality gate failed",
        "rows_in": 3,
        "quarantine": {"path": "@Q", "has_files": False},
    }
    assert "error" not in canon.normalise_result({"status": "error", "error": "boom"}, {})


def _stored(directory, run_id: str, engine: str, target: str, name: str | None = None) -> None:
    row = {"run_id": run_id, "started_at": dt.datetime(2026, 12, 19, tzinfo=dt.UTC), "engine": engine}
    row |= {"target": target, "error": "quality gate failed: unique:b", "rule": "unique:b"}
    name = name or canon.result_file_name(target, run_id)
    pq.write_table(pa.Table.from_pylist([row]), directory / name)


def test_read_results_normalises_what_differs_between_engines(tmp_path) -> None:
    paths = {"silver": str(tmp_path / "silver"), "results": str(tmp_path)}
    assert canon.read_results("results", "rust", {"results": str(tmp_path / "nothing")}) is None
    _stored(tmp_path, "0b3a5b0e-1111-4222-8333-444455556666", "rust", paths["silver"])
    doc = canon.read_results("results", "rust", paths)
    assert doc is not None and "wrong_file_names" not in doc
    expected = {"run_id": "@uuid", "started_at": "p0", "engine": "@engine", "target": "@silver"}
    assert doc["rows"] == [{**expected, "error": "quality gate failed", "rule": "unique:b"}]


def test_read_results_keeps_a_wrong_engine_run_id_or_file_name(tmp_path) -> None:
    _stored(tmp_path, "day-1", "spark", "/elsewhere", name="part-00000-x.parquet")
    doc = canon.read_results("results", "rust", {"results": str(tmp_path)})
    assert doc is not None and doc["wrong_file_names"] == ["part-00000-x.parquet"]
    row = doc["rows"][0]
    assert (row["run_id"], row["engine"], row["target"]) == ("day-1", "spark", "/elsewhere")
