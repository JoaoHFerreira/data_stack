# CDC applier job spec (version 1)

The contract of the `cdc-applier` image: how it is started, what a job file contains, what
it writes and how it reports. It mirrors the conventions of
[processors/BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md) and
[processors/SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md) (flags, exit codes, result
line, strict validation, `s3:` block, `engine_options`, metadata column names), so Airflow
starts it like any other processor.

A change to this file comes first; the code (`applier/src/cdc_applier/`) and the tests follow.

## 1. Invocation

```
cdc-applier (--job FILE | --job-json JSON) [--once | --maintenance | --validate]
            [--reset-offsets earliest] [--metrics-port PORT] [--log-level LEVEL] [--version]
```

| Mode | Behaviour |
|------|-----------|
| *(default)* continuous | consume and apply until SIGTERM/SIGINT; finishes the current batch, then exits 0 |
| `--once` | records the end offset of every partition at start, applies up to there, exits |
| `--maintenance` | optimize (compact or z-order) + vacuum + checkpoint + log cleanup of every table, then merges the files of the change logs (§6), then exits |
| `--validate` | parses and validates the job (no I/O), exits |

`--reset-offsets earliest` ignores the consumer group's committed offsets and, for a table
with a change log, reads the topic from its oldest message:

- a message at or below the offset already applied to the Delta table (§5) goes **to the
  change log only** and is never merged again; it counts in `replayed_skipped`;
- a message after it is applied as always;
- a table that already has an offset and has no change log goes on after that offset: there is
  nothing to read again;
- a table (or partition) without an offset, such as a new or a moved one, gets the whole topic.

`--metrics-port` (or `CDC_APPLIER_METRICS_PORT`; default 0, off) serves Prometheus metrics on
`/metrics` in continuous mode. The other modes ignore it: they end before anything reads them.

| Metric | Labels | Meaning |
|--------|--------|---------|
| `cdc_applier_lag_seconds` | `table` | age of the oldest change that was read and is not applied yet; 0 when none waits |
| `cdc_applier_lag_messages` | `table` | messages of the topic that are not applied yet |
| `cdc_applier_messages_applied_total` | `table` | messages applied since the process started |

| Exit code | Meaning |
|-----------|---------|
| `0` | success |
| `1` | runtime error (Kafka, storage, schema change that cannot be applied, ...) |
| `2` | invalid job / invalid arguments (nothing was read or written) |

- Logs go to **stderr** (`CDC_APPLIER_LOG_LEVEL` or `--log-level`).
- The **last line of stdout** is one JSON object:

```json
{"status": "ok", "engine": "cdc-applier", "layer": "silver", "mode": "once",
 "started_at": "...", "batches": 3, "messages": 1200, "replayed_skipped": 0,
 "inserted": 800, "updated": 380, "deleted": 20, "unchanged": 0, "missing_topics": [],
 "tables": {"orders": {"target": "s3://lake/silver/sales/orders", "messages": 900,
   "tombstones": 20, "deduplicated": 15, "commits": 3, "version": 41,
   "changelog_files": ["s3://.../_ingest_date=2026-12-20/part-00000-<uuid>.parquet"],
   "max_lag_ms": 812, "...": "..."}},
 "finished_at": "..."}
```

`status` is `ok`, `error` (exit 1, with `error`) or `invalid` (exit 2, with `error`).
`--maintenance` returns `tables.<name>` with the optimize/vacuum metrics
(`files_added`, `files_removed`, `files_vacuumed`, `version`). A table with a change log also has what was
merged in it (§6): the days, the merged files written, the small files deleted, and the rows in the merged files:

```json
{"changelog": {"days": ["2026-12-21"], "files_added": 1, "files_removed": 17280, "rows": 172800}}
```

`--validate` returns the table names.

## 2. Job file

YAML or JSON. **Unknown keys are errors** at every level except `engine_options` entries of
other engines. Credentials are never in the job: only names of env vars.

