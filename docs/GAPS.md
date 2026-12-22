# What is missing

Only what is still open, from a review of the whole repository on 2026-12-22. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points), where the `O` numbers come from; larger topics are in
[ROADMAP.md](ROADMAP.md). A fix removes its lines here, in the same pull request.

## Take a gap in a new session

1. Choose a row of [Open now](#open-now) that waits for nothing, or the next step of
   [the data portal](#the-data-portal-step-by-step).
2. Start the session with the model of that row, and write: `/gap-analysis run O36`.
3. [What can run at the same time](#what-can-run-at-the-same-time) says which rows are safe in parallel.
   Use one session and one branch per gap.

**Complexity and model** are a judgment, not a measurement. They follow the cost of a mistake, not the
number of lines ([the scale](../.claude/skills/gap-analysis/SKILL.md)). When both a design and a build
are needed, the first model designs and the second builds. If a model fails the same check twice, use
the next one: `haiku` → `sonnet` → `opus` → `fable`.

## Open now

These wait for no answer from the owner, unless the column says so. Easiest first.

| ID | Gap | Complexity | Model | Needs first | Why this level |
|---|---|---|---|---|---|
| [O43](#o43-images-are-published-without-their-tests) | Images are published without their tests, and three images are never tested with data | Medium | `sonnet` | nothing | the release workflow, and tests that exist for other images |
| [O44](#o44-nobody-proposes-newer-images-for-the-charts) | Nobody proposes newer images for the charts | Medium | `sonnet` | nothing | the cause is in a tool we do not control |
| [O18](#o18-the-demo-was-never-run-on-a-laptop) | The demo was never run on a laptop | Medium | `sonnet` | a computer with Docker that can start the cluster | the scripts are tested; the numbers of the page are not |
| [O26](#o26-lineage-stops-at-batch-silver) | Lineage of CDC tables | Medium | `sonnet` | nothing | one tool; needs the applier's job file understood |
| [O26](#o26-lineage-stops-at-batch-silver) | Lineage of gold tables | High | `opus` | nothing | reads any SQL; a wrong answer looks right |
| [O6](#o6-no-dashboard-on-gold) | A Metabase dashboard on gold | High | `opus` | nothing | Trino, Metabase and the cluster test together |
| [O36](#o36-pull-requests-wait-for-each-other-in-ci) | Several pull requests at once make each other wait in CI | High | `opus` | nothing | a mistake here lets bad changes pass as green |
| [O37](#o37-a-new-source-column-goes-unnoticed) | A new source column enters the lake unnoticed | High | `opus` | nothing | three engines, the definitions and CDC |
| [O42](#o42-the-portal-cannot-show-rows-of-live-and-raw-tables) | The portal shows no rows of live and raw tables, and no check results of gold | High | `opus` | T9 of the [plan](self-service-plan.md#t9-describe-the-live-tables) for the live tables | a personal column that is not marked would be shown |
| [O38](#o38-every-night-reads-every-table-in-full) | Every night reads every table in full | Very high | `fable`, then `opus` | a talk with the owner ([chapter 2](ROADMAP.md#chapter-2-know-when-it-breaks)) | changes the contract of every engine |
| [O39](#o39-no-safe-way-to-load-a-past-day-again) | No safe way to load a past day again | High | `opus` | O38 | can overwrite good data |

## Waits for the owner

The last column is the number of the question in [QUESTIONS.md](QUESTIONS.md). The model is for the work after the answer.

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

O30: the steps of [portal-connections.md](detailed-todo/portal-connections.md) that are not connected yet. That page
says what each one brings and needs. **One session, one step at a time**, in
this order, from the easiest to the most difficult, as the owner decided.

| Step | Connect | Complexity | Model |
|---|---|---|---|
| 4 | Metabase: links to dashboards. Needs the dashboard of O6 | Low | `haiku` |
| 5 | Airflow, only reading: opens its API, with a new user | High | `opus` |
| 8 | Trino: rows and results, with a limit per query | High | `opus` |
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
| [O45](#o45-the-portal-has-no-rights-on-aws) | The portal has no rights on AWS | Medium | `sonnet` | O1 |
| O5 | Kafka login with IAM | High | `opus` | O1, and only if MSK is used |
| O7 | The security exception for Netty; it ends on 2027-03-31 | Low | `haiku` | a pyspark release with Netty 4.2.17 or newer |

Topics of [roadmap](ROADMAP.md) chapters 3 to 6 that are not in this list, such as one table format for all
of silver, become gaps after the owner has discussed them.

## What can run at the same time

```mermaid
flowchart LR
  subgraph now [Can start now]
    A[O6 dashboard]
    B[O26 lineage of CDC and gold]
    C[O36 CI queue]
    D[O37 new columns]
    E["Portal steps 5 and 8"]
  end
  A --> P4[Portal step 4]
  C --> F["O43 and O44, images"]
  E --> P11[Portal step 11]
```

Portal step 11 also needs step 10, which waits for the owner ([question 8](QUESTIONS.md#needs-some-thought)).

| Session | Edits | Watch out |
|---|---|---|
| O6 | `metabase/`, `k8s/charts/metabase/`, `e2e/` | portal step 8 also uses the `trino` chart |
| O26 | `lineage/` | the portal shows what the tool answers, so run the portal's tests too |
| O36 | `.github/workflows/`, `ci/` | not at the same time as O43, which edits the same workflows |
| O37 | the processors, `cdc/`, `analytics/` | O42 also edits `analytics/tables/` |
| Portal steps 5 and 8 | `portal/`, and the chart of the tool | both add a line to `connections/known.py` and to `portal/README.md`: keep both sides |

Every fix also edits this page and [CHECKLIST.md](CHECKLIST.md), so merge one at a time and update the
next branch first. The more pull requests are open, the longer each one waits for CI (O36).

## Evidence and fixes

### O6: no dashboard on gold

Trino answers SQL on the gold tables on a laptop ([chart](../k8s/charts/trino/README.md)), but Metabase is not
connected to it. The branch `claude/gap-o6-3-metabase-gold` has a first version, and is not finished.

**Fix:** step 3 of [query-engine.md](detailed-todo/query-engine.md#steps): a job that connects Metabase, a first
dashboard, and one question asked through Metabase in the cluster test. The last step, taking the source
databases away from Metabase, waits for the owner ([question 9](QUESTIONS.md#quick-yes-or-no)).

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

### O18: the demo was never run on a laptop

`make demo` starts the whole platform ([demo.md](demo.md)). CI runs its scripts on kind, with 4 CPUs. Nobody has run it on
a laptop, so the memory in that page is the sum of what the charts ask for, not a measurement.

**Fix:** run `make demo` and `make demo-full` on a laptop, measure memory and time, and write both into the page.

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

The [lineage tool](../lineage/README.md) follows a column or a row through batch bronze and silver, and the portal
shows the answers for columns. The CDC tables, gold and the dashboards are not covered: there the portal says "We
cannot tell". It says the same for columns that a job does not name. The run records in the lake know those, but the
portal does not read them yet.

**Fix:** step 6 (CDC) and step 8 (gold) of [the design](detailed-todo/lineage.md#steps); then the run records in the portal.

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

**Fix:** compare the columns that each run wrote, which are in its [run record](../processors/BRONZE_JOB_SPEC.md),
with the table's definition, and report what is not described. The owner decides later whether that is a warning or a stop.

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

### O42: the portal cannot show rows of live and raw tables

- **Rows.** The portal shows rows only of tables that have a [definition](../analytics/README.md), because the definition
  says which columns are personal. The CDC tables and the bronze tables have none, so their pages say why no row
  is shown.
- **Checks.** The silver jobs store what each rule found. The gold job does not, so the page of a gold table lists its
  rules without a result.

**Fix:** definitions for the live tables (task T9 of the [plan](self-service-plan.md#t9-describe-the-live-tables), which waits for the
owner), then for bronze; stored results in the [gold spec](../processors/GOLD_JOB_SPEC.md), as in silver. Checks on
CDC tables themselves are O17.

### O43: images are published without their tests

- A pull request runs `make test-image` right after it builds an image. The release path builds the image again, in
  `.github/workflows/_publish.yml`, scans it and publishes it, but does not run these tests.
- The image tests of `duckdb/bronze`, `rust/bronze` and `rust/silver` only prove that the image starts. The tests of
  the other processors also move data. The images of `cdc` and `oltp_simulator` have no such test. The end-to-end tests run
  them all, but only with a few jobs.

**Fix:** `make test-image` in `_publish.yml`, before the push to the registry, and one small job with data for each
of these images.

### O44: nobody proposes newer images for the charts

Dependabot updates the dependencies of the charts, but not the images in `k8s/charts/*/values.yaml`, such as
MinIO and Trino. Our charts write an image as `{registry: ..., repository: ..., tag: ...}`. Dependabot then
asks the host `docker.io`, which it blocks, so the images are left out in `.github/dependabot.yml` and
[checked by hand](../k8s/README.md#upgrades).

**Fix:** a form of the image names that Dependabot can look up, or a small check of our own that lists newer tags.

### O45: the portal has no rights on AWS

The portal runs on a laptop only. On AWS two things are missing that exist locally:

- a role that may read the lake ([the rights it needs](../portal/README.md#lake));
- the Secrets `db-commerce-catalog-reader` and `db-operations-catalog-reader`, for the user that sees only the names of
  the source tables ([contract](../k8s/RUNTIME_CONTRACT.md)). Without them that user is not created.

**Fix:** both in Terraform, together with the portal's own chart, and after it has a sign-in (step 13).
