# Documentation index

Every Markdown document of the repository, grouped by what you want to do. Each line says
which document answers which question. People and AI agents start here; agents then read the
`AGENTS.md` of the folder they change.

Rules for the documents in `docs/` are in [AGENTS.md](AGENTS.md). `make check-docs` checks
that every link in this index and in the others works.

## Start

| Question | Document |
|----------|----------|
| What is this platform and how do its parts fit together? | [architecture.md](architecture.md), then the [root README](../README.md#architecture) |
| What does the repository contain and how do I run it? | [README.md](../README.md) (map, engine guide, quickstart) |
| How do I show the whole platform to people, on my computer? | [demo.md](demo.md) (one command, and a script to present it) |
| What rules apply to an AI agent everywhere in the repository? | [AGENTS.md](../AGENTS.md) |
| What is the short version for a machine that reads only one file? | [llms.txt](../llms.txt) |
| What do the numbers mean: a sale, a refund, a day? | [business-rules.md](business-rules.md) (decided by the owner; every gold table and dashboard follows it) |
| Which gold tables and dashboards exist, and what is in each column? | [analytics/README.md](../analytics/README.md) |
| How does the work move into a project in Claude? | [HANDOVER.md](HANDOVER.md) (temporary: what only the old conversation knew) |
| **What does the owner still have to answer?** | [QUESTIONS.md](QUESTIONS.md) |
| Who decides while the owner is away, and what may it never decide? | [the delegate](../.claude/agents/owner-delegate.md) (an agent; it reports to the owner once a week) |
| **What would make the platform easier for people and for assistants, and what do I decide?** | [self-service-plan.md](self-service-plan.md) (one card per task, to follow from top to bottom) |
| How do I add a table to the nightly pipeline? | [recipes/add-a-table.md](recipes/add-a-table.md) (one page: the files, an example and the commands) |
| How do I add a gold table? | [recipes/add-a-gold-table.md](recipes/add-a-gold-table.md) (the same) |
| How do I add a quality rule, and what does it do to the rows? | [recipes/add-a-quality-rule.md](recipes/add-a-quality-rule.md) (the same) |
| What is open, and what was decided? | [CHECKLIST.md](CHECKLIST.md) (open points, component status, decisions) |
| What is missing in the repository, with the evidence? | [GAPS.md](GAPS.md) |
| How will Metabase and SQL read the lake: which engine, catalog, cost and steps? | [detailed-todo/query-engine.md](detailed-todo/query-engine.md) (built on a laptop, a proposal for AWS) |
| What comes after the current stack? | [ROADMAP.md](ROADMAP.md) |
| Where does a column or a row come from, and how should lineage be built? | [detailed-todo/lineage.md](detailed-todo/lineage.md) (the design, with its steps), and the tool: [README](../lineage/README.md), [AGENTS](../lineage/AGENTS.md) |
| What is missing before people can use the platform by themselves? | [detailed-todo/self-service.md](detailed-todo/self-service.md) (an analysis) |
| How will people find data and ask for pipelines without an engineer? | [portal](../portal/README.md) (the real tables; the forms still use sample data), [AGENTS](../portal/AGENTS.md), [AGENTS of its server](../portal/server/AGENTS.md) |
| Should data quality and masking be our own framework or a tool? | [detailed-todo/data-quality.md](detailed-todo/data-quality.md) (a proposal; the first checks after the write are in [quality/](../quality/README.md)) |
| How can the portal work with *an* orchestrator or *a* dataviz tool, and not only with Airflow and Metabase? | [detailed-todo/connectors.md](detailed-todo/connectors.md) (steps 1 to 4 are built: kinds of tools, interfaces, schemas, steps) |
| In which order is the data portal connected to the tools? | [detailed-todo/portal-connections.md](detailed-todo/portal-connections.md) (the list, with its status) |
| What will the portal remember in a database of its own, and why only that? | [detailed-todo/portal-database.md](detailed-todo/portal-database.md) (a design), and [portal/database/](../portal/database/README.md) (people and roles, with backup and restore) |
| How do a semantic layer, access by role and APIs as products fit in the plan? | [detailed-todo/numbers-access-api.md](detailed-todo/numbers-access-api.md) (the order is decided; the semantic layer and the sign-in are built) |
| How does an application get data, and how will a key end? | [api/](../api/README.md) (one API, only on its own computer), and [detailed-todo/data-api.md](detailed-todo/data-api.md) (the design; keys are not built) |
| Which assistant instructions does the repository carry? | [CLAUDE.md](../CLAUDE.md) (pointers to the two files above) |
| How will we notice that the platform is broken, and what is left to build for it? | [detailed-todo/observability.md](detailed-todo/observability.md) |

## Work on a component

Every component has a `README.md` for people and an `AGENTS.md` with the exact commands,
invariants and gotchas. The rules every component follows are in
[component-contract.md](component-contract.md) (targets) and [code-style.md](code-style.md)
(Python and Rust).

| Component | Question | Document |
|-----------|----------|----------|
| Conventions | What `make` targets must every component have? | [component-contract.md](component-contract.md) |
| Conventions | How is Python written here, and Rust? | [code-style.md](code-style.md) |
| OLTP simulator | What are the two source databases and how is the workload run? | [README](../oltp_simulator/README.md), [AGENTS](../oltp_simulator/AGENTS.md) |
| Processors | Which engine and which layer is in which folder? | [README](../processors/README.md), [AGENTS](../processors/AGENTS.md) |
| Bronze processors | What must every bronze engine do, identically? | [BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md) |
| Silver processors | What must every silver engine do, identically? | [SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md) |
| Gold processor | What is a gold job, and how does it replace its table? | [GOLD_JOB_SPEC.md](../processors/GOLD_JOB_SPEC.md) |
| DuckDB bronze | How do I run and change the DuckDB bronze job? | [README](../processors/duckdb/bronze/README.md), [AGENTS](../processors/duckdb/bronze/AGENTS.md) |
| DuckDB silver | How do I run and change the DuckDB silver job? | [README](../processors/duckdb/silver/README.md), [AGENTS](../processors/duckdb/silver/AGENTS.md) |
| DuckDB gold | How do I run and change the gold job? | [README](../processors/duckdb/gold/README.md), [AGENTS](../processors/duckdb/gold/AGENTS.md) |
| Spark bronze | How do I run and change the Spark bronze job? | [README](../processors/spark/bronze/README.md), [AGENTS](../processors/spark/bronze/AGENTS.md) |
| Spark silver | How do I run and change the Spark silver job? | [README](../processors/spark/silver/README.md), [AGENTS](../processors/spark/silver/AGENTS.md) |
| Rust bronze | How do I run and change the Rust bronze job? | [README](../processors/rust/bronze/README.md), [AGENTS](../processors/rust/bronze/AGENTS.md) |
| Rust silver | How do I run and change the Rust silver job? | [README](../processors/rust/silver/README.md), [AGENTS](../processors/rust/silver/AGENTS.md) |
| Silver conformance | How are the three silver engines compared against golden files? | [README](../processors/silver_conformance/README.md), [AGENTS](../processors/silver_conformance/AGENTS.md) |
| CDC | What is CDC here, and when is it used instead of batch? | [README](../cdc/README.md) |
| CDC | What does the applier job file contain and what does it write? | [CDC_SPEC.md](../cdc/CDC_SPEC.md) |
| CDC | Why does the applier work the way it does (order, exactly-once)? | [design.md](../cdc/docs/design.md) |
| CDC | How do I add or retire a connector, resnapshot a table or handle an incident (slot lag, applier failure)? | [runbook.md](../cdc/docs/runbook.md) |
| CDC applier | How is `cdc-applier` built, tested and changed? | [README](../cdc/applier/README.md), [AGENTS](../cdc/applier/AGENTS.md) |
| CDC connectors | How are Debezium connectors rendered and applied with `cdcctl`? | [README](../cdc/connectors/README.md), [AGENTS](../cdc/connectors/AGENTS.md) |
| CDC infra | How do I start Kafka and Kafka Connect locally? | [README](../cdc/infra/README.md), [AGENTS](../cdc/infra/AGENTS.md) |
| CDC test | What proves that CDC works in a cluster, and how do I install CDC on kind? | [README](../e2e/cdc/README.md), [AGENTS](../e2e/cdc/AGENTS.md) |
| Alerts test | What proves that an alert arrives when something breaks? | [README](../e2e/observability/README.md), [AGENTS](../e2e/observability/AGENTS.md) |
| CDC (agents) | What is the rule set for the whole `cdc/` folder? | [cdc/AGENTS.md](../cdc/AGENTS.md) |
| Airflow | How are pipelines written as YAML, and what is the reference? | [README](../airflow/README.md) |
| Airflow | How do I go from a processing script to a scheduled pipeline? | [DAG_DEVELOPMENT_GUIDE.md](../airflow/DAG_DEVELOPMENT_GUIDE.md) |
| Airflow (agents) | What may and may not change in the DAG factory? | [airflow/AGENTS.md](../airflow/AGENTS.md) |
| Airflow tests | Where are the tests of the DAG factory, and how do I run them? | [README](../tests/README.md), [AGENTS](../tests/AGENTS.md) |
| Table definitions | How is a silver or gold table described, what checks the description, and how does Trino get it? How is a dashboard made? Which columns has nobody described? | [README](../analytics/README.md), [AGENTS](../analytics/AGENTS.md) |
| Checks on finished tables | What is checked after a table was written, how do I run it, and what did the trial of dbt show? | [README](../quality/README.md), [AGENTS](../quality/AGENTS.md) |
| Numbers for applications | How do I ask the API, describe one, or make a new version? | [README](../api/README.md), [AGENTS](../api/AGENTS.md) |
| Metabase (Compose) | How do I run Metabase without Kubernetes? | [README](../metabase/README.md), [AGENTS](../metabase/AGENTS.md) |
| End-to-end test | What proves that the batch pipeline works in a cluster? | [README](../e2e/README.md), [AGENTS](../e2e/AGENTS.md) |
| Scripts | How do I start the test databases, or save a checkpoint? | [README](../scripts/README.md), [AGENTS](../scripts/AGENTS.md) |

## Contracts and names

These are shared by pipelines, charts, Terraform and processors. Changing one is a breaking
change that touches every implementation in the same pull request.

| Question | Document |
|----------|----------|
| Which names (namespaces, service accounts, `lake-config`, `db-*` secrets, images) are fixed on kind and AWS? | [k8s/RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md) |
| Which CI components exist and what are their paths, images and services? | [ci/components.toml](../ci/components.toml) (the registry; read by `make components`) |

## Kubernetes (`k8s/`)

| Question | Document |
|----------|----------|
| What runs in the cluster, and in which order is it installed? | [k8s/README.md](../k8s/README.md) |
| What are the rules for changing the charts? | [k8s/AGENTS.md](../k8s/AGENTS.md) |
| Which charts exist, and what does each one hold? | the chart list in [k8s/AGENTS.md](../k8s/AGENTS.md) and [k8s/README.md](../k8s/README.md) |

| Chart | For people | For agents |
|-------|-----------|------------|
| `pipeline-runtime` | [README](../k8s/charts/pipeline-runtime/README.md): namespaces, identities, quotas, network policies | [AGENTS](../k8s/charts/pipeline-runtime/AGENTS.md) |
| `common` (library) | [README](../k8s/charts/common/README.md): the shared helpers | [AGENTS](../k8s/charts/common/AGENTS.md) |
| `minio` | [README](../k8s/charts/minio/README.md): the local S3 lake | [AGENTS](../k8s/charts/minio/AGENTS.md) |
| `oltp-simulator` | [README](../k8s/charts/oltp-simulator/README.md): the source databases, bootstrap and seed jobs | [AGENTS](../k8s/charts/oltp-simulator/AGENTS.md) |
| `kafka` | [README](../k8s/charts/kafka/README.md): Strimzi, Kafka, Connect and the connectors | [AGENTS](../k8s/charts/kafka/AGENTS.md) |
| `cdc-applier` | [README](../k8s/charts/cdc-applier/README.md): applier deployments and cron jobs | [AGENTS](../k8s/charts/cdc-applier/AGENTS.md) |
| `airflow` | [README](../k8s/charts/airflow/README.md): Airflow and its runtime glue | [AGENTS](../k8s/charts/airflow/AGENTS.md) |
| `observability` | [README](../k8s/charts/observability/README.md): metrics, alerts and dashboards; [RUNBOOK](../k8s/charts/observability/RUNBOOK.md): what to do when an alert fires | [AGENTS](../k8s/charts/observability/AGENTS.md) |
| `trino` | [README](../k8s/charts/trino/README.md): SQL on gold and on clean tables without personal columns, on a laptop | [AGENTS](../k8s/charts/trino/AGENTS.md) |
| `metabase` | [README](../k8s/charts/metabase/README.md): the BI tool, its database, and the dashboards on gold | [AGENTS](../k8s/charts/metabase/AGENTS.md) |
| `processor-job` | [README](../k8s/charts/processor-job/README.md): run one processor image as a Job | [AGENTS](../k8s/charts/processor-job/AGENTS.md) |

## Infrastructure (`terraform/`)

| Question | Document |
|----------|----------|
| What infrastructure exists on AWS and locally, and how is it applied? | [terraform/README.md](../terraform/README.md) |
| Which environment is which, and what must I check before an apply? | [terraform/envs/README.md](../terraform/envs/README.md), [AGENTS](../terraform/envs/AGENTS.md) |
| What are the rules for changing Terraform? | [terraform/AGENTS.md](../terraform/AGENTS.md) |

| Module | For people | For agents |
|--------|-----------|------------|
| `aws_stack` | [README](../terraform/modules/aws_stack/README.md): the composition for the AWS environments | [AGENTS](../terraform/modules/aws_stack/AGENTS.md) |
| `network` | [README](../terraform/modules/network/README.md): VPC, subnets, NAT, endpoints | [AGENTS](../terraform/modules/network/AGENTS.md) |
| `eks` | [README](../terraform/modules/eks/README.md): the cluster and its node groups | [AGENTS](../terraform/modules/eks/AGENTS.md) |
| `lake` | [README](../terraform/modules/lake/README.md): the S3 lake bucket and its policies | [AGENTS](../terraform/modules/lake/AGENTS.md) |
| `registry` | [README](../terraform/modules/registry/README.md): one ECR repository per image | [AGENTS](../terraform/modules/registry/AGENTS.md) |
| `irsa_role` | [README](../terraform/modules/irsa_role/README.md): one IAM role for a service account | [AGENTS](../terraform/modules/irsa_role/AGENTS.md) |
| `iam_workloads` | [README](../terraform/modules/iam_workloads/README.md): the runtime roles and their prefixes | [AGENTS](../terraform/modules/iam_workloads/AGENTS.md) |
| `databases` | [README](../terraform/modules/databases/README.md): RDS for the sources and the platform | [AGENTS](../terraform/modules/databases/AGENTS.md) |
| `kafka` | [README](../terraform/modules/kafka/README.md): Strimzi or Amazon MSK | [AGENTS](../terraform/modules/kafka/AGENTS.md) |
| `secrets` | [README](../terraform/modules/secrets/README.md): generated secrets in Secrets Manager | [AGENTS](../terraform/modules/secrets/AGENTS.md) |
| `k8s_secrets` | [README](../terraform/modules/k8s_secrets/README.md): copies secrets into Kubernetes | [AGENTS](../terraform/modules/k8s_secrets/AGENTS.md) |
| `platform` | [README](../terraform/modules/platform/README.md): installs the Helm charts | [AGENTS](../terraform/modules/platform/AGENTS.md) |
| `github_oidc` | [README](../terraform/modules/github_oidc/README.md): CI roles for GitHub Actions | [AGENTS](../terraform/modules/github_oidc/AGENTS.md) |
| `state_backend` | [README](../terraform/modules/state_backend/README.md): the state bucket | [AGENTS](../terraform/modules/state_backend/AGENTS.md) |
| `local_cluster` | [README](../terraform/modules/local_cluster/README.md): the kind cluster | [AGENTS](../terraform/modules/local_cluster/AGENTS.md) |

## CI/CD (`ci/`, `.github/`)

| Question | Document |
|----------|----------|
| How do builds, tests, publishing, deploys and releases run? | [ci/README.md](../ci/README.md) |
| Which workflows exist, and what does each one do? | [.github/README.md](../.github/README.md) |
| What may an agent change in the CI scripts? | [ci/AGENTS.md](../ci/AGENTS.md) |
| What may an agent change in the workflows? | [.github/AGENTS.md](../.github/AGENTS.md) |
| What must a pull request description and its checks contain? | [pull_request_template.md](../.github/pull_request_template.md), and "Pull requests" in [AGENTS.md](../AGENTS.md) |

## Operate and troubleshoot

| Question | Document |
|----------|----------|
| How do I handle a CDC incident or resnapshot a table? | [cdc/docs/runbook.md](../cdc/docs/runbook.md) |
| How do I install and start the local platform on kind? | [k8s/README.md](../k8s/README.md#quickstart-on-kind) and [terraform/README.md](../terraform/README.md#local-environment) |
| What works on the sandbox machine and what to do about its limits? | "Starting in a cloud session" in [AGENTS.md](../AGENTS.md) |

## Maintain the documentation

| Question | Document |
|----------|----------|
| How do I look for gaps, rank them and run several at once with Claude Code? | [gap-analysis skill](../.claude/skills/gap-analysis/SKILL.md) |
| Which document tracks status, and which only explains? | [docs/AGENTS.md](AGENTS.md) |
| How is a new component documented? | [component-contract.md](component-contract.md) and [ci/README.md](../ci/README.md#adding-a-component) |
