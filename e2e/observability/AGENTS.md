# AGENTS.md — e2e/observability/

For AI coding agents. Human docs, with what is checked and why: [README.md](README.md). The other tests on kind:
[batch](../AGENTS.md), [CDC](../cdc/AGENTS.md).

## Layout

```
e2e/observability/
├── Makefile                           # contract targets; test-integration = tools and deps of k8s/, then the script
├── values-observability.yaml          # shorter waiting, on top of the chart's values-local.yaml
├── scripts/kind-observability-e2e.sh  # cluster, charts, break and repair, diagnostics; uses ../scripts/kind-lib.sh
├── src/observability_e2e/
│   ├── apis.py                        # Prometheus, Alertmanager and Grafana over HTTP (standard library)
│   ├── chart.py                       # the targets and dashboards the chart promises, from its files
│   ├── health.py                      # targets, rules, dashboards, silence: each returns what is wrong, or None
│   ├── alerts.py                      # the expected alerts arrived, and no others
│   ├── rules.py                       # the test's values change how long the alerts wait, and nothing else
│   ├── waiting.py                     # repeats a check until it finds no problem
│   └── cli.py                         # observability-e2e same-rules | healthy | fires | quiet
└── tests/unit/                        # the checks on fakes; that the test still matches chart, pipeline and CI
```

## Commands

```bash
make -C e2e/observability lint              # ruff, flake8, mypy, shellcheck
make -C e2e/observability test-unit         # no cluster
make -C e2e/observability test-integration  # kind; not possible in the sandbox (no kind, no quay.io)
```

## Invariants — do not break

1. `values-observability.yaml` only holds durations. A threshold or an expression that is easier to reach would test
   other alerts than the ones people install (`same-rules` and a unit test refuse it).
2. An alert that nothing in the test explains fails it. Do not ignore one: find out why it fires.
3. No panel may be empty and no selector of a rule may be without series. If one is empty for a good reason in this
   cluster, make the cluster have the data.
4. Targets, connectors and dashboards are read from the chart, not listed here.
5. No receiver: where alerts go is the owner's decision.
6. Passwords are read from the cluster's Secrets, never written in the script.

## How to

- **The chart gets a source, a rule or a panel**: nothing here; the checks read the chart and the APIs. If the new
  source needs something in the cluster, install it in the script.
- **Play another alert**: break and repair it in the script, next to the others, and add `NAME:LABEL=VALUE` to `fires`.

## Decisions and gotchas

- A component of its own. In `e2e/cdc` it would share the set-up, some minutes of a CI runner, but it needs Airflow
  there too, more than doubles that test, and a red CDC test would no longer mean that CDC is broken. In `e2e` there is
  no Kafka, and that is already the slowest job. Here it runs next to the others instead of making one longer.
- The pipeline is `commerce__cdc_maintenance` because it needs no image that CDC does not have already.
- `commerce__live_checks` runs here because CDC and Airflow are both here, and nowhere else.
- The wrong password goes into the Secret of the namespace `cdc`. Running pods keep the environment they started
  with, so only the pipeline fails. Restore the Secret before the applier starts again.
- `PipelineFailed` comes last: the pipeline keeps its retry and its delay. The three faults are made together, so
  that wait costs nothing.
- A pod that is gone leaves its good answers in the window: `CdcApplierDown` needs the whole window plus `for`, and
  a process that answers with errors only half of the window.
- `sqlExporter.scrapeInterval` cannot be under 15 seconds: the scrape timeout is 15, and the Prometheus operator
  drops a monitor whose timeout is longer than its interval. The chart refuses such a value.
- `helm install --wait` does not wait for Prometheus and Alertmanager, which the operator makes afterwards.
- **Developing it without kind.** kube-apiserver and etcd run as plain processes (envtest archives of
  `kubernetes-sigs/controller-tools`). Helm installs the charts there, and the Prometheus operator, built with Go and
  given the token of its service account, turns them into the real configuration. Pods made by hand, with an address
  in their status, point Prometheus to exporters that run locally. Then only the kubelet, the network and Strimzi
  are missing.