```yaml
version: 1                       # required, must be 1
source:
  connector: postgres            # postgres | mysql (the Debezium connector of the topics)
kafka:
  bootstrap_servers: kafka:9092  # required
  group_id: cdc-applier-sales    # required; one group per job
  auto_offset_reset: earliest    # earliest | latest, for partitions with no offset at all
  security_protocol: SASL_SSL    # optional (librdkafka security.protocol)
  sasl_mechanism: SCRAM-SHA-512  # optional; needs both *_env keys
  sasl_username_env: KAFKA_USERNAME
  sasl_password_env: KAFKA_PASSWORD
  properties: {}                 # extra librdkafka properties; the ones the applier owns are refused
tables:                          # required, non-empty
  - name: orders                 # [A-Za-z0-9_-]+, unique
    topic: cdc.sales.commerce_pg.sales.orders   # unique
    target:
      path: s3://lake/silver/sales/orders       # Delta table: local path, file:// or s3://; unique
      partition_by: []                          # only used when the table is created; see §4
      table_properties: {}                      # delta.* properties at creation
    primary_key: []              # default: the Kafka message key (the table's PK / replica identity)
    delete_mode: hard            # hard | soft; default: apply.delete_mode
    changelog: {path: s3://lake/bronze/cdc/sales/orders}   # optional raw change log (Parquet)
apply:
  delete_mode: hard              # default for tables
  max_batch_messages: 10000      # flush after this many messages ...
  max_batch_seconds: 5           # ... or this many seconds (>= 0.05)
  position_guard: true           # never overwrite a row with an older source position
maintenance:
  optimize_every: 1h             # continuous mode only; 0 or null disables; 90 | 30s | 5m | 1h30m | 2d
  vacuum_every: 24h
  vacuum_retention_hours: 168
  target_file_size_mb: 128       # also of a merged change log file (§6)
  strategy: compact              # compact | zorder (z-order by primary_key)
s3:
  # Each key is optional and defaults to the environment (section 7).
  endpoint_url: http://minio:9000   # MinIO; unset = AWS
  region: us-east-1
  allow_http: false
engine_options:
  cdc-applier:
    streamed_exec: false         # delta-rs MERGE streamed execution (false keeps file pruning)
    compression: zstd            # snappy | zstd | gzip | lz4 | none
    compression_level: null
    commit_retries: 5            # retries on concurrent Delta commits
```

Primary keys, partition columns and source columns may not use the reserved names in §4.

## 3. Input: Debezium topics

- One topic per table, `JsonConverter` with `schemas.enable=true` for key and value
  (the connector templates in `connectors/templates/` set this).
- `decimal.handling.mode=precise` (decimals as base64 bytes + scale, or JSON numbers; every
  digit is kept, also in a decimal of more than 38 digits, which becomes a string),
  `time.precision.mode=adaptive_time_microseconds`.
- Ops: `r` snapshot read, `c` insert, `u` update, `d` delete; a tombstone (null value) after
  a delete is skipped; `t` (truncate) is skipped by the connector config.
- Topic data uses `cleanup.policy=delete`; the retention must be longer than any applier
  outage you want to survive without a resnapshot.

## 4. Output: Delta table

Columns: the source columns (Connect schema mapped to Arrow, see `schema.py`), then:

| Column | Type | Meaning |
|--------|------|---------|
| `_source` | string | `postgres://<topic.prefix>/<db>/<schema>.<table>` / `mysql://<topic.prefix>/<db>/<table>` |
| `_silver_processed_at` | timestamp(us, UTC) | when the applier wrote the row |
| `_cdc_op` | string | last op applied to the row (`r`, `c`, `u`, `d` in soft mode) |
| `_cdc_position` | string | source position of that op (sortable, see below) |
| `_cdc_source_ts` | timestamp(us, UTC) | commit time in the source (`source.ts_ms`) |
| `_deleted` / `_deleted_at` | bool / timestamp | soft mode only |

- **Hard delete**: the row is removed. **Soft delete**: `_deleted=true`, `_deleted_at`,
  `_cdc_op='d'`, the other columns keep their last value; an insert after a delete revives the row.
- **Position**: Postgres `<lsn:020d>.<ts_ms:015d>`; MySQL
  `<binlog file seq:010d>.<pos:020d>.<row:010d>.<ts_ms:015d>`. Incremental-snapshot reads have
  no position of their own: they get the last real position of their partition plus `~`
  (sorts after it, before the next change). This only holds for a read at its own place in
  the topic, which is why a message is never merged a second time (§5).
- **Ordering within a batch**: the latest event per key by (position, Kafka offset) wins.
- **Row identity**: the MERGE matches by the primary key alone. A partition column outside the
  key may change: the row then moves to its new partition. MERGE only skips the files of other
  partitions when the partition columns are part of the key.
- **Schema evolution**: a new column in the source becomes a new nullable column; a type
  that widens safely is cast (a decimal to a float only when no digit is lost); anything else
  fails with exit 1 (`SchemaChangeError`) and needs a decision (see README, Failure scenarios).
- **Postgres TOAST**: unchanged TOASTed values (`__debezium_unavailable_value`) keep the
  value already in the table.
