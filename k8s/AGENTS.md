# AGENTS.md — k8s/

Instructions for AI coding agents working in this folder. Human docs: [README.md](README.md);
the interface with pipelines and Terraform: [RUNTIME_CONTRACT.md](RUNTIME_CONTRACT.md).

## Purpose

Helm 3 charts (IaC) for everything running in the cluster, identical in kind and EKS.
Terraform installs them from these paths; pipelines rely on the names they create.

Each chart has its own `AGENTS.md`: [common](charts/common/AGENTS.md), [pipeline-runtime](charts/pipeline-runtime/AGENTS.md),
[minio](charts/minio/AGENTS.md), [oltp-simulator](charts/oltp-simulator/AGENTS.md), [kafka](charts/kafka/AGENTS.md),
[cdc-applier](charts/cdc-applier/AGENTS.md), [airflow](charts/airflow/AGENTS.md), [metabase](charts/metabase/AGENTS.md),
[trino](charts/trino/AGENTS.md), [processor-job](charts/processor-job/AGENTS.md), [observability](charts/observability/AGENTS.md). Their human docs are listed in [docs/README.md](../docs/README.md).

## Layout

```
k8s/
├── AGENTS.md                 # this file
├── README.md                 # architecture, install order, quickstart, values, security, troubleshooting
├── RUNTIME_CONTRACT.md       # stable names: namespaces, SAs/IRSA, RBAC, lake-config, db-*, kafka, airflow
├── Makefile                  # tools deps lint test-unit test-integration template sync-connectors image clean
├── .gitignore                # .bin/ .cache/ .out/ charts/*/charts/ *.tgz
├── kind/cluster.yaml         # kind cluster (node v1.34.0 pinned, repo mounted at /data-stack)
├── scripts/
│   ├── install-tools.sh      # pinned helm, helm-unittest, kubeconform, promtool, kind, kubectl -> .bin/ (checksums)
│   ├── deps.sh               # chart dependencies into charts/*/charts (library + deps.lock archives)
│   ├── deps.lock             # Airflow, Strimzi, kube-prometheus-stack: version, URL + sha512
│   ├── crd-schemas.sh        # kubeconform schemas from the pinned Strimzi and Prometheus CRDs -> .cache/schemas
│   ├── lint.sh               # helm lint --strict + kubeconform -strict, every chart x values file
│   ├── sync-connectors.sh    # cdc/connectors -> charts/kafka/files/connectors (--check in lint)
│   ├── test-alerts.sh        # alert rules of charts/observability with promtool (part of test-unit)
│   ├── test-queries.sh       # make test-queries: PostgreSQL and Airflow in containers, runs test_queries.py
│   ├── test_queries.py       # runs in the Airflow image: the exporter's query on waiting pipelines
│   └── kind-smoke.sh         # make test-integration
└── charts/
    ├── common/               # library chart data-stack-common: ds.* helpers
    ├── pipeline-runtime/     # namespaces, SAs, RBAC, lake-config, quotas, network policies
    ├── minio/                # local lake (local only)
    ├── oltp-simulator/       # Postgres + MySQL (or ExternalName→RDS), db-* objects, bootstrap/seed, workload
    ├── kafka/                # Strimzi + Kafka + Connect + KafkaConnectors from cdc templates
    ├── cdc-applier/          # applier Deployments / CronJobs
    ├── airflow/              # official Airflow chart + contract glue
    ├── trino/                # SQL on gold and its table registration (local only, optional)
    ├── metabase/             # BI
    ├── observability/        # Prometheus, Alertmanager, Grafana, exporters, alerts, dashboards (optional)
    └── processor-job/        # run a processor image once
```

Each chart: `Chart.yaml` (annotations `data-stack.io/namespace`, `data-stack.io/layer`),
`values.yaml`, `values.schema.json`, `values-local.yaml`, `values-aws.yaml`, `templates/`
(incl. `NOTES.txt`), `tests/*_test.yaml`, `README.md`, `AGENTS.md`, `.helmignore`.

## Commands

```bash
make -C k8s tools             # once: tools into k8s/.bin (helm built with Go if get.helm.sh is blocked)
make -C k8s deps              # chart dependencies (network once; cached)
make -C k8s lint              # helm lint + kubeconform, every chart x values file
make -C k8s test-unit         # helm-unittest + promtool, no cluster
make -C k8s test-queries      # the Airflow exporter's query on a real Airflow database (Docker)
make -C k8s test-integration  # test-queries, then kind smoke (Docker, ~3 GB RAM, ~3 GB disk)
make -C k8s template CHART=oltp-simulator VALUES=aws
export PATH=$PWD/k8s/.bin:$PATH HELM_PLUGINS=$PWD/k8s/.bin/helm-plugins
helm unittest --strict k8s/charts/kafka      # one chart
```

## Conventions

- Labels via `ds.labels` (`app.kubernetes.io/*`, `part-of: data-stack`, `data-stack.io/layer`,
  `data-stack.io/env`); selectors via `ds.selectorLabels`, with a `component`.
- Contract objects use fixed names (`lake-config`, `commerce-postgres`, `db-commerce-...`),
  never release-derived names.
