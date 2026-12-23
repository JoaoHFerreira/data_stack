# What to do when an alert fires

One section per alert. Every alert links to its section here. Times and sizes are defaults; they are
values of the [chart](values.yaml).

Open the pages:

```bash
kubectl -n observability port-forward svc/observability-alertmanager 9093   # what fires now, and silences
kubectl -n observability port-forward svc/grafana 3001:80                   # dashboards "Pipelines" and "CDC"
kubectl -n airflow port-forward svc/airflow-webserver 8080                  # runs and task logs
```

Silence an alert in Alertmanager while you work on it, with an end time. Do not delete the rule.

## PipelineFailed

**Means:** the newest finished run of a pipeline failed, after its retries. The tables it writes keep the
data of the last good run.

1. Open the pipeline in Airflow, then the red task and its log. The last line is the JSON result of the
   job, with the `error`.
2. Correct the cause. "Clear" the failed task to run it again: the jobs can be repeated safely.

The alert ends when a run succeeds. If the pipeline runs once a day, clear the failed run; do not wait.

## PipelineLate

**Means:** a run should have started or finished 2 hours ago. Unlike PipelineFailed, nothing has failed:
something does not run at all.

1. Are *many* pipelines late? Then it is Airflow:
   `kubectl -n airflow get pods`, and the log of the scheduler.
2. Is it one pipeline, with a run that is "running" or "queued"? Look at its pod:
   `kubectl -n data-pipelines get pods`, then `describe` the one that waits. No room in the quota and an
   image that cannot be pulled are the usual causes.
3. No run at all? Airflow cannot read its YAML file: look for "Import Errors" at the top of the DAG list.
4. Was the pipeline removed on purpose? Airflow still knows it. Pause it, or run
   `airflow dags delete <name>` in the scheduler pod.

A pipeline that normally takes longer than 2 hours needs a higher `pipelines.lateAfterSeconds`.

## PipelineBehindTables

**Means:** all the tables that a pipeline [waits for](../../../airflow/README.md#waiting-for-tables) were written
2 hours ago or more, and it has had no successful run since. Its tables are old. While one of its tables is still
missing this alert stays quiet: the alert is the one of the pipeline that writes it.

1. Is the pipeline paused? Then nobody ever switched it on. Unpause it, and see the next step.
2. No run since the tables were written? Airflow forgets what is written while a pipeline is paused, so it waits
   for the next write of **each** table. To build now, trigger a run.
3. Did a run fail? PipelineFailed fires too: follow it.
4. Was the pipeline removed on purpose? Run `airflow dags delete <name>` in the scheduler pod.

The alert is quiet while a run is going on (a run that is stuck is PipelineLate), and ends when a run succeeds.

## PipelineDataMissing

**Means:** for 10 minutes nobody could read the Airflow database, so the three alerts above are blind.

1. `kubectl -n airflow get pods -l app.kubernetes.io/component=airflow-exporter`, then its log.
2. If the pod runs, the database is the problem, and Airflow itself will not work either: check
   `airflow-metadata-db` (kind) or the RDS instance (AWS).
3. "column does not exist" after an Airflow upgrade: adapt the queries in
   [airflow-exporter.yml](files/sql-exporter/airflow-exporter.yml).

## CdcApplierBehind

**Means:** a change has waited in Kafka for more than 5 minutes. Nothing is lost; the table in the lake
is old.

1. Dashboard "CDC", "Changes applied per second". Is it above zero and is "Changes waiting" going down? It
   is catching up after a break or a large load: wait.
2. Zero? Read the log of the applier: `kubectl -n cdc logs deploy/cdc-applier-<job> --tail=100`. Usual
   causes: the lake refuses writes, or another writer works on the same table.
3. Always a little too slow? See
   [latency and throughput](../../../cdc/README.md#latency-and-throughput-tuning).

## CdcApplierDown

**Means:** an applier has not answered for most of the last 10 minutes: it is not there, or it starts and
stops again and again.

1. `kubectl -n cdc get pods -l app.kubernetes.io/name=cdc-applier`, then `logs --previous` of its pod.
2. The error and what to do about it: [the applier fails](../../../cdc/docs/runbook.md#the-applier-fails).
3. The pod runs well and the alert stays? The applier serves no metrics: `metrics.enabled` must be `true` in
   the cdc-applier chart.

Changes wait in Kafka for 7 days. After that they are gone and the tables need a new copy.

## CdcConnectorDown

**Means:** a connector does not run, or it runs and has lost its database. Changes wait in the source
database. **For PostgreSQL this fills its disk: do not leave it for tomorrow.**

1. `kubectl -n cdc get kafkaconnector <name> -o yaml`, at `status`: a failed task shows its error. The
   connector can say `RUNNING` while its task says `FAILED`.
2. Does the database answer, and does the password of `debezium` still work?
3. Is the Connect pod there? `kubectl -n cdc get pods -l strimzi.io/kind=KafkaConnect`.
4. When the cause is gone:
   `kubectl -n cdc annotate kafkaconnector <name> strimzi.io/restart=true`.
5. Every connector alerts, but they work? Connect serves no metrics: `connect.metrics.enabled` must be
   `true` in the kafka chart.

During the first copy of large tables the dashboard shows the database as "Down". That is normal and does
not alert.

## CdcConnectorBehind

**Means:** the connector works, but the changes it reads are more than 5 minutes old.

1. Was there a break or a large load in the source database? Then it is catching up: the line "Source
   database to Kafka" goes down.
2. If it goes up, look at the memory and CPU of the Connect pod: `kubectl -n cdc top pod`.

## ReplicationSlotGrowing

**Means:** PostgreSQL keeps more than 1 GiB of log for the connector, or the log has grown by 100 MiB in an
hour without going down once. **It ends with a full disk and a stopped source database**, or, when the server
has a limit (`max_slot_wal_keep_size`, set in kind), with a lost slot and a new copy of all tables.

1. Is CdcConnectorDown firing too? Repair the connector first; the slot then shrinks by itself.
2. If not, follow [slot lag is growing](../../../cdc/docs/runbook.md#slot-lag-is-growing-postgres).
3. Is the disk nearly full? Dropping the slot frees it at once. The price is a new copy of every table.
   Ask the owner of the source database before.

## ReplicationSlotDataMissing

**Means:** for 10 minutes nobody could read the size of the slot. The slot may be fine, but nobody would see
it grow.

1. `kubectl -n cdc get pods -l app.kubernetes.io/component=replication-slot-exporter`, then its log.
2. Does the commerce database answer? If not, CdcConnectorDown follows; start there.
3. "password authentication failed": the Secret `db-commerce-debezium` and the database disagree. The
   password also must not contain characters that have a meaning in a URL, such as `@` or `/`.
