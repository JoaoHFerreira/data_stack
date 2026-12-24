# What is missing

Only what is still open, from a review of the whole repository on 2026-12-22 and what the work on it found since. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points), where the `O` numbers come from; larger topics are in
[ROADMAP.md](ROADMAP.md). A fix removes its lines here, in the same pull request.

## Take a gap in a new session

**Paused:** the owner asked on 2026-12-23 to start nothing new. Take a gap only when the owner asks for it
([question 40](QUESTIONS.md)).

1. Choose a row of [Open now](#open-now) that waits for nothing, or the next step of
   [the data portal](#the-data-portal-step-by-step).
2. Start the session with the model of that row, and write: `/gap-analysis run O18`.
3. [What can run at the same time](#what-can-run-at-the-same-time) says which rows are safe in parallel.
   Use one session and one branch per gap.

**Complexity and model** are a judgment, not a measurement. They follow the cost of a mistake, not the
number of lines ([the scale](../.claude/skills/gap-analysis/SKILL.md)). When both a design and a build
are needed, the first model designs and the second builds. If a model fails the same check twice, use
the next one: `haiku` → `sonnet` → `opus` → `fable`.

## Open now

The column *Needs first* says what each one waits for. Easiest first.

| ID | Gap | Complexity | Model | Needs first | Why this level |
|---|---|---|---|---|---|
| [O18](#o18-the-demo-was-never-run-on-a-laptop) | The demo was never run on a laptop | Medium | `sonnet` | a computer with Docker that can start the cluster ([question 32](QUESTIONS.md#quick-yes-or-no)) | the scripts are tested; the numbers of the page are not |
| [O38](#o38-every-night-reads-every-table-in-full) | Every night reads every table in full | Very high | `fable`, then `opus` | a talk with the owner ([chapter 2](ROADMAP.md#chapter-2-know-when-it-breaks)) | changes the contract of every engine |
| [O38](#o38-every-night-reads-every-table-in-full), second part | No safe way to load a past day again (was O39) | High | `opus` | the row above | can overwrite good data |

## Waits for the owner

The last column is the number of the question in [QUESTIONS.md](QUESTIONS.md). The model is for the work after the answer.

| ID | Gap | Complexity | Model | Question |
|---|---|---|---|---|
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
| [O42](#o42-the-portal-cannot-show-rows-of-live-and-raw-tables) | The portal shows no rows of live and raw tables | High | `opus` | [what to show of a deleted row](#o42-the-portal-cannot-show-rows-of-live-and-raw-tables) |

## The data portal, step by step

O30: the portal reads every tool on its list now, and can open a pull request on GitHub. The first real one waits for a token of
the owner ([checkpoint 6](detailed-todo/portal-connections.md#checkpoints)). These are the steps of
[portal-connections.md](detailed-todo/portal-connections.md) that are left; that page says what each one brings and needs. **One session, one step at a time**, in
this order, from the easiest to the most difficult, as the owner decided.

| Step | Connect | Complexity | Model |
|---|---|---|---|
| 13 | Sign-in and roles, with [the portal's own tables](detailed-todo/portal-database.md) (designed). Question 8 | Very high | `fable`, then `opus` |
| 14 | Start a run, load a past day (needs the second part of O38) | High | `opus` |
| 15 | CDC from a form | Very high | `fable`, then `opus` |
| 16 | New kinds of sources | Very high | `fable`, then `opus` |
| 17 | Data API | Very high | `fable`, then `opus` |

## Parked or blocked

The owner decided on 2026-12-22 to do only what runs locally, so nothing that needs AWS is started.

| ID | Gap | Complexity | Model | Waits for |
|---|---|---|---|---|
| [O1](#o1-first-aws-deployment) | First AWS deployment, its eight known parts, and a restore that was tried | High | `opus` | an AWS account |
| O7 | The security exception for Netty; it ends on 2027-03-31 | Low | `haiku` | a pyspark release with Netty 4.2.17 or newer |

Topics of [roadmap](ROADMAP.md) chapters 3 to 6 that are not in this list, such as one table format for all
of silver, become gaps after the owner has discussed them.

## What can run at the same time

Nothing on this page can start without an answer, a laptop or a talk. These do not touch each other:

```mermaid
flowchart LR
  L["A laptop with Docker"] --> B[O18]
  Q["Answers of the owner"] --> F["O42, rows of live tables"]
  Q --> D["O17, checks on live tables"]
  Q --> S["O40, security settings"]
  K["A token of the owner"] --> G["O30, first real request"]
  T["A talk with the owner"] --> I["O38, then loading a past day"]
```

The questions are in [QUESTIONS.md](QUESTIONS.md). The tasks of the [self-service plan](self-service-plan.md#all-tasks) have their own list.

Every fix also edits this page and [CHECKLIST.md](CHECKLIST.md), so merge one at a time and update the
next branch first. The more pull requests are open, the longer each one waits for CI: GitHub runs 20 jobs at a time, and a full run has 34.

## Evidence and fixes

### O1: first AWS deployment

Nothing was ever deployed on AWS: Terraform is only applied on kind, in CI. The owner parked everything that needs an account.
What is known to be missing or wrong keeps its own number:

| Part | Complexity | Model | Also waits for |
|---|---|---|---|
| [O28](#o28-pipelines-on-aws-ask-for-images-that-do-not-exist): pipelines ask for images that do not exist | Medium | `sonnet` | built on `claude/gap-o28-pipeline-image-tag` |
| [O29](#o29-airflow-on-aws-finds-no-pipelines): Airflow finds no pipelines | Medium | `sonnet` | – |
| [O55](#o55-the-setup-of-the-databases-cannot-start-on-aws): the setup of the source databases cannot start | Medium | `sonnet` | question 30: it can be repaired without an account |
| [O56](#o56-airflow-and-metabase-keep-an-old-password-on-aws): Airflow and Metabase keep an old database password | High | `opus` | question 34 |
| O6: a query engine, and dashboards on gold: steps 4 to 6 of [query-engine.md](detailed-todo/query-engine.md#steps) | High | `opus` | question 9, for the last step |
| [O45](#o45-the-portal-has-no-rights-on-aws): the portal has no rights | Medium | `sonnet` | a chart for the portal, and its sign-in |
| [O57](#o57-the-cheaper-machines-on-aws-are-never-used): the cheaper machines are never used | High | `opus` | question 35 |
| O5: Kafka login with IAM, in the Connect image and the applier. Until then SCRAM or TLS | High | `opus` | only if MSK is used |

**Order of the first deployment:** first apply with `enable_platform=false`, then the MySQL binlog retention and
`CREATE DATABASE metabase` by hand, then the platform. Dev first; prod also needs a self-hosted runner. Then try a restore.

#### O28: pipelines on AWS ask for images that do not exist

Terraform never tells Airflow which image tag was deployed, so the Variable `data_stack_image_tag`
stays `dev`, and the release pipeline never publishes that tag. Every task would fail to start its
pod. A deploy also only warns when an image is missing.

**Fix:** built and tested without AWS, on the branch: one tag for the charts and the pipelines, and a
deploy that stops when an image is missing. `main` has moved on since: merge it into the branch first. Six files
conflict, `ci/components.toml` and five documents, and all its tests must run again.

#### O29: Airflow on AWS finds no pipelines

The airflow chart reads the pipelines from an example address, `your-org/data_stack`, and Terraform
does not set the real one. It also follows `main`, so production would get a new pipeline before its
deployment is approved.

**Fix:** Terraform sets the repository and the deployed commit, and a credential if the repository is
private.

#### O45: the portal has no rights on AWS

The portal runs on a laptop only. On AWS two things are missing that exist locally:

- a role that may read the lake ([the rights it needs](../portal/README.md#lake));
- the Secrets `db-commerce-catalog-reader` and `db-operations-catalog-reader`, for the user that sees only the names of
  the source tables ([contract](../k8s/RUNTIME_CONTRACT.md)). Without them that user is not created.

**Fix:** both in Terraform, together with the portal's own chart, and after it has a sign-in (step 13).

#### O55: the setup of the databases cannot start on AWS

Two Jobs create the users in the source databases. They run in the namespace `sources` and need the passwords of
`bronze_reader` and `debezium` there, as the [contract](../k8s/RUNTIME_CONTRACT.md) says. The Terraform module `k8s_secrets`
copies them only to the namespaces of the pipelines, the dashboards and CDC. Read in the code, not tried on AWS.

**Fix:** `sources` in the four entries of `namespaces`, and a Terraform test that compares them with the contract.

#### O56: Airflow and Metabase keep an old password on AWS

RDS replaces the master password of a database by itself. `airflow-metadata` and `metabase-appdb` hold a copy of it, which
is only written again when `revision` of `k8s_secrets` changes, and `aws_stack` does not pass that setting on. After the
first replacement both would lose their database.

**Fix:** users of their own for Airflow and Metabase, with passwords that only we replace; or something that copies the
new one: [question 34](QUESTIONS.md#needs-some-thought).

#### O57: the cheaper machines on AWS are never used

The group of spot machines, `batch`, is meant for the processors. It has a mark that keeps other work away, no pod says that
it may run there, and nothing installed starts a machine when it is needed. So all work runs on the two machines of `system`.

**Fix:** an autoscaler, and the setting in the processor pods that allows `batch`; or remove the group: [question 35](QUESTIONS.md#needs-some-thought).

### O9: `main` is not protected

GitHub has no rulesets, so a pull request with failing checks can be merged. The rules in
[ci/rulesets/](../ci/rulesets/) are ready for one maintainer: a pull request and a green
`ci-success`, without an approval.

**Fix:** an administrator runs `ci/scripts/apply-rulesets.sh` ([how, and how to undo it](../ci/README.md)).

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

### O38: every night reads every table in full

Every job of `commerce__lake_daily` rewrites its whole table. The bronze spec has no way to read only what
changed since the last run. This is fine for the size of the simulator, not for a large table.

**Fix:** a design first: how a job knows what changed, what happens to deleted rows, and how it starts
again after a failure. Then both specs, three engines and the conformance suite together.

**Loading a past day** (was O39). `catchup` is off and the jobs do not know which day they run for, so repeating a past day reads today's
data. There is no written procedure. It needs the design above first; then a tested command for one table and a range of days.

### O40: security settings of the repository

The repository is public, but has no `SECURITY.md` and private vulnerability reporting is off, so nobody
knows where to report a weakness. GitHub's `dependabot_security_updates` is `disabled`, so a known weakness waits for the weekly update.

**Fix:** the owner turns on private reporting and security updates; a short `SECURITY.md` points to it.

### O42: the portal cannot show rows of live and raw tables

The portal shows rows only of tables that have a [definition](../analytics/README.md), because the definition
says which columns are personal. The bronze tables have none. The live tables (CDC) have one, but their rows are closed on purpose: they
can hold rows that the source deleted, and columns that only say how a change arrived.

**Fix:** the owner decides what to show of a deleted row and of the CDC columns. Then open the live tables in
`portal/server/src/portal_server/connections/lake.py` (`CLOSED`), without the personal columns. Then definitions for bronze.
Checks on CDC tables themselves are O17.
