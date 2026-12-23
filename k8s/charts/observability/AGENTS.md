# AGENTS.md — k8s/charts/observability

Wrapper of kube-prometheus-stack (Prometheus operator, Prometheus, Alertmanager, Grafana), trimmed, plus our
exporters, alerts and dashboards. Human docs: [README.md](README.md); per alert: [RUNBOOK.md](RUNBOOK.md).

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/exporters.yaml` — two sql_exporter Deployments with their ConfigMaps, in `airflow` and `cdc`
- `templates/monitors.yaml` — PodMonitors; relabelings give the constant `job`, `instance` and `applier` labels
- `templates/networkpolicy.yaml` — ingress from Prometheus only
- `templates/alerts.yaml` — PrometheusRule, one helper call per alert
- `templates/dashboards.yaml` — ConfigMap `observability-dashboards`
- `templates/NOTES.txt` — post-install summary
- `files/sql-exporter/*.yml` — queries; `files/dashboards/*.json` — Grafana dashboards
- `tests/*_test.yaml` — helm-unittest suites; `tests/alerts.promtool.yaml` — cases for the alert rules

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/observability
k8s/scripts/test-alerts.sh     # only the alert rules
make -C k8s test-queries       # the query on waiting pipelines, on the database of a real Airflow (Docker)
make -C k8s lint
make -C e2e/observability test-integration   # on kind: real targets, dashboards and alerts
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped, resources set.
- An alert has a section with its name in `RUNBOOK.md` and at least one case where it fires and one where it is
  silent. `test-alerts.sh` fails otherwise.
- `cdc.applierJobs` and `cdc.connectors` name what the cdc-applier and kafka charts install by default;
  `test-alerts.sh` compares them. A job or connector that is missing here has no "down" alert.
- Metric names are a contract with `cdc/applier` (`metrics.py`) and `charts/kafka/files/connect-metrics.yml`.
  Use a name only after seeing it in the real output of the component.
- `alerts.for` and `alerts.window` hold every waiting time of 5 and 10 minutes. The rules must stay the same for
  other values: [e2e/observability](../../../e2e/observability/AGENTS.md) shortens them and checks that.
- No receiver and no address in values: they go into a Secret.

## Gotchas

- `PipelineBehindTables` reads `dag_schedule_dataset_reference` and `dataset_event`, not
  `dataset_dag_run_queue`: the queue is emptied when a run is created, so it forgets a failed run, and it gets
  nothing while a pipeline is paused.
- `airflow_dag_unused_tables_seconds` has a series, mostly 0, for every pipeline that is switched on, also one
  with a time. Keep it so: e2e/observability refuses a rule that selects nothing, and no pipeline waits there.
- `absent()` around a function returns no labels. Set the label of the object in the rule, or Alertmanager
  takes two alerts for one.
- A pod in a crash loop answers now and then: `up == 0` with `for` never fires. Use `avg_over_time`.
- `debezium_seconds_behind_source` keeps its last value while the database is quiet, and `debezium_connected` is 0
  during the first copy. Both are handled in the rules and have a case in the tests.
- The state of a *connector* says RUNNING while its task has failed; the rules use the task.
- With `target.name` in its configuration sql_exporter answers 200 while the database is down. Leave it out:
  without it the answer is 500, and the `...DataMissing` alerts work.
- The operator drops a monitor whose scrape timeout is longer than its interval, with no more than an event. The
  schema refuses a `sqlExporter.scrapeInterval` under the 15 seconds of the timeout.
- Helm does not upgrade the CRDs: see "Upgrades" in [k8s/README.md](../../README.md#upgrades).
- The `promtool` in `scripts/install-tools.sh` has the version of the Prometheus this chart installs.