- Images via `ds.image`: our images have `registry: ""` (→ `global.imageRegistry`). An image of Docker
  Hub has **no `registry` key** (`ds.image` writes `docker.io/`) and a tag, in a mapping under the key
  `image`: only then Dependabot proposes newer ones (`ci/tests/test_chart_images.py`).
- Values: `global.{environment,imageRegistry,imagePullSecrets}` everywhere; one block per
  component with `image`, `resources`, `persistence`; security contexts through
  `ds.podSecurityContext` / `ds.containerSecurityContext`.
- local vs aws differences live only in `values-local.yaml` / `values-aws.yaml`; Terraform
  adds computed values (ARNs, bucket, hosts, registry).

## Invariants — do not break

1. Runtime contract names never change without updating RUNTIME_CONTRACT.md, the charts,
   their tests, Terraform and pipelines in the same change.
2. Only `pipeline-runtime` creates namespaces; other charts install into them.
3. No static cloud credentials in AWS values; `lake-s3-credentials` exists only locally and
   is always referenced with `optional: true`.
4. Every pod restricted-compliant (non-root, seccomp, no escalation, drop ALL, resources);
   read-only root fs unless the image cannot (Metabase).
5. Nothing large vendored: chart dependencies come from `make deps` (gitignored).
6. `charts/kafka/files/connectors` is a copy of `cdc/connectors`; edit cdc, then
   `make sync-connectors` (lint fails on drift).
7. `files` of the charts `trino`, `metabase` and `pipeline-runtime` holds links to `analytics/`, not copies: Helm reads through them
   (and says so with a `found symbolic link` line). A link replaced by a file would go stale without an error.
8. Airflow does not process data: no `_PIP_ADDITIONAL_REQUIREMENTS`, no processing images.

## How to add a chart / component

1. `charts/<name>/` with the files listed above; `Chart.yaml` depends on
   `data-stack-common` (`file://../common`) and sets the two annotations.
2. Generate `values.schema.json` (top-level `additionalProperties: false`, typed keys).
3. Tests for every template and switch (local/aws, IRSA, optional secrets, resources,
   security context); add the chart to `CHARTS` in the Makefile and `charts=` in `scripts/lint.sh`.
4. New contract names → RUNTIME_CONTRACT.md + README tables; new service account →
   `pipeline-runtime` `serviceAccounts` (+ IRSA policy row in the contract).
5. A remote dependency → `Chart.yaml` + `scripts/deps.lock` (URL + checksum).

## Gotchas

- Dependabot updates `Chart.yaml` and the images of `values.yaml`, not `scripts/deps.lock`: add the new
  line there in the same pull request.
- What Dependabot's helm updater does with an image (read in its source, dependabot-core `helm/`): with a
  `registry` it asks that host, and its proxy blocks `docker.io`, which fails the whole run; it edits a
  tag only under a key `image` (not `clientImage`); a tag that is no version number (MinIO's `RELEASE.…`)
  gets no proposal and no error, so `.github/workflows/chart-images.yml` watches those
  ([README](README.md#upgrades)).
- A chart repository that Dependabot does not know is blocked without an error: declare it under `registries`
  in `.github/dependabot.yml`, with a user and a password also when it is public (`ci/tests/test_dependabot.py`).
- `my`/`pg` in `kind-smoke.sh` must show the database's errors: name the database in MySQL queries
  (`operations.<table>`), and never discard stderr, or a failed query ends the script without a message.
- `kind-smoke.sh` builds `oltp-simulator:dev` only when it is missing: after changing the simulator, rebuild it
  (`make -C oltp_simulator image`) before a local smoke run.
- `kind-smoke.sh` runs with pipefail: capture `kubectl` output before matching it. Piping into `grep -q` closes the
  pipe early and fails with exit 141 (SIGPIPE).
- `kind-smoke.sh` stays fast and does not install Airflow. The airflow chart and a whole pipeline run in
  [e2e/](../e2e/AGENTS.md), the kafka and cdc-applier charts in [e2e/cdc/](../e2e/cdc/AGENTS.md), the observability
  chart in [e2e/observability/](../e2e/observability/AGENTS.md). All use these charts and `kind/cluster.yaml`.
- `.helmignore` must not exclude `*.tgz` (packaged dependencies live in `charts/`).
- helm-unittest paths with `["..."]` must be quoted in flow mappings.
- `mergeOverwrite` ignores `false`; the security-context helpers use a key loop.
- Helm cannot pass parent values into the official Airflow chart: contract values go
  through the wrapper's ConfigMap (`airflow-runtime-env`) and `extraEnvFrom`.
- oltp-simulator must be installed without `--wait` (post-install hooks gate readiness).
- Strimzi 1.x serves only `kafka.strimzi.io/v1`; `spec.build.output` takes
  `additionalBuildOptions`/`additionalPushOptions` (not `additionalKanikoOptions`).
  It builds with Buildah and refuses the whole `KafkaConnect` when an option is not one of Buildah's
  (`--insecure` of Kaniko is `--tls-verify=false` here). kubeconform does not see this, only the operator does.
- Sandbox network: get.helm.sh, strimzi.io, airflow.apache.org, quay.io are blocked; tools
  and charts come from GitHub releases / archive.apache.org / the Go proxy.
