# Design: ordering, exactly-once and the fast path to silver

Why the applier works the way it does. The contract is [../CDC_SPEC.md](../CDC_SPEC.md); the
code is in [../applier/src/cdc_applier/](../applier/src/cdc_applier).

## Pipeline of one batch

```mermaid
sequenceDiagram
  participant K as Kafka (topic partitions)
  participant A as cdc-applier
  participant D as Delta table
  participant B as change log (bronze)
  A->>D: load: txn versions kafka/TOPIC/PARTITION (last applied offset), cdc_applier.positions
  A->>K: assign partitions manually, seek table offset + 1 (without one: group offset)
  loop until max_batch_messages or max_batch_seconds
    K-->>A: messages
  end
  A->>A: skip offsets <= applied, parse (schema cache), derive incremental-snapshot positions
  A->>B: Parquet file of the raw messages (optional)
  A->>A: latest event per key by (position, offset), TOAST carry-forward
  A->>D: MERGE + txn(app_id, offset) + positions in ONE commit (retry on conflict)
  A->>K: commit offsets (only now)
```

## Why the offsets are stored in Delta

Committing to Kafka after the table write is at-least-once: a crash between the two
replays the batch. The replay is harmless because:

1. Every Delta commit carries a *transaction* (`txn` action) per partition,
   `appId=kafka/<topic>/<partition>`, `version=<last offset>`. It is atomic with the data.
   At start, the applier seeks past it, and while running it drops any message with an
   offset ≤ it.
2. Even without (1), the MERGE only overwrites a row when the incoming `_cdc_position` is
   greater than the stored one (`position_guard`), so an older or equal event changes nothing.

(2) alone is not enough. The row of an incremental snapshot has no position of its own: it gets
one from its place in the topic (see below), and a message that is read again is not at that
place any more. With the last position of the table, an old snapshot row would beat every
newer change, and a deleted row would come back. So a message the table has is never merged
again, whatever the group or `--reset-offsets` says; it can only go to the change log, with a
position derived from the messages before it.

A Delta `RESTORE` brings the rows of an older version back but keeps the newest `txn` actions.
The applier therefore looks for the last commit that moved the offsets. When that is a
`RESTORE`, it takes offsets and positions from the version that was restored. The first commit
after it is then the last one that moved the offsets, so it stores the offsets of all partitions,
not only those of its batch. Otherwise a stop right after it would leave the other partitions with
their offsets from before the `RESTORE`, and the changes in between would be lost.

(1) makes replays cheap; (2) protects against re-emission by Debezium itself (a connector
restart re-sends changes since its last flushed offset, with new Kafka offsets).

Partitions are assigned manually instead of using `subscribe()`. Two appliers on the
same group would otherwise split partitions between them and race on the same Delta
table. With manual assignment, one job is one writer, and a second copy is an operator
error. Delta's optimistic concurrency then retries one of the commits rather than
corrupting anything.

## Source positions

Positions must order changes to the same row, across snapshot and streaming, and they
must be comparable as strings so that MERGE can compare them in SQL.

- **Postgres**: `lsn` of the change, zero-padded to 20 digits, then `ts_ms`. The commit LSN
  in `source.sequence` is not used: it is `null` for the first event after a connector
  restart.
- **MySQL**: binlog file sequence number, position, row number within the event, then
  `ts_ms`.
- **Initial snapshot** `r` events carry the position at which the snapshot was taken,
  so every streamed change after it sorts higher.
- **Incremental snapshot** `r` events (Postgres) have no LSN. They get
  `<last real position of the partition>~`. `~` sorts after the digits, so the read
  beats every change already seen and loses to the next one. Debezium's watermarking
  already drops a read whose key changed during its chunk window. The last real
  position per partition is saved in the commit metadata (`cdc_applier.positions`), so
  this also works right after a restart.

Within a batch the latest event per key is chosen by (position, Kafka offset); the
offset breaks ties between events with an equal position.

## MERGE plan

`MergePlanner.plan()` in `sink.py` builds the predicate and clauses. It is pure, so it is unit-tested.

| Mode | matched + op d | matched + other op | not matched |
|------|----------------|--------------------|-------------|
| hard | delete | update all columns | insert unless op d |
| soft | update `_deleted`, `_deleted_at`, `_cdc_*` only | update all, `_deleted=false` | insert all (a delete never seen as a row becomes a soft-deleted row) |

Rows match by the primary key alone. A partition column outside the key is left out on purpose:
it can have another value in the table than in the event, and a delete does not carry it, so
matching on it would miss the old row. The price is that MERGE cannot skip partitions then.
When the partition columns are part of the key they are in the predicate anyway.

All matched clauses carry the position guard. Delete events only bring key columns.
With `REPLICA IDENTITY DEFAULT`, Debezium fills the other NOT NULL columns of the
before-image with defaults (`''`, `1970-01-01`), which must never reach the table.

`streamed_exec=False` is the default because delta-rs only prunes target files by the
batch's key range when the source is materialized. That matters more than memory for
CDC batches, which are small.

## TOAST

Postgres does not send an unchanged TOASTed column (large text/jsonb) in an update
unless the table has `REPLICA IDENTITY FULL`. Debezium writes the placeholder
`__debezium_unavailable_value` instead. The applier:

1. carries forward the value from an earlier event of the same key in the batch, if any;
2. otherwise adds a hidden flag column `__unavailable__<col>`, and the MERGE uses
   `CASE WHEN flag THEN target.col ELSE source.col END`.

## Decimals

Connect sends a decimal as an integer of any size and a scale. Python rounds every calculation
with a `Decimal` to 28 digits unless it is told otherwise, and a JSON number becomes a float with
about 15. `schema.py` calculates with a context that never rounds (`EXACT`), and `events.py` reads
a message a second time when a decimal of more than 15 digits came as a JSON number.

## Schema evolution

Each message carries its Connect schema (`schemas.enable=true`). The parser caches the
mapping by schema text, so only new schemas cost anything. A batch with several schema
versions is concatenated with permissive type promotion.

Columns that are new to the table are added with `alter.add_columns`, always nullable.
A source type that differs from the table type is cast when the cast is safe. Anything
else raises `SchemaChangeError` before the commit, so the offsets do not move.

## The fast path

Bronze → silver through the batch processors takes two jobs and a full scan. Here the
silver table is updated straight from the change stream, and the bronze change log is
written as a side output of the same batch. Latency is dominated by `max_batch_seconds`
and the Delta commit (~100-300 ms locally). Measured end to end: ~0.35-0.5 s p50.
