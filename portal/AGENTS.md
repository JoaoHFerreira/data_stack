# AGENTS.md — portal/

For AI coding agents. Human docs, with the screens and what is missing: [README.md](README.md). Modules, settings,
routes and tests of the server: [server/AGENTS.md](server/AGENTS.md).

## Layout

```
portal/
├── index.html, vite.config.ts   # the build is one file, dist/index.html
├── search-words.txt             # words people type for a table (README.md, "Search words")
├── src/types.ts                 # tables, recipes (gold), requests, APIs: start here
├── src/samples/                 # sample data: sources, rows, and the catalog made from them
├── src/lib/                     # no React: engine (gold tables, SQL), pipeline (rules, masking), lineage, search, csv
├── src/connection.ts            # asks the server for the real catalog
├── src/state.tsx                # the real catalog or the sample; requests and drafts in localStorage, the page in location.hash
├── src/ui/                      # shared parts: Wizard, Graph, fields, tables, bars
├── src/pages/                   # one file per screen
├── tests/                       # logic, flows (a person clicks through the sample), connected (with a catalog), one per tool
├── integration/                 # starts the server on this repository and opens every real table
├── database/                    # people and roles: users, numbered changes, backup and restore
└── server/                      # Python: the page and GET /api/catalog
    ├── src/portal_server/       # pipelines.py reads jobs, catalog.py adds the meaning, dashboards.py the dashboards, words.py, app.py
    │   ├── connectors/          # one module per tool (airflow, trino, duckdb ...); __init__.py: what each kind must answer
    │   └── connections/         # one module per kind: joins the answers to our tables; known.py lists the tools
    └── integration/             # each connection against its real tool, in a container (start_tool)
```

## Commands

```bash
make -C portal serve                    # the real tables, http://localhost:8100
make -C portal run                      # the sample, reloads while you edit
make -C portal lint test-unit
make -C portal test-integration         # needs Docker for the tools
make -C portal format
make -C portal build                    # dist/index.html: opened as a file, it shows the sample
cd portal && npx vitest run tests/logic.test.ts     # one file of the page's tests
```

`make -C portal test-integration` first runs `integration/run.sh`: it starts the server on port 18100 (another one with
`PORTAL_PORT`), and the tests of `integration/` render the page in Node with the catalog that this server gives. The last part is
`integration/keycloak.sh`: one person signs in at Keycloak on a kind cluster that is deleted afterwards. Where kind does not start,
`server/integration/keycloak_sign_in.py` also works with a Keycloak in a container and the three variables of that script.

## Invariants — do not break

- `lookups` in `src/lib/engine.ts` follows only ways that give at most one row. Without that, a gold
  table counts sales twice, and nobody sees it.
- Search (`src/lib/search.ts`): `search-words.txt` is the only list of words; another search (on the server) reads the
  same file. It defines no word. A technical name (`_` or `.`) is matched only as written. `integration/search.test.tsx`
  has real questions, and every suggestion of the search box of Home must be one of them.
- Everything shown is calculated: sample gold tables use the same `run` as the ones a person builds.
  Do not write numbers by hand.
- Personal columns are not offered in gold tables and APIs, and a new pipeline asks what to do with them.
- The sample tables are seeded: the same on each visit and in each test.
- Plain words on the screen: "Clean", not "silver", first. A technical word may follow.
- A colour means a stage: grey system, bronze raw, silver clean, gold ready, black app.
- **Never show a sample as real.** With a catalog, a page without a connection is inside `SampleWorld` and has the
  notice on top (`SAMPLE_PAGES` in `src/App.tsx`; `REAL_PAGES` are the forms that a code host makes real). Something unknown is said to be unknown: `has('lake')` and the
  others guard it. No tick without a result. When the server fails, the page shows the error.
- The server only answers to its own name on this computer, until the owner opens it to others. It changes one thing: with `PORTAL_GIT` it adds a
  branch `portal/<id>` (`connectors/git.py`), only with new files. It never touches the working tree, the index or
  another branch, and never pushes; `tests/test_git.py` compares all of them before and after.
- **The tables** (`database/`, `portal_server/database.py`): a file that has run is never edited; a change is the next number. The user of the server
  deletes nothing, writes only the columns that these files grant, and cannot change an ended role. A new table needs its rights in the
  same file, and a line in `server/integration/test_database.py`. Tests invent every person.
- **Every address has a line in `ACCESS`** (`access.py`), or it is closed. The gate there checks the role; an address about a table also asks
  `rights_of(request).tables(...)` or `.builds(domain)`, because only it knows the table. The gate reads
  `scope["path"]`, as the router does, never `request.url`, which contains the `Host` header. `tests/test_access.py` compares the list with the server
  and asks every address with every role.
