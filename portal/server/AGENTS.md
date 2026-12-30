# AGENTS.md: portal/server/

For AI coding agents. The server of the data portal: a Python package of its own (`pyproject.toml`, `uv.lock`)
inside the component `portal`. What must not break, how to add a connection, and what is special about each
tool are in [../AGENTS.md](../AGENTS.md); settings, rights and screens are in [../README.md](../README.md).

## Modules

| Module of `src/portal_server/` | Does |
|---|---|
| `__main__.py` | the command `portal-server`: reads the settings, starts uvicorn |
| `app.py` | the page, `/api/health`, `/api/catalog`, the routes of the connections, the security headers |
| `catalog.py` | one entry per table: the job, plus its meaning from `analytics/tables` and `docs/business-rules.md` |
| `pipelines.py` | reads the jobs from the DAG YAML (rendered with Jinja), the applier's values and the connectors |
| `numbers.py` | the numbers of a table that are defined once, from `analytics/metrics`, with the text of their rule. No values |
| `shared_numbers.py` | asks for one of those numbers: which may run, and whether its parts give the result. The formula runs only when `check_metrics.py`, asked through `checks.py`, finds no mistake in its file. Known limit: the file is read just after the check, so one that changes in that moment gets through; that takes the right to change files on this computer |
| `dashboards.py` | which dashboards read a table, from `analytics/dashboards` |
| `gold_sql.py` | which numbers of a gold table may be added up, proved from its SQL |
| `questions.py` | a choice of a person as SQL in the words of Trino, with only names that the catalog has |
| `words.py` | schedules and rules in plain words |
| `connections/__init__.py` | the shape of a connection, and how the answers are put into the catalog |
| `connections/known.py` | the tools of each kind, and the order in which their answers are added |
| `requests.py` | what a person asks for, as data; what every plan needs to know (`Platform`) and gives back (`Plan`) |
| `bring_in.py`, `silver_types.py` | the plan of "Bring data in": the raw and the clean job, and the description |
| `build_gold.py`, `clean_tables.py`, `gold_query.py` | the plan of "Combine tables": which tables may be joined, the SQL, the gold job, the description |
| `give_data.py` | the plan of "Give data to an app": one file of an API. The domain comes from the table; the words of a person go through the YAML writer or `as_written` |
| `api_files.py`, `api_checks.py` | what a file of `analytics/apis` may say, and what is wrong with it. `api/` uses the same two. `api_checks.py` is no part of `checks.py`: that one would import itself |
| `apis.py` | the APIs for the pages, with an example that works |
| `checks.py` | runs `airflow/check_pipelines.py` and `analytics/tools/check_tables.py` on a copy with the new files |
| `connections/code_host.py` | preview and propose: request → plan → checks → proposal |
| `connections/<kind>.py` | joins the answers of a kind of tool to our tables: `orchestrator`, `oltp`, `dataviz`, `monitoring`, `query_engine`, `lake` |
| `connections/lineage.py`, `quality.py` | answers that only this platform has, so no tool behind them. `run_records.py` belongs to lineage |
| `connectors/__init__.py` | what each kind of tool must answer |
| `connectors/<tool>.py` | one tool: `airflow`, `metabase`, `prometheus`, `trino`, `duckdb`, `postgres`, `mysql`. It says at its top which settings it reads |
| `connectors/git.py` | the local copy of the repository as a code host: a proposal is a branch |
| `database.py` | the command `portal-database`: runs the numbered files of `portal/database/changes`. The server only checks that they have all run |
| `people_store.py` | every question to these tables, away from the loop that answers the pages |
| `connections/people.py` | who has which role: the settings, the addresses and the order in which they refuse |
| `connections/sign_in.py` | who is there: the sessions, the cookie and the four routes. With a database it writes the person down first |
| `connectors/openid_connect.py` | the way to the provider and back, and which answers count |
| `connectors/airflow_files.py` | a pipeline as the YAML of our Airflow. It asks no server and has no settings |
| `connectors/object_store.py`, `names.py` | the files of the lake; what the databases have in common |

What a gold plan keeps to (`build_gold.py` says why):

