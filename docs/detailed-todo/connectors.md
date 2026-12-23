# Connectors: one interface per kind of tool

**Status: steps 1 and 2 are built, steps 3 to 6 are not.** The owner asked for it on 2026-12-23: the self-service
[portal](../../portal/README.md) should connect to *an orchestrator*, *an OLTP database* and *a dataviz tool*, not to Airflow,
PostgreSQL and Metabase. What the owner [decided](#what-the-owner-decided) is at the end.

**In short.**

- Each **kind** of tool gets one small interface. Each **tool** gets one connector that speaks it. What is special about
  Airflow stays inside the Airflow connector, and nothing outside it knows the word.
- For reading this works now. The query engine has two tools, Trino and DuckDB, and both give the same numbers.
- For asking we have nothing. A form saves sentences for a person to read, and no program can build a table from them.
  That is the largest gap, and it needs a **request** with a schema.
- A connector never changes the platform by itself. It **writes files**, a person approves them in Git, and the pipelines run them.

## The words

| Word | Means | Example |
|---|---|---|
| kind | what a tool is for | `orchestrator` |
| connector | the code for one tool | `airflow` |
| connection | one installed tool, with its address and user | the Airflow on kind |
| ability | one thing a connector can do | `reads_runs`, `starts_runs` |
| core | the part of the portal that knows our tables, and no tool | joins a run to the table it made |

Two other things have the same name. A *Debezium connector* ([cdc/connectors](../../cdc/connectors/README.md)) copies changes
out of a database. And [self-service.md](self-service.md#what-not-to-build-now) advises against connectors of our own that
*load data* from other systems. This page is about neither: a connector here moves no data.

## The kinds

*Must*: without it there is no connection. *May*: the page offers it only when the connector has it.

| Kind | Tool today | Must | May | Another tool, to test the idea |
|---|---|---|---|---|
| `orchestrator` | Airflow | read pipelines and their last run | write a pipeline, start a run | Airflow 3, which has another API; Dagster |
| `oltp` | PostgreSQL, MySQL | list tables and columns, never a row | say how a job reaches a table | SQL Server |
| `dataviz` | Metabase | find the link of a dashboard | publish a dashboard, list those that people made | Superset, Power BI |
| `query_engine` | Trino, DuckDB | list tables, run one SQL query that can be stopped | – | Athena, [proposed for AWS](query-engine.md) |
| `lake` | MinIO, S3, a folder | describe a table, show a few rows | – | Google Cloud Storage |
| `monitoring` | Prometheus | read alerts, and how far live tables are behind | link to its dashboards | CloudWatch |
| `code_host` | none yet | propose a change, say how far it is | – | GitHub, GitLab, a local Git branch |
| `change_stream` | Debezium, Kafka and the applier | – | start to follow a table | design it with [step 15](portal-connections.md#the-list) |

`oltp`, `lake` and `query_engine` work with more than one tool, so their interface is tested by real use. The others have one tool
each: their interface is a good guess until a second tool uses it.

**What is not a connector.** The table definitions, the business rules, the job specs, lineage and the stored check
results are ours. No other product can take their place, so they stay in the core. The engines (DuckDB, Spark, Rust)
have their neutral interface already: the [job specs](../../processors/README.md).

## What is built

| Where | What |
|---|---|
| [connectors/](../../portal/server/src/portal_server/connectors/__init__.py) | one module per tool, and at its top what each kind must answer. It knows none of our tables: a test fails when it imports them |
| [connections/](../../portal/server/src/portal_server/connections/__init__.py) | one module per kind: the core, which joins the answer of a tool to our tables |
| [known.py](../../portal/server/src/portal_server/connections/known.py) | which tools there are for a kind. mypy proves that each one answers what its kind must answer |
| [test_connectors.py](../../portal/server/tests/test_connectors.py) | what every tool must do, asked in the same way |
| The pages | ask for a kind, `has('orchestrator')`, and take the name of the tool from the catalog |

Not neutral yet: [pipelines.py](../../portal/server/src/portal_server/pipelines.py) reads the YAML of Airflow, which belongs to
step 3, and a form still saves sentences (`detail` in `PortalRequest`).

### To add a tool

For a kind that exists, such as Superset or Airflow 3:

1. A module in `connectors/` with a class and `connect(settings)`. Its settings start with `PORTAL_<TOOL>_`.
2. A line in `known.py`; for a database, in `DATABASES` of `connections/oltp.py`.
3. A line in `TOOLS` of `test_connectors.py`, which fails until it is there. Then a test with the real tool in `integration/`.

No page and no module of a kind changes. When one has to, the interface was wrong: correct it for both tools.

## The interface

```mermaid
flowchart LR
  P[pages] --> C["core<br/>tables, meaning, rules, requests"]
  C --> O{{orchestrator}} --> A[airflow]
  C --> D{{oltp}} --> PG[postgres]
  D --> MY[mysql]
  C --> V{{dataviz}} --> M[metabase]
  C --> Q{{query_engine}} --> T[trino]
  C --> H{{code_host}} --> G[github]
  H --> L[local git]
```

Three rules keep it simple:

1. **A connector speaks about its tool, and the core about our tables.** The connector says "pipeline X, step Y failed". The
   core knows which table step Y writes. So a new orchestrator is only the part that is different.
2. **Abilities are separate and small.** A connector that cannot start a run does not have that method. The page then says
   so, instead of showing a button that fails.
3. **Unknown is an answer.** As today: a tool that is away changes only its own part of the page, and nothing is guessed.

Built, in short; [connectors/\_\_init\_\_.py](../../portal/server/src/portal_server/connectors/__init__.py) has the exact answers:

```python
class Orchestrator(Tool):
    def pipelines(self, first): ...  # with the last run and its steps; `first`: the ones that make our tables


class Oltp(Tool):
    def tables(self): ...  # names, types and comments, never a row


class Dataviz(Tool):
    def links(self, names): ...  # None: the tool does not have it. A link is never made up


class QueryEngine(Tool):
    def registered(self): ...  # which tables can be asked
    def start(self, sql): ...  # a query that can be waited for and cancelled


class Monitoring(Tool):
    def look(self): ...  # alerts that fire, rules that work, measures
```

For step 3 and later:

```python
class WritesPipelines(Protocol):
    def write(self, pipeline: PipelineSpec) -> list[FileChange]: ...


class GivesJobAddress(Protocol):  # a database
    def address(self, table: str) -> JobAddress:
        """The `source` block of a bronze job, and the name of the Secret with the password. Never a password."""


class ProposesChanges(Protocol):  # the code host
    def propose(self, change: Change) -> Proposal: ...
    def follow(self, ids: Collection[str]) -> list[Proposal]: ...


class StartsRuns(Protocol):  # step 14 of the portal: needs a sign-in first
    def start(self, pipeline: str, asked_by: str) -> Run: ...
```

`lake` has no interface of its own: one module, `object_store.py`, serves MinIO, S3 and a folder.

### What stays inside a connector

This is the "specific approach" for each tool that we have:

| Connector | Only it knows |
|---|---|
| `airflow` | the API `/api/v1` and its password; `upstream_failed` means `blocked`; a step in parts is as good as its worst part. To write: the DAG YAML, `kubernetes_pod`, the names of the [runtime contract](../../k8s/RUNTIME_CONTRACT.md) |
| `postgres` | `pg_catalog`, which shows every table to every user; schemas; port 5432 |
| `mysql` | `information_schema`, and the right `REFERENCES`; no schemas; `tinyint(1)` is yes or no |
| `metabase` | the search for a name in the collection *From Git*; the API key; `/dashboard/<id>` |
| `trino` | post a statement, follow `nextUri`, cancel; its error names in plain words; the user `portal` |
| `duckdb` | translates the SQL; reads the files itself; one thread per query; its own limits, because no server sets them |
| `prometheus` | the query language; the names of metrics and labels |
| `github` | which identity opens the pull request ([question 8](../QUESTIONS.md#needs-some-thought)); the template with What, Why and Reference docs |

## The schemas

### 1. A connection: which tool, and where

Not built (step 6). One file per environment, given to the server with `PORTAL_CONNECTIONS`. It holds names of variables, never a password,
like `password_env` in the job specs. Today's `PORTAL_AIRFLOW_URL` and the others go on working: they make the same
connections.

```yaml
version: 1
connections:
  - id: airflow
    kind: orchestrator
    tool: airflow
    url: http://localhost:8080
    user: portal
    password_env: PORTAL_AIRFLOW_PASSWORD
  - id: commerce
    kind: oltp
    tool: postgres
    url: postgres://localhost:15432/commerce
    user: catalog_reader               # the portal: names only
    password_env: PORTAL_SOURCES_COMMERCE_PASSWORD
    for_jobs:                          # the pipelines: another user, another address
      host: commerce-postgres.sources.svc.cluster.local
      port: 5432
      user: bronze_reader
      secret: db-commerce-bronze-reader
```

`for_jobs` matters: the portal may see only names, and the job reads rows. They are never the same user.

**At first, one connection of each kind, and any number of `oltp`.** With two orchestrators every pipeline would also have to
say where it runs, and nobody needs that yet. The `id` leaves room for it.

### 2. The catalog: what the pages get

Built. One list in place of `connected` and `away`. A kind that is not in it is not connected:

```json
{"connections": [
  {"kind": "orchestrator", "title": "Airflow", "state": "connected"},
  {"kind": "dataviz", "title": "Metabase", "state": "away", "why": "Metabase does not answer."}
]}
```

Each table says the three facts that `engine == "cdc"` hid: `format` (`parquet` or `delta`), `madeBy.kind` (`orchestrator`
or `change_stream`), and `checksStored`. The list gets `can`, the abilities, with step 3: until then every tool of a kind can
do the same.

### 3. A request: what a person asks for

Not built (step 3). This is what the form sends in place of sentences. It names no orchestrator, no engine and no code host:

```json
{"version": 1, "kind": "bring-in",
 "source": "commerce", "table": "crm.addresses",
 "domain": "commerce", "name": "addresses",
 "meaning": "One address of a customer.", "owner": "data-team", "schedule": "41 2 * * *",
 "columns": [
   {"name": "address_id", "type": "bigint", "meaning": "The address", "key": true, "keep": "keep"},
   {"name": "customer_id", "type": "bigint", "meaning": "Whose address", "personal": true, "keep": "keep"},
   {"name": "street", "type": "varchar", "meaning": "Street", "personal": true, "keep": "leave out"}],
 "rules": [{"kind": "unique", "column": "address_id"}]}
```

The schema refuses what cannot be built. The form offers "Mask it" today, and no engine can mask (F6), so such a
request is refused with that reason. A request for a gold table is the same idea around the `Recipe` that exists already.

### 4. From a request to files

```mermaid
sequenceDiagram
  participant P as Person
  participant C as Core
  participant D as oltp
  participant O as orchestrator
  participant G as code_host
  P->>C: request
  C->>D: does the table exist, and how does a job reach it?
  D-->>C: columns, source block, name of the Secret
  C->>C: write the bronze and silver jobs, and the table definition
  C->>O: write this pipeline
  O-->>C: files
  C->>C: check-pipelines, check-tables
  C->>G: propose these files
  G-->>P: link, and how far it is
```

- **The core writes the jobs**, because the job specs are ours. The orchestrator connector only wraps them: `PipelineSpec`
  is a name, a schedule, an owner, and steps with an image, a job and what they wait for.
- **One new file per request.** The portal never edits `lake_daily.yaml`: its comments and shared blocks are written by
  hand, and a program would lose them.
- **The core checks what the checkers cannot.** `check-pipelines` judges the form of a file. It accepts a table that does not
  exist and a Secret with a wrong name. Only the `oltp` connection knows those.

## What was tried

Before step 1, with code that was thrown away, and for the last row with the two engines:

| Question | Result |
|---|---|
| Can the Airflow module lose its knowledge of our tables? | yes. Split in a connector and a core, it gave exactly today's answer for the real tables in 45 invented situations: runs that failed, wait or do not exist, and steps in 9 states |
| Does an invented second orchestrator fit? | yes. To read it needs no change of the core. To write, the same `PipelineSpec` became an Argo workflow; Argo did not judge that file |
| Is the request enough to build a table? | yes, in form. One request became a pipeline and a table definition without a hand on them. `check-pipelines` and `check-tables` found no mistake, and the portal showed the table with its owner, its personal column and its lineage. The jobs were **not** run on a database |
| Do the checkers find mistakes in such files? | a wrong image, key or kind of database: yes. A wrong Secret or a table that does not exist: **no** |
| Can one SQL serve every query engine? | not by itself. For DuckDB the translated query ran without an error, and gave a time where Trino gives a date. The connector repairs it, and the same questions now go to both engines in a test |

## How we know that a connector is right

As the [conformance suite](../../processors/silver_conformance/README.md) does for the silver engines: one set of tests, and every
connector must pass it.

- [test_connectors.py](../../portal/server/tests/test_connectors.py): without settings it is not connected; when it is away it says so in
  time, without an address or a password; a password goes to one address only; it knows none of our tables.
- [test_query_engine.py](../../portal/server/integration/test_query_engine.py): the real Trino and DuckDB get the same questions on the
  same files. Every number of every gold table, by each way to split it, must be the same.
- The other tests of `integration/` ask each real tool, with the rights that it really gets.

## Steps

Each is useful without the next. Sizes as in [portal-connections.md](portal-connections.md#the-list).

| Step | What | What people see | Size | Waits for |
|---|---|---|---|---|
| 1 ✅ | Kinds in the catalog and the pages; `engine == "cdc"` becomes three facts | nothing new | S | – |
| 2 ✅ | Split the modules into connectors and core; the shared tests; DuckDB as a second query engine | questions about gold on a computer without Trino | M | 1 |
| 3 | The request and its schema; the Airflow connector writes; the local Git connector proposes | "Bring data in" makes a real branch, on a laptop | L | – |
| 4 | The same for a gold table ([step 11](portal-connections.md#the-list)) | "Combine tables" makes a real branch | M | 3 |
| 5 | The GitHub connector ([step 10](portal-connections.md#the-list)) | a pull request, and how far it is | M | question 8 |
| 6 | The file with connections | – | S | the first tool that the variables cannot describe |

**Step 3 does not need to wait for GitHub.** Portal steps 11 and 12 wait for step 10, and that one for the answer about the
GitHub identity. A connector that puts the files on a new branch of the local copy needs no identity, and is a second
tool of the kind `code_host`, which tests its interface. The person pushes the branch.

## What is difficult

- **A new kind of database is more than a connector.** It also needs support in the bronze processors, which accept
  `postgres` and `mysql`. The connector makes the portal ready for it, not the platform.
- **A gold table that waits for another pipeline.** Steps can only wait for steps of their own file. A new gold table that
  reads `silver/commerce/orders` cannot wait for `lake_daily`. To decide in step 4: a later time, which is a guess, or a
  way to wait for a table in the DAG factory.
- **The server starts to write.** Today it only reads. Another web page in the same browser can send a request to
  this computer, so every route that writes must check where it comes from (`Origin`). The local Git connector works in a
  folder of its own, never in the files that somebody is editing.
- **Too much too early.** No plugin system, no marketplace, no second tool that nobody uses. A connector is a module in
  this repository.

## What the owner decided

On 2026-12-23:

| Question | Answer |
|---|---|
| Build steps 1 and 2, the connectors, before new features? | yes |
| May the portal write a branch in the local copy of the repository, until GitHub is connected? | "we will work here": yes, only new files, never on `main`, and nothing is pushed |
| Which second tool tests an interface first? | left to Claude: DuckDB as a query engine. It runs without AWS, which Athena does not, and it works in another way than Trino: no server, no user, another SQL |

[Question 11](../QUESTIONS.md#direction), our own company or a product to sell, changes how much this is worth. For our
own company the gain is the write side and simpler code. To sell it, customers bring their own tools, and connectors
become necessary.
