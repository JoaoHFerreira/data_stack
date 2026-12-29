# cdc/connectors: Debezium connector configs and `cdcctl`

Connectors are deployed once per source database and then monitored. They are not
Airflow tasks. This folder holds what defines them:

```
connectors/
├── cdcctl.py                       # render + manage connectors via the Connect REST API (stdlib only)
├── templates/postgres.json         # Debezium Postgres connector, {{VAR}} placeholders
├── templates/postgres.defaults.env # every variable, documented; empty value = required
├── templates/mysql.json / mysql.defaults.env
├── instances/<domain>/<source>.env # one file per source database: the variables
├── sql/postgres_setup.sql          # one-time DBA setup: role, grants, publication, signal/heartbeat tables
├── sql/mysql_setup.sql             # one-time DBA setup: user, grants, signal table, server settings
└── tests/test_cdcctl.py            # unit tests of the rendering (make test-unit)
```

## Rendering

An instance file sets `TEMPLATE=postgres|mysql` and the variables. `cdcctl render` merges
them over `templates/<t>.defaults.env`, resolves `{{VAR}}` references (cycles and unknown
names are errors), checks that every required variable is set, and substitutes them into
the template. Lines `config.<property>=value` set or override a connector property directly.

```bash
python3 connectors/cdcctl.py render connectors/instances/sales/commerce_pg.env
python3 connectors/cdcctl.py render --set DB_HOST=db.prod.internal connectors/instances/sales/commerce_pg.env
```

The output is `{"name": "...", "config": {...}}`. It can be:
- sent to Connect with `cdcctl apply`, which does `PUT /connectors/<name>/config` and is idempotent;
- turned into a Strimzi `KafkaConnector`: `metadata.name` = name,
  `spec.class` = `config["connector.class"]`, `spec.tasksMax` = 1, `spec.config` = the
  rest of `config`. Requires `strimzi.io/use-connector-resources: "true"` on the
  `KafkaConnect`.

Passwords are never rendered. `DB_PASSWORD` defaults to `${env:CDC_PG_PASSWORD}` /
`${env:CDC_MYSQL_PASSWORD}`, which the Connect worker resolves from its own environment.
`${file:/opt/secrets/db.properties:password}` works too, for mounted secrets.

### Naming (derived defaults)

| Thing | Default |
|-------|---------|
| connector | `cdc-<DOMAIN>-<SOURCE_NAME>` |
| topics | `cdc.<DOMAIN>.<SOURCE_NAME>.<schema>.<table>` (Postgres) / `….<db>.<table>` (MySQL) |
| slot / publication (Postgres) | `cdc_<DOMAIN>_<SOURCE_NAME>` |
| schema history topic (MySQL) | `_cdc-schema-history.<DOMAIN>.<SOURCE_NAME>` |
| heartbeat topic | `__debezium-heartbeat.cdc.<DOMAIN>.<SOURCE_NAME>` |

### Settings fixed by the templates (the applier relies on them)

`JsonConverter` with schemas, `decimal.handling.mode=precise`,
`time.precision.mode=adaptive_time_microseconds`, `tombstones.on.delete=true`,
truncates skipped, source signal channel, `topic.creation.*` (delete policy, 7 days,
lz4), `slot.drop.on.stop=false`, MySQL `bigint.unsigned.handling.mode=precise`,
`include.schema.changes=false`.

## cdcctl

`--url` or `$CONNECT_URL` (default `http://localhost:8083`; the local stack is on `:18083`).
Exit codes: 0 ok, 1 failure, 2 usage / invalid instance.

| Command | Use |
|---------|-----|
| `render INSTANCE…` | print the JSON |
| `validate INSTANCE…` | ask the plugin to validate the config (`PUT /connector-plugins/<class>/config/validate`) |
| `apply INSTANCE… [--dry-run] [--wait SECONDS]` | create or update; `--wait` until RUNNING |
| `list` / `status NAME` | states; `status` shows the stack traces of failed tasks |
| `check [NAME…] [--restart-failed]` | exit 1 unless every connector/task is RUNNING. Use it as a liveness/cron check |
| `restart NAME` / `pause` / `resume` / `stop` | lifecycle |
| `delete NAME` | remove the connector, and print the SQL to drop its replication slot |
| `offsets NAME` / `reset-offsets NAME` | stored source positions; reset forces a new snapshot (connector must be STOPPED) |
| `signal-sql INSTANCE --tables T[,T] [--condition SQL] [--type incremental\|blocking]` | the INSERT that triggers an (incremental) snapshot |
| `plugins` | installed plugins and versions |

## Operational concerns

- **Postgres replication slots keep WAL** until the connector confirms it. A stopped or
  deleted connector without a dropped slot fills the disk. Set `max_slot_wal_keep_size`.
  Monitor the slots (queries at the end of `sql/postgres_setup.sql`). Heartbeats
  (`HEARTBEAT_INTERVAL_MS`, plus `config.heartbeat.action.query` on busy servers with
  quiet tables) keep the slot advancing.
- **Publication**: `PUBLICATION_AUTOCREATE_MODE=filtered` makes Debezium manage it, which
  needs table ownership. `disabled` (used by `commerce_pg.env`) leaves it to the DBA.
  When you add a table, also run `ALTER PUBLICATION … ADD TABLE`.
- **Replica identity**: the default (PK) is enough for the applier. Use `FULL` only if
  consumers need complete before-images; it costs WAL volume.
- **MySQL**: `SERVER_ID` must be unique among replicas and binlog clients. Binlog
  retention must outlast connector outages. The schema history topic must never be
  deleted or compacted.
- **Snapshots**: `SNAPSHOT_MODE=initial` runs once per connector (offsets stored in
  `_cdc-connect-offsets`). Resnapshot one table without locks with `signal-sql`
  (incremental). A full resnapshot is `stop` → `reset-offsets` → `resume`.
- **Re-creating a connector with the same name** resumes from the old offsets, which
  Connect keeps after delete. Reset them (create the connector STOPPED, `reset-offsets`,
  `resume`) when the old position is gone.
- **Columns that stay in the source**: `config.column.exclude.list` in the instance file. Personal columns that nothing
  uses never reach Kafka. A name with a mistake leaves out nothing and gives no error; `make -C analytics test-unit` finds it.
  Values that are stored already: [runbook](../docs/runbook.md#remove-a-column).
- **Topic partitions**: `TOPIC_PARTITIONS=1` by default. More partitions give more
  applier parallelism. Order stays per key, because Debezium partitions by key.

See [../docs/runbook.md](../docs/runbook.md) for step-by-step procedures.
