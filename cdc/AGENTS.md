# AGENTS.md: cdc/

Instructions for AI coding agents. Human docs: [README.md](README.md). Applier contract:
[CDC_SPEC.md](CDC_SPEC.md). Design notes: [docs/design.md](docs/design.md). Procedures:
[docs/runbook.md](docs/runbook.md). Build/test contract: [../docs/component-contract.md](../docs/component-contract.md).

## Purpose

Change data capture for hot tables: Debezium (Postgres + MySQL) on Kafka Connect writes
one Kafka topic per table, and `cdc-applier` MERGEs the changes into Delta silver tables
(local or S3), with an optional Parquet change log in bronze. Connectors are long-running
and deployed once. The applier runs continuously or as `--once` pods from Airflow.

The parts have their own `AGENTS.md`: [infra](infra/AGENTS.md) (local Kafka and Connect),
[connectors](connectors/AGENTS.md) (`cdcctl`, the Debezium configs) and [applier](applier/AGENTS.md)
(`cdc-applier`).

## Layout

```
cdc/
├── AGENTS.md / README.md / CDC_SPEC.md
├── .flake8                     # complexity plugins (docs/code-style.md)
├── Makefile                    # lint, test-unit, test-integration, image, test-image (the three images, `tests/integration/test_images.py`), clean (+ infra-up/down, plugin-checksums)
├── .dockerignore               # build context is cdc/ for every image: a whitelist
├── docs/{design,runbook}.md
├── infra/                      # local Kafka (KRaft) + Connect + optional Kafka UI; the cdc-connect image
│   ├── docker-compose.yml      # host network; Kafka 19092/19093, Connect 18083, UI 18080
│   └── connect/{Dockerfile,fetch-plugin.sh,entrypoint.sh,log4j2.yaml}
├── connectors/                 # templates + cdcctl (stdlib only) + DB setup SQL + instances
│   ├── cdcctl.py
│   ├── templates/{postgres,mysql}.json + *.defaults.env
│   ├── instances/<domain>/<source>.env
│   ├── sql/{postgres,mysql}_setup.sql
│   └── tests/test_cdcctl.py    # unit (rendering)
├── applier/                    # Python package cdc_applier + Dockerfile + examples + unit tests
│   ├── src/cdc_applier/{cli,config,events,schema,batch,sink,changelog,changelog_merge,storage,metrics,runner}.py
│   ├── examples/*.yaml
│   └── tests/unit/             # no Kafka, no DB, no S3, no Docker
└── tests/integration/          # end to end: real Debezium + Kafka + PG/MySQL + Delta (+ moto S3, + docker image)
```

## Commands (run from cdc/)

```bash
export UV_CACHE_DIR=/tmp/<scratch>/uvcache        # optional
make lint               # ruff check/format (config: applier/pyproject.toml), flake8 (.flake8), mypy, bash -n, JSON syntax
make test-unit          # seconds, nothing external
make image              # all three images, as CI publishes them (needs quay.io); IMAGE_REGISTRY, IMAGE_TAG=dev, DOCKER_BUILD_ARGS
make image-connect image-applier   # without cdc-connect-strimzi, the image of the kafka chart (stage `strimzi`)
make test-integration   # builds those two first, ~2 min; one test is skipped on MySQL (TOAST)
make test-image         # the three built images; needs Docker, a free :19092 or a Kafka there, S3 or a local moto
make clean
```

Sandbox (TLS-intercepting proxy):
`DOCKER_BUILD_ARGS="--secret id=ca,src=/root/.ccr/ca-bundle.crt --network host --build-arg HTTPS_PROXY=$HTTPS_PROXY"`.

Single tests: `uv run --project applier --all-groups pytest applier/tests/unit/test_sink.py -k soft`.
Integration env: `TEST_PG_*`, `TEST_MYSQL_*` (defaults localhost, test/test), `TEST_S3_ENDPOINT`
(unset: moto on `CDC_IT_MOTO_PORT`, default 9105), `CDC_KEEP_INFRA=1` (leave Kafka/Connect running),
`CDC_IT_RESULTS=<file>` (latency samples), `CDC_APPLIER_IMAGE`.

The Kafka and Connect that listen on `CDC_KAFKA_BOOTSTRAP` and `CDC_CONNECT_URL` (default: the ports of the compose
file) are used as they are; the compose file is started only when one of them does not answer.

Always pass `--config applier/pyproject.toml` to ruff when calling it by hand from cdc/, because
otherwise it takes the configuration of the repository root.
Python style (applier, cdcctl, tests): [../docs/code-style.md](../docs/code-style.md), enforced by
`make lint`; refactor instead of adding ignores.

## Invariants: do not break

1. **Kafka offsets are committed only after the Delta commit**, and every Delta commit
   carries `txn(kafka/<topic>/<partition>, offset)` for the partitions it contains. Start
   offset = table offset + 1; the group offset only counts for a partition without one. Txn
   versions never go backwards, except in the first commit after a Delta `RESTORE`, which stores the
   restored offset of every partition (`-1`: nothing applied). **A message the table has is never
   merged again**, also with `--reset-offsets earliest`: the position guard cannot stop an old
   incremental-snapshot row, because its position comes from where it is read.
