# What is missing

The gaps found in a review of the whole repository on 2026-12-22, with the evidence and the
proposed fix. It explains; it does not track. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points) (the `O` numbers below) and in
[ROADMAP.md](ROADMAP.md). A fix removes its section here, in the same pull request.

## Start here

1. **O8**: the check that the three silver engines agree runs no engine in CI.
2. **O9**: nothing stops a merge into `main` when CI is red.
3. **O10**: local files, one of them a `.env`, are committed.

These three are small. O8 and O9 come first because the other fixes rely on CI to prove them.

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
| `scripts/` | two scripts that every session uses |
| `metabase/` | when to use the compose file and when the chart |

One pair per row is enough: one for `terraform/envs/`, not one per environment. Folders of code
inside a component need none.

### O15: no license

The repository is public without a `LICENSE` file, so by default nobody else has permission to
reuse the code. The owner chooses one, or decides to keep it that way.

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
| [2: know when it breaks](ROADMAP.md#chapter-2-know-when-it-breaks) | alerts: no pipeline has a failure callback and Airflow's metrics are off; CDC monitoring is described in [cdc/README.md](../cdc/README.md#monitoring), not installed; incremental loads: every job of `commerce__lake_daily` rewrites its whole table |
| [3: one place for tables](ROADMAP.md#chapter-3-one-place-for-tables) | catalog, contracts and lineage; silver is Parquet from batch and Delta from CDC |
| [4: usable data](ROADMAP.md#chapter-4-usable-data) | gold and a query engine (O6), so Metabase reads the source databases |
| [5](ROADMAP.md#chapter-5-controlled-access) and [6](ROADMAP.md#chapter-6-agents) | everything; they need chapters 2 to 4 |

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
