# Connecting the portal to the platform

**Status: all nine reading connections are built. Two forms propose real tables, as branches in the copy of the repository on one computer; the connection
to GitHub is built too, and off until it has a token.** The data portal ([portal/](../../portal/README.md)) has all its screens; what still shows sample data says so. This is the list of every tool of the repository that it has to talk to, in the order we
connect them: **one at a time, from the easiest to the most difficult.** What each screen is for comes from
[self-service.md](self-service.md); codes such as B1 below are its items.

## The list

Size: **S** one pull request, **M** two to four, **L** more, or needs a design first.
Status: ⬜ not started, 🔨 being built, ✅ connected and merged.

### First: read (nothing in the platform can change)

| # | Connect | What becomes real in the portal | Before it can start | Size | Status |
|---|---|---|---|---|---|
| 1 | **The files of this repository**: pipelines, job rules, gold SQL, [business rules](../business-rules.md) | Data and One table: which tables exist, how they are made, their rules, schedule and owner. Help: the business terms (B1, B2, B6) | nothing. It also adds the small server that all other connections use, and one small file per table for what is written nowhere today: meaning, owner, personal columns | M | ✅ |
| 2 | **The lake** (MinIO, S3) | One table: columns and types, number of rows, how fresh it is, a look at the rows (B2, B5) | 1. The key `lake-reader`, which can only read ([minio chart](../../k8s/charts/minio/README.md)). Raw tables show no rows, on purpose | S | ✅ |
| 3 | **Quality results** | One table: the checks of the last 14 days, and how many rows were rejected (B4) | 2. They are files in the same lake. Gold tables too. Live tables have no checks yet (O17), and their pages say that there is no result | S | ✅ |
| 4 | **Metabase** | One table: the dashboards that use it, with a link (E2) | a dashboard on gold, and a key that can only view ([how](../../portal/README.md#metabase)). Off on AWS (O6) | S | ✅ |
| 5 | **Airflow, only reading** | Home and One table: last run, running now, late, failed (G7) | 1. A user that can only read ([chart](../../k8s/charts/airflow/README.md#the-user-of-the-data-portal)). It opens the API to every user's password, so it is on for kind and off on AWS ([question 17](../QUESTIONS.md#quick-yes-or-no)) | S | ✅ |
| 6 | **Prometheus and its alerts** | Home: what is broken now, and how far CDC is behind (G7) | the [observability chart](../../k8s/charts/observability/README.md) | S | ✅ |
| 7 | **Lineage** (`stack-lineage`) | Lineage: a table or one column, back to its source (B3) | 1, and the [lineage tool](../../lineage/README.md). It covers bronze, silver, gold and live tables; what only the run records of a clean table know shows with the lake (2) | M | ✅ |
| 8 | **Trino** | One table: real numbers of a gold table, and Explain: the rows behind one (E1, F3) | [Trino](../../k8s/charts/trino/README.md), with a user and limits for the portal | M | ✅ gold |
| | the same, for clean tables | Create, combine tables: the real result while somebody chooses. Explain: down to the orders | clean tables in Trino, only those without personal columns ([decided](../CHECKLIST.md#decisions)). [Checkpoints 1 to 3](#checkpoints). *Explain* stops at the gold table: the orders are closed | M | ✅ |
| 9 | **The source databases** (PostgreSQL, MySQL), only their list of tables | Create, bring data in: the real tables and columns to choose from (C1) | 1. The user `catalog_reader`, which sees names and types and no row ([its rights](../../portal/README.md#source-databases)) | M | ✅ |

### Then: ask (a person approves every change)

[connectors.md](connectors.md) built 11 and 12 before 10: a request becomes a branch in the local copy of the repository.

| # | Connect | What becomes real in the portal | Before it can start | Size | Status |
|---|---|---|---|---|---|
| 10 | **GitHub** | "Send for approval" opens a pull request. Requests: its checks, and how far it is (F4, F5) | 1, and a token of the owner for this repository only | M | 🔨 [checkpoints 4 to 6](#checkpoints): the connector and the page are there, off until there is a token |
| 11 | **The gold processor** (`duckdb-gold`) | Create, combine tables: the form writes the SQL, its checks and the pipeline step (D2) | – | M | ✅ as a local branch |
| 12 | **The bronze and silver processors** (DuckDB, Spark, Rust) | Create, bring data in: the form writes the jobs and picks the engine (C1, C2) | – The jobs can leave a personal column out, but **cannot mask it**: that is new work in three engines (F6) | L | ✅ as a local branch, DuckDB only |

### Last: needs a design, or does not exist yet

| # | Connect | What becomes real in the portal | Before it can start | Size | Status |
|---|---|---|---|---|---|
| 13 | **Sign-in and roles**, with [the portal's own tables](portal-database.md) | "I am a" becomes who you are, and decides what you see and approve (A1, A2, A5) | the owner: which sign-in. **Needed before anybody else uses the portal** | L | ⬜ |
| 14 | **Airflow, starting runs** | run a pipeline now, or load a past day again (D4) | 5 and 13: the platform must know who asked | M | ⬜ |
| 15 | **CDC** (Debezium, Kafka, the applier) | Create, bring data in: "within minutes" instead of "every night" | 12. One request changes three things: the connector, the rights in the source database, and the applier's job | L | ⬜ |
| 16 | **New sources**: another database, a CSV file | Create, bring data in: a source that we do not have yet (C3, C7) | 12 and 13. Bronze reads only PostgreSQL and MySQL; passwords need a safe place | L | ⬜ |
| 17 | **Data API** | Create, give data to an app: an address that answers (E4) | 8 and 13. Nothing exists: the API itself is new, with keys and limits ([proposed steps](numbers-access-api.md#3-api-as-a-product)) | L | ⬜ |

## Checkpoints

What is built next, in steps that can each be the last one. **A checkpoint is one pull request.** After it is merged:

- `main` works, and nothing is half finished: what is not connected yet still says that it is a sample, or is off;
- there is something to look at, and a way back that loses no data;
- the next session needs only this table, not the conversation: the row says what is done, in the same pull request.

The next one starts as soon as the one before is finished and in review, without asking (the owner, 2026-12-23). Merging, and what the
column *Waits for* names, stay with the owner. Inside one, `scripts/checkpoint.sh save` keeps the work after each part that passes its tests.

| # | Checkpoint | How to look at it | The way back | Waits for | Status |
|---|---|---|---|---|---|
| | **Real rows in "Combine tables"** | | | | |
| 1 | Clean tables without personal columns can be read with SQL, by people and by the portal | in [Trino](../../k8s/charts/trino/README.md#install): `SELECT count(*) FROM lake.silver_commerce.refunds` | revert, and `helm upgrade trino`: the tables leave the list, the files stay | – | ✅ |
| 2 | The portal's server tries a combined table before somebody asks for it: it answers with the first rows, or says why it cannot | `POST /api/query_engine/try` ([README](../../portal/README.md#trino)); no page changes | revert | 1 | ✅ |
| 3 | "Combine tables" shows these rows while somebody chooses, with Trino and with DuckDB | the page, next to the real catalog | revert: the page works as before, without rows | 2 | ✅ |
| | **GitHub** | | | | |
| 4 | The GitHub connector opens a pull request, tried against a GitHub that a test plays. Off until somebody gives it a token | `make -C portal test-unit`; the settings are in the [README](../../portal/README.md#requests-as-pull-requests-on-github) | leave the setting out | – | ✅ |
| 5 | Requests shows the real state: open, checks running or failed, merged, closed | the page, against the same stand-in | the same | 4 | ✅ |
| 6 | The first real request: a person asks for a table, a pull request opens, its checks pass, a person merges it | GitHub | close the pull request; delete the token | 5, and the owner: a token for this repository only | ⬜ |
| | **Sign-in** | | | | |
| 7 | Proposed in [small steps](numbers-access-api.md#2-sign-in-and-roles); agreed on 29 December 2026, after the semantic layer ([the tables for it](portal-database.md)) | – | – | the semantic layer; for the real sign-in the owner: [question 8](../QUESTIONS.md#needs-some-thought) | ⬜ |

**What the rule on personal data means for 1 to 3.** `orders` has a personal column, so it stays closed as a
whole. A table combined from it can be asked for as today, and is built by its pipeline, but shows no rows before that. This is more
than the orders: **the currency of items and refunds is only in `orders`**, and an amount is never added up without its currency. So before
somebody asks, the portal can show counts, quantities, weights and shipping costs, and no sales or refund amounts.
For the same reason *Explain* cannot go from a number down to the orders. Both would need another decision: such a table without its personal columns
([question 41](../QUESTIONS.md#needs-some-thought)).

**Which model** (a judgment, [the scale](../../.claude/skills/gap-analysis/SKILL.md)): step 14 `opus`; steps 13, 15, 16 and 17 `fable` for the
design, then `opus`. Step 14 also needs a safe way to load a past day ([O38](../GAPS.md#o38-every-night-reads-every-table-in-full)).

## What is not in the list

| Part of the repository | Why |
|---|---|
| Terraform and AWS | only local work for now (the owner). Every connection takes its addresses from the environment, so the same portal can run there later |
| Helm charts | they install the portal and give it its rights; people do not see them. The portal gets a chart when it first runs in the cluster |
| CI | its results show on the pull requests of 10, so it needs no connection of its own |
| Grafana | for whoever repairs the platform. The portal reads the same numbers from Prometheus (6) and can link to it |
| OLTP simulator | it is the invented company behind the source databases (9) |
| Conformance suite, end-to-end tests | they test the platform; they hold nothing for a user |

## How the portal connects

```mermaid
flowchart LR
  P[portal<br/>in the browser] --> S[portal server<br/>added in step 1]
  S -->|read| F[files of the repository]
  S -->|read| L[(lake)]
  S -->|read| T[Airflow, Prometheus,<br/>Trino, Metabase]
  S -->|"names of tables"| D[(source databases)]
  S -->|"asks for a change"| G[GitHub pull request]
  G -->|"approved and merged"| A[Airflow runs it]
```

- **The browser only talks to the portal server.** Passwords and keys stay there, and never reach the page.
- **Git stays the only way to change a pipeline.** The portal writes a pull request; it never changes the
  lake, a database or Airflow's definitions by itself.
- **Personal data stays hidden until step 13.** Before there is a sign-in the server cannot know who asks. It
  shows rows only of tables whose personal columns are marked (step 1), without those columns, and never a
  rejected row.
- **The portal still works when a tool is away.** The part of the screen says that it cannot be read now. It
  never shows sample data as if it were real.

## When is a connection finished?

1. The screen shows real data, and says so; what is not connected yet is marked as a sample.
2. A test proves it against the real tool, not only a copy of its answers.
3. The tool being away is tested too.
4. The portal has only the rights that this step needs, and no secret is in Git.
5. Its row here is ✅, in the same pull request.
