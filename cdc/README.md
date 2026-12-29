# cdc/: change data capture for hot tables

Debezium reads the Postgres WAL and the MySQL binlog into Kafka, and `cdc-applier` merges
those changes into Delta Lake silver tables (local disk or S3) within about a second.
Use this for **hot tables**: tables that change all day, need deletes propagated, or are
too large to re-extract on every run. Everything else stays on the batch bronze → silver
processors in [`processors/`](../processors).

| | Batch (`processors/*`) | CDC (this folder) |
|-|-----------------------|-------------------|
| Freshness | schedule (hourly / daily) | ~0.5 s (continuous) or the `--once` interval |
| Deletes | only with full reloads | yes (hard or soft) |
| Load on the source | a query per run | reads the WAL/binlog; a snapshot once |
| Runs | a pod per Airflow task | Connect is always on; the applier is always on or `--once` from Airflow |
| Cost | none when idle | Kafka + Connect always running; a replication slot to watch |

Contents:
[Architecture](#architecture) ·
[Quickstart](#quickstart) ·
[Make targets](#make-targets) ·
[Runbook](#runbook) ·
[Monitoring](#monitoring) ·
[Tuning](#latency-and-throughput-tuning) ·
[Failure scenarios](#failure-scenarios-and-recovery) ·
[Old rows](#rows-that-an-older-version-left-wrong) ·
[Airflow](#airflow-integration) ·
[Deployment requirements](#deployment-requirements) ·
[Limitations](#limitations)

More detail: [CDC_SPEC.md](CDC_SPEC.md) (applier job contract),
[docs/design.md](docs/design.md) (ordering and exactly-once),
[docs/runbook.md](docs/runbook.md) (step-by-step procedures),
[infra/](infra/README.md), [connectors/](connectors/README.md), [applier/](applier/README.md).

## Architecture

```mermaid
flowchart LR
  subgraph sources[OLTP sources]
    PG[(Postgres<br/>wal_level=logical)]
    MY[(MySQL<br/>binlog ROW, GTID)]
  end
  subgraph connect[Kafka Connect: image cdc-connect]
    DPG[Debezium Postgres<br/>slot + publication]
    DMY[Debezium MySQL<br/>schema history topic]
  end
  subgraph kafka[Kafka KRaft]
    T1[[cdc.domain.source.schema.table<br/>one topic per table]]
    INT[[_cdc-connect-* / _cdc-schema-history.*<br/>__debezium-heartbeat.*]]
  end
  subgraph applier[cdc-applier: continuous or --once]
    P[parse + dedup per key<br/>by source position]
    M[Delta MERGE<br/>+ offsets in the same commit]
  end
  PG -- pgoutput --> DPG
  MY -- binlog --> DMY
  DPG --> T1
  DMY --> T1
  connect -.-> INT
  T1 --> P --> M
  M --> S[(silver Delta<br/>s3://lake/silver/domain/table)]
  P -. optional .-> B[(bronze change log<br/>Parquet, _ingest_date=)]
  AF[Airflow] -. "--once / --maintenance (kubernetes_pod)" .-> applier
  CTL[cdcctl] -. REST :8083 .-> connect
```

- **Connectors** are deployed once (with `connectors/cdcctl.py apply`, or as Strimzi
  `KafkaConnector` resources rendered from the same templates) and monitored. Airflow
  does not run them.
- **The applier** is a stateless CLI. Its state lives in the Delta table (the last
  applied offset of each partition is committed together with the data) and in the
  consumer group, so it can be killed at any time and run anywhere: as a Deployment
  (continuous) or as an Airflow pod (`--once`).
- Naming: connector `cdc-<domain>-<source>`, topics `cdc.<domain>.<source>.<schema>.<table>`,
  slot/publication `cdc_<domain>_<source>`, silver `…/silver/<domain>/<table>`, change log
  `…/bronze/cdc/<domain>/<table>`.

## Quickstart

Local, against Postgres on :5432 and MySQL on :3306 (`scripts/dev-services.sh up` from the
repo root starts them; `oltp_simulator/` creates the `commerce` and `operations` databases).

```bash
cd cdc
make image-connect image-applier   # cdc-connect:dev and cdc-applier:dev
make infra-up                  # Kafka :19092, Connect :18083 (add the UI: docker compose -f infra/docker-compose.yml --profile ui up -d)

# 1. prepare the source once (DBA): user, grants, signal table, publication
psql -h localhost -U postgres -d commerce -v cdc_password="'$CDC_PG_PASSWORD'" -f connectors/sql/postgres_setup.sql
mysql -h 127.0.0.1 -u root -p operations < connectors/sql/mysql_setup.sql   # then ALTER USER ... IDENTIFIED BY (see the file)

# 2. deploy the connectors (passwords are read by the Connect worker from CDC_PG_PASSWORD / CDC_MYSQL_PASSWORD)
export CONNECT_URL=http://localhost:18083
python3 connectors/cdcctl.py apply --wait 60 connectors/instances/sales/commerce_pg.env
python3 connectors/cdcctl.py check

# 3. apply the changes to Delta
docker run --rm --network host -v "$PWD/applier/examples:/jobs:ro" -v /tmp/lake:/lake \
  cdc-applier:dev --job /jobs/local-postgres.yaml --once
# or continuously: drop --once (Ctrl-C finishes the current batch and exits)

make infra-down                # stops Kafka + Connect and deletes their volumes
```

Read the result with anything that reads Delta (`deltalake`, DuckDB `delta_scan`, Spark).

## Make targets

Per [docs/component-contract.md](../docs/component-contract.md); CI calls `make -C cdc <target>`.

| Target | Does | Needs |
|--------|------|-------|
| `make lint` | ruff check + format check, flake8 complexity plugins ([code style](../docs/code-style.md)), mypy, `bash -n` on the Connect entrypoint, JSON syntax of the templates | nothing external |
| `make test-unit` | applier (events, schema mapping, dedup/TOAST, merge plan, Delta sink on a temp dir, config, CLI) + `cdcctl` rendering | nothing external (seconds) |
| `make test-integration` | builds `cdc-connect` and `cdc-applier`, then the end-to-end suite (~2 min) | Docker; Postgres/MySQL from `TEST_PG_*` / `TEST_MYSQL_*`; S3 from `TEST_S3_ENDPOINT` or its own moto |
| `make test-image` | the three built images: the applier applies recorded changes to S3, `cdc-connect` starts and offers both connectors, `cdc-connect-strimzi` loads them | Docker; a Kafka of the compose file is started when none listens; S3 from `TEST_S3_ENDPOINT` or its own moto |
| `make image` | the three images CI publishes: `cdc-connect`, `cdc-applier` and `cdc-connect-strimzi`, context `cdc/`; one of them: `make image-connect`, `image-applier`, `image-strimzi` | Docker, quay.io (Strimzi); `IMAGE_REGISTRY`, `IMAGE_TAG` (default `dev`), `DOCKER_BUILD_ARGS` |
| `make clean` | removes the venv, caches and `__pycache__` | |
| `make infra-up` / `infra-down` | local Kafka + Connect | Docker |
| `make plugin-checksums` | SHA-256 of the Debezium archives, for a version bump | network |

Behind a TLS-intercepting proxy (use your proxy's CA file):
`DOCKER_BUILD_ARGS="--secret id=ca,src=/root/.ccr/ca-bundle.crt --network host --build-arg HTTPS_PROXY=$HTTPS_PROXY"`.

The integration suite starts Kafka + Connect from `infra/docker-compose.yml` when they
are not reachable on :19092 / :18083 and stops them afterwards (`CDC_KEEP_INFRA=1` keeps
them). It creates `cdc_it_pg` / `cdc_it_my`, their slot, publication and connectors, and
drops all of them at the end. It covers, for both engines: snapshot + streaming in hard
and soft mode, a crash between the table commit and the Kafka commit, a run from
earliest, a new column, TOAST (Postgres), incremental snapshots, reading them again, a
restored table, a column that is removed with its stored values, S3 + change log and the merge of its files, the
Docker image, maintenance and the continuous-mode latency (`CDC_IT_RESULTS=<file>` writes
the samples). Its tables are its own. [e2e/cdc](../e2e/cdc/README.md) tests the simulator's tables, the
connectors as the Helm charts deploy them, and all of it in a cluster.

## Runbook

Step-by-step versions are in [docs/runbook.md](docs/runbook.md).

**Postgres slot and WAL growth.** A replication slot keeps WAL until the connector
confirms it. A stopped connector, or one whose tables never change while others do,
makes WAL grow without limit. Watch `pg_replication_slots` (query in
`connectors/sql/postgres_setup.sql`). Heartbeats every 10 s
(`heartbeat.interval.ms`, plus `heartbeat.action.query` on databases where the captured
tables are quiet) keep the slot moving. Set `max_slot_wal_keep_size` on the server so a
dead connector cannot fill the disk. If the slot is invalidated, you need a new snapshot.
When you retire a connector, `cdcctl delete` prints the `pg_drop_replication_slot` SQL;
run it, or the slot pins WAL forever.

**MySQL binlog retention.** The connector resumes from a binlog file/position (or a GTID).
`binlog_expire_logs_seconds` must be longer than the longest outage you want to survive
(7 days recommended). If the binlog is purged, the connector fails. Resnapshot
(`snapshot.mode=when_needed`) or follow "Topic or offsets lost" below.

**Snapshot vs streaming.** `snapshot.mode=initial` emits `r` events for every row, then
streams. The applier treats `r` like an upsert, and the position guard keeps a later
streamed change from being overwritten. For one table, or for a filtered subset, use an
**incremental snapshot** (no lock, interleaved with streaming):
`cdcctl signal-sql <instance.env> --tables sales.orders [--condition "id > 1000"]` prints
the INSERT into the signal table.

**Schema changes.**
- Adding a nullable column is automatic: the next event adds it to the Delta table.
- Postgres: Debezium picks up a column only after a row with it is changed. The rows
  already present get the column from the next incremental snapshot.
- A column that the source or the connector no longer sends stays in the table: old rows keep their value, new rows have
  none. To remove what is stored: [runbook](docs/runbook.md#remove-a-column).
- A renamed column is a new one beside the old one.
- An incompatible type change stops the applier (exit 1, `SchemaChangeError`). Decide per table: add the new column under a new name, or
  rebuild the table (move the old one away, then reset the group and replay, or run an
  incremental snapshot).
- MySQL DDL is recorded in the schema-history topic. Never delete that topic, or the
  connector must be recreated with a new snapshot.

**Restarting from offsets.**
- The connector's offsets live in `_cdc-connect-offsets` under the connector name.
  `cdcctl offsets <name>` shows them. `cdcctl stop` then `cdcctl reset-offsets` forces a
  new snapshot.
- Gotcha: Connect keeps the offsets of a *deleted* connector. Re-creating it with the
  same name resumes from a slot position that may be gone ("no longer available on the
  server"). Reset the offsets before re-creating it. The integration tests do this
  (create STOPPED, delete offsets, resume).
- The applier needs no reset. It resumes at the offset stored in the table, whatever the
  consumer group says, also after a restore (see [failure scenarios](#failure-scenarios-and-recovery)).
- `--reset-offsets earliest` reads the topic again for the **change log**. What the table
  already has goes to the change log only and is never merged a second time. Without a
  change log there is nothing to read again. A table without offsets, because it is new or
  was moved away, gets the whole topic.

**Ordering and delivery.** Order is guaranteed per key: Debezium partitions by key and
the applier keeps the latest event per key by source position. Delivery from Debezium is
at-least-once. Duplicates and replays are harmless because of the position guard and the
offsets stored in the table. One applier per job (manual partition assignment, single
writer per table).

**Topic compaction.** Data topics use `cleanup.policy=delete` with 7 days of retention.
They are a buffer, not the source of truth: silver is. Do not switch them to `compact`
unless you also keep tombstones long enough (`delete.retention.ms`) for every consumer.
The Connect internal topics are compacted (`_cdc-connect-*`); the schema history topic is
infinite and delete-only.

## Monitoring

| What | Where | Alert when |
|------|-------|-----------|
| Connector/task state | `cdcctl check` (exit 1 unless all RUNNING), `GET /connectors?expand=status` | not RUNNING for > 5 min (`check --restart-failed` restarts failed tasks) |
| Postgres slot lag | `pg_replication_slots`: `pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)` | > 1 GB or growing for 30 min |
| Slot active | `pg_replication_slots.active` | false for > 5 min |
| MySQL binlog | `SHOW BINARY LOGS`, connector JMX `MilliSecondsBehindSource` | lag > 60 s |
| Applier behind its topics | `cdc_applier_lag_seconds`, `cdc_applier_lag_messages` ([CDC_SPEC.md](CDC_SPEC.md#1-invocation)), or `kafka-consumer-groups.sh --describe --group <group_id>` | > 5 min |
| Applier freshness | result line / logs: `max_lag_ms` (source commit → applied) | > SLA |
| Applier exit | Deployment restarts / Airflow task failures | exit 1 twice in a row |
| Delta file count | `--maintenance` result (`files_removed`), table history | small files keep growing (maintenance not running) |
| Change log file count | `--maintenance` result (`changelog.days`, `changelog.files_removed`) | a closed day still has `part-00000-*` files (maintenance not running) |

In Kubernetes the [observability chart](../k8s/charts/observability/README.md) watches the
connectors, the applier and the slot, and its [runbook](../k8s/charts/observability/RUNBOOK.md)
says what to do first for each alert. The connector numbers come from Debezium's JMX metrics
through the Prometheus JMX exporter in the Connect pod (`connect.metrics.enabled` in the kafka
chart). Kafka UI (`--profile ui`, :18080) shows topics, groups and connectors locally.

## Latency and throughput tuning

Measured locally (single-node Kafka, `max_batch_seconds: 0.2`, continuous mode), from the
source commit to the row being visible in Delta:
**Postgres p50 488 ms / max 568 ms, MySQL p50 350 ms / max 565 ms** (8 samples each).

| Knob | Where | Effect |
|------|-------|--------|
| `apply.max_batch_seconds` | job | the main latency knob (default 5 s). Lower means fresher data but more Delta commits and small files, also one change log file per batch; run maintenance more often |
| `apply.max_batch_messages` | job | upper bound per commit (memory: about 2-3× the batch size in JSON) |
| `poll.interval.ms`, `max.batch.size`, `max.queue.size` | connector (`POLL_INTERVAL_MS`, ...) | Debezium's own batching (100 ms by default here) |
| `TOPIC_PARTITIONS` | connector | more partitions give the applier more parallel fetches; order is still per key |
| `maintenance.optimize_every` / `strategy: zorder` | job | compaction of small files; z-order by PK speeds up MERGE file pruning on big tables |
| `target.partition_by` | job | only for very large tables, with a column of the primary key: MERGE then skips the other partitions. A column outside the key works too, but MERGE has to look for the keys in every partition, as in a table without partitions; usually leave empty |
| `--once` interval | Airflow | `*/5 * * * *` gives ~5 min freshness with no long-running pod |
| `snapshot.fetch.size`, `incremental.snapshot.chunk.size` | connector | snapshot speed vs source load |

A MERGE reads the files that contain the batch's keys. Keep tables compacted, and prefer
a few big batches over many tiny ones when latency allows it.

## Failure scenarios and recovery

| Scenario | What happens | Recovery |
|----------|--------------|----------|
| Applier crashes after the Delta commit, before the Kafka commit | on restart it seeks to the table offset + 1; nothing is applied twice (tested) | none |
| Applier down for hours | Kafka retains 7 days; on restart it catches up in large batches | none, if the outage is shorter than the retention |
| Applier down longer than the retention | offsets fall off the topic; the applier warns which messages are gone and goes on with the oldest one that is left, so changes are lost | incremental snapshot of the tables (`cdcctl signal-sql`); rows that were deleted in the gap stay: rebuild the table to lose them |
| Table restored to an older version (Delta `RESTORE`) or copied back from a backup | the applier goes on from the offset of that older table, so the topic brings the later changes back. A change log gets those messages a second time | stop the applier during the restore. If it warns that messages left the topic: a new snapshot. If it stops with `RestoredTableError`, the message says which case it is: restored while the applier ran (start it again), or the log of the older version is gone (rebuild the table). With `auto_offset_reset: latest` and a backup without any offset of a partition, the applier goes on from the group offset there and warns `messages A..B are not applied`: run once with `--reset-offsets earliest` |
| Consumer group reset or deleted | nothing: the table decides where to go on | none |
| Table moved away or deleted, same group | the table starts empty at the group's offset; the applier warns which messages it leaves out | one run with `--reset-offsets earliest` applies what the topic still has; an incremental snapshot brings the older rows |
| Connect / connector task fails | the slot or binlog keeps the changes; WAL/binlog grows | fix the cause, `cdcctl restart <name>` or `check --restart-failed` |
| Topic deleted and recreated | Kafka offsets restart at 0 but the table holds higher offsets, so the new messages are skipped | move the table away (or delete its `_delta_log` txn by rebuilding it) and resnapshot; or create the topic under a new name |
| Slot dropped / binlog purged / Postgres PITR / MySQL `RESET MASTER` / failover to a replica | positions restart lower than those stored, so the position guard **skips** changes to rows already seen | stop the connector, reset its offsets, rebuild the target tables (or run with `position_guard: false` during the resnapshot, then switch it back) |
| Schema change that cannot be applied | exit 1 with `SchemaChangeError`; the offsets do not move | see "Schema changes" |
| `--maintenance` stops while it merges a change log (timeout, crash) | some events are in a merged file and still in their small files; none is missing | none: the next run goes on from there |
| A reader of the change log is at work while a day is merged | it can find that a file is gone, and fails | run it again |
| Two `--maintenance` runs at the same time | one can fail because the other deleted the small files first; events can stay in two merged files, none is missing | run one at a time; readers remove repeats anyway |
| Two appliers on the same table | concurrent commits are retried, but ordering across writers is not guaranteed | never: one job per table set |
| Hard delete followed by a re-emitted old event (connector restart re-sends before the delete) | a row can come back until the delete is re-sent; the guard cannot compare with a row that no longer exists | use `delete_mode: soft` for tables where this matters (the tombstone row keeps its position) |

### Rows that an older version left wrong

Earlier versions of the applier could leave old rows or rounded numbers in a table in three
cases. The applier does not do it any more, but it does not look for such rows either. Compare
the rows that these queries find with the source; the examples are in DuckDB.

| Case | Which rows | Repair |
|------|-----------|--------|
| `--reset-offsets earliest` was used after an incremental snapshot | rows that the snapshot read and that changed or were deleted later: they show the old value, or are back. All of them have `_cdc_op = 'r'` and a position that ends in `~`, but most rows that look so are right | rebuild |
| `target.partition_by` names a column outside the primary key | a key that is there more than once; and rows that the source deleted | rebuild |
| a decimal of more than 28 digits | numbers that used more than 28 digits: the last ones are wrong, or zero | snapshot; rebuild when the column is part of the primary key |

```sql
-- 1. Candidates in the table; with a change log, the second query says which ones were read twice.
SELECT * FROM delta_scan('s3://lake/silver/sales/orders') WHERE _cdc_op = 'r' AND _cdc_position LIKE '%~';
SELECT _partition, _offset, any_value("key") AS "key"
FROM read_parquet('s3://lake/bronze/cdc/sales/orders/*/*.parquet') WHERE op = 'r'
GROUP BY _partition, _offset HAVING count(DISTINCT position) > 1;

-- 2. More than one row for a key (`id` stands for the primary key).
SELECT id, count(*) FROM delta_scan('s3://lake/silver/sales/orders') GROUP BY id HAVING count(*) > 1;
```

- **Rebuild**: stop the applier, move the table's folder away, start the applier again and ask for an
  incremental snapshot of the table (`cdcctl signal-sql`, see
  [the runbook](docs/runbook.md#resnapshot-a-table-incremental-no-locks)). The table is complete when
  the snapshot has ended. This also removes the rows that the source no longer has.
- **Snapshot**: ask for the same incremental snapshot, without moving the table. It writes every row
  that the source has again, and removes none. Run the applier with `apply.position_guard: false` until
  the snapshot has ended, then take it out: the guard leaves a row alone when its position is that of the
  last change before the snapshot.

## Airflow integration

Connectors are not run by Airflow. The applier can be (instead of a Deployment), with the generic `kubernetes_pod`
operator of the DAG factory. The two pipelines of this repository are
[cdc_apply.yaml](../airflow/dags/domains/commerce/cdc_apply.yaml) and
[cdc_maintenance.yaml](../airflow/dags/domains/commerce/cdc_maintenance.yaml). They are created paused, and take their
job files from the ConfigMap of the `cdc-applier` chart. A third one,
[live_checks.yaml](../airflow/dags/domains/commerce/live_checks.yaml), checks two of the tables ([quality/](../quality/README.md)). The example below is a made-up domain with its job in the
YAML.

```yaml
# airflow/dags/domains/sales/cdc_commerce.yaml
description: Apply CDC changes of the commerce database to silver every 5 minutes
schedule: "*/5 * * * *"
max_active_runs: 1                    # never two appliers on the same tables
catchup: false
tasks:
  - task_id: apply_changes
    operator: kubernetes_pod
    image: cdc-applier:dev
    arguments: ["--job-json", '{"version": 1, "source": {"connector": "postgres"},
      "kafka": {"bootstrap_servers": "kafka.kafka.svc:9092", "group_id": "cdc-applier-sales-commerce"},
      "tables": [{"name": "orders", "topic": "cdc.sales.commerce_pg.sales.orders",
                  "target": {"path": "s3://lake/silver/sales/orders"},
                  "changelog": {"path": "s3://lake/bronze/cdc/sales/orders"}}]}',
      "--once"]
    service_account_name: cdc-applier  # IRSA in the cloud; locally add: secrets: [{secret: lake-s3}]
    resources:
      requests: {cpu: 500m, memory: 512Mi}
      limits: {memory: 1Gi}
    execution_timeout: 15m
    retries: 2
    retry_delay: 1m

# airflow/dags/domains/sales/cdc_commerce_maintenance.yaml
description: Compact and vacuum the CDC silver tables of commerce
schedule: "17 3 * * *"
max_active_runs: 1
tasks:
  - task_id: maintain
    operator: kubernetes_pod
    image: cdc-applier:dev
    arguments: ["--job", "/jobs/sales_commerce_pg.yaml", "--maintenance"]
    volumes: [{name: jobs, pvc: cdc-jobs, mount_path: /jobs, read_only: true}]
    resources:
      requests: {cpu: "1", memory: 1Gi}
      limits: {memory: 2Gi}
    execution_timeout: 1h
```

If the applier runs as a Deployment (continuous), it already compacts and vacuums the Delta tables on its
`maintenance.*_every` schedule. It does not merge the change logs, because that would hold up the changes:
a job with a `changelog` needs the separate `--maintenance` task every night, as heavy jobs (z-order) do. Do not run `--once` while a continuous applier serves
the same tables. A `--maintenance` run at the same time as the applier is safe: Delta
retries the conflicting commit, and of a change log it only merges the days that are over.
The first run on an old change log can take longer than the task may; what it merged stays, and the
next run goes on from there.

## Deployment requirements

**Images** (registry-agnostic, built by `make image IMAGE_REGISTRY=… IMAGE_TAG=…`):

| Image | Base | Contents | Runs as |
|-------|------|----------|---------|
| `cdc-connect` | `apache/kafka:4.4.0` (Docker Hub, Java 25) | Debezium 3.8.0.Final Postgres + MySQL plugins (sha256-pinned), env-driven entrypoint | uid 1000 (`appuser`) |
| `cdc-connect-strimzi` | `quay.io/strimzi/kafka` | the same plugins, for the Strimzi operator of the `kafka` chart; no entrypoint of ours | uid 1001 |
| `cdc-applier` | `python:3.12-slim` | `cdc-applier` CLI (deltalake 1.x, confluent-kafka 2.x, pyarrow), locked with uv | uid 10001 |

`quay.io` (the usual Debezium image registry) is unreachable from this build
environment, so Connect is built from the Apache Kafka image plus the Maven Central
plugin archives. The result is equivalent and needs only Docker Hub and Maven Central.
The Strimzi operator needs its own Kafka image as base: give it `cdc-connect-strimzi` as
`KafkaConnect.spec.image`, or the same plugins in `spec.build`.

**Kafka Connect (`cdc-connect`)** (long-running; a Deployment/StatefulSet or Strimzi `KafkaConnect`):

| | |
|-|-|
| Env | `CONNECT_BOOTSTRAP_SERVERS` (required), `CONNECT_GROUP_ID` (default `cdc-connect`), `CONNECT_CONFIG/OFFSET/STATUS_STORAGE_TOPIC` (defaults `_cdc-connect-configs/-offsets/-status`), `CONNECT_REST_ADVERTISED_HOST_NAME`, `CONNECT_LISTENERS`; any worker property as `CONNECT_<PROP>` (`.`→`_`, `_`→`__`, `-`→`___`); `KAFKA_HEAP_OPTS` (default `-Xms256m -Xmx512m`) |
| Secrets (env) | `CDC_PG_PASSWORD`, `CDC_MYSQL_PASSWORD`; any `CDC_*` var can be referenced from a connector config as `${env:CDC_…}`; files via `${file:/path:key}`; Kafka SASL as `CONNECT_SASL_JAAS_CONFIG`, … |
| Ports | 8083 REST (internal only, no auth: put it behind a NetworkPolicy) |
| CPU / memory | request 500m / 1 GiB, limit 2 GiB; heap ≤ 50% of the limit. Snapshots are the peak |
| Replicas | 1 per Connect cluster is enough for a handful of connectors (`tasks.max=1` per Debezium connector); 2 for failover |
| Network out | Kafka brokers; each source DB on 5432 / 3306 |

**Kafka topics and ACLs** (the broker has `auto.create.topics.enable=false`; Connect
creates the data topics via `topic.creation.*`):

| Topic | Created by | Config | Connect principal | Applier principal |
|-------|-----------|--------|-------------------|-------------------|
| `_cdc-connect-configs` / `-offsets` / `-status` | Connect worker | compact, RF 3 in prod | Read, Write, Describe, Create | none |
| `cdc.<domain>.<source>.*` (data) | connector | delete, 7 d, lz4 | Write, Describe, Create | Read, Describe |
| `__debezium-heartbeat.cdc.<domain>.<source>` | connector | delete, 1 d | Write, Create | none |
| `_cdc-schema-history.<domain>.<source>` (MySQL) | connector | 1 partition, infinite retention, delete | Read, Write, Describe, Create | none |
| groups `cdc-connect`, `<schema-history consumer>` | | | Read | |
| group `<job kafka.group_id>` | | | | Read, Describe (commits offsets) |

Connect also needs cluster `Describe` and `DescribeConfigs`, and `IdempotentWrite` if
idempotence is enabled.

**Connector templates.** `connectors/templates/{postgres,mysql}.json` with variables
documented in `*.defaults.env`. One `instances/<domain>/<name>.env` per source database.
- Required for Postgres: `DOMAIN`, `SOURCE_NAME`, `DB_HOST`, `DB_NAME`, `DB_USER`,
  `TABLE_INCLUDE_LIST`.
- Required for MySQL: those plus `SERVER_ID` (unique per cluster),
  `DATABASE_INCLUDE_LIST`, `KAFKA_BOOTSTRAP_SERVERS` (for the schema history). MySQL
  does not need `DB_NAME`.
- Common options: `DB_PORT`, `DB_PASSWORD` (default `${env:CDC_*_PASSWORD}`),
  `SNAPSHOT_MODE`, `PUBLICATION_AUTOCREATE_MODE`, `HEARTBEAT_INTERVAL_MS`,
  `TOPIC_PARTITIONS`, `TOPIC_RETENTION_MS`. Any `config.<property>=value` line
  overrides a connector property.
- `cdcctl render <instance>` prints `{"name": …, "config": {…}}`: POST `config` to
  `PUT /connectors/<name>/config`, or put it under a Strimzi `KafkaConnector`
  (`metadata.name: <name>`, `spec.class: config["connector.class"]`, `spec.tasksMax: 1`,
  `spec.config`: the rest). Secrets stay `${env:…}` / `${file:…}` references, resolved
  in the worker.

**Source databases** (one-time DBA setup: `connectors/sql/postgres_setup.sql`, `mysql_setup.sql`):

| | Postgres | MySQL |
|-|----------|-------|
| Server | `wal_level=logical`, `max_replication_slots`/`max_wal_senders` +1 per connector, `max_slot_wal_keep_size` (e.g. 50GB) | `binlog_format=ROW`, `binlog_row_image=FULL`, `gtid_mode=ON`, `enforce_gtid_consistency=ON`, `binlog_expire_logs_seconds` ≥ 7 d, unique `server_id` |
| User | `LOGIN REPLICATION` (RDS: `rds_replication`), `CONNECT` on the DB, `USAGE` on schemas, `SELECT` on captured tables; owner of the tables for `PUBLICATION_AUTOCREATE_MODE=filtered`, otherwise the DBA creates the publication (`disabled`) | `SELECT, RELOAD, SHOW DATABASES, LOCK TABLES, REPLICATION SLAVE, REPLICATION CLIENT` on `*.*` |
| Tables | a primary key (or `REPLICA IDENTITY FULL`); `REPLICA IDENTITY FULL` only if you need full before-images | a primary key |
| Extra | signal table `public.debezium_signal` and heartbeat table `public.debezium_heartbeat` (SELECT, INSERT, UPDATE, DELETE for the user) | signal table `<db>.debezium_signal` (INSERT, UPDATE, DELETE) |

**Applier (`cdc-applier`)**:

| | |
|-|-|
| Modes | **long-running** Deployment (`--job /jobs/x.yaml`, `replicas: 1`, `strategy: Recreate`, SIGTERM → finishes the batch, `terminationGracePeriodSeconds: 60`), or **`--once`** pod from Airflow (`max_active_runs: 1`). `--maintenance` as a nightly pod |
| Args | `--job <file>` (ConfigMap mount) or `--job-json '<json>'` |
| Env | `CDC_APPLIER_LOG_LEVEL`; `CDC_APPLIER_METRICS_PORT` (Prometheus metrics, off by default); S3: `AWS_REGION`, plus `AWS_ENDPOINT_URL_S3`, `AWS_ALLOW_HTTP` and `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` for MinIO, or nothing extra with IRSA (`AWS_ROLE_ARN` + `AWS_WEB_IDENTITY_TOKEN_FILE` are injected); Kafka SASL: the env vars named in `kafka.sasl_*_env` |
| Secrets | S3 keys (MinIO only), Kafka SASL user/password; none in the image or the job |
| Ports | none, or the metrics port when it is set (9108 in the chart) |
| CPU / memory | request 250m / 512 MiB, limit 1 GiB with the default `max_batch_messages: 10000`; MERGE of large tables and `--maintenance` with z-order: 2 GiB |
| Disk | none (temp only); `readOnlyRootFilesystem` works with an `emptyDir` on `/tmp` |
| S3 IAM | on `arn:aws:s3:::<bucket>/silver/<domain>/*` and `…/bronze/cdc/<domain>/*`: `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` (vacuum, log cleanup, merge of the change log); on the bucket: `s3:ListBucket` (with prefix conditions); `s3:AbortMultipartUpload` for large files |
| Network out | Kafka brokers, S3 endpoint |

## Limitations

- Kafka auth: PLAINTEXT, SSL, SASL PLAIN/SCRAM. AWS MSK IAM auth is not supported (use SCRAM on MSK).
- One applier per job; parallelism is by splitting the tables over jobs.
- MySQL does not write the rows that `ON DELETE CASCADE` removes to its binlog, so CDC never sees those deletes.
  Delete the child rows with a statement of their own, first. PostgreSQL does send them.
- A batch in which a column changes from a decimal to a float, or the other way, reads the decimals of that
  batch as floats: they keep about 15 digits.
- Positions are not comparable across a source failover, PITR or binlog reset (see the failure table).
- The change log is at-least-once; silver is exactly-once.
- The change log of today has one file per batch until the maintenance of the next night. It has no expiry date.
- Debezium JSON with schemas is verbose. Avro or Protobuf with a schema registry would be
  smaller, but needs a registry and a decoder in the applier (not implemented).