- `apis.py` shows the APIs, and does not check them: `api_checks.py` does, for `check-apis` in [api/](../api/AGENTS.md) and before a new one is sent. What a file may say is in `api_files.py`. The example
  that `apis.py` writes must work: `api/` asks it, also on Trino and DuckDB. Whoever may see the table of an API sees the API.
- **`visible.py` builds the catalog from lists of keys.** A new key in `types.ts` fails a test until it is in one: ask first whether it can name
  another table. Something left out must be said on the page (`alsoFrom`, `alsoUsedBy`, `onlyYours`), or "nothing" would be wrong.
- **People and roles** (`connections/people.py`, `people_store.py`, `src/pages/People.tsx`): a role is read from the database at each request, never kept in the session. Every
  change is in `PeopleStore._change`: one after the other, and it looks again whether the one who asks is an admin. A new address there goes
  through `_for_admin`, into `ACCESS` and into `ADDRESSES` of `server/integration/test_people.py`. The log has numbers of people, never a name or an id.
  Decided and not built ([decisions](../docs/CHECKLIST.md#decisions)): everybody with a role sees the roles; a name goes 90 days after somebody left; who
  sent a request, asked for a table or a key, or looked at a table is shown only to an admin; keys of an API are behind a switch that is off.
- **Signing in** (`connections/sign_in.py`, `connectors/openid_connect.py`, `src/ui/SignIn.tsx`): Authlib does the flow and checks the token;
  the top of the connector lists what it leaves open. After an update of `authlib`, `joserfc` or `httpx2` run
  `server/tests/test_sign_in.py`: each refusal is a test there, against a provider that lies (`tests/fake_provider.py`). Roles
  depend on them: look for known weaknesses of these three at each update.
- With `PORTAL_GITHUB_REPOSITORY` it opens a pull request instead (`connectors/github.py`). `tests/fake_github.py` plays GitHub on a real Git
  repository: a new question to GitHub needs its answer there, with the fields and codes of GitHub's own documentation. The key goes to the
  API only: the files come from another address, which must not get it. What both code hosts share is in `connectors/branches.py`.
  How far the checks are comes from the runs of GitHub Actions: a fine-grained token has no right to read `check-runs`.
- **The page sends what a person chose, never a file or SQL.** The server makes the files again when it proposes them. `requests.py`
  has the schema, and `BringIn` and `BuildGold` in `src/types.ts` mirror it. What cannot be built is refused with a sentence.
- What a person or a database wrote goes into a job as data: `connectors/airflow_files.py` writes braces of a template as
  JSON escapes, and SQL is made with sqlglot. Never put such a text in a template or in SQL by hand.
- Every POST needs JSON and the `Origin` of the portal itself (`OnlyThisPage` in `app.py`).
- A column that nobody looked at never reaches the lake: a request names every column that the database has now, and the
  raw step reads the kept ones by name.
- Lineage comes from `stack-lineage` as a library (`connections/lineage.py`): no lineage logic in the portal.
  A column without `from`, outside a source table and not `generated`, is "we cannot tell", never "starts here".
  The connection asks the tool about each table by its path and names no layer: what the tool learns to follow
  shows by itself. Columns it adds are marked `seenByLineage`: such a list may be short.
- Lineage is asked after the other tools (`after_others`), because the lake names the columns that nobody has
  described. Which columns a table has: its definition or the lake, never the source database, which is no proof for a
  live table. Without either, the table has `columnsUnknown`, and `mayUse` in `src/lib/lineage.ts` keeps it in doubt.
- Types of raw columns decide "if it is text" (`_raw_types` in `connections/lineage.py`) only when raw and clean have the
  same `lake.loaded`. Do not take the type of a clean column or of a definition instead: a cast hides the raw one.
- Run records (`connections/run_records.py`) only fill what the files leave unknown, and only for clean tables that the
  lake has. The record is found by the run id in the file names of the table, never by "the newest". An answer has
  `fromRun`; when the job file differs from the job of the record (`same_job`), there is no answer. `mayUse` keeps a table
  with `fromRun` in doubt for columns that the run did not read. Never send another part of a record to the page: it names
  hosts and users. `integration/test_run_records.py` runs the real silver jobs and fails when the key has no right.
- The cards that use a column are asked of the tool for gold, and for another table that a card reads. `cardsOf` in
  `src/lib/lineage.ts` finds them for earlier columns. A dashboard that cannot be read counts as "we cannot tell" for every
  column, because "nothing uses it" would be a guess.
- A reason of the tool that is not in plain words gets a line in `PLAIN` in `connections/lineage.py`.
- A connector (`connectors/`) speaks about its tool, a connection (`connections/`) about our tables. No page and no
  connection names a tool: the page asks `has('orchestrator')` and gets the name with `tool('orchestrator')`.
  `tests/other-tools.test.tsx` shows the pages with tools that we do not have.
- The query engine (`connections/query_engine.py`): the page sends a `Recipe`, never SQL. `questions.py` makes the query from names that the
  catalog has and that may be asked. `gold_sql.py` proves from the SQL of a gold table which columns may be added up: do not
  offer a number that it does not prove, and do not write such a list by hand.
- A shared number (`shared_numbers.py`): the page sends its name, and the formula comes from `analytics/metrics`. The rules for a formula are only in
  `analytics/tools/check_metrics.py`; do not write one here. When it allows a new part, `_value` must be able to calculate it.
  `integration/test_query_engine.py` compares the answer with the card of the dashboard, in the same Trino.
- `line.py` holds the places, the time limits and the stop when nobody waits. [api/](../api/AGENTS.md) uses it, `questions.py`, `shared_numbers.py` and the connectors
  as a library: a change there runs its tests too (`ci/components.toml`).
- `POST /api/query_engine/try` (`try_gold.py`, page: `ui/FirstRows.tsx`) gives the first rows of a gold table that nobody asked for yet. It is the query of
  `build_gold.py` with other table names: change `gold_query.py`, never the text here. A table with a personal column is not read at all,
  not even its other columns (the owner decided it). DuckDB does not know which columns are personal, so this check is the only one there.
  `integration/test_try_gold.py` runs the real job and compares its rows with what both engines show.
- A run says what the orchestrator did, not how old the data is: `connections/orchestrator.py` never sets `age`. A step
  is shown only when the tool names it; a table of CDC has no run, and the page says so. The portal only sends `GET`.
- A tool that is away changes only its own part of the page, and never the time the page needs: `LIMIT`.
- One bad file is a line in `problems`, not a portal without tables.
- The catalog has the names of `Table` in `src/types.ts`. Change both sides together; `integration/` compares them.
- No secret in the portal, ever: it is a public file.

## The lake

- `connections/lake.py`: a table with `format` `delta`, or with a `_delta_log`, is Delta. Never read its
  folder as Parquet: old files stay there and give wrong rows with no error.
- **A live table shows no row that is marked as deleted** (`_deleted`, in `connections/lake.py`), and no column of `HOW_IT_ARRIVED`. The delegate's
  decision is in [CHECKLIST.md](../docs/CHECKLIST.md#decisions). The filter looks at the files, not at the definition, so a table that starts to keep deleted
  rows is safe before somebody describes it. "Combine tables" (`clean_tables.py`) and DuckDB still refuse Delta; each has a test with a described live table.
- Live comes from the job, not from the definition. When the `live` of a definition says something else, the catalog has a problem
  (`_live_problems`), because Trino trusts the definition.
- The catalog reads listings, footers and Delta logs only. Rows come from `/api/lake/rows/<table id>`: only
  columns that a definition names as not personal, never `_record_hash`, at most `MAX_ROWS` rows and
  `MAX_STORED_BYTES`.
- `age` is the newest data file (Parquet) or the last commit that changed rows (Delta; `OPTIMIZE` and `VACUUM`
  are not loads). `changesOnly` tables are never late. Unknown age: no health mark (`health` is `unknown`).
- Integration tests need Docker and `uv`: they run `processors/duckdb/silver` and `gold` to write the files, and use the
  policy file of the minio chart.

- **Checks on live tables** (`live_checks.py`) come from `quality/tables` and `quality/checks`, never from a list here. The files are only
  parsed: dbt is not a dependency. A mistake in them becomes a problem of the catalog, and the tables stay, each live one
  with `checksUnread`: without its rules it must not look like a table that nothing checks. The rule names must be
  those that `quality/` stores: `test_repository.py` here and the integration tests there name the same ones.
- `connections/quality.py` names each check as the engines name its result (`_named`): a change of the rule
  names in SILVER_JOB_SPEC.md changes it too. A day without a result is never drawn as passed (`ranDays`).
- A run can be stopped with no broken rule (a gold query without rows), so read `lastRun.stopped`, not only the
  checks: `health` in `src/lib/lineage.ts` puts it before the marks and the age. Every place that decides whether a
  table is fine asks `health` or `inTrouble`. `_why_stopped` in `connections/quality.py` gives a reason only when the
  result proves it from the gates of the two job specs: a new gate there needs a line here.
- A table with no `checks` says that nothing checks it (`TablePage.tsx`), which is not "no results". The word
  "checked" is only for tables that have checks: `tests/unchecked.test.tsx` fails when a page says it of another.
- A gold job checks its `keys` without naming a rule for it: `_rules` in `pipelines.py` adds those two, so that a result
  about them has a line on the page. `rejected` of a gold run is null, which the page does not show as 0.

## How to extend

- **A tool of a kind that exists:** [three steps](../docs/detailed-todo/connectors.md#to-add-a-tool). No page changes.
- **A new kind of tool:** a row of [portal-connections.md](../docs/detailed-todo/portal-connections.md).
  1. What it must answer, as a Protocol in `server/src/portal_server/connectors/__init__.py`, and a module there for the tool.
  2. A module in `connections/` with a class: `kind`, `title`, `read(tables)`, which returns `Additions`, and `routes()` for what
     a page asks later, below `/api/<kind>`. It goes in `known.py`.
  3. Its name in `Kind` in `src/types.ts`. The pages show what `has('<kind>')` guards. Without it, `NoTool` says
     that nothing is connected, or why it cannot be read now (`AwayError`).
  4. Tests: `server/tests/` with a copy of its answers, a line in `test_connectors.py`, `server/integration/` with the real
     tool, and `tests/` for the page, also with the tool away.
  5. The end-to-end test, `e2e/src/pipeline_e2e/portal_check.py` and `portal_rights.py`: they ask this server next to the
     installed charts, so they know the settings and the keys of the catalog. A new kind goes there too. A
     change in `connections/` or `connectors/` runs it in CI; elsewhere in the server it only runs at night, or for a change
     of a chart.
- **A screen:** a file in `src/pages/`, a line in `PAGES` (longest route first) and in `MENU` in `src/App.tsx`.
- **A form:** `Wizard` with one decision per step; `problem` says in words what is missing. Keep the draft
  with `useStored`, and let the address follow the choice (`go`).
- **A rule for pipelines:** add it to `Rule` in `src/types.ts`; TypeScript shows the places to complete.
- **Stored state changes shape:** raise the number in `PREFIX` in `src/state.tsx`.

## Gotchas

- Metabase (`connectors/metabase.py`): which dashboards read a table comes from `analytics/dashboards` (`dashboards.py`),
  so it shows without Metabase. Metabase is asked only `GET /api/search`, for the id of each name in the collection
  *From Git*; a link is shown only while it answers, and `link: null` means "not in Metabase yet". Never a guessed id.
  `integration/test_metabase.py` starts the image that analytics pins and checks a view-only key.
- Prometheus: the metrics and labels in `connectors/prometheus.py`, and the alert names in `connections/monitoring.py`, are
  those of `k8s/charts/observability`. A new alert there needs a line in `PLAIN` (a test compares them). "No alert" is only
  said with what is unknown next to it. An alert is put at a table only when its labels name it.
- `integration/test_prometheus.py` renders the rules of the chart with a Helm container, without the upstream
  chart, and runs the Prometheus of the chart: change its version with `PROMTOOL_VERSION` of
  `k8s/scripts/install-tools.sh`.

- No `@app.middleware` in `app.py`: behind it a route cannot see that the person has left, and the queries go on.
- DuckDB (`connectors/duckdb.py`) has no server that limits it, so the module does: `CONFIG`, only gold and clean tables that are Parquet, and the
  settings are locked before the query. It gets the SQL of Trino, translated by sqlglot. That a translated query runs does
  not prove that it means the same (`date_trunc` gave a time, not a date; the day of a time followed the computer's zone): `integration/test_query_engine.py` compares both.
- `integration/test_query_engine.py` runs the gold processor, the job of `analytics/` and the files of the trino chart. Its few sales
  are in `write_gold.py`, and `gold_lake.py` makes the lake, also for the tests of `api/`; the expected numbers follow from them.
- A new template of Airflow in a pipeline, such as `ts_nodash`, needs a value in `RUN` in `pipelines.py`. Without it
  the tables of that pipeline are missing; `tests/test_repository.py` finds it.
- `madeBy.task` (`pipelines.py`) is the step of the pipeline that writes the table. The newest run is the one with the
  latest `execution_date`, as in the alarms of the observability chart, so that Home does not say two things.
- `data/` is ignored by Git in the whole repository. That is why the folder is called `samples/`.
- Routes are plain names (`#create-gold-silver-orders`). Column names have `_`, table ids have `-`.
- Source databases (`connectors/postgres.py`, `connectors/mysql.py`): `information_schema` of PostgreSQL shows only tables that the user has a
  right on, `pg_catalog` shows all; in MySQL only `REFERENCES` shows columns without giving rows. A table that no pipeline
  reads is in `sourceTables`, not in `tables`, and has `notBroughtIn`: Home and Lineage leave it out. `soundsPersonal`
  is a proposal; only a person sets `personal`. The integration test runs the SQL of the README: keep both the same.
- "Bring data in" is partly real with that connection: it is not inside `SampleWorld`, and says itself what is real. Its
  requests still go to the sample, without tables. The CSV way is the same in both.
- CI takes the Node version in `.nvmrc` from the runner; the Makefile finds it.
