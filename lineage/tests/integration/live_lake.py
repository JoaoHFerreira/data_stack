"""Change events as Debezium writes them, applied to a lake on disk by the applier's own code."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import read_bronze_columns
from stack_lineage.connectors import read_connectors
from stack_lineage.live_rows import DEFAULT_LOOK_BACK, LiveAnswer, LiveRows, LiveStory
from stack_lineage.sources import read_cdc_jobs

from .conftest import HERE, ROOT, engine_command, engine_environment, refuse_a_real_bucket

KAFKA_VALUES = ROOT / "k8s/charts/kafka/values.yaml"
ORDERS = "cdc.sales.commerce_pg.sales.orders"
APPLIER = ("CDC_APPLIER_PYTHON", "cdc/applier", "python")
FIRST_COMMIT_MS = 1_700_000_000_000

Json = dict[str, Any]
Row = dict[str, Any]


def connect_type(value: Any) -> str:
    return "string" if isinstance(value, str) else "int32"


def fields_of(row: Row, logical: Json) -> list[Json]:
    """``logical``: column -> the rest of its Connect type, for the types that travel as another one."""
    return [
        {"field": name, "type": connect_type(value), "optional": True, **logical.get(name, {})}
        for name, value in row.items()
    ]


@dataclass
class Topic:
    """Writes the events of one table. The offset grows by one, the place in the source's log by ten."""

    name: str = ORDERS
    key: tuple[str, ...] = ("id",)
    logical: Json = field(default_factory=dict)
    offsets: dict[int, int] = field(default_factory=dict)
    lsn: int = 0
    database: str = "commerce"  # PostgreSQL only: a topic does not name it

    def event(
        self,
        op: str,
        row: Row,
        *,
        partition: int = 0,
        lsn: int | None = None,
        incremental: bool = False,
    ) -> Json:
        """``lsn``: an earlier place, to send a change again or to write the second half of one."""
        if lsn is None:
            self.lsn += 10
            lsn = self.lsn
        image = "before" if op == "d" else "after"
        fields = fields_of(row, self.logical)
        payload = {"op": op, image: row, "source": self._source(None if incremental else lsn, incremental)}
        envelope = {"type": "struct", "fields": [{"type": "struct", "field": image, "fields": fields}]}
        return self._message(row, partition, {"schema": envelope, "payload": payload})

    def tombstone(self, row: Row) -> Json:
        return self._message(row, 0, None)

    def _source(self, lsn: int | None, incremental: bool) -> Json:
        prefix, schema, table = self.name.rsplit(".", 2)
        source = {"name": prefix, "ts_ms": FIRST_COMMIT_MS + (lsn or self.lsn)}
        if prefix.endswith("mysql"):
            return {**source, "db": schema, "table": table, "file": "mysql-bin.000007", "pos": lsn, "row": 0}
        snapshot = {"snapshot": "incremental"} if incremental else {}
        return {**source, "db": self.database, "schema": schema, "table": table, "lsn": lsn, **snapshot}

    def _message(self, row: Row, partition: int, value: Json | None) -> Json:
        offset = self.offsets.get(partition, 0)
        self.offsets[partition] = offset + 1
        key = {name: row[name] for name in self.key}
        schema = {"type": "struct", "fields": fields_of(key, self.logical)}
        return {
            "topic": self.name,
            "partition": partition,
            "offset": offset,
            "key": {"schema": schema, "payload": key},
            "value": value,
        }


@dataclass(frozen=True)
class LiveLake:
    """One table of one job. ``logs``: whether the job keeps the change log."""

    folder: Path
    logs: bool = True
    table_keys: Json = field(default_factory=dict)
    topic: str = ORDERS
    apply_keys: Json = field(default_factory=dict)

    @property
    def table(self) -> Path:
        return self.folder / "silver/orders"

    @property
    def change_log(self) -> Path:
        return self.folder / f"bronze/{self.topic}"

    @property
    def job(self) -> Json:
        log = {"changelog": {"path": str(self.change_log)}} if self.logs else {}
        target = {"path": str(self.table)} | self.table_keys.get("target", {})
        keys = {name: value for name, value in self.table_keys.items() if name != "target"}
        return {
            "version": 1,
            "source": {"connector": "mysql" if "mysql" in self.topic else "postgres"},
            "kafka": {"bootstrap_servers": "unused:9092", "group_id": "test"},
            "tables": [{"name": "orders", "topic": self.topic, **log, **keys, "target": target}],
            "apply": self.apply_keys,
        }

    def with_(self, **changes: Any) -> LiveLake:
        return replace(self, **changes)

    def apply(self, *batches: list[Json], vacuum_hours: int = 168, fails: bool = False) -> None:
        refuse_a_real_bucket(self.job)
        process = subprocess.run(
            [
                *engine_command(*APPLIER),
                str(HERE / "brokerless_applier.py"),
                *("--job-json", json.dumps(self.job), "--vacuum-hours", str(vacuum_hours)),
            ],
            input=json.dumps(batches),
            capture_output=True,
            text=True,
            check=False,
            env=engine_environment(),
        )
        assert (process.returncode != 0) == fails, process.stderr

    def delta(self, expression: str) -> str:
        """What delta-rs, not this tool, says about ``table``."""
        # Without os._exit the threads of delta-rs can hang the interpreter at its end (cdc/AGENTS.md).
        script = (
            "import os, sys, deltalake; table = deltalake.DeltaTable(sys.argv[1]); "
            f"{expression}; sys.stdout.flush(); os._exit(0)"
        )
        command = [*engine_command(*APPLIER), "-c", script, str(self.table)]
        return subprocess.run(
            command, capture_output=True, text=True, check=True, env=engine_environment()
        ).stdout

    def files(self) -> list[str]:
        return self.delta("print(*table.file_uris(), sep='\\n')").split("\n")[:-1]

    def stored_rows(self) -> list[Row]:
        """Without the partition columns, which are not in the files."""
        return [row for file in self.files() if file for row in pq.ParquetFile(file).read().to_pylist()]

    def job_file(self) -> Path:
        path = self.folder / f"{self.topic}.json"
        path.write_text(json.dumps(self.job))
        return path

    def catalog(self, *others: LiveLake) -> LineageCatalog:
        connectors = read_connectors(KAFKA_VALUES)
        jobs = [run for lake in (self, *others) for run in read_cdc_jobs(lake.job_file(), connectors)]
        return LineageCatalog(jobs, read_bronze_columns)

    def ask(self, *others: LiveLake, look_back: int = DEFAULT_LOOK_BACK, **key: Any) -> LiveAnswer:
        catalog = self.catalog(*others)
        dataset = catalog.find_dataset(str(self.table), inputs_too=True)
        text = {name: str(value) for name, value in key.items()}
        (answer,) = LiveRows(catalog, look_back).follow(dataset, text)
        return answer

    def story(self, *others: LiveLake, look_back: int = DEFAULT_LOOK_BACK, **key: Any) -> LiveStory:
        (story,) = self.ask(*others, look_back=look_back, **key).stories
        return story
