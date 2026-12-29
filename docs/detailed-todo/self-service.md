# What is missing for a self-service data platform

**Status: an analysis.** One part is started: the [portal](../../portal/README.md). It reads the real tables,
but cannot take requests yet: its Create and Requests pages still show sample data. It also says which points
below have a screen. Written on 22 December 2026, from the
code on `main` and the work in progress on that day. It adds to [GAPS.md](../GAPS.md), which lists
what is missing in the stack itself, and to the [roadmap](../ROADMAP.md).

**In short.** The engine room is good: three engines, CDC, quality rules, charts, Terraform, CI. What
is missing is the front door. Today every request, from "which table has the sales?" to "add this
source", needs somebody who knows this repository and Kubernetes. Four things would change that most:

1. **People can sign in**, and each one sees only what they may see.
2. **People can find a table** and know what it means, who owns it and whether it is fresh.
3. **A new table or source is a short form**, not many lines of YAML and a secret made by hand.
4. **A mistake stays small**: limits per team, and automatic checks instead of a person who remembers.

"Self-service" here means: *a person gets the result without waiting for the platform maintainer*.
It does not mean without rules. If it also means selling the platform to other companies, read
[part I](#i-only-if-we-sell-it) too; it is the question that changes this plan the most.

## Can people serve themselves today?

| Who | Wants to | Today | Alone? |
|---|---|---|---|
| Business user | open a dashboard | one [on gold](../../analytics/README.md#dashboards), on a laptop. On AWS Metabase reads the source databases | 🟡 |
| Business user | know if a number is right and fresh | the portal shows the age of a table and what its checks found, on a laptop. The live tables have no checks | 🟡 |
| Analyst | find the right table | the portal's Data page finds a table by name, meaning or column, and says which of two similar tables to use | 🟡 |
| Analyst | query the lake with SQL | the gold tables, [on a laptop](../../k8s/charts/trino/README.md). Not on AWS | 🟡 |
| Analyst | define a metric once, for everyone | writes it again in each dashboard | ❌ |
| Data engineer | add a table from a known source | one YAML pull request, by hand | 🟡 |
| Data engineer | add a new source | a database user, a secret, a network path and the pipeline, each by hand | ❌ |
| Data engineer | try a change on real-looking data first | on a laptop with kind; no shared place | 🟡 |
| Data engineer | load past days again | by hand; batch jobs read the full table every time | ❌ |
| Table owner | hear that their table broke | nobody is told | ❌ |
| Another team | use the data from an application | not possible: there is no API | ❌ |
| New colleague | get access | the maintainer creates each account by hand | ❌ |

## The target

```mermaid
flowchart LR
  U((person)) --> L[sign in once]
  L --> C[catalog:<br/>find, understand, ask for access]
  C --> Q[SQL, Metabase, API]
  L --> F[short form:<br/>new table or source]
  F --> P[pull request<br/>written by a tool]
  P --> K{automatic checks:<br/>owner, contract,<br/>personal data, cost}
  K -->|pass, owner approves| R[pipelines]
  R --> D[(lake)]
  D --> Q
  R --> C
  R --> A[alert to the owner]
```

Git stays the only way in. The form writes files and opens a pull request, so everything keeps its
review, its history and its undo. That is also what [chapter 6](../ROADMAP.md#chapter-6-agents) needs:
an agent can fill in the same form a person does.

## Everything that is missing

Size: **S** one pull request, **M** two to four, **L** more, or needs a design first.
Status: ✅ done, 🔨 being built, 📝 designed or being evaluated, ❌ not started.

### A. People and access

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| A1 | One sign-in for Airflow, Metabase and what comes next | each tool has its own accounts; no chart configures single sign-on | M | ❌ |
| A2 | Roles: who may see, build and approve | four are [designed](portal-database.md#the-tables), with [steps](numbers-access-api.md#2-sign-in-and-roles) | M | 📝 |
| A3 | Access per domain | the identities are per layer: `silver-runner` reads all of bronze, whichever team owns the pipeline | L | ❌ |
| A4 | Access per column and row | nothing | L | ❌ |
| A5 | Ask for access, approve it, let it expire | nothing | M | ❌ |
| A6 | Audit: who read what | S3 keeps access logs, but they name the shared identity, not the person | M | ❌ |
| A7 | HTTPS address for each tool | Metabase's chart can create one; the cluster has no component that serves it | S | ❌ |

A3 matters earlier than it looks. All pipelines share one namespace, so a pipeline of one team can use
the source password of another. With one team that is fine; with two it is not.

### B. Find it and trust it

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| B1 | Catalog: tables, columns, meaning, owner | the portal's Data page, from [analytics/tables](../../analytics/README.md), also for the live (CDC) tables | L | 🔨 |
| B2 | A contract per table: columns, freshness, personal data, owner | the job file says how to write a table, not what it promises | M | ❌ |
| B3 | Lineage of columns and rows | the [lineage tool](../../lineage/README.md) answers both; the portal shows the columns | L | 🔨 |
| B4 | Quality results with history | rejected rows and the results of each rule are kept; the portal shows those of the last 14 days. No checks on the CDC tables (O17) | M | 🔨 |
| B5 | A mark on each table: tested, owned, fresh | the portal marks a table that is late, stopped or broken, on a laptop | S, after B1 and B4 | 🔨 |
| B6 | Business terms: what is a sale, a customer, a late delivery | [business-rules.md](../business-rules.md) for the gold tables; some definitions wait for the owner | S | 🔨 |

### C. Bring data in

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| C1 | A template: name the table, get bronze, silver, checks and schedule | each table is some 50 lines in `lake_daily.yaml`, by hand | M | ❌ |
| C2 | Shared rules: "this is an email" instead of the same checks in each job | rules are repeated per job | M | 📝 |
| C3 | Connect a database that the company already has | Terraform only knows databases that it creates itself; the user, the secret and the network path are by hand | M | ❌ |
| C4 | More kinds of sources: files, APIs, SaaS tools, SQL Server, Oracle | bronze reads PostgreSQL and MySQL only | L | ❌ |
| C5 | Read only what changed | batch reads the full table every night | M | ❌ |
| C6 | Handle a changed source column on purpose | CDC adds new columns by itself; batch copies them, and a report each night names those that nobody described | M | 🔨 |
| C7 | Upload a spreadsheet | nothing | S | ❌ |

For C4, compare an existing tool (such as Airbyte or dlt) with writing our own before any code. Each
API that we connect ourselves is code to maintain for years.

### D. Build something with it

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| D1 | Gold tables | three, for sales and deliveries | M | 🔨 |
| D2 | Analysts write a gold table in SQL, with tests, without an engineer | the SQL and its checks are in the pipeline file, by hand | M | ❌ |
| D3 | A place to try a change: own copy or schema, removed by itself | laptop only | L | ❌ |
| D4 | Load past days again, safely | by hand | M | ❌ |
| D5 | Notebooks for exploration | nothing | M | ❌ |

### E. Use it

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| E1 | SQL on the lake | Trino on a laptop, for gold. Athena on AWS is proposed | L | 🔨 |
| E2 | Metabase on gold | one dashboard on a laptop. On AWS it reads the source databases | S, after E1 | 🔨 |
| E3 | Shared metrics (a semantic layer): "revenue" defined once | the four numbers of the dashboard are [defined and checked](../../analytics/README.md#metrics-one-definition-for-each-number); the dashboard uses them, the portal shows them and answers with them | M | ✅ |
| E4 | Data API for applications | nothing; [proposal](numbers-access-api.md#3-api-as-a-product) | L | 📝 |
| E5 | Send data back to business tools, scheduled exports | nothing | M | ❌ |
| E6 | Questions in plain language | chapter 6 of the roadmap | L | ❌ |

### F. Keep a mistake small

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| F1 | Limits per team | one limit for all pipelines together: 8 CPU, 16 GB, 50 pods | S | ❌ |
| F2 | Cost per team, a budget and an alarm | resources have tags; no budget exists | M | ❌ |
| F3 | Limit per query | part of the query engine proposal | S | 📝 |
| F4 | Checks on each pull request: owner, contract, personal data, naming | CI checks each job, image, account and password of a pipeline, and the owner and types in a table description; not what a table promises | M | 🔨 |
| F5 | Domain owners approve their own changes | one maintainer owns every file | S | ❌ |
| F6 | Personal data marked and masked | columns can be left out, not masked | M | 📝 |
| F7 | Delete one person everywhere: bronze, silver, quarantine, CDC, backups | nothing | L | ❌ |
| F8 | How long each layer keeps data | on AWS, rejected rows expire after 30 days; raw, bronze, silver and gold are kept forever | S | ❌ |

### G. Keep it running

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| G1 | First deployment on AWS | written and tested with mocks, never run (O1) | M | ❌ needs an account |
| G2 | Metrics, dashboards, alerts | they exist, and are tested on kind; the alerts reach nobody yet (O20) | L | 🔨 |
| G3 | Alerts reach the owner of the table | every pipeline has the same owner, `data-team` | S, after G2 | ❌ |
| G4 | A promise per table: "ready at 06:00" | nothing | S, after B2 | ❌ |
| G5 | Restore, tested | the lake keeps versions and RDS keeps backups; nobody has restored them | M, after G1 | ❌ |
| G6 | Nodes that grow with the work | the AWS role for it exists; the component is not installed | S | ❌ |
| G7 | Status page: what is late or broken now | the portal shows the alerts and the age of the tables, on a laptop | S, after G2 | 🔨 |
| G8 | More than one person who can repair it | one maintainer | not code | ❌ |

### H. Help people use it

| # | Missing | Today | Size | Status |
|---|---|---|---|---|
| H1 | Guides per person: "I want a dashboard", "I want to add a table" | the documentation is written for engineers | S | ❌ |
| H2 | A demo with everything in it | [make demo](../demo.md), never run on a laptop yet | M | 🔨 |
| H3 | A front page that links the tools | nothing | S | ❌ |
| H4 | One place to ask for help, with a clear answer time | GitHub issues | S | ❌ |
| H5 | Measure use: active people, time to a first dashboard, unused tables | nothing | S | ❌ |

### I. Only if we sell it

None of this is needed for our own company, and it is as much work as everything above.

| # | Missing | Why it matters |
|---|---|---|
| I1 | Separation between customers | the most expensive choice to change later. One installation per customer is the safest start; a shared one needs separation in every component |
| I2 | A new customer in hours, by itself | today it is Terraform by hand, never run on AWS |
| I3 | Measure use per customer, plans, billing | nothing exists; F2 is the base for it |
| I4 | A service agreement, support, status page | cannot be promised with one maintainer |
| I5 | Security proof: penetration test, SOC 2 or ISO 27001 | larger customers ask for it before they sign; it takes months |
| I6 | Privacy contracts, data region, deletion on request | needs a lawyer for LGPD and GDPR, not only code |
| I7 | The licenses of what we include | ours is [Apache 2.0](../../LICENSE). Check that each included tool allows this use before selling; Metabase first |
| I8 | Upgrades for many installations | releases exist per image, not for the platform as a whole |
| I9 | What makes it different | Databricks, Snowflake, BigQuery and Fabric are already self-service. An answer is needed before the code |

## What to build first

The smallest set that makes it self-service for one company. Each step is useful even if the next
never comes.

| Step | What | Items | The proof that it works |
|---|---|---|---|
| 0 | Finish what is running (done) | B3, B4, D1, G2 | alerts, gold tables and lineage are on `main` |
| 1 | **A contract per table**, in Git, checked by CI | B2, F4, F5 | a table without owner or meaning cannot be merged |
| 2 | **SQL on the lake, Metabase on gold** | E1, E2, F3 | an analyst answers a question without an engineer |
| 3 | **A template for a new table** | C1, C2, F6 | a person who does not know Kubernetes adds a table in under an hour |
| 4 | **First real environment, one sign-in, roles** | G1, A1, A2, A7 | a new colleague gets access without a password made by hand |
| 5 | **Catalog**, filled from contracts, lineage and quality results | B1, B5, H1, H3 | a person finds the right table and its owner in two minutes |
| 6 | **Second team** | A3, F1, F2, G3 | two teams work without seeing or slowing each other |

**The contract comes first** because everything else reads it: the catalog shows it, the query engine
takes its columns, the alert finds the owner, masking finds the personal data, and an agent learns what
a table means. One small file per table, for example:

```yaml
# an example, not a decided format
table: gold/commerce/daily_sales
owner: sales-team
meaning: Sales per day and currency, without cancelled orders
ready_by: "06:00 UTC"
columns:
  sales_date: {type: date, meaning: day of the order in UTC}
  revenue: {type: "decimal(18,2)", meaning: value sold, in the currency of the row}
```

**Later, when somebody asks:** more kinds of sources (C4), data API (E4), notebooks (D5), exports (E5),
preview environments (D3).

## What not to build now

- **Our own sign-in or connectors.** Good open source exists. Our part is to fill it from Git.
- This list also advised against our own portal and catalog. **The owner decided otherwise on
  22 December 2026:** the [portal](../../portal/README.md) starts with its user interface, apart from
  the existing stack. The reason for the advice stays true: it is a product of its own to maintain.
- **Real-time dashboards and machine learning tools.** Nobody has asked, and they need the steps above.
- **Separation between customers "just in case".** It makes every component harder. Decide it with
  question 1 below, not by accident.

## What the owner decides

| # | Question | Recommendation |
|---|---|---|
| 1 | Self-service for our own company, or a product to sell? | our own first. Sell later as one installation per customer, which keeps the door open without extra work now |
| 2 | Who is the first real user, by name? | one analyst with one real question; build steps 1 to 3 for them |
| 3 | Is the contract per table the next step? | yes |
| 4 | When does the AWS account come? | before step 4. Sign-in, access and cost cannot be proved on a laptop |
| 5 | Which sign-in does the company already have: Google, Microsoft, other? | use that one; do not run our own |
| 6 | Who else can repair the platform? | name a second person before other teams depend on it |

## How sure this is

Checked in the code: every cell of "Today". Those about the portal, lineage, checks, gold, alerts and the demo were
corrected on 23 December 2026. **Not checked:** sizes are estimates; part I is general knowledge about
selling software, not market research or legal advice; no tool named here was compared or tried.
