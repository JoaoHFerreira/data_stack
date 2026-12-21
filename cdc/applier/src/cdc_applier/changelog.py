"""Optional append-only bronze change log: the raw Debezium events as Parquet.

Layout: ``<changelog.path>/_ingest_date=YYYY-MM-DD/part-00000-<uuid>.parquet``, one file
per table per micro-batch, written BEFORE the silver MERGE (every applied event is in the
log). It is at-least-once: a batch replayed after a crash may be logged twice, so readers
deduplicate on ``(_topic, _partition, _offset)``. Replay into a new table: read the files
in ``(_partition, _offset)`` order and feed ``key``/``value`` to the parser.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from cdc_applier.config import S3Config
from cdc_applier.events import ChangeEvent
from cdc_applier.schema import TIMESTAMP
from cdc_applier.storage import arrow_filesystem

SCHEMA = pa.schema(
    [
        ("_topic", pa.string()),
        ("_partition", pa.int32()),
        ("_offset", pa.int64()),
        ("_kafka_timestamp", TIMESTAMP),
        ("op", pa.string()),
        ("position", pa.string()),
        ("source_ts", TIMESTAMP),
        ("gtid", pa.string()),
        ("lsn", pa.int64()),
        ("key", pa.string()),
        ("value", pa.string()),
        ("_ingested_at", TIMESTAMP),
    ]
)


def _utc_millis(values: list[int | None]) -> pa.Array:
    return pa.array(values, pa.int64()).cast(pa.timestamp("ms", tz="UTC")).cast(TIMESTAMP)


def _decoded(raw: bytes | None) -> str | None:
    return raw.decode() if raw else None


class ChangeLogWriter:
    def __init__(self, path: str, s3: S3Config):
        self.fs, self.root = arrow_filesystem(path, s3)

    def write(self, events: Sequence[ChangeEvent], ingested_at: dt.datetime) -> str:
        """Write one file; return its path relative to the change log root."""
        table = pa.Table.from_arrays(
            [
                pa.array([e.topic for e in events], pa.string()),
                pa.array([e.partition for e in events], pa.int32()),
                pa.array([e.offset for e in events], pa.int64()),
                _utc_millis([e.kafka_ts_ms for e in events]),
                pa.array([e.op for e in events], pa.string()),
                pa.array([e.position or None for e in events], pa.string()),
                _utc_millis([e.source_ts_ms for e in events]),
                pa.array([e.source.get("gtid") for e in events], pa.string()),
                pa.array([e.source.get("lsn") for e in events], pa.int64()),
                pa.array([_decoded(e.raw_key) for e in events], pa.string()),
                pa.array([_decoded(e.raw_value) for e in events], pa.string()),
                pa.array([ingested_at] * len(events), TIMESTAMP),
            ],
            schema=SCHEMA,
        )
        relative = f"_ingest_date={ingested_at:%Y-%m-%d}/part-00000-{uuid.uuid4()}.parquet"
        directory = f"{self.root}/_ingest_date={ingested_at:%Y-%m-%d}"
        if isinstance(self.fs, pafs.LocalFileSystem):  # object stores have no directories (no marker objects)
            self.fs.create_dir(directory, recursive=True)
        pq.write_table(table, f"{self.root}/{relative}", filesystem=self.fs, compression="zstd")
        return relative
