"""CLI contract (exit codes, last stdout line) and the change log writer."""

import datetime as dt
import json
import subprocess
import sys

import pyarrow.parquet as pq

from cdc_applier.changelog import ChangeLogWriter
from cdc_applier.config import S3Config

from conftest import Factory


def run_cli(*args):
    proc = subprocess.run(
        [sys.executable, "-m", "cdc_applier", *args], capture_output=True, text=True, timeout=60, check=False
    )
    return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1]), proc.stderr


def test_invalid_job_exits_2_with_json_line():
    code, line, stderr = run_cli("--job-json", '{"version": 1, "typo": true}')
    assert code == 2 and line["status"] == "invalid" and "typo" in line["error"] and "invalid job" in stderr


def test_validate_ok():
    job = {
        "version": 1,
        "source": {"connector": "mysql"},
        "kafka": {"bootstrap_servers": "x:1", "group_id": "g"},
        "tables": [{"name": "a", "topic": "t", "target": {"path": "/tmp/x"}}],
    }
    code, line, _ = run_cli("--job-json", json.dumps(job), "--validate")
    assert code == 0 and line["status"] == "ok"
    assert line["tables"] == ["a"] and line["engine"] == "cdc-applier"


def test_changelog_writes_raw_events(tmp_path):
    f = Factory()
    events = f.events([f.record("c", 1, {"name": "a"}, pos=3), f.record("tombstone", 1)])
    now = dt.datetime(2026, 12, 20, 10, tzinfo=dt.UTC)
    relative = ChangeLogWriter(str(tmp_path / "log"), S3Config()).write(events, now)
    assert relative.startswith("_ingest_date=2026-12-20/part-00000-")
    table = pq.read_table(tmp_path / "log" / relative)
    assert table.column("op").to_pylist() == ["c", "tombstone"]
    assert table.column("_offset").to_pylist() == [0, 1]
    first_value = json.loads(table.column("value")[0].as_py())
    assert first_value["payload"]["after"]["name"] == "a"
