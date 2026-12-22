# What is missing

Only what is still open, from a review of the whole repository on 2026-12-22. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points), where the `O` numbers come from; larger topics are in
[ROADMAP.md](ROADMAP.md). A fix removes its lines here, in the same pull request.

## Take a gap in a new session

1. Choose a row that waits for nothing, in [Finish first](#finish-first) or [Open now](#open-now).
2. Start the session with the model of that row, and write: `/gap-analysis run O31`.
3. [What can run at the same time](#what-can-run-at-the-same-time) says which rows are safe in parallel.
   Use one session and one branch per gap.

**Complexity and model** are a judgment, not a measurement. They follow the cost of a mistake, not the
number of lines ([the scale](../.claude/skills/gap-analysis/SKILL.md)). When both a design and a build
are needed, the first model designs and the second builds. If a model fails the same check twice, use
the next one: `haiku` → `sonnet` → `opus` → `fable`.

## Finish first

Built and tested on a branch, but not on `main`. **One session, one at a time, from the top:** each
branch already contains the ones above it, or edits the same files.

| # | ID | What | Branch | Left to do | Complexity | Model |
|---|---|---|---|---|---|---|
| 1 | O30 | The screens of the data portal | `claude/data-portal-ui`, #50 | merge when green | Low | `haiku` |
| 2 | O6 | Every gold column has a meaning and a check | `claude/gap-o6-1-table-definitions`, #52 | merge when green | Low | `haiku` |
| 3 | O22 | The Kafka Connect image for Kubernetes is published | `claude/gap-o22-connect-image`, #54 | merge when green | Low | `haiku` |
| 4 | O25 | One Metabase version in Compose and the chart | `claude/gap-o25-metabase-version`, #60 | merge when green, **not before 2026-12-22 21:29 UTC**: the release must be 7 days old | Low | `haiku` |
| 5 | O30 | Portal step 1: the real tables of this repository | `claude/portal-1-files` | update from `main`, open the pull request | Medium | `sonnet` |
| 6 | O26 | Lineage of batch bronze and silver, by column and row | `claude/gap-lineage-main` | update from `main`, open the pull request; its first cluster run is in CI | Medium | `sonnet` |
| 7 | O18 | A demo of the whole platform: `make demo` | `claude/gap-o18-demo` | the same; then try it on a laptop and measure memory | Medium | `sonnet` |
| 8 | O6 | Trino: SQL on gold, on a laptop | `claude/gap-o6-2-trino` | the same; Trino has never run inside the cluster test | High | `opus` |
| 9 | O6 | A Metabase dashboard on gold | `claude/gap-o6-3-metabase-gold` | **unfinished**: all tests after its last merge, and the question asked through Metabase in the cluster test. Needs 4 and 8 | High | `opus` |

## Open now

These wait for no answer from the owner, unless the column says so. Easiest first.

| ID | Gap | Complexity | Model | Needs first | Why this level |
|---|---|---|---|---|---|
| [O33](#o33-the-scripts-folder-is-not-checked) | `scripts/`: snapshots fail in a linked worktree, and CI does not check the folder | Low | `haiku` | nothing | one line and one check |
| [O34](#o34-documents-that-contradict-the-code) | Four documents contradict the code, and one image has a moving tag | Low | `haiku` | nothing | text; easy to see when wrong |
| [O31](#o31-image-tests-never-run-in-ci) | The tests of the processor images never run in CI | Medium | `sonnet` | nothing | CI for all the processors |
| [O32](#o32-dependabot-runs-that-fail) | Dependabot runs fail for the Helm charts and for DuckDB | Medium | `sonnet` | nothing | the cause is in a tool we do not control |
| [O35](#o35-terraform-ignores-a-misspelled-setting) | Terraform ignores a misspelled setting | Medium | `sonnet` | nothing | one variable that dev and prod share |
| [O26](#o26-lineage-stops-at-batch-silver) | Lineage of CDC tables | Medium | `sonnet` | row 6 above | one tool; needs the applier's job file understood |
| [O26](#o26-lineage-stops-at-batch-silver) | Lineage of gold tables | High | `opus` | rows 6 and 9 | reads any SQL; a wrong answer looks right |
| [O36](#o36-pull-requests-wait-for-each-other-in-ci) | Several pull requests at once make each other wait in CI | High | `opus` | O31 | a mistake here lets bad changes pass as green |
| [O37](#o37-a-new-source-column-goes-unnoticed) | A new source column enters the lake unnoticed | High | `opus` | rows 5 and 6 | three engines, the definitions and CDC |
| [O38](#o38-every-night-reads-every-table-in-full) | Every night reads every table in full | Very high | `fable`, then `opus` | a talk with the owner ([chapter 2](ROADMAP.md#chapter-2-know-when-it-breaks)) | changes the contract of every engine |
| [O39](#o39-no-safe-way-to-load-a-past-day-again) | No safe way to load a past day again | High | `opus` | O38 | can overwrite good data |

## Waits for the owner

The [question](#questions-for-the-owner) is in the last column. The model is for the work after the answer.

| ID | Gap | Complexity | Model | Question |
|---|---|---|---|---|
| [O15](#o15-no-license) | No license | Low | `haiku` | 1 |
| [O40](#o40-security-settings-of-the-repository) | No way to report a weakness; security updates are off | Low | `haiku` | 2 |
| [O9](#o9-main-is-not-protected) | `main` is not protected | Medium | `sonnet` | 3 |
| [O20](#o20-alerts-reach-nobody) | Alerts reach nobody | Medium | `sonnet` | 4 |
| [O20](#o20-alerts-reach-nobody) | Nobody notices when the whole cluster is gone | Medium | `sonnet` | 4 |
| [O17](#o17-tables-without-quality-checks) | Checks on CDC tables, links between tables, freshness | High | `opus` | 5 |
| [O17](#o17-tables-without-quality-checks) | Source and lake compared after each load | Medium | `sonnet` | 5, and the row above |
| [O17](#o17-tables-without-quality-checks) | Shared rules, written once per domain | High | `opus` | 5 |
| [O17](#o17-tables-without-quality-checks) | A limit for missing values, and masking, in three engines | Very high | `fable`, then `opus` | 5, 6 |
| [O23](#o23-personal-data-is-kept-and-readable) | Unused personal columns are copied into the lake | High | `opus` | 6 |
| [O23](#o23-personal-data-is-kept-and-readable) | A deleted customer stays in the lake | High | `opus` | 6 |
| [O24](#o24-cdc-misses-cascaded-deletes-in-mysql) | CDC misses cascaded deletes in MySQL | High | `opus` | 7 |

## The data portal, step by step

O30: steps 2 to 17 of [portal-connections.md](detailed-todo/portal-connections.md), which says what each
one brings and needs. **One session, one step at a time**, as the owner decided. Step 1 is in
[Finish first](#finish-first).

| Step | Connect | Complexity | Model |
|---|---|---|---|
| 2 | The lake: rows, sizes, freshness, with a key that can only read | Medium | `sonnet` |
| 3 | Quality results | Medium | `sonnet` |
| 4 | Metabase: links to dashboards | Low | `haiku` |
| 5 | Airflow, only reading: opens its API, with a new user | High | `opus` |
| 6 | Prometheus and its alerts | Medium | `sonnet` |
| 7 | Lineage | Medium | `sonnet` |
| 8 | Trino: rows and results, with a limit per query | High | `opus` |
| 9 | Names of the tables in the source databases | High | `opus` |
| 10 | GitHub: a request becomes a pull request. Question 8 | High | `opus` |
| 11 | Gold tables from a form | High | `opus` |
| 12 | Bronze and silver from a form | Very high | `fable`, then `opus` |
| 13 | Sign-in and roles. Question 8 | Very high | `fable`, then `opus` |
| 14 | Start a run, load a past day (needs O39) | High | `opus` |
| 15 | CDC from a form | Very high | `fable`, then `opus` |
| 16 | New kinds of sources | Very high | `fable`, then `opus` |
| 17 | Data API | Very high | `fable`, then `opus` |

## Parked or blocked

The owner decided on 2026-12-22 to do only what runs locally, so nothing that needs AWS is started.

| ID | Gap | Complexity | Model | Waits for |
|---|---|---|---|---|
| O1 | First AWS deployment, and a restore that was tried | High | `opus` | an AWS account |
| [O28](#o28-pipelines-on-aws-ask-for-images-that-do-not-exist) | Pipelines on AWS ask for images that do not exist | Medium | `sonnet` | O1. Built on `claude/gap-o28-pipeline-image-tag` |
| [O29](#o29-airflow-on-aws-finds-no-pipelines) | Airflow on AWS finds no pipelines | Medium | `sonnet` | O1 |
| O6 | Athena and Glue, steps 4 to 6 of [query-engine.md](detailed-todo/query-engine.md#steps) | High | `opus` | O1 |
| O5 | Kafka login with IAM | High | `opus` | O1, and only if MSK is used |
| O7 | The security exception for Netty; it ends on 2027-03-31 | Low | `haiku` | a pyspark release with Netty 4.2.17 or newer |

Topics of [roadmap](ROADMAP.md) chapters 3 to 6 that are not in this list, such as one table format for all
of silver, become gaps after the owner has discussed them.

## What can run at the same time

```mermaid
flowchart LR
  subgraph now [Five sessions can start now]
    A[Finish first, 1 to 9]
    B[O31 image tests]
    C[O32 Dependabot]
    D[O33, then O34]
    E[O35 Terraform]
  end
  A --> P[Portal steps 2 to 17]
  A --> L[O26 lineage of CDC and gold]
  A --> N[O37 new columns]
  B --> Q[O36 CI queue]
```

| Session | Edits | Watch out |
|---|---|---|
| Finish first | almost every folder | it merges, so the other sessions update from `main` before they open a pull request |
| O31 | `.github/workflows/_component.yml`, `processors/*/*/Makefile` | not at the same time as O36, which edits the same workflows |
| O32 | `.github/dependabot.yml`, `processors/duckdb/bronze/` | rows 5 and 6 of Finish first add one line to `dependabot.yml` |
| O33, then O34 | `scripts/`, `ci/`; then documents | O34 edits `ci/README.md`, which row 7 also edits |
| O35 | `terraform/envs/aws-*`, `terraform/modules/aws_stack/` | nothing |

Every fix also edits this page and [CHECKLIST.md](CHECKLIST.md), so merge one at a time and update the
next branch first. The more pull requests are open, the longer each one waits for CI (O36).

## Evidence and fixes

### O9: `main` is not protected

GitHub has no rulesets, so a pull request with failing checks can be merged. The rules in
[ci/rulesets/](../ci/rulesets/) are ready for one maintainer: a pull request and a green
`ci-success`, without an approval.

**Fix:** an administrator runs `ci/scripts/apply-rulesets.sh` ([how, and how to undo it](../ci/README.md)).

### O15: no license

The repository is public without a `LICENSE` file, so by default nobody else may reuse the code.

### O17: tables without quality checks

Batch silver has rules, a quarantine and stored results. Still missing:

- CDC silver tables take whatever the source holds.
- Nothing checks links between tables, or how fresh a table is.
- Bronze is compared with the source only in the end-to-end test, not after each load.
- Rules that many tables share are repeated in every job.

**Fix:** the steps in [data-quality.md](detailed-todo/data-quality.md#steps).

### O20: alerts reach nobody

The alerts are proven on kind in CI ([e2e/observability](../e2e/observability/README.md)), but the
[chart](../k8s/charts/observability/README.md) has no address to send them to: its only receiver is
`ui-only`. And when the cluster is gone, its alerts are gone too.

**Fix:** a receiver in the chart, with its secret outside Git, and a test that a message arrives. Then a
check outside the cluster that expects a sign of life.

### O23: personal data is kept and readable

- The CDC table `customers` only marks a deleted customer as deleted; the personal data stays.
- `bronze_orders` copies personal columns that nothing uses.
- Nothing is masked in silver.
- The CDC change log and the layers `raw`, `bronze`, `silver` and `gold` have no expiry date.

**Fix:** the owner chooses which columns to keep; the proposal per column is in
[data-quality.md](detailed-todo/data-quality.md#personal-data).

### O24: CDC misses cascaded deletes in MySQL

When MySQL deletes child rows through `ON DELETE CASCADE`, it does not write them to its log, so they
stay in the lake. It is [documented](../cdc/README.md), not solved.

**Fix, if the owner wants one:** design it first. One way is a regular comparison of the keys in the
source and in the lake.

### O26: lineage stops at batch silver

The tool on `claude/gap-lineage-main` follows a column or a row through batch bronze and silver. The CDC
tables, gold and the dashboards are not covered.

**Fix:** step 6 (CDC) and step 8 (gold) of the design, `docs/detailed-todo/lineage.md` on that branch.

### O28: pipelines on AWS ask for images that do not exist

Terraform never tells Airflow which image tag was deployed, so the Variable `data_stack_image_tag`
stays `dev`, and the release pipeline never publishes that tag. Every task would fail to start its
pod. A deploy also only warns when an image is missing.

**Fix:** built and tested without AWS, on the branch: one tag for the charts and the pipelines, and a
deploy that stops when an image is missing.

### O29: Airflow on AWS finds no pipelines

The airflow chart reads the pipelines from an example address, `your-org/data_stack`, and Terraform
does not set the real one. It also follows `main`, so production would get a new pipeline before its
deployment is approved.

**Fix:** Terraform sets the repository and the deployed commit, and a credential if the repository is
private.

### O31: image tests never run in CI

Four processors have tests that run their finished image. In CI none of them is executed, and the jobs
are green:

| Processor | In the log of the [nightly run](https://github.com/JoaoHFerreira/data_stack/actions/runs/51050334206) |
|---|---|
| `duckdb/silver`, `duckdb/gold` | `SKIPPED ... image duckdb-silver:dev not built (make image)`, and the same for gold |
| `spark/bronze`, `spark/silver` | `3 deselected`, `2 deselected`: `make test-integration` leaves them out, and nothing calls `make test-image` |

The end-to-end test does run these images, but only with the jobs of one pipeline.

**Fix:** run these tests in the `image` job, where the image was just built. A missing image must fail
there, not skip. The Rust images and `duckdb/bronze` only have `make smoke`, which CI does not call either.

### O32: Dependabot runs that fail

- **Helm charts:** every recent run on `main` ends in an error: `could not find protocol handler for: file`.
  Each chart depends on our own library through `file://../common`, which Dependabot cannot read. It
  still opened one update, so which updates are lost is not known.
- **DuckDB in `duckdb/bronze`:** `dependency_file_not_resolvable`. The extensions need exactly the same
  version as DuckDB, and Dependabot raises only one of them. So bronze stays on 2.0.0, while silver and
  gold are on 2.0.1.

**Fix:** move the DuckDB packages of bronze together, and group them in `.github/dependabot.yml`. For the
charts, find a configuration that skips `common`; if there is none, write down what to check by hand.

### O33: the scripts folder is not checked

- `scripts/checkpoint.sh save` fails in a linked worktree, which is where parallel agents work:
  `index file smaller than expected`. It copies `.git/index`, but there `.git` is a file.
- No component of `ci/components.toml` covers `scripts/`, so CI never checks these two scripts.
  ShellCheck finds no problem in them today.

**Fix:** `git rev-parse --git-path index` in the script; the folder in the `ci` component, with ShellCheck
and a test that saves from a linked worktree.

### O34: documents that contradict the code

| Where | It says | But |
|---|---|---|
| `terraform/README.md`, first diagram | a pull request plans dev and prod | `.github/workflows/ci.yml` plans dev only |
| `ci/README.md`, environment `aws-prod` | prevent self-review | with one maintainer nobody could approve a deployment |
| `k8s/RUNTIME_CONTRACT.md`, `cdc-applier` | it writes `silver/*` and `_cdc/*` | the chart also writes a change log to `bronze/cdc`, and Terraform allows it |
| `docs/CHECKLIST.md`, rows Kubernetes charts and End-to-end test | 8 charts; only keys are compared | there are more charts, and gold is compared by value. Correct them after #50, which edits the next row |
| `airflow/docker-compose.yml` | – | `alpine:latest` is a moving tag; every other image has a version |

### O35: Terraform ignores a misspelled setting

`stack` in `terraform/envs/aws-dev` and `aws-prod` has `type = any`. A misspelled key, such as
`deletion_protecton`, is accepted, and `main.tf` then uses the default: it reads each key with
`lookup(var.stack, ..., default)`.

**Fix:** a type that names every key, or a check that refuses unknown ones, with a test for a wrong key.
It can be tested without AWS.

### O36: pull requests wait for each other in CI

A full run has 74 jobs. Alone, the nightly run needed 18 minutes; a
[push to `main`](https://github.com/JoaoHFerreira/data_stack/actions?query=branch%3Amain) while other pull
requests were being tested needed 57.

**Fix:** fewer jobs, for example lint and unit tests of a component in one job, and images built once and
shared by the end-to-end tests. Measure before and after. `ci-success` must still fail when any part
fails, is cancelled or is missing.

### O37: a new source column goes unnoticed

A missing or badly typed column fails a job. A new one does not: batch jobs that read a whole table pass
it on to silver, and CDC adds it by itself. If it holds personal data, nobody knows
([data-quality.md](detailed-todo/data-quality.md#what-the-tables-need)).

**Fix:** compare the columns that each run wrote, which the lineage branch records, with the table's
definition, and report what is not described. The owner decides later whether that is a warning or a stop.

### O38: every night reads every table in full

Every job of `commerce__lake_daily` rewrites its whole table. The bronze spec has no way to read only what
changed since the last run. This is fine for the size of the simulator, not for a large table.

**Fix:** a design first: how a job knows what changed, what happens to deleted rows, and how it starts
again after a failure. Then both specs, three engines and the conformance suite together.

### O39: no safe way to load a past day again

`catchup` is off and the jobs do not know which day they run for, so repeating a past day reads today's
data. There is no written procedure.

**Fix:** after O38, a tested command for one table and a range of days.

### O40: security settings of the repository

The repository is public, but has no `SECURITY.md` and private vulnerability reporting is off, so nobody
knows where to report a weakness. GitHub's `dependabot_security_updates` is `disabled`, so a known weakness waits for the weekly update.

**Fix:** the owner turns on private reporting and security updates; a short `SECURITY.md` points to it.

## Questions for the owner

1. License (O15): Apache 2.0 or MIT? Recommended: Apache 2.0.
2. Turn on private vulnerability reporting and Dependabot security updates (O40)? Recommended: yes.
3. Turn on the protection of `main` (O9)? Recommended: yes.
4. Where do alerts go: Slack, e-mail or a pager (O20)?
5. Data quality (O17): the decisions in
   [data-quality.md](detailed-todo/data-quality.md#what-the-owner-decides). Recommended: our own rules
   before the write, dbt tests after it.
6. Which personal columns stay, and does deleting a customer erase the data in the lake (O23)?
7. Cascaded deletes in MySQL (O24): solve or accept?
8. Portal: which GitHub identity opens its pull requests (step 10), and which sign-in does the company
   use (step 13)?
9. After its dashboards read gold, may Metabase lose its access to the source databases (O6)?
10. Are the [proposed definitions](business-rules.md#proposed-not-confirmed-by-the-owner) of the gold
    tables right?
11. Is self-service for our own company, or a product to sell? See
    [self-service.md](detailed-todo/self-service.md#what-the-owner-decides).
12. Close pull request #4 (Spark 4.3)? Recommended: yes, its content is on `main`.
