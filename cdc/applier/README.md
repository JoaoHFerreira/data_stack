# cdc-applier

Applies Debezium change events from Kafka to Delta Lake tables (local disk or S3): the
fast path from CDC to silver. Contract: [../CDC_SPEC.md](../CDC_SPEC.md). Design:
[../docs/design.md](../docs/design.md).

- Ops `r` / `c` / `u` / `d`; tombstones are skipped.
- Latest change per primary key by source position (LSN / binlog position), then Kafka offset.
- Hard or soft deletes (`_deleted`, `_deleted_at`).
- Exactly-once into the table: Kafka offsets are stored in the Delta commit itself, and
  committed to Kafka only afterwards. Replays and crashes change nothing. The table decides
  where to go on, also after it was restored or the consumer group was reset.
- Decimals keep every digit.
- Position guard: an older event never overwrites a newer row.
- New nullable columns are added automatically. Postgres TOAST placeholders keep the
  stored value.
- Optional raw change log in Parquet (bronze), partitioned by `_ingest_date`; `--maintenance` merges the small
  files of the days that are over.
- Continuous mode, `--once` (drain and exit, for Airflow), `--maintenance` (compact or
  z-order, vacuum, checkpoint).

## Run

```bash
cdc-applier --job job.yaml --validate        # no I/O
cdc-applier --job job.yaml --once            # apply everything up to now, exit
cdc-applier --job job.yaml                   # continuous (SIGTERM finishes the batch and exits 0)
cdc-applier --job job.yaml --maintenance
cdc-applier --job job.yaml --once --reset-offsets earliest   # read the topic again, for the change log only
cdc-applier --job-json '{"version": 1, ...}' --once
```

Exit codes 0 / 1 / 2 (ok / runtime error / invalid job). Logs go to stderr; the last
stdout line is the JSON result.

```bash
docker run --rm --network host -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY \
  -v $PWD/examples:/jobs:ro cdc-applier:dev --job /jobs/sales_commerce_pg.yaml --once
```

## Job file (short form)

```yaml
version: 1
source: {connector: postgres}               # or mysql
kafka: {bootstrap_servers: kafka:9092, group_id: cdc-applier-sales}
tables:
  - name: orders
    topic: cdc.sales.commerce_pg.sales.orders
    target: {path: s3://lake/silver/sales/orders}
    changelog: {path: s3://lake/bronze/cdc/sales/orders}   # optional
    delete_mode: soft                                      # default: apply.delete_mode (hard)
apply: {max_batch_seconds: 5, max_batch_messages: 10000}
maintenance: {optimize_every: 1h, vacuum_every: 24h, vacuum_retention_hours: 168}
s3: {endpoint_url: http://minio:9000, allow_http: true}   # omit on AWS
```

Every key, with defaults: [../CDC_SPEC.md](../CDC_SPEC.md#2-job-file). Examples are in `examples/`:
`local-postgres.yaml` is what the compose profile `applier` runs ([../infra](../infra/README.md)), and the two others
show the tables of each source database on S3. No test reads them, so after a change of the job format run
`cdc-applier --job <file> --validate` on each. The jobs that run in Kubernetes are in the values of the [cdc-applier
chart](../../k8s/charts/cdc-applier/README.md).

## Credentials

- **S3**: the AWS default chain. Use `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` for
  MinIO or local runs, and IRSA / web identity / instance profile in the cloud. The job
  carries only the endpoint, region and `allow_http`. What it leaves out comes from `AWS_ENDPOINT_URL_S3`,
  `AWS_REGION` and `AWS_ALLOW_HTTP` ([CDC_SPEC.md](../CDC_SPEC.md), section 7), so the charts' job files name none.
- **Kafka SASL**: `kafka.sasl_username_env` / `sasl_password_env` name the env vars.

## Image

`Dockerfile`: python:3.12-slim with a uv-locked venv (`uv.lock`), no dev dependencies,
non-root (uid 10001), entrypoint `cdc-applier`. Built from `cdc/` as context:
`make -C cdc image-applier` (`IMAGE_REGISTRY`, `IMAGE_TAG`, `DOCKER_BUILD_ARGS`). The CA secret
`--secret id=ca,src=<bundle>` is optional and only needed behind a TLS-intercepting proxy.

Resources: 250m CPU / 512 MiB request, 1 GiB limit with the default batch size.

## Develop

```bash
cd cdc
make lint test-unit                 # no services needed
make test-integration               # Kafka + Connect + PG + MySQL (+ moto) end to end
uv run --project applier --all-groups pytest applier/tests/unit -k merge
```

| Module | Role |
|--------|------|
| `cli.py` | flags, exit codes, JSON result line |
| `config.py` | strict job parsing → frozen dataclasses |
| `events.py` | Debezium JSON → `ChangeEvent` (schema cache, key, op, position) |
| `schema.py` | Connect schema → Arrow types and value conversion |
| `batch.py` | latest per key, TOAST carry-forward, Arrow table with metadata columns |
| `sink.py` | Delta table: create, schema evolution, MERGE plan + commit with txn offsets, maintenance |
| `changelog.py` | bronze Parquet change log |
| `changelog_merge.py` | merges the small files of a closed day, compares, then deletes them |
| `storage.py` | path normalization, delta-rs / pyarrow S3 options |
| `metrics.py` | lag per table for Prometheus, served by a thread in continuous mode |
| `runner.py` | consumer, manual assignment, batching loop, offsets, scheduled maintenance |