- Table created with `delta.logRetentionDuration=interval 7 days`,
  `delta.deletedFileRetentionDuration=interval 1 days`, `delta.checkpointInterval=50`
  (overridable with `target.table_properties`).

## 5. Delivery guarantees

- Each Delta commit stores, in the same atomic commit, the last applied Kafka offset of
  every partition it contains (Delta transaction ids `kafka/<topic>/<partition>`) and the
  last source position (`commitInfo` metadata `cdc_applier.positions`).
- At start, each partition resumes at `table offset + 1`: the table decides, also when the group
  is behind (it was reset) or ahead (the table came back from a backup). Messages with an offset ≤
  the table offset are never merged. Kafka offsets are committed **only after** the Delta commit.
  → effectively exactly-once into the table, across crashes and replays.
- A partition without a table offset resumes at the group offset, with a warning when that leaves
  messages out; without a group offset, `auto_offset_reset` decides. One exception: when the table
  has commits of other partitions and `auto_offset_reset` is `earliest`, it is read from its start.
  With `latest` it is not: the messages before the group offset can be history that the job left out,
  followed by messages without a row (tombstones), which store no table offset.
- After a Delta `RESTORE`, the table offset and the positions are the ones of the version that was
  restored, so the later changes are applied again. The first commit after it stores the offset of
  **every** partition again. `-1` means that the restored version has nothing of a partition that
  later versions had: it is read from its start, also with `latest`. When the restored version
  cannot be read any more, or the applier meets a `RESTORE` while it runs, it fails (exit 1,
  `RestoredTableError`).
- When the messages after the table offset have left the topic, the applier warns and goes on with
  the oldest one that is left.
- Partitions are assigned manually (no consumer-group rebalancing): **one applier per job**
  (single writer per table). Run several jobs for parallelism, one table set each.
- The change log (`changelog.path`) is written before the table commit and is
  **at-least-once** (a crash between the two writes a file again); dedup it by
  `(_topic, _partition, _offset)`. While its files are merged an event can also be in two files.

## 6. Change log (bronze)

`<changelog.path>/_ingest_date=YYYY-MM-DD/part-00000-<uuid>.parquet` (zstd), one row per
Kafka message, tombstones included: `_topic`, `_partition`, `_offset`, `_kafka_timestamp`,
`op`, `position`, `source_ts`, `gtid`, `lsn`, `key` (JSON), `value` (JSON payload),
`_ingested_at`.

The applier writes one such file per table and batch. `--maintenance` merges them, continuous mode does not:

- It merges **closed days** only: the folders before today (UTC). The applier may run at the same time.
- A day becomes `_ingest_date=YYYY-MM-DD/part-merged-<uuid>.parquet`, or several of about
  `maintenance.target_file_size_mb`. The rows, columns and types are the same, also the tombstones, the events
  that were logged twice, and `_ingested_at`, which still names the batch. No event is dropped and nothing expires.
- A small file is deleted only after all its rows were read back from a merged file and every column was
  equal. When they are not, the run fails (exit 1, `ChangeLogMergeError`) and deletes none of them. A merged
  file is never changed or deleted.
- A run that stopped half-way leaves events in two files, never in none. The next run deletes the small files
  that are merged already, and merges the others, also a file that came after its day was merged.
- Files with other names, and small files that are not one batch of one topic, are left alone.

For readers: read every `*.parquet` file and remove repeats by `(_topic, _partition, _offset)`. A reader that
listed the files before a merge can find that one is gone: that is an error, not an event less; list again. A listing
that goes on during the merge misses nothing on S3: it is in the order of the names, and `part-merged-` comes
after `part-00000-`.

## 7. Storage and credentials

- Paths: local directory, `file://...` or `s3://bucket/prefix`.
- S3 credentials come from the AWS default chain of the process: `AWS_ACCESS_KEY_ID` /
  `AWS_SECRET_ACCESS_KEY` (MinIO, local), or web identity / IRSA / instance profile
  (`AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE`) in the cloud. The job only holds
  `s3.endpoint_url`, `region`, `allow_http`. A key that the job leaves out comes from `AWS_ENDPOINT_URL_S3` or
  `AWS_ENDPOINT_URL`, from `AWS_REGION` or `AWS_DEFAULT_REGION` (then `us-east-1`), and from `AWS_ALLOW_HTTP`.
  In Kubernetes these are in `lake-config`. They apply to the Delta tables and to the change log.
- Delta on S3 uses conditional puts (no DynamoDB lock); MinIO ≥ 2024 and AWS S3 support it.
- Kafka SASL credentials come from the env vars named in `kafka.sasl_*_env`.
