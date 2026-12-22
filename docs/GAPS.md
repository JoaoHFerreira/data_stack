# What is missing

The gaps found in a review of the whole repository on 2026-12-22, with the evidence and the
proposed fix. It explains; it does not track. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points) (the `O` numbers below) and in
[ROADMAP.md](ROADMAP.md). A fix removes its section here, in the same pull request.

## Is it there already?

| Question | Answer | What is missing |
|---|---|---|
| Is CDC connected to our PostgreSQL and MySQL? | **Configured, not proven.** The Helm charts connect Debezium to both simulator databases, eight tables in total, and the applier writes them to silver. CI tests the whole path for both engines, but on small tables of its own, never on the simulator and never in a cluster. | O16; the CDC cluster test of roadmap chapter 1 |
| Is data quality handled? | **In batch silver, yes.** Six kinds of rules, four actions, limits and a quarantine, on all three engines; each silver job of `commerce__lake_daily` uses rules. | O17 |
| Do we have observability? | **Hardly.** Logs and health checks exist; metrics, dashboards and alerts do not. | [Observability](#observability-in-detail) |
| Does each folder have an AGENTS.md? | **Every component, chart and Terraform module does.** Twelve other folders have none and are covered only by the root file. | O14 |
| Is there one place to find everything? | **For people, yes:** the [README](../README.md#documentation) leads to every guide in at most two clicks. For agents, partly. | O19 |
| Are there diagrams? | **Yes:** the platform, Airflow, CDC, Kubernetes, AWS and local infrastructure, CI/CD, the source tables and each processor. | nothing important |
| Is there a demo of everything together? | **No.** | O18 |

## Start here

1. **O8**: the check that the three silver engines agree runs no engine in CI.
2. **O9**: nothing stops a merge into `main` when CI is red.
3. **O10**: local files, one of them a `.env`, are committed.

4. **O16**: in Kubernetes, reloading a PostgreSQL table through CDC does nothing.

These four are small. O8 and O9 come first because the other fixes rely on CI to prove them.

## Order of work

What can start now, and what has to wait. Work in the same step does not depend on each other and
can run in parallel.

| Step | Work | Needs first | Why it waits |
|---|---|---|---|
| **1** | O10 local files, O11 Kaggle CLI, O13 Hadoop test, O14 folder docs, O16 CDC reload | nothing | |
| **1** | Merge PR #26, O9 protect `main`, O15 license | an answer from the owner | see [the questions](#questions-for-the-owner) and CHECKLIST.md |
| **2** | O8 conformance in CI | PR #26 | both change how CI prepares a component |
| **2** | O12 dependency updates | PR #26 | both change `.github/dependabot.yml` |
| **2** | O17, first part: quarantine | PR #26 | its test proves that the pipeline still works |
| **2** | O19 index | O14 | it links to those pages |
| **2** | CDC tested in a cluster | PR #26, O16 | it extends that test, and must include reloading a table |
| **3** | O17, second part: keep the results | O17, first part | |
| **3** | Spark 4.3 upgrade | O8, O13 | these two show whether the upgrade is safe |
| **3** | Observability | a discussion of roadmap chapter 2; the CDC cluster test for the CDC alerts | alerts need something running to be tested on |
| **3** | O18 demo | the CDC cluster test, the owner's answer | it reuses its Kafka setup |
| **4** | Column-level lineage | O8, a discussion of chapter 3 | it changes both job specs, so the engines must be compared |

Three things follow their own path:

| Work | Needs first |
|---|---|
| O1 AWS deployment | an AWS account. Then: O5 (only if MSK is used), the restore test, and Athena |
| O6 gold and query engine | the choice between Athena and ClickHouse; Athena also needs O1. Then: Metabase on the lake |
| O7 Netty exception | a pyspark release with the fixed Netty; Spark 4.3 does not have it |

```mermaid
flowchart LR
  P26[PR #26] --> O8[O8 conformance]
  P26 --> O12[O12 updates]
  P26 --> Q1[O17 quarantine]
  P26 --> CDC[CDC cluster test]
  O16[O16 CDC reload] --> CDC
  O14[O14 folder docs] --> O19[O19 index]
  Q1 --> Q2[O17 keep results]
  O8 --> SP[Spark 4.3]
  O13[O13 Hadoop test] --> SP
  O8 --> LIN[column lineage]
  CDC --> OBS[observability]
  CDC --> DEMO[O18 demo]
```

[AGENTS.md](../AGENTS.md#rules) allows two tasks at a time. These pairs touch different folders:

| Order | First task | Second task |
|---|---|---|
| 1 | O16 CDC reload | O10 local files |
| 2 | O8 conformance | O11 Kaggle CLI |
| 3 | O17 quarantine | O13 Hadoop test |
| 4 | CDC cluster test | O14 folder docs |
| 5 | O12 dependency updates | O19 index |

PR #26 should be merged before the second pair. Every fix also edits this page and CHECKLIST.md,
so the pull request merged second has to be updated from `main` first.

## Fix now

### O8: the conformance suite tests nothing in CI

`silver-conformance / test-integration` is green, but its log ends with every case skipped:
`duckdb engine not found`, and the same for Spark and Rust. All twelve recent pull request runs
that were checked show it. The suite passes when run by hand with the engines installed; CI never
installs them, and a missing engine is a skip, not a failure.

Until this is fixed, a change that makes one engine differ can be merged with green checks.

**Fix:** build the engines before the suite in CI, and fail when a requested engine is missing.
Keep the skip for local runs.

### O9: `main` is not protected

GitHub reports no branch protection and no rulesets. The rules exist in
[ci/rulesets/](../ci/rulesets/) but were never applied.

**Do not apply them unchanged.** They ask for one approval, also for the last push, and allow no
bypass. GitHub does not let authors approve their own pull requests, so a repository with a
single maintainer could not merge its own work. `.github/CODEOWNERS` also still names
placeholder teams.

**Fix:** require the `ci-success` check and a pull request, without an approval while there is
one maintainer. Then run `ci/scripts/apply-rulesets.sh`.

### O10: local files are committed

All of these match `.gitignore` but were added before it, or by force:

| File | Problem |
|---|---|
| `airflow/.env` | breaks the "never commit `.env`" rule; it holds only the default development login |
| `.coverage` | output of a local test run |
| `terraform/modules/*/.terraform/` | 16 links into the `/tmp` folder of an old session, broken everywhere else, and two generated `modules.json` |

**Fix:** `git rm --cached`, and a check in CI that no tracked file is ignored
(`git ls-files -ci --exclude-standard` prints nothing).

### O11: errors in the Kaggle CLI

In [src/ingestion/kaggle.py](../src/ingestion/kaggle.py) and
[src/cleanup/dataset.py](../src/cleanup/dataset.py):

- When the zip is missing, the "not found" result is ignored and the next step fails with
  `FileNotFoundError`.
- Names are not checked. Deleting the dataset `..` points at `data/raw`, so one "y" would delete
  the whole folder.
- It says "dataset" but calls Kaggle's *competition* download, so ordinary datasets do not work.

### O12: dependencies nobody updates

- Dependabot looks for Python in `/cdc`, but the project is in `cdc/applier`.
- `metabase/` is not covered, and its compose file uses `metabase/metabase:latest`. The Helm
  chart pins a version, so the two can differ.
- `.github/dependabot.yml` and the Airflow chart's README.md and AGENTS.md still say that the
  compose file uses Airflow 2.7.3. It uses 2.11.0.

### O13: Spark silver does not check its Hadoop version

Bronze has a test that `jars.lock` matches the Hadoop inside pyspark. Silver has the same rule
but no test. That is why PR #4 (Spark 4.3) failed for bronze and passed for silver with the same
mismatch.

### O14: folders without README.md and AGENTS.md

Every registered component, chart and Terraform module has both files, and `make check-docs`
checks the components. These folders have neither:

| Folder | Why it needs them |
|---|---|
| `terraform/envs/` | four environments; the place where a wrong command costs most |
| `processors/` | holds both job specs and six processors, with no entry page or shared rules |
| `src/` and `tests/` | the Kaggle CLI has no page of its own, and `tests/dag_factory/` belongs to Airflow |
| `docs/` | no page says which document answers which question (O19) |
| `scripts/` | two scripts that every session uses |
| `metabase/` | when to use the compose file and when the chart |

One pair per row is enough: one for `terraform/envs/`, not one per environment. Folders of code
inside a component need none.

### O15: no license

The repository is public without a `LICENSE` file, so by default nobody else has permission to
reuse the code. The owner chooses one, or decides to keep it that way.

### O16: CDC cannot reload a PostgreSQL table in Kubernetes

To reload one table, the [runbook](../cdc/docs/runbook.md) inserts a row into
`public.debezium_signal`. Debezium only sees that row if the table is in the PostgreSQL
publication. In Kubernetes it is not:

- The Kafka chart uses the simulator's publication, `dbz_commerce`, and may not change it
  (`publication.autocreate.mode: disabled`).
- The simulator puts only its nine business tables in it.

Tried on PostgreSQL with the simulator's own schema: the row does not appear in the replication
stream, and it does once the table is added. `public.debezium_heartbeat` is missing for the same
reason; it is meant to stop the database log from growing while the captured tables are quiet.
The setup in `cdc/connectors/sql/postgres_setup.sql` includes both tables, so only Kubernetes is
affected. Normal changes still flow, and MySQL has no publications.

**Fix:** let the simulator add both tables when they exist. Its `apply` step resets the table
list on every run, so adding them by hand does not last. Test it with the simulator's schema.

### O17: data quality stops at batch silver

- **CDC has no rules.** Its silver tables take whatever the source holds.
- **Bronze is not compared with the source** after a load. PR #26 does it in a test only.
- **Rejected rows are lost.** `commerce__lake_daily` uses `drop` for `orders` and
  `shipment_events`. The quarantine is built, but no pipeline uses it.
- **Results are not kept.** Each job prints what every rule found, but only to its log. A `warn`
  is seen by nobody, and there is no history to show that a table is getting worse.

**Fix, in this order:** use `quarantine` instead of `drop`; store each job's result line in a
table; then alerts, checks for CDC tables, and a comparison with the source after each load. The
last three belong to roadmap chapter 2.

### O18: no demo of the whole platform

The pieces exist: a simulator that produces orders, eight charts, a DAG that uses all three
engines, and [one order followed on paper](architecture.md#follow-one-order). What is missing:

- **One command.** The [quickstart](../k8s/README.md#quickstart-on-kind) is a list of manual
  steps, and Kafka also needs a local image registry set up by hand. Terraform's local
  environment leaves Kafka, the applier, Airflow and Metabase off by default.
- **Something to look at.** Metabase starts empty: no connection and no dashboard.
- **A script to follow:** change an order, see it arrive through CDC in about a second, run the
  nightly DAG, see a bad row rejected, open the dashboard.

PR #26 automates the batch half on kind and is the natural base.

**Fix:** `make demo` and `make demo-down`, with a page that says what to look at. Decide first
how much memory it may use: the full set may not fit on a normal laptop, so a batch-only version
is useful too. The lake cannot appear in Metabase before there is a query engine (O6).

### O19: no index for agents

An agent starts at [AGENTS.md](../AGENTS.md), which sends it to the README's table. That table
does not list the AGENTS.md files of the charts, the Terraform modules or the parts of `cdc/`;
no document links to those.

**Fix:** a `docs/README.md` that says, in one line each, which document answers which question,
for people and agents, and links from each component's AGENTS.md to those below it. An
`llms.txt` at the root can point to it, for tools that look for that name. `make check-docs`
could then report any document that nothing links to.

## Open pull requests

| PR | State | Recommendation |
|---|---|---|
| #26, end-to-end test | all checks passed, and it is the first proof that the batch pipeline works in a cluster | merge, after the owner answers the question in CHECKLIST.md about when it runs |
| #4, Spark 4.3 | fails; needs Hadoop 3.5 jars in both `jars.lock` files | close, and upgrade in a separate change |

#26 compares primary keys, not values: an engine that wrote a wrong amount would still pass.
Comparing values is the next step for that test.

## Missing by design, for now

These are roadmap topics. Each is discussed with the owner before work starts.

| Chapter | Missing today |
|---|---|
| [1: prove it runs](ROADMAP.md#chapter-1-prove-it-runs) | CDC in a cluster test; an AWS deployment (O1); a restore that was tried (RDS backups are configured, never restored) |
| [2: know when it breaks](ROADMAP.md#chapter-2-know-when-it-breaks) | metrics, dashboards and alerts, see [below](#observability-in-detail); incremental loads: every job of `commerce__lake_daily` rewrites its whole table |
| [3: one place for tables](ROADMAP.md#chapter-3-one-place-for-tables) | catalog, contracts and lineage; silver is Parquet from batch and Delta from CDC |
| [4: usable data](ROADMAP.md#chapter-4-usable-data) | gold and a query engine (O6), so Metabase reads the source databases |
| [5](ROADMAP.md#chapter-5-controlled-access) and [6](ROADMAP.md#chapter-6-agents) | everything; they need chapters 2 to 4 |

### Observability in detail

| | Exists | Missing |
|---|---|---|
| Pipelines | run history in Airflow; one JSON result line per job; on AWS, Airflow logs kept in S3 | alerts on failure or delay (no failure callback); metrics (`statsd` is off); freshness of tables |
| CDC | `cdcctl check`; delay in the applier's log; a table of [what to watch and when to worry](../cdc/README.md#monitoring) | anything that watches it: every check is run by hand |
| Kubernetes | health checks on most services, but not on the `cdc-applier` | metrics, dashboards, and logs of the services after a pod is gone |
| AWS | in Terraform: logs of the EKS control plane, network and databases; detailed RDS metrics | alarms: none is defined |
| Data | quality results in each job's log (O17) | history and trends |

**Proposal:** Prometheus, Grafana and Alertmanager on both kind and AWS, starting with four
alerts: a pipeline failed, a pipeline is late, CDC is behind, and the PostgreSQL replication slot
is growing. The last one can fill the source database's disk.

## Proposals to discuss

Nothing here is decided or built.

### Column-level lineage

The goal: from a column in a dashboard back to the source column, through silver and bronze.

**Where it comes from.** The [silver spec](../processors/SILVER_JOB_SPEC.md) declares each step
(`rename`, `cast`, `trim`, ...), so one generator can serve all three engines:

| In the job | Lineage |
|---|---|
| a column kept or renamed | direct, unchanged |
| `cast`, `trim`, `uppercase`, `defaults` | direct, transformed |
| `record_hash` | direct, from every column in the hash |
| `filters`, `where`, `deduplicate`, rules that drop rows | indirect: they decide which rows stay |

The job alone is not enough. A job without `select` keeps every column, and the job's result line
does not list them. Adding the output columns to the result line of both specs solves this, and
is a contract change for all six processors. `filters`, `where` and `expression` rules are SQL text,
and a bronze `query` can be any SQL; those need a SQL parser such as sqlglot. CDC needs its own
mapping.

**Format.** [OpenLineage](https://openlineage.io/docs/spec/facets/dataset-facets/column_lineage_facet/),
which has a column lineage facet and an
[Airflow provider](https://airflow.apache.org/docs/apache-airflow-providers-openlineage/stable/index.html).
The provider's minimum is Airflow 2.11.0, the version used here. It reports every task, but it
cannot see inside our pods, so the columns must come from the generator.

**Tool that stores and shows it:**

| | Columns from OpenLineage | Metabase | Notes |
|---|---|---|---|
| [DataHub](https://docs.datahub.com/docs/lineage/openlineage) | yes, documented | [tables; columns only for questions saved as models](https://docs.datahub.com/docs/generated/ingestion/sources/metabase) | also a catalog; a heavy installation |
| [OpenMetadata](https://docs.open-metadata.org/v2.1.x/connectors/pipeline/openlineage) | not confirmed; its API accepts column lineage | [tables to dashboards](https://docs.open-metadata.org/v2.0.x/connectors/dashboard/metabase) | also a catalog; reads OpenLineage from Kafka or Kinesis, in beta |
| [Marquez](https://github.com/MarquezProject/marquez/releases) | yes | none | light, but the latest release found is from October 2024 |
| [Metabase itself](https://www.metabase.com/docs/latest/data-studio/dependency-graph) | no | its own questions and tables | only in the Pro and Enterprise plans |

**Recommendation:** try DataHub first and OpenMetadata second, on one pipeline. Either also
covers the catalog of chapter 3. Because the events are OpenLineage, the choice can change later.

### Query engine: Athena or ClickHouse

| | Athena | ClickHouse |
|---|---|---|
| To operate | nothing | a database: upgrades, backups, memory; or a paid cloud service |
| Cost | [per TB scanned, 10 MB minimum per query](https://aws.amazon.com/athena/pricing/) | fixed, also when idle |
| Speed | seconds | well under a second on tables designed for it |
| Our lake | reads Parquet, and [Delta read-only through Glue](https://docs.aws.amazon.com/athena/latest/ug/delta-lake-tables.html) | reads the lake, but is fastest on its own copy |
| Metabase | [official driver](https://www.metabase.com/docs/latest/databases/connecting) | official driver |
| On a laptop | **no** | yes |

**Recommendation:** Athena, for a small or medium company with a few dashboards: no server to
run, and almost no cost at low volume. ClickHouse is the better choice for many simultaneous users, or for
dashboards inside a product that must answer at once; company size matters less than that.

Athena breaks the rule that a laptop and AWS behave the same. Trino on kind is the closest
substitute, because Athena is built on it. Test that before deciding.

## Questions for the owner

1. License (O15): which one, or none on purpose?
2. Is there one maintainer or several? It decides the rules of O9.
3. Lineage: now, or after the first AWS deployment? The recommendation is after, together with
   the catalog.
4. Will dashboards serve a small team or many users? It decides between Athena and ClickHouse.
5. Demo (O18): on a laptop, and with how much memory, or in the cloud?
