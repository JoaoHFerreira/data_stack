# What is missing

Only what is still open, from a review of the whole repository on 2026-12-22 and what the work on it found since. Status lives in
[CHECKLIST.md](CHECKLIST.md#open-points), where the `O` numbers come from; larger topics are in
[ROADMAP.md](ROADMAP.md). A fix removes its lines here, in the same pull request.

## Take a gap in a new session

**Paused:** the owner asked on 2026-12-23 to start nothing new. Take a gap only when the owner asks for it
([question 40](QUESTIONS.md)).

1. Choose a row of [Open now](#open-now) that waits for nothing, or the next step of
   [the data portal](#the-data-portal-step-by-step).
2. Start the session with the model of that row, and write: `/gap-analysis run O60`.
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
| [O46](#o46-the-rust-silver-image-is-often-built-from-nothing) | The `rust-silver` image is often built from nothing in CI | Medium | `sonnet` | some days of runs since #94 | the repair is in; whether it is enough shows only in later runs |
| O60 | Two small faults in the end-to-end tools ([row](CHECKLIST.md#open-points)) | Low | `haiku` | nothing | CI is not affected |
| [O18](#o18-the-demo-was-never-run-on-a-laptop) | The demo was never run on a laptop | Medium | `sonnet` | a computer with Docker that can start the cluster ([question 32](QUESTIONS.md#quick-yes-or-no)) | the scripts are tested; the numbers of the page are not |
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
| [O42](#o42-the-portal-cannot-show-rows-of-live-and-raw-tables) | The portal shows no rows of live and raw tables | High | `opus` | 22 |
| [O61](#o61-the-portal-knows-each-tool-by-its-name) | The portal knows each tool by its name, and a request cannot be built by a program | High | `opus` | 41, 42, 43 |

## The data portal, step by step

O30: the portal reads every tool on its list now. These are the steps of
[portal-connections.md](detailed-todo/portal-connections.md) that are left; that page says what each one brings and needs. **One session, one step at a time**, in
this order, from the easiest to the most difficult, as the owner decided.

| Step | Connect | Complexity | Model |
|---|---|---|---|
| 8, second half | Trino for clean tables: real results in "Combine tables", and the orders behind a number. [Question 19](QUESTIONS.md#needs-some-thought) | High | `opus` |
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
| O6 | A query engine and dashboards on gold on AWS: steps 4 to 6 of [query-engine.md](detailed-todo/query-engine.md#steps) | High | `opus` | O1 |
| [O45](#o45-the-portal-has-no-rights-on-aws) | The portal has no rights on AWS | Medium | `sonnet` | O1 |
| [O55](#o55-the-setup-of-the-databases-cannot-start-on-aws) | The setup of the source databases cannot start on AWS | Medium | `sonnet` | question 30 |
| [O56](#o56-airflow-and-metabase-keep-an-old-password-on-aws) | Airflow and Metabase keep an old database password on AWS | High | `opus` | O1, question 34 |
| [O57](#o57-the-cheaper-machines-on-aws-are-never-used) | The cheaper machines on AWS are never used | High | `opus` | O1, question 35 |
| O5 | Kafka login with IAM | High | `opus` | O1, and only if MSK is used |
| O7 | The security exception for Netty; it ends on 2027-03-31 | Low | `haiku` | a pyspark release with Netty 4.2.17 or newer |

Topics of [roadmap](ROADMAP.md) chapters 3 to 6 that are not in this list, such as one table format for all
of silver, become gaps after the owner has discussed them.

## What can run at the same time

O60 can start. O46 needs time, and the rest waits for an answer:

```mermaid
flowchart LR
  A["Some days of runs"] --> C[O46]
  L["A laptop with Docker"] --> B[O18]
  Q["Answers of the owner"] --> F["O42, rows of live tables"]
  Q --> G["Portal steps 8 and 10"]
  Q --> D["O17, checks on live tables"]
  T["A talk with the owner"] --> I["O38, then O39"]
  G --> H[Portal step 11]
```

The questions behind the arrows: [22, 19, 8, 5 and 15](QUESTIONS.md#needs-some-thought).

Every fix also edits this page and [CHECKLIST.md](CHECKLIST.md), so merge one at a time and update the
next branch first. The more pull requests are open, the longer each one waits for CI: GitHub runs 20 jobs at a time, and a full run has 34.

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

### O28: pipelines on AWS ask for images that do not exist

Terraform never tells Airflow which image tag was deployed, so the Variable `data_stack_image_tag`
stays `dev`, and the release pipeline never publishes that tag. Every task would fail to start its
pod. A deploy also only warns when an image is missing.

**Fix:** built and tested without AWS, on the branch: one tag for the charts and the pipelines, and a
deploy that stops when an image is missing. `main` has moved on since: merge it into the branch first. Six files
conflict, `ci/components.toml` and five documents, and all its tests must run again.

### O29: Airflow on AWS finds no pipelines

The airflow chart reads the pipelines from an example address, `your-org/data_stack`, and Terraform
does not set the real one. It also follows `main`, so production would get a new pipeline before its
deployment is approved.

**Fix:** Terraform sets the repository and the deployed commit, and a credential if the repository is
private.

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

The portal shows rows only of tables that have a [definition](../analytics/README.md), because the definition
says which columns are personal. The eight live tables (CDC) and the bronze tables have none, so their pages say why no
row is shown. For the same reason the portal lists the columns of a live table only when the lake is connected, and the
nightly check for new columns warns about a live table only when the name of a column sounds personal.

**Fix:** definitions in `analytics/tables/silver/sales` and `operations` (task T9 of the
[plan](self-service-plan.md#t9-describe-the-live-tables)), after the owner has said who writes them; then for bronze.
Checks on CDC tables themselves are O17.

### O45: the portal has no rights on AWS

The portal runs on a laptop only. On AWS two things are missing that exist locally:

- a role that may read the lake ([the rights it needs](../portal/README.md#lake));
- the Secrets `db-commerce-catalog-reader` and `db-operations-catalog-reader`, for the user that sees only the names of
  the source tables ([contract](../k8s/RUNTIME_CONTRACT.md)). Without them that user is not created.

**Fix:** both in Terraform, together with the portal's own chart, and after it has a sign-in (step 13).

### O46: the `rust-silver` image is often built from nothing

From nothing it takes about 12 minutes in CI, most of it the compiler. All caches of the repository share one limit, 10 GB
unless it was changed. Every pull request saved its own copies, far more than that in a day by the sizes in the logs, so GitHub
dropped layers within minutes or hours. Since [#94](https://github.com/JoaoHFerreira/data_stack/pull/94) pull requests only
read the caches, and runs of `main` write them ([the rule](../ci/AGENTS.md#gotchas)).

**Left:** see whether it is enough. The first pull requests since then found the layers, and the job took about
2 minutes. In the log of `rust-silver / image` of a pull request that changes no Rust, the build
steps should say `CACHED`, also after a day with many runs. One full set of all caches is estimated at 15 GB, so it may not
be. Then the owner chooses: a larger limit, which costs money, or the image layers in GitHub's image registry.

### O55: the setup of the databases cannot start on AWS

Two Jobs create the users in the source databases. They run in the namespace `sources` and need the passwords of
`bronze_reader` and `debezium` there, as the [contract](../k8s/RUNTIME_CONTRACT.md) says. The Terraform module `k8s_secrets`
copies them only to the namespaces of the pipelines, the dashboards and CDC. Read in the code, not tried on AWS.

**Fix:** `sources` in the four entries of `namespaces`, and a Terraform test that compares them with the contract.

### O56: Airflow and Metabase keep an old password on AWS

RDS replaces the master password of a database by itself. `airflow-metadata` and `metabase-appdb` hold a copy of it, which
is only written again when `revision` of `k8s_secrets` changes, and `aws_stack` does not pass that setting on. After the
first replacement both would lose their database.

**Fix:** users of their own for Airflow and Metabase, with passwords that only we replace; or something that copies the
new one: [question 34](QUESTIONS.md#needs-some-thought).

### O57: the cheaper machines on AWS are never used

The group of spot machines, `batch`, is meant for the processors. It has a mark that keeps other work away, no pod says that
it may run there, and nothing installed starts a machine when it is needed. So all work runs on the two machines of `system`.

**Fix:** an autoscaler, and the setting in the processor pods that allows `batch`; or remove the group: [question 35](QUESTIONS.md#needs-some-thought).

### O61: the portal knows each tool by its name

- The pages ask for `airflow`, `trino` and `metabase`, and the modules of the server put the answers of a tool and our own
  tables together. Another tool of the same kind means changing both.
- A form saves its request as sentences (`detail` in `PortalRequest`, `portal/src/types.ts`). No program can make a pipeline from
  them, so connecting GitHub alone would not make the forms work.

**Fix:** one interface per kind of tool, and a request with a schema: the steps in
[connectors.md](detailed-todo/connectors.md#steps).
