# AGENTS.md: cdc/applier

Human docs: [README.md](README.md). Contract: [../CDC_SPEC.md](../CDC_SPEC.md). Design:
[../docs/design.md](../docs/design.md). Parent: [../AGENTS.md](../AGENTS.md).

## Commands (from cdc/)

```bash
make lint                     # ruff (config applier/pyproject.toml) + flake8 + mypy
make test-unit                # applier/tests/unit + connectors/tests; no services
uv run --project applier --all-groups pytest applier/tests/unit/test_sink.py -q
make image-applier            # cdc-applier:<tag>
make test-integration         # tests/integration (real Debezium/Kafka/PG/MySQL/moto + this image)
```

Dependencies: `uv add --project applier <pkg>` (keep `uv.lock` committed; the Dockerfile
uses `--frozen`). Groups: `dev` (pytest, ruff, mypy), `integration` (psycopg, pymysql,
boto3, moto[server]).

## Data flow (one batch)

`runner.Applier._flush` → `_apply_topic` per topic:
1. `_read`: split off offsets ≤ the applied offset. They are dropped, or with `--reset-offsets` and a
   change log kept for step 4 only;
2. `EventParser.parse(KafkaRecord)`;
3. derive incremental-snapshot positions (`PartitionPositions.derive`);
4. write the change log;
5. `batch.prepare` → `MergeSourceBuilder` (latest per key, TOAST);
6. `DeltaSink.apply` (MERGE + txn + positions in one commit, retried on conflict);
7. `consumer.commit`.

## Invariants: do not break

- What step 1 split off never reaches step 5. A re-read incremental-snapshot row would get the newest
  position and overwrite newer rows; `TableState.reread_positions` gives it the one of its own place, for
  the change log.
- Offsets and positions of a table come from `DeltaSink.applied`, not from `delta_table`: after a Delta
  `RESTORE` they are the ones of the version that was restored. The first commit after it stores the
  offsets of all partitions of the topic (`DeltaSink.partitions`, filled by the runner).
- The MERGE predicate is the key alone, never a partition column outside it.
- Calculate with a `Decimal` only with `schema.EXACT`; the default context rounds to 28 digits.
- Step 7 comes after step 6, always. The fault hook `CDC_APPLIER_FAULT=after_table_commit`
  (used by the e2e crash test) sits between them.
- `sink.MergePlanner.plan()` stays pure (no I/O) and fully unit-tested. The position guard
  is on every matched clause.
- Identifiers in MERGE expressions are quoted (`sink.quote_identifier`). Column names come from the source.
- Delete before-images only contribute key columns (`batch.prepare`).
- Position strings: fixed width, lexicographically ordered, `~` suffix for derived ones.
  Changing them is a breaking change for existing tables.
- Unit tests use only `tmp_path` Delta tables and the synthetic `Factory` / real-message
  fixtures in `tests/unit/conftest.py`. No Kafka, no network. `tests/unit/fake_kafka.py` stands in for a topic
  and a group, for whole `--once` runs.
- `changelog_merge.py`: a merged file is never changed or deleted and never gets a name again, and a small file is
  deleted only after its rows were read back from a merged file (`_held`). With these two no order of crashes, readers
  and parallel runs loses an event. So: no fixed names, and no clean-up of a merged file after an error,
  because another run may have deleted small files for it already.
- `part-merged-` sorts after `part-00000-`: a paged S3 listing during a merge finds one or the other.
- `cli.run()` must end with `os._exit(code)` after flushing stdout and stderr.
- Validation (`config.py`) rejects unknown keys and happens before any I/O.
- The metrics thread only reads `Progress`; the consume loop is the only writer. Lag is computed when it
  is read, so it keeps growing while a MERGE hangs.
- Storage options never contain credentials: `storage.delta_storage_options` only sets
  region, endpoint and allow_http, so the default chain (IRSA) works.

- Committed offsets (`Applier._committed_offsets`): a broker that just started or a coordinator that moves answers
  with an error for a while, so the applier asks again for errors the client marks as retriable and for the
  coordinator ones, for a fixed time, then fails with Kafka's error. A stop signal ends the wait with that error.
  An error of a single partition comes as `tp.error` without an offset and is never read as "nothing committed":
  that would start the partition at `auto_offset_reset` and, with `latest`, lose what is before.

## Extending

- New Connect logical type: `schema.py` (`_mapping` / `Column.build`) + a test in `test_schema.py`.
- New job option: `CDC_SPEC.md` → `config.py` → `test_config.py` → the code using it.
- New metric in the result line: `TableStats` in `runner.py` (it is serialized as is).
- New Prometheus metric: `metrics.py` (`Progress` holds the numbers, `ProgressCollector` names them) +
  `test_metrics.py` + the table in `CDC_SPEC.md`. The alerts and the dashboard of the observability
  chart use these names: renaming one means changing `k8s/charts/observability` in the same change.

## Gotchas

- `DeltaTable.history()` of an older version also lists the newer commits, numbered from that version down.
  Ask the newest version and filter by number, as `sink._last_progress` does.
- A batch of nothing but tombstones makes no Delta commit, so the table offset stays before them and the next
  start reads them again (and logs them again).
- `streamed_exec=True` disables delta-rs early file pruning in MERGE. Keep the default `False`.
- Postgres incremental snapshot events have no `lsn`. See `runner.PartitionPositions` and
  `test_incremental_snapshot.py`.
- `pa.concat_tables(promote_options="permissive")` is needed when a batch spans schema versions.
- pyarrow ignores `AWS_ENDPOINT_URL*`, delta-rs reads them: without `S3Config`'s defaults from the environment the
  Delta tables go to MinIO and the change log to AWS.
- Do not call `create_dir` on S3 (it creates marker objects): see `changelog.py`. pyarrow's `delete_file` does it
  too, so `storage.file_remover` deletes with delta-rs.
- A pyarrow output stream that is left by an exception can still complete the object. `changelog_merge._store` gets the
  whole file at once, so there is no half-written one.
- Run ruff from `cdc/` with `--config applier/pyproject.toml`. isort sections are pinned
  there (`known-first-party`, `known-local-folder`).
- Code style is [docs/code-style.md](../../docs/code-style.md), enforced by `make lint`
  (ruff rule set + mccabe 10 + PLR1702 3, flake8 CCR001 12 / ECE001 7 from `cdc/.flake8`,
  line length 110). Fix findings by refactoring; the only ignores are `TRY003` (messages are
  the result-line contract), `PLR2004` in tests and `E402` in the cdcctl tests, each with its
  reason in `pyproject.toml`. Job errors raise `config.InvalidJobError` (exit 2).