2. **Position guard**: matched MERGE clauses only fire when
   `t._cdc_position IS NULL OR s._cdc_position > t._cdc_position`. Positions are fixed-width
   strings that sort lexicographically (`events.py`); changing the format breaks existing
   tables. Incremental-snapshot reads use `<last position>~`, persisted in commit metadata
   `cdc_applier.positions`.
3. **Manual partition assignment** (no `subscribe()`), so there is exactly one writer per table.
4. Delete before-images contribute **key columns only** (Debezium fills NOT NULL columns
   with `''`/epoch defaults).
5. The TOAST placeholder `__debezium_unavailable_value` never reaches a table (carry-forward or `__unavailable__<col>` flag + CASE).
6. CLI contract from `CDC_SPEC.md`: exit 0/1/2, logs on stderr, last stdout line JSON,
   strict unknown-key validation before any I/O. `cli.run()` ends with `os._exit` (native
   threads of deltalake/librdkafka can abort at interpreter shutdown). Keep it.
7. Metadata column names (`_source`, `_silver_processed_at`, `_cdc_op`, `_cdc_position`,
   `_cdc_source_ts`, `_deleted`, `_deleted_at`) are shared with `processors/SILVER_JOB_SPEC.md`.
8. No credentials in images, job files, templates or compose defaults beyond the local
   `test` passwords. Connector passwords are `${env:CDC_*}` references, resolved by the
   Connect worker (`EnvVarConfigProvider`, allowlist `^CDC_.*`). S3 credentials come from
   the AWS default chain (env keys locally, IRSA in the cloud).
9. `make test-unit` must stay free of external services: no network, no Docker, no Kafka.
10. The change log never loses an event when its files are merged: see `applier/AGENTS.md`, "Invariants".
11. Heaps: Kafka and Connect ≤ 512m (`KAFKA_HEAP_OPTS`). Other workloads share the machine.

## How to extend

- **New connector setting**: add a `{{VAR}}` to `connectors/templates/<db>.json`, document
  it with a default in `<db>.defaults.env` (empty = required), and add a rendering test
  in `connectors/tests/test_cdcctl.py`. One-off overrides: `config.<prop>=value` in the instance file.
- **New Debezium/Connect type**: map it in `applier/src/cdc_applier/schema.py`, add a fixture
  message and a test in `tests/unit/test_schema.py`.
- **New job key**: spec first (`CDC_SPEC.md`), then `config.py` (strict `_keys`), then a test
  in `test_config.py`.
- **New source engine** (e.g. SQL Server): position function in `events.py` (must sort as a
  string), a template, a setup SQL file and an e2e `Source` subclass in `tests/integration/test_e2e.py`.
- **Debezium/Kafka version bump**: change the ARGs in `infra/connect/Dockerfile`, run
  `make plugin-checksums`, update the two `*_SHA256` ARGs, then `make test-integration image`.
  Debezium 3.8 is built against Kafka 4.4; keep them in step,
  and with the kafka chart (`make -C e2e/cdc test-unit` compares the versions).

## Gotchas

- **PostgreSQL signals and heartbeats need their tables in the publication.** In Kubernetes that is
  the simulator's `dbz_commerce`: `oltp-sim schema apply` adds `public.debezium_signal` and
  `public.debezium_heartbeat` when they exist and its role owns them
  ([oltp_simulator/README.md](../oltp_simulator/README.md#debezium--already-enabled)). The integration
  tests here use their own tables and publication, so they do not cover it;
  [e2e/cdc](../e2e/cdc/AGENTS.md) does.
- `make test-image` starts its own Connect worker and never uses one that listens: it tests the image it is
  given.
- `quay.io` is blocked here (403), so only CI builds and scans `cdc-connect-strimzi`. `image-strimzi` is its only
  recipe: `make image` (pull requests, CD) and `e2e/cdc` both call it. `cdc-connect` is built from `apache/kafka` plus the
  plugin tarballs from Maven Central (`infra/connect/fetch-plugin.sh`: retries, also from
  Google's mirror, until the pinned SHA-256 matches. Not `ADD --checksum`, which cannot retry when Maven Central rate-limits CI).
- Connect keeps offsets of deleted connectors. The e2e `register()` creates connectors
  `STOPPED`, deletes their offsets, then resumes. Do the same in any test that reuses a name.
- Postgres `source.sequence[0]` is `null` after a connector restart, so it is not used for positions.
- MySQL `BIGINT UNSIGNED` needs `bigint.unsigned.handling.mode=precise` (it overflows as long).
- `ds.dataset()` over S3 change-log prefixes is fragile with moto; read the individual keys.
- Writing on S3 must not create "directory" marker objects (`changelog.py` only calls `create_dir` locally), and
  neither must deleting (`storage.file_remover`).
- `tests/integration/test_changelog_merge_s3.py` needs S3 only: it runs without Kafka, Connect and the databases.
- delta-rs 1.x on S3 needs no locking provider (conditional put); moto supports it.
- Shared dev DBs: create only `cdc_*` databases in tests and drop them together with their slot and publication.

## Not here (owned elsewhere)

Helm/Strimzi manifests (`k8s/`), Terraform (`terraform/`), DAG YAML (`airflow/`), CI
(`.github/`). README "Deployment requirements" lists what they need from this component.
