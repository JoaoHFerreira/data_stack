# Runbook

Procedures for operating the CDC pipeline. `cdcctl` is `python3 connectors/cdcctl.py`,
with `CONNECT_URL` set (e.g. `http://localhost:18083`, or a port-forward to the Connect
service on 8083). Every command exits 0 on success, 1 on failure and 2 on bad usage.

## Add a source database

1. DBA: run `connectors/sql/postgres_setup.sql` or `mysql_setup.sql`, adapted to the
   database, schemas and tables. Check the server settings listed at the top of the file.
2. Create `connectors/instances/<domain>/<source>.env` (copy an existing one; the
   variables are documented in `connectors/templates/*.defaults.env`). For MySQL pick a
   `SERVER_ID` that is unique in the replication topology.
3. Put the password in the Connect worker's env (`CDC_PG_PASSWORD` / `CDC_MYSQL_PASSWORD`,
   or a new `CDC_<NAME>` var referenced as `DB_PASSWORD=${env:CDC_<NAME>}`), then restart
   the worker.
4. `cdcctl validate <file>` → `cdcctl apply --wait 120 <file>` → `cdcctl check`.
5. Write an applier job (`applier/examples/*.yaml`), validate it with `cdc-applier --job x.yaml --validate`,
   and deploy it (a Deployment, or an Airflow `--once` task).

## Add a table to an existing connector

1. Postgres with a DBA-managed publication: `ALTER PUBLICATION <pub> ADD TABLE s.t;`
2. Add it to `TABLE_INCLUDE_LIST` in the instance file and run `cdcctl apply <file>`.
3. Snapshot only that table: `cdcctl signal-sql <file> --tables s.t` and run the
   printed INSERT on the source.
4. Add the table to the applier job and restart the applier.

## Remove a column

For a column that must not be in the platform, such as personal data that nothing uses. It takes two parts.

**New values** stop with the configuration. Add the column to `config.column.exclude.list` in the instance file, as
`<schema>.<table>.<column>` (MySQL: `<database>.<table>.<column>`), run `make -C k8s sync-connectors`, delete its
definition in `analytics/tables`, and deploy. In a table that exists
already the column stays: old rows keep their value, also when they change, and new rows have none.

**Stored values** go only when the table is built again. This cannot be undone, so the owner of the data decides
first. What is lost:

| Lost for good | Why |
|---|---|
| the rows of a soft-delete table that the source deleted (`_deleted`) | the source does not have them any more |
| the change log of the table | a snapshot has the state of now, not the changes |
| the values themselves, in the lake | that is the goal; the source still has them |

Only the tables that had the column are built again. The others keep their topic and their folder:

1. Stop the applier, and wait until no pod of it runs.
2. Deploy the connector with the new configuration, then stop it: `cdcctl apply <file>`, `cdcctl stop <name>`. With the chart:
   `connectors.state: stopped`, which is one setting for **both** connectors: all eight live tables pause. PostgreSQL keeps its log for a stopped connector, so do not leave it here.
3. Delete the topic of each table (`kafka-topics.sh --delete --topic cdc.<domain>.<source>.<schema>.<table>`): its messages
   hold the values for up to seven days. Not the topics that start with `_`.
4. Delete the folder of each table in silver, and in the change log if it has one (`target.path` and `changelog.path` of the
   job). Look at the paths twice. A bucket with versions keeps the old files for up to 30 days more
   ([terraform](../../terraform/README.md)); to be sooner, delete the old versions of these folders too.
5. Start the connector (`cdcctl resume <name>`; chart: `running`) and wait for `cdcctl check`. Then ask for the rows, as below:
   `cdcctl signal-sql <file> --tables <schema>.<table>[,…]`, and run the SQL on the source.
6. Start the applier. The consumer group stays as it is: Kafka forgot its offsets together with the topic.
7. Compare the number of rows with the source, and check that the column is gone:
   `DeltaTable(path).schema()`.

Backups, exports and queries that somebody saved are not part of this. `test_12_a_removed_column_leaves_no_stored_value`
does steps 1 to 7 on both databases, and searches every file for the old values.
**Not tried yet:** these steps on Kubernetes, and deleting old S3 versions. The test uses a local Kafka, Debezium and lake.

## Resnapshot a table (incremental, no locks)

```bash
cdcctl signal-sql connectors/instances/sales/commerce_pg.env --tables sales.orders
cdcctl signal-sql ... --tables sales.orders --condition "updated_at > now() - interval '1 day'"
```

Run the printed SQL on the source database. Progress shows in the Connect log
(`Incremental snapshot ...`). The applier applies the reads like upserts, and they
never overwrite a newer change.

PostgreSQL: if nothing happens, check that the signal table is in the connector's publication
(`publication.name`; in Kubernetes `dbz_commerce`):

```sql
SELECT schemaname, tablename FROM pg_publication_tables
WHERE pubname = 'dbz_commerce' AND tablename LIKE 'debezium%';
```

