"""A result line that contradicts the files of its run is found, and a good one is not."""

import datetime as dt
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from silver_conformance import canon, identity

RUN, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
STAMP = dt.datetime(2026, 12, 21, 2, 17, 0, 5, tzinfo=dt.UTC)
STAMP_TEXT = "2026-12-21T02:17:00.000005Z"
TIMES = {"started_at": "2026-12-21T02:17:00Z", "finished_at": "2026-12-21T02:17:09Z"}


@pytest.fixture
def lake(tmp_path):
    paths = {name: str(tmp_path / name) for name in ("silver", "quarantine", "run_log")}
    stamps = pa.array([STAMP] * 2, pa.timestamp("us", tz="UTC"))
    table = pa.table({"id": pa.array([1, 2], pa.uint32()), "_silver_processed_at": stamps})
    folder = tmp_path / "silver" / "day=1"
    folder.mkdir(parents=True)
    pq.write_table(table, folder / f"part-00000-{RUN}.parquet")
    line = {
        "status": "ok",
        "mode": "overwrite",
        "run_id": RUN,
        **TIMES,
        "processed_at": STAMP_TEXT,
        "files": [f"day=1/part-00000-{RUN}.parquet"],
        "quarantine": None,
        "columns": [
            {"name": "id", "type": "uint", "source": "Id"},
            {"name": "day", "type": "string", "source": "day"},
            {"name": "_silver_processed_at", "type": "timestamp", "source": None},
        ],
    }
    return line, paths


def test_a_line_that_agrees_with_its_files(lake):
    assert identity.problems(*lake) == []


@pytest.mark.parametrize(
    ("wrong", "problem"),
    [
        ({"run_id": OTHER}, "not named after run_id"),
        ({"run_id": "scheduled__2026-12-21"}, "not a uuid"),
        ({"processed_at": None}, "null, and rows have one"),
        ({"processed_at": "2026-12-21T02:17:00Z"}, "another format"),
        ({"processed_at": "2026-12-21T02:17:00.000006Z"}, "the rows have"),
        ({"columns": []}, "columns are"),
        ({"columns": [{"name": "id", "type": "bigint", "source": "Id"}]}, "columns are"),
    ],
)
def test_a_line_that_contradicts_its_files(lake, wrong, problem):
    line, paths = lake
    found = identity.problems({**line, **wrong}, paths)
    assert len(found) == 1 and problem in found[0]


def test_a_merge_keeps_rows_of_other_runs(lake, tmp_path):
    line, paths = lake
    old = pa.array([STAMP - dt.timedelta(days=1), STAMP], pa.timestamp("us", tz="UTC"))
    table = pa.table({"id": pa.array([1, 2], pa.uint32()), "_silver_processed_at": old})
    pq.write_table(table, tmp_path / "silver" / line["files"][0])
    assert identity.problems({**line, "mode": "merge"}, paths) == []
    assert identity.problems(line, paths)


def test_lines_without_output():
    assert identity.problems({"status": "failed", "run_id": RUN, **TIMES}, {}) == []
    assert identity.problems({"status": "failed", "run_id": RUN}, {}) == [
        "a run without started_at and finished_at"
    ]
    assert identity.problems({"status": "error"}, {}) == ["run_id is not a uuid: None"]
    assert identity.problems({"status": "error", "run_id": RUN, "columns": [], **TIMES}, {})
    assert identity.problems({"status": "invalid"}, {}) == []
    assert identity.problems({"status": "invalid", "run_id": RUN}, {})


def test_records(tmp_path):
    job = {"version": 1}
    line = {"status": "ok", "run_id": RUN, "files": ["day=1/a"], "quarantine": {"path": "/q", "files": ["b"]}}
    assert identity.record_problems(job, line, str(tmp_path)) == ["no record"]
    kept = {"status": "ok", "run_id": RUN, "quarantine": {"path": "/q"}}
    path = tmp_path / f"{RUN}.json"
    path.write_text(json.dumps({"job": job, "result": kept}))
    assert identity.record_problems(job, line, str(tmp_path)) == []
    assert identity.record_problems({"version": 2}, line, str(tmp_path))
    path.write_text(json.dumps({"job": job, "result": line}))
    assert identity.record_problems(job, line, str(tmp_path)), "file names must stay out"
    assert identity.record_problems(job, {"status": "error", "run_id": RUN}, str(tmp_path))


def test_columns_in_golden_files():
    columns = [{"name": "a", "type": "int", "source": "A"}, {"name": "b", "type": "string", "source": None}]
    line = canon.normalise_result({"run_id": RUN, "processed_at": STAMP_TEXT, "columns": columns}, {})
    assert line == {"columns": ["a: int, from A", "b: string, added by the job"]}
    odd = {"name": "a", "type": "int"}
    assert canon.normalise_result({"columns": [odd]}, {}) == {"columns": [odd]}
