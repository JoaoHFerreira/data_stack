# Observability: somebody notices when the platform breaks

**Status: the metrics, the alerts and the dashboards are built and tested on kind; the [steps](#steps) say what is left.** The
alerts reach nobody until the owner says where they go ([question 4](../QUESTIONS.md#needs-some-thought)).

Before this work nobody was told when a pipeline fails, a pipeline is late, CDC falls behind, or the PostgreSQL
replication slot grows until it fills the disk of the source database. This document compares ways
to change that, recommends one and lists the steps.

## Recommendation

**Run Prometheus, Alertmanager and Grafana inside the cluster, from the
[kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack)
chart, on the laptop and on AWS alike, with everything we do not need switched off.**

- The same chart, alerts and dashboards run in both places, so an alert can be tried on a laptop.
- It costs memory and no new bill: about 0.6 GiB, of which Grafana takes more than half.
- Alert rules and dashboards are plain files in open formats. Moving to any other option in the table
  below keeps them.

Switched off: node and Kubernetes metrics, the more than one hundred alerts on them, long-term
storage, and the chart's web hooks. The node exporter would also be refused by our
[Pod Security level](../../k8s/README.md#security-model), because it needs the network of the host.

Plain Prometheus would also do. The larger chart is worth one extra small pod, the operator: alerts and
targets become Kubernetes objects that are checked before they are installed, and Grafana, Alertmanager
and their upgrades come tested together.

### Where each number comes from

| Number | Source chosen | Rejected, and why |
|---|---|---|
| A pipeline failed, is late or does not use new tables | SQL on Airflow's own database, with [sql_exporter](https://github.com/burningalchemist/sql_exporter) (MIT), read-only | **statsd** and **OpenTelemetry**: [the same events](https://github.com/apache/airflow/blob/2.11.0/docs/apache-airflow/administration-and-deployment/logging-monitoring/metrics.rst) in two formats. Nothing is sent when a pipeline does *not* run, or when the scheduler is dead, so "late" cannot be seen. Counters are lost when the exporter restarts. OpenTelemetry also needs a collector |
| Connectors run, and how far behind they are | [JMX exporter](https://github.com/prometheus/jmx_exporter) (Apache-2.0), already inside the Strimzi image | Strimzi's own metrics reporter: it shows Kafka's numbers, not Debezium's |
| The applier is behind | a small metrics page in `cdc-applier` itself | Strimzi's Kafka Exporter: one more pod, counts messages and not seconds, and does not cover Amazon MSK |
| Size of the replication slot | SQL again, with the same exporter | [postgres_exporter](https://github.com/prometheus-community/postgres_exporter): one more image, and its support for own queries is being removed; it recommends sql_exporter |

The price of reading Airflow's database: its tables are not a public interface. The Airflow version is
pinned, and an upgrade has to check these queries.

## Comparison

Prices are for `us-east-1`, read on 2026-12-22 for about 500 metric series read every 30 seconds
(the first version needs fewer). They leave out tax and the engineer's time.

| | In the cluster: **kube-prometheus-stack, trimmed** | In the cluster: plain Prometheus, or VictoriaMetrics | Amazon Managed Prometheus and Grafana | CloudWatch | Grafana Cloud |
|---|---|---|---|---|---|
| **Memory on a laptop** | about 0.6 GiB, measured without the operator: Grafana 380 MiB, Prometheus 80, Alertmanager 30, two exporters 30 each | the same: VictoriaMetrics used 66 MiB where Prometheus used 82; Grafana stays | does not run on a laptop | does not run on a laptop | an agent only |
| **AWS, per month** | about 6 USD: 0.7 GiB of nodes that already run, and 11 GiB of disk | about 6 USD | samples fit the [free tier](https://aws.amazon.com/prometheus/pricing/) or cost a few USD; about 29 USD for the managed collector; [9 USD per editor, 5 per viewer](https://aws.amazon.com/grafana/pricing/) | about 150 USD at [0.30 per custom metric](https://aws.amazon.com/cloudwatch/pricing/); less with its newer OpenTelemetry price per GB | 0 in the [free tier](https://grafana.com/products/cloud/free-tier/): 10,000 series, 3 users, 14 days |
| **To operate** | upgrade one chart; its custom resource definitions are upgraded by hand | write and maintain the wiring ourselves | IAM roles and a collector; no servers | IAM roles and an agent | one account and one token |
| **Laptop and AWS alike** | yes | yes | no: a second setup for the laptop | no | yes, but a laptop needs the internet and a token |
| **Licence** | Apache-2.0; Grafana AGPL-3.0, fine for use without changes | Apache-2.0; Grafana as before | paid service | paid service | paid service |
| **Leaving later** | easy: open formats, a few days of history to lose | easy; VictoriaMetrics adds its own query functions | easy for rules and dashboards | hard: its own alarms and dashboards | easy for rules and dashboards |

How the numbers were found:

- **Memory:** the real programs, in the versions of the chart, on Linux, reading real output of
  Airflow, Kafka Connect, the applier and PostgreSQL. Grafana used between 230 MiB (idle) and 380 MiB
  (dashboards open). The operator's image could not be downloaded
  here, so its memory is not measured; the chart gives it at most 192 MiB.
- **Node price:** 8 GiB of [t3.large](https://aws.amazon.com/ec2/instance-types/t3/) is about 61 USD a
  month, so 1 GiB is about 7.6; [gp3 disk](https://aws.amazon.com/ebs/pricing/) is 0.08 USD per GB.
- **Not verified:** the pages of AWS and Grafana could not be opened from the machine that wrote this.
  Their prices were read in the extracts of a search engine. Check them before buying anything.

## Rejected

- **VictoriaMetrics.** It uses less memory when there is a lot of data. We have a few hundred series, and
  there the two are equal. It is the first thing to try if Prometheus grows out of its limit: it reads the
  same targets, rules and dashboards.
- **Amazon Managed Prometheus and Grafana.** Sound, but only half a solution: the laptop needs its own.
  Its Alertmanager [sends only to SNS and PagerDuty](https://docs.aws.amazon.com/prometheus/latest/userguide/AMP-alertmanager-config.html).
  Worth it when history must be kept for months, or when nobody wants to look after a volume.
- **CloudWatch.** Alarms and dashboards in a format that only AWS reads, and the highest price per
  number. It stays the right place for RDS and EKS themselves, whose metrics are already there.
- **Grafana Cloud.** The least work of all, and free at our size. Rejected as the default because pipeline
  and table names would leave the account and every laptop would need a token. If the owner accepts that,
  it is a good second choice, and it also notices when the whole cluster is gone.
- **Only a failure callback in Airflow.** It reports a failed task, but not a pipeline that never started,
  and nothing about CDC.

## Not included

| Left out | Worth adding when |
|---|---|
| Storing logs (Loki, CloudWatch Logs) | somebody has needed the log of a pod that was already gone. Airflow already keeps its task logs in S3 |
| Traces | requests cross several services. Our jobs are single processes that report one result |
| Metrics for longer than 15 days | trends over months matter, for example for cost |
| Memory and CPU of nodes and pods | pods are killed for memory, or the cluster is resized often |
| Freshness and quality of tables | an exporter for the quality results, which are already stored in the lake |
| An alarm for "the cluster itself is gone" | production depends on it: a monitor inside the cluster dies with the cluster |

## Steps

One pull request each.

- [x] The applier says how far behind each table is (`cdc-applier --metrics-port`).
- [x] The connectors say whether they run and how far behind they are (kafka chart).
- [x] Chart [`observability`](../../k8s/charts/observability/README.md): Prometheus, Alertmanager, Grafana, the exporters, the alerts with their tests,
      two dashboards, a runbook, and the switch in Terraform.
- [x] Prove it in a cluster in CI ([e2e/observability](../../e2e/observability/README.md)): install the chart on kind,
      break a pipeline, an applier and a connector, wait for the alerts, repair them.
- [ ] Send the alerts to people. The owner decides where: Slack, e-mail or a pager.
- [ ] An outside check that notices when the cluster or Alertmanager is gone.
- [x] An alert for a pipeline that [waits for tables](../../airflow/README.md#waiting-for-tables) and does not use them.
- [ ] Other alerts on the freshness and quality of tables.