Both `debezium_signal` and `debezium_heartbeat` should be listed. If not, for the simulator
run `oltp-sim schema apply --target postgres` (in Kubernetes, `helm upgrade` of `oltp-simulator`
runs it) and check its log for a warning about the table's owner
([oltp_simulator](../../oltp_simulator/README.md#debezium--already-enabled)). For a publication
that a DBA manages, `ALTER PUBLICATION <pub> ADD TABLE public.debezium_signal, public.debezium_heartbeat;`.
Then insert a new signal row (with a new `id`): a row written before is never delivered.

## Full resnapshot of a connector

```bash
cdcctl stop cdc-sales-commerce_pg
cdcctl reset-offsets cdc-sales-commerce_pg
cdcctl resume cdc-sales-commerce_pg       # snapshot.mode=initial runs again
```

The rows are re-read. In hard mode, rows deleted while the connector was stopped stay
in silver. To remove them, rebuild the silver tables first (move them away, then reset
the applier with a new `group_id`).

## Retire a connector

```bash
cdcctl delete cdc-sales-commerce_pg       # prints the SQL to drop the slot
psql ... -c "SELECT pg_drop_replication_slot('cdc_sales_commerce_pg');"
psql ... -c "DROP PUBLICATION IF EXISTS cdc_sales_commerce_pg;"
```

Also reset its offsets before reusing the name. Otherwise a new connector with the same
name resumes from the old positions (`cdcctl reset-offsets` needs the connector to
exist in STOPPED state: create it with `initial_state: STOPPED`, reset, resume).

## Slot lag is growing (Postgres)

```sql
SELECT slot_name, active, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)) AS lag
FROM pg_replication_slots WHERE slot_type = 'logical';
```

- `active = false`: the connector is not running. Run `cdcctl status <name>` and check the
  Connect log, then `cdcctl restart <name>`.
- Active but lagging while the captured tables are quiet: other databases or tables
  are producing WAL. Set `config.heartbeat.action.query` (it updates the heartbeat
  table) and keep `HEARTBEAT_INTERVAL_MS` set.
- Last resort, when the disk is about to fill: drop the slot. You will then need a full
  resnapshot (see above).

## The applier fails

| Log / result `error` | Action |
|----------------------|--------|
| `no broker reachable` | Kafka / network / bootstrap servers |
| `topic(s) not found yet` (warning, `missing_topics` in the result) | connector not deployed or no snapshot yet; continuous mode picks the topic up within 30 s, `--once` skips it and exits 0 |
| `SchemaChangeError` | an incompatible source change: see README "Schema changes" |
| `RestoredTableError` | "while the applier was running": start the applier again. Otherwise the table was restored to a version whose log is gone: rebuild it (README, "Rows that an older version left wrong") |
| `CommitFailedError` after retries | another writer on the table: there must be one applier per table |
| `ChangeLogMergeError` (`--maintenance`) | a merged file does not hold what its small files hold; those were kept. Run it again: it deletes the small files that are merged and merges the others. If it fails again, keep the files and look at the storage |
| `FileNotFoundError` on a `part-00000-*` file (`--maintenance`) | another maintenance run merged that day at the same time: run one at a time, then again |
| S3 `AccessDenied` | IAM policy / IRSA role / MinIO keys (README, Deployment requirements) |
| exit 2 `invalid` | job file: the message names the key path |

The offsets do not move on failure. Fix the cause and restart. Nothing is lost or
applied twice.

## Re-read a topic for the change log

```bash
cdc-applier --job x.yaml --once --reset-offsets earliest
```

The silver table does not get those messages again: they are already applied, and go to the
change log only (`replayed_skipped` in the result). Newer messages are applied as always. Only
use this when the change-log path is empty or deduplicated by `(_topic, _partition, _offset)`,
and not next to a running applier of the same job. A table without a change log is not read again.

## Restore a table to an older version

1. Stop the applier. One that keeps running has read past the messages that the table needs again.
   It stops with `RestoredTableError` when it notices the restore at its next commit.
2. Restore the table (`DeltaTable(path).restore(version)`, or `RESTORE` in Spark), or copy a
   backup of the whole folder back, `_delta_log` included.
3. Start the applier. It logs `restored to version N` and applies again what came after that
   version. `messages A..B left the topic` means that the topic no longer has all of it: ask
   for a snapshot (above).

## Kafka topic lost or recreated

The table's stored offsets are now ahead of the topic. Either:
- move the silver table away (new path), use a new `group_id`, and resnapshot; or
- keep the table, and use a new topic prefix for the connector and a new topic in the job.

## Source failover, PITR, `RESET MASTER`

Positions from the new timeline can be lower than the ones in silver. The position
guard would then ignore real changes. Stop the connector, reset its offsets, rebuild the
silver tables from a new snapshot, and only then resume the applier.

## Local infra

```bash
make infra-up                  # Kafka :19092 + Connect :18083
docker compose -f infra/docker-compose.yml --profile ui up -d kafka-ui   # :18080
docker logs -f cdc-connect
make infra-down                # removes the containers and their volumes
```
