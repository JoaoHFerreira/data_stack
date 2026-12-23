# observability chart

Prometheus, Alertmanager and Grafana for the platform, with alerts and two dashboards for pipelines and
CDC. It wraps [kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack)
and switches off what we do not use. Why this one and not another, and what is left to build:
[docs/detailed-todo/observability.md](../../../docs/detailed-todo/observability.md).

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md#13-metrics).

> **Nobody is notified until you say where.** With the default values alerts are visible in the
> Alertmanager and Grafana pages only: see [Send the alerts somewhere](#send-the-alerts-somewhere).

## Alerts

What to do for each one: [RUNBOOK.md](RUNBOOK.md).

| Question | Alerts |
|---|---|
| Did a pipeline fail? | `PipelineFailed` |
| Is a pipeline late? | `PipelineLate` |
| Does a pipeline that waits for tables not use them? | `PipelineBehindTables` |
| Is CDC behind or stopped? | `CdcApplierBehind`, `CdcApplierDown`, `CdcConnectorBehind`, `CdcConnectorDown` |
| Does the replication slot fill the disk of the source database? | `ReplicationSlotGrowing` |
| Can we still see all this? | `PipelineDataMissing`, `ReplicationSlotDataMissing` |

## Install

Install it last. The appliers and the connectors serve metrics only when they are told to:

```bash
C=k8s/charts
helm upgrade kafka $C/kafka -n cdc --reuse-values --set connect.metrics.enabled=true
helm upgrade cdc-applier $C/cdc-applier -n cdc --reuse-values --set metrics.enabled=true
helm install observability $C/observability -n observability -f $C/observability/values-local.yaml --wait
```

Without Kafka and the applier add `--set cdc.enabled=false`; without Airflow `--set pipelines.enabled=false`.
Otherwise their alerts fire, because what they watch is not there. Terraform sets all of these switches
itself: `releases = {observability = true}` in the [platform module](../../../terraform/modules/platform/README.md).

Open Grafana on <http://localhost:3001>. The user is `admin`; the password is made at install time:

```bash
kubectl -n observability get secret grafana -o jsonpath='{.data.admin-password}' | base64 -d
kubectl -n observability port-forward svc/grafana 3001:80
```

The dashboards are "Pipelines" and "CDC", in the folder "Data stack". They are files of this chart: a change
made in the browser is not kept.

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind: history is lost with the pod), [values-aws.yaml](values-aws.yaml) (EKS: history and silences on EBS
volumes), [values.schema.json](values.schema.json) (unknown top-level keys are rejected). How long the alerts wait
is in `alerts.for` and `alerts.window`.

## Send the alerts somewhere

The address of a chat or pager is a secret, so the Alertmanager configuration goes into a Secret and never into
Git. Write [the configuration](https://prometheus.io/docs/alerting/latest/configuration/) to a file outside the
repository, for example for Slack:

```yaml
route: {receiver: team, group_by: [alertname], repeat_interval: 12h}
receivers:
  - name: team
    slack_configs:
      - api_url: "<the webhook address>"
        channel: "#data-alerts"
        send_resolved: true
        title: "{{ .CommonLabels.alertname }} ({{ .Status }})"
        text: "{{ range .Alerts }}{{ .Annotations.summary }}\n{{ .Annotations.runbook_url }}\n{{ end }}"
```

Create the Secret, delete the file, and point the chart to it:

```bash
kubectl -n observability create secret generic alertmanager-config --from-file=alertmanager.yaml=/path/to/file
helm upgrade observability k8s/charts/observability -n observability --reuse-values \
  --set kube-prometheus-stack.alertmanager.alertmanagerSpec.useExistingSecret=true \
  --set kube-prometheus-stack.alertmanager.alertmanagerSpec.configSecret=alertmanager-config
```

With Terraform the two values go into `release_overrides.observability`.

## Where the numbers come from

| Source | Read from | Port |
|---|---|---|
| pipelines | the Airflow database, with SQL ([airflow-exporter.yml](files/sql-exporter/airflow-exporter.yml)) | 9399 |
| replication slot | `pg_replication_slots` of the commerce database ([replication-slot-exporter.yml](files/sql-exporter/replication-slot-exporter.yml)) | 9399 |
| applier | its own page (chart `cdc-applier`, `metrics.enabled`) | 9108 |
| connectors | JMX exporter in the Connect pods (chart `kafka`, `connect.metrics.enabled`) | 9404 |

## Limits

- It runs in the cluster it watches: when the cluster is gone, so are the alerts.
- A MySQL connector that is connected but reads nothing looks like a quiet database. For PostgreSQL the
  replication slot gives it away.
- The Airflow tables are not a public interface. Check the queries when Airflow is upgraded.
- A pipeline whose file was deleted counts as late until it is paused or deleted in Airflow.
- A pipeline that waits for tables has no next run, so `PipelineLate` cannot see that it does not start.
  `PipelineBehindTables` does: it counts from the moment the last of its tables was written, and waits
  `pipelines.lateAfterSeconds` too. A paused pipeline is left out, like in the other alerts, unless it never ran:
  then nobody switched it on. So a new pipeline that stays paused alerts after its tables were written.
- Not included: logs, traces, metrics of nodes and pods, storage for more than 15 days.

## Templates

- `templates/exporters.yaml`: the two SQL exporters, each in the namespace of the Secret it reads
- `templates/monitors.yaml`: what Prometheus reads (PodMonitors)
- `templates/networkpolicy.yaml`: lets Prometheus reach the exporters and the applier
- `templates/alerts.yaml`: the alert rules
- `templates/dashboards.yaml`: `files/dashboards/*.json` as a ConfigMap

## Tests

```bash
make -C k8s test-unit     # helm-unittest suites, then the alert rules with promtool (scripts/test-alerts.sh)
make -C k8s lint          # helm lint --strict + kubeconform for the three values files
make -C k8s template CHART=observability VALUES=local
```

[tests/alerts.promtool.yaml](tests/alerts.promtool.yaml) plays a bad and a good case for every alert.
The query behind `PipelineBehindTables` runs against the database of a real Airflow in
`make -C k8s test-queries` (Docker), a part of `make -C k8s test-integration`.
[e2e/observability](../../../e2e/observability/README.md) installs the chart on kind next to Airflow and CDC, breaks
a pipeline, an applier and a connector, and waits until their alerts arrive and end.