- It joins only over the whole key of the other table, as `lookups` of the page does: change both together.
- An amount needs its currency, as a split or a filter; at least one split. The page says the same earlier: `splitProblem` in
  `src/lib/recipe.ts`.
- No personal column. The business rules are **not** in the query, and the text of the proposal says so to the reviewer.

A connector imports nothing of this package except `connectors`: `tests/test_connectors.py` checks it.

## Settings of the server

| Variable | Default |
|---|---|
| `PORTAL_REPOSITORY` | the copy of the repository that the installed package is in |
| `PORTAL_PAGE` | `portal/dist/index.html` in that copy |
| `PORTAL_HOST` | `127.0.0.1`. Also `localhost` and `::1`; with another one the server does not start, because no role is checked yet |
| `PORTAL_PORT` | `8100` |
| `PORTAL_GIT` | off. `yes`: requests become branches of `PORTAL_REPOSITORY`. |
| `PORTAL_NAMES` | `localhost,127.0.0.1`: a request with another host name is refused |

## Routes

| Route | Answers |
|---|---|
| `GET /` | the built page, marked with `data-server`, by which it knows that it must not show the sample |
| `GET /api/health` | `ok`, without asking a tool |
| `GET /api/catalog` | every table. The files are read again for each visit |
| `GET /api/lake/rows/<table id>` | a few rows (`connections/lake.py`) |
| `POST /api/query_engine/ask`, `POST /api/query_engine/explain`, `GET /api/query_engine/values/<table>/<column>` | numbers of a gold table, the rows behind one, the values of a filter (`connections/query_engine.py`) |
| `POST /api/code_host/preview`, `POST /api/code_host/propose` | the files of a request and what is wrong with them; the same, sent as a proposal (`connections/code_host.py`). 422: it cannot be built, with a sentence |
| `GET /api/sign_in/start`, `GET /api/sign_in/return` | to the provider and back; both always end at `/`, and take no address from a link |
| `GET /api/sign_in/me`, `POST /api/sign_in/end` | the name of the person and, once, why signing in failed; ends the session on the server. With a database the first also gives the id and the open roles |
| `GET /api/people/roles`, `GET /api/people/without_role`, `POST /api/people/give`, `/take`, `/left` | only for an admin: the roles, who waits for one, and the changes. 401 nobody, 503 no database, 403 no admin, 422 it cannot be done |

A route of a connection exists only when its tool is connected.

## How the answers of the tools are put together

- All tools are asked at the same time. A tool that does not answer within `LIMIT` is away for this visit; its thread
  goes on, so a module needs time limits of its own, below `LIMIT`.
- Connections with `after_others = True` are asked in a second round, with their own `LIMIT`, and see what the first
  round found.
- For the keys of the catalog itself, the files win. For the keys of a table, an answer replaces what is there: give a new
  key a name that the files and the other tools do not use.
- An answer about a table that the files do not have is left out. A column that they do not have is added.
- An exception other than `AwayError` is a fault of the module: the page says that the answer cannot be understood, and
  the log has the details. The message of an `AwayError` goes to the page, so it has no address and no password.

## Tests

```bash
make -C portal lint test-unit                                          # the page and the server
cd portal/server && uv run pytest tests/test_catalog.py                # one file of the unit tests
cd portal/server && uv run pytest integration/test_lake.py             # one tool, with Docker
```

- `tests/` runs on a small copy of a repository (`repository` in `tests/conftest.py`) that a test can break, and with
  copies of the answers of the tools. `tests/test_repository.py` is the exception: it reads this repository.
- `integration/` starts the real tools with `start_tool` (`integration/containers.py`): containers named `portal-test-…`, with
  a memory limit and a port on 127.0.0.1 only. They are removed at the end; after a test run that was killed, look for that name.
- Metabase, Trino, Prometheus, and the MinIO of the Trino test have the version of their chart. The others are named
  in the test: after a new version of Airflow or of a source database, change it there too.

## Gotchas

- `stack-lineage` is installed from `../../lineage` as an editable package: a change there is seen here at once, and can
  break these tests. `ci/components.toml` runs them for it.
- The tests of `integration/` are not in `testpaths`, so `uv run pytest` alone runs only the unit tests.
