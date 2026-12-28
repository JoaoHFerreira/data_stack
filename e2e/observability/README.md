# End-to-end test of the alerts

Proves that somebody could notice when the platform breaks: on a real cluster, the
[observability chart](../../k8s/charts/observability/README.md) reads every source, shows it, stays silent while all is
well, and an alert arrives when a pipeline, an applier or a connector stops working.

```mermaid
flowchart LR
  I[install CDC, Airflow<br/>and observability] --> H[healthy: everything<br/>is read, shown, silent]
  H --> B[break a pipeline,<br/>an applier, a connector]
  B --> A[exactly three alerts<br/>arrive]
  A --> R[repair all three]
  R --> Q[no alert is left]
```

## Run it

```bash
make -C e2e/observability lint test-unit      # no cluster
make -C e2e/observability test-integration    # Docker with about 10 GB of RAM; quay.io must be reachable
KEEP_CLUSTER=1 make -C e2e/observability test-integration   # keep the cluster to look around
```

| Variable | Default | Meaning |
|---|---|---|
| `KEEP_CLUSTER` | `0` | `1` leaves the kind cluster running and prints its `KUBECONFIG` |
| `KIND_CLUSTER` | `data-stack-observability-e2e` | name of the cluster |
| `RUN_TIMEOUT` | `600` | seconds a pipeline run may take |
| `ALERT_TIMEOUT` | `600` | seconds the alerts may take to arrive, and to end |
| `DOCKER_BUILD_ARGS` | empty | extra `docker build` flags for the images (replaced in CI by the image cache) |

## What it checks

Everything is read through the HTTP APIs of Prometheus, Alertmanager and Grafana, not from the files of the chart.

**While nothing is wrong**, after one good run of the pipeline:

1. **Targets.** The Airflow exporter, the replication slot exporter, Kafka Connect and both appliers are there and
   answer, and Prometheus reads nothing else.
2. **Rules.** Prometheus evaluates every alert rule of the chart, and everything a rule selects exists, with those
   labels. A rule on a name that nobody sends would stay silent for ever.
3. **Dashboards.** "Pipelines" and "CDC" are in the folder "Data stack", and every query of every panel, asked
   through Grafana, returns numbers. No panel is allowed to be empty.
4. **Checks on live tables.** `commerce__live_checks` ends well: it reads the tables while the appliers run, and stores what it found.
5. **Silence.** For a minute no alert fires, and none is about to.

**After breaking three things at once:**

| What is broken | How | The alert that must arrive |
|---|---|---|
| the pipeline `commerce__cdc_maintenance` | a wrong password for the lake; Airflow runs it, and its retry | `PipelineFailed` |
| the applier `sales-commerce` | scaled to zero | `CdcApplierDown` |
| the MySQL connector | stopped | `CdcConnectorDown` |

Exactly these three must reach Alertmanager, about these objects, and be visible in Grafana. Any other alert fails
the test. After the repair and a good run, no alert may be left.

## Shorter waiting

By default an alert waits up to 15 minutes, on purpose. [values-observability.yaml](values-observability.yaml)
shortens the waiting and the intervals between two reads. Before the cluster starts, the test renders the
rules with and without these values and fails if anything but the waiting differs.

## Limits

- Three of the alerts are played here. The others are tested only with
  [promtool](../../k8s/charts/observability/tests/alerts.promtool.yaml); the rule check above shows that what they
  read exists.
- That the default waiting times suit real life is not tested.
- Nothing is sent to anybody: the chart has no receiver until somebody
  [adds one](../../k8s/charts/observability/README.md#send-the-alerts-somewhere).
- One Kafka broker on kind. Volumes for the history, RDS and MSK on AWS are not covered.

## Deployment requirements

None: this component is a test. It has no image and is never deployed.
