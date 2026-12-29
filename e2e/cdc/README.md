# End-to-end CDC test

Proves that CDC works in a real cluster, with our Helm charts and the simulator's tables: rows change in
PostgreSQL and MySQL, and silver in MinIO becomes equal to them. The integration tests of
[cdc/](../../cdc/README.md) cover the applier's rules on small tables of their own, without Kubernetes.

```mermaid
flowchart LR
  PG[(PostgreSQL<br/>commerce)] --> KC[Kafka Connect<br/>Debezium]
  MY[(MySQL<br/>operations)] --> KC
  KC --> K[(Kafka<br/>Strimzi)]
  K --> AP[cdc-applier]
  AP --> S[(silver Delta<br/>MinIO)]
  T[cdc-e2e] -. changes rows .-> PG
  T -. changes rows .-> MY
  T -. compares .-> S
```

## Run it

```bash
make -C e2e/cdc lint test-unit      # no cluster
make -C e2e/cdc test-integration    # Docker with about 8 GB of RAM; quay.io must be reachable
KEEP_CLUSTER=1 make -C e2e/cdc test-integration   # keep the cluster to look around
```

| Variable | Default | Meaning |
|---|---|---|
| `KEEP_CLUSTER` | `0` | `1` leaves the kind cluster running and prints its `KUBECONFIG` |
| `KIND_CLUSTER` | `data-stack-cdc-e2e` | name of the cluster |
| `CDC_TIMEOUT` | `300` | seconds a table may take to become equal to its source |
| `CDC_COMMERCE_PORT`, `CDC_OPERATIONS_PORT`, `CDC_LAKE_PORT` | `25432`, `23306`, `29000` | local ports of the forwards to PostgreSQL, MySQL and MinIO; a program that holds one stops the test |
| `DOCKER_BUILD_ARGS` | empty | extra `docker build` flags for the images (replaced in CI by the image cache) |

## Install CDC in another cluster

`scripts/install-cdc.sh` is the part that adds CDC to a kind cluster. It needs `pipeline-runtime`, `minio` and
`oltp-simulator` ([k8s/README.md](../../k8s/README.md), Quickstart), builds and loads the two images, installs
the `kafka` and `cdc-applier` charts, and returns when the connectors run. It can be run again.

```bash
make -C k8s tools deps
KIND_CLUSTER=data-stack e2e/cdc/scripts/install-cdc.sh    # the current kubectl context must be that cluster
```

`scripts/install-observability.sh` adds Prometheus and Grafana after that. It switches on the metrics of the two
charts, installs [observability](../../k8s/charts/observability/README.md) and returns when there is data.

## What it checks

The tables are the ones of the deployed applier's job files, so a table added there is tested too.

1. **Snapshot.** Every table is in silver, equal to its source.
2. **Heartbeat.** Debezium writes its heartbeat row, which keeps the replication slot moving.
3. **Changes.** Each table gets an insert, an update and a delete
   ([changes.py](src/cdc_e2e/changes.py)), and silver becomes equal again. A row deleted from a table with
   `delete_mode: soft` must stay in silver, with `_deleted`.
4. **Reload.** One table is taken out of the publication while its rows change, so silver misses them. The test
   first makes sure that it did. The signal of the
   [runbook](../../cdc/docs/runbook.md), from `cdcctl signal-sql`, must then repair the table, while its
   rows keep changing.
5. **The applier did not restart.** It continues where it stopped, so a crash would not show in the data.
6. **The demo.** The two parts of the [demo](../../docs/demo.md) that need CDC run at the end: a change to an
   order is followed to silver, and the observability chart is installed. Prometheus must have the metrics of the
   applier, the connectors and the replication slot, and Grafana the CDC
   dashboard (the one of the pipelines is only installed together with Airflow).

"Equal" means the same primary keys, each once, and the same value in every column of the source. A column
of the connector's `column.exclude.list` must be in the source and not in silver. Values are
compared after the type changes that the applier documents: UUID and JSON as text, times in UTC.

On failure it prints, in the order the data flows: replication slots, publication and signals, the status of the
Strimzi resources, the end offset of every topic, and the logs of every pod of the `cdc` namespace. The last part
that looks right is just before the problem.

## Limits

One Kafka broker, plain text, on kind. No alert is made to fire. MSK, several brokers, restarts during a write and AWS are not
covered; crashes and replays are covered in [cdc/](../../cdc/README.md#make-targets).

## Deployment requirements

None: this component is a test. It has no image and is never deployed.
