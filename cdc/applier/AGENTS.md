# AGENTS.md: cdc/applier

Human docs: [README.md](README.md). Contract: [../CDC_SPEC.md](../CDC_SPEC.md). Design:
[../docs/design.md](../docs/design.md). Parent: [../AGENTS.md](../AGENTS.md).

## Commands (from cdc/)

```bash
make lint                     # ruff (config applier/pyproject.toml) + mypy
make test-unit                # applier/tests/unit + connectors/tests; no services
uv run --project applier --all-groups pytest applier/tests/unit/test_sink.py -q
make image                    # cdc-applier:<tag> (and cdc-connect)
make test-integration         # tests/integration (real Debezium/Kafka/PG/MySQL/moto + this image)
```

Dependencies: `uv add --project applier <pkg>` (keep `uv.lock` committed; the Dockerfile
uses `--frozen`). Groups: `dev` (pytest, ruff, mypy), `integration` (psycopg, pymysql,
boto3, moto[server]).

## Data flow (one batch)

`runner._flush`:
1. drop offsets ≤ the applied offset;
2. `EventParser.parse`;
3. derive incremental-snapshot positions;
4. write the change log;
5. `batch.prepare` (latest per key, TOAST);
6. `DeltaSink.apply` (MERGE + txn + positions in one commit, retried on conflict);
7. `consumer.commit`.

## Invariants: do not break

- Step 7 comes after step 6, always. The fault hook `CDC_APPLIER_FAULT=after_table_commit`
  (used by the e2e crash test) sits between them.
- `sink.plan_merge()` stays pure (no I/O) and fully unit-tested. The position guard
  is on every matched clause.
- Identifiers in MERGE expressions are quoted (`sink.q`). Column names come from the source.
- Delete before-images only contribute key columns (`batch.prepare`).
- Position strings: fixed width, lexicographically ordered, `~` suffix for derived ones.
  Changing them is a breaking change for existing tables.
- Unit tests use only `tmp_path` Delta tables and the synthetic `Factory` / real-message
  fixtures in `tests/unit/conftest.py`. No Kafka, no network.
- `cli.run()` must end with `os._exit(code)` after flushing stdout and stderr.
- Validation (`config.py`) rejects unknown keys and happens before any I/O.
- Storage options never contain credentials: `storage.delta_storage_options` only sets
  region, endpoint and allow_http, so the default chain (IRSA) works.

## Extending

- New Connect logical type: `schema.py` (`_mapping` / `Column.build`) + a test in `test_schema.py`.
- New job option: `CDC_SPEC.md` → `config.py` → `test_config.py` → the code using it.
- New metric in the result line: `TableStats` in `runner.py` (it is serialized as is).

## Gotchas

- `streamed_exec=True` disables delta-rs early file pruning in MERGE. Keep the default `False`.
- Postgres incremental snapshot events have no `lsn`. See `runner._derive_positions` and
  `test_incremental_snapshot.py`.
- `pa.concat_tables(promote_options="permissive")` is needed when a batch spans schema versions.
- Do not call `create_dir` on S3 (it creates marker objects): see `changelog.py`.
- Run ruff from `cdc/` with `--config applier/pyproject.toml`. isort sections are pinned
  there (`known-first-party`, `known-local-folder`).
