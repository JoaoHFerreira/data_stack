# AGENTS.md: lineage/

Instructions for AI coding agents. Human docs: [README.md](README.md). Design and its steps:
[docs/detailed-todo/lineage.md](../docs/detailed-todo/lineage.md). Contracts it reads:
[BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md),
[SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md),
[GOLD_JOB_SPEC.md](../processors/GOLD_JOB_SPEC.md), [CDC_SPEC.md](../cdc/CDC_SPEC.md).

## Layout

```
src/stack_lineage/
├── model.py        # the types of an answer; errors.py: LineageError, UnresolvedError
├── specs.py        # the keys of the specs, parsed only as far as lineage needs; dataset and job names
├── sources.py      # job file, pipeline YAML (Airflow templates), run record, applier job -> JobRun
├── connectors.py   # which table is behind a topic: the Debezium connectors of cdc/connectors
├── lake.py         # Parquet datasets on disk or S3: files, columns, hive partitions
├── delta.py        # a Delta table from its transaction log: columns, files, commits
├── query.py        # a SELECT: bronze `source.query` (PostgreSQL, MySQL), gold `query` (DuckDB), card (Trino)
├── scope.py        # what a name means at one place of a query
├── predicate.py    # silver `where`, `filters`, `expression`: the portable subset (sqlglot)
├── bronze.py       # source -> bronze
├── mapping.py      # silver name -> bronze column, from a result line, the bronze files or the job
├── silver.py       # bronze -> silver and quarantine
├── gold.py         # silver -> gold, through one query
├── cdc.py          # source -> silver Delta table and change log, through the applier
├── catalog.py      # all jobs together; follows a column through them
├── dashboards.py   # the cards of analytics/dashboards, with the formulas of analytics/metrics, and the columns of analytics/tables
├── usage.py        # the way forward: what uses a column or a table; usage_report.py: text
├── openlineage.py  # events; report.py: text; cli.py: commands
├── json_report.py  # --json of columns, row and uses, from the objects that the text is printed from
├── notes.py        # what to say about a column name that no job has; suggest.py: the nearest name
├── redact.py       # hides secrets in every line that is printed
├── replay.py       # rows: marked copy of bronze, the silver job run again on it (the engine's command)
├── evidence.py     # rows: compares a replay with the silver and quarantine that exist
├── rows.py         # rows: the outcome of one bronze row, and whether the lake confirms it
├── follow.py       # rows: from any dataset's key to the jobs; row_report.py: text
├── live_rows.py    # rows of CDC tables: the outcome and what proves it; live_report.py: text
├── live_table.py   # ... the rows of the Delta table, now and in the versions still on disk
├── change_log.py   # ... the change events that the applier kept
schemas/            # our facet for what is unknown
tests/openlineage/  # copies of the schemas in OpenLineage's repository (spec/), Apache-2.0
tests/integration/  # runs duckdb-bronze, -silver, -gold and cdc-applier on local files, and the cards in DuckDB
                    # and Trino (run.sh starts it); live_lake.py makes the CDC lake that the row tests read
```

## Commands

```bash
make lint test-unit         # no engine, no network
make test-integration       # the DuckDB engines and cdc-applier, through uv; Trino in Docker; no database or Kafka
```

`DUCKDB_BRONZE_PYTHON`, `DUCKDB_SILVER_CMD`, `DUCKDB_GOLD_CMD` and `CDC_APPLIER_PYTHON` point the
integration tests to environments that exist.
`LINEAGE_ENGINES=duckdb,spark,rust` runs `test_every_row_has_the_fate_that_its_note_says` on the other
silver engines too; they need `SPARK_SILVER_CMD` and `RUST_SILVER_CMD`. Do it after a change to `replay.py`.

The answers for cards are tried on Trino (`test_trino.py`), with the image of `k8s/charts/trino/values.yaml`.
`tests/integration/run.sh` starts it on 127.0.0.1 and removes it at the end, and runs these tests beside the others,
several at once with `pytest-xdist`. They share that Trino: a schema name holds the worker. Do not add a skip for
them: they are the only proof of an answer about a card. `LINEAGE_TRINO_URL` uses a Trino that runs already.

To work on one of them:

```bash
docker run --detach --name lineage-trino --memory 3g --publish 127.0.0.1:18190:8080 trinodb/trino:484
LINEAGE_TRINO_URL=http://127.0.0.1:18190 uv run pytest tests/integration/test_trino.py -k UNION
docker rm --force --volumes lineage-trino
```

## Used as a library

Rows of CDC tables: `LiveRows(catalog).follow(dataset, key)` gives `LiveAnswer`s, with everything that
`live_report.py` prints. Nothing imports it yet.

The portal server imports this package (`portal/server/src/portal_server/connections/lineage.py`):
`PipelineReader` (bronze, batch silver and gold), `read_cdc_jobs` with `read_connectors` (CDC), `LineageCatalog`
(`find_dataset`, `output`, `trace`), `DashboardReader` and `UsageFinder` (which cards use a column of gold), the
types of `model.py` and `LineageError`, and `loaded_at` of `lake.py` with `read_raw_types` of the catalog, for the
types of raw columns. Its `read_columns` gives the columns of the definitions in
`analytics/tables`, and it asks for a column with `exists=True` when a definition or the lake has it:
`other_column` must then be right for every name, the reserved ones too. It also puts some reasons and
transformation descriptions into plain words by their text, so after a change to them or to those names run
`make -C portal test-unit test-integration`. A change in `src/` or `pyproject.toml` makes CI test the portal
too.

## Invariants: do not break

1. **Unknown is an answer, a guess is a bug.** Raise `UnresolvedError` with the reason when the
   text does not prove something. Every new SQL construct starts as unknown; support it with a test.
2. **A key that is not in `specs.py` makes the whole job unknown.** When a spec gets a key,
   `test_every_key_of_the_spec_is_known` fails: decide whether the key changes where a value or a
   row comes from, then add it.
3. "No input" (an empty tuple: a generated column) and "unknown" (a `Gap`) are never mixed.
4. The schema of the source database is never read, so `SELECT *` and unqualified names in a join stay unknown
   unless one table alone can own them.
5. Rules with `warn` or `fail` remove no row and are not row inputs; they do appear in
   `_rejection_reason`.
6. The engine is the judge: `test_changing_one_bronze_column_changes_exactly_the_columns_that_name_it`
   changes each bronze column in turn, runs the engine and compares.

7. **Rows: never write a rule of the silver spec here.** Change the job, run the engine and look
   (`replay.py`). Only actions, limits, filters and deduplication are changed or left out.
8. An outcome that the tables in the lake do not confirm is `unknown` (`RowStory.doubt`), also when
   the replay is clear.
9. Row values are printed only for the key and the deduplication order.
   Rows of CDC tables too: the key and the columns of the applier. `LiveTable` reads no other column of the table,
   and `ChangeLog` reads `value` for one event only, to name columns.
10. A record of a run that did not end `ok` is an event, never an answer: that run wrote nothing
    (`JobRun.wrote`). Among records of the same table the latest `finished_at` answers.
11. In a pipeline, a value of the DAG run (`{{ ds }}`) makes the job unknown, except inside `run_log` and
    `quality.results`.
12. A connector property that is not in `connectors.py` makes its tables unknown: a transform or a mask
    changes what a topic holds. `test_every_property_of_the_templates_is_known` fails when a template
    gets a new one.
13. **DuckDB has its own rules for names** (`scope.py`): capitals do not matter, a source column wins over an
    output name, the first of two equal names wins, a subquery in `FROM` sees the tables before it. Each was
    tried in DuckDB. An answer given without the columns of a table must hold for every table:
    `test_every_change_was_named` runs each query on tables with more columns too. Add a query there for
    every new construct, and see the test fail before the fix.
    A query keeps one column for each output, also when two have one name (`add_column` of `query.py`): `UNION`,
    a column list after `AS` and `GROUP BY 3` count positions.
14. `test_no_function_of_duckdb_loses_an_argument` runs all functions of the installed DuckDB through the
    parser. When a new version fails it, make the function unknown.
15. The expected answers in `tests/unit/test_gold.py` are derived by hand from the SQL in
    `airflow/dags/domains/commerce/gold/`. When a query changes, derive them again; do not paste the output.

16. **Rows of CDC tables: only what is stored.** An outcome other than `unknown` needs a fact that the applier left:
    - An event is the one of a row only when `_ingested_at` of the event equals `_silver_processed_at` of the row
      (`runner.py` gives one time to both). An equal `_cdc_position` alone is not enough: Debezium sends a change
      again with a new offset, and positions that end with `~` are shared.
    - "Deleted" needs a delete event, or a version of the table where the applier's `MERGE` removed the row.
    - Only the columns of the merge condition cannot change while the row stays. The table does not name them;
      they are read from the last merge in the log. For any other column "no row" proves nothing.
17. A key of a message that cannot be compared with the table (`change_log.py`) raises, and is never "not found".
18. `test_live_rows.py` lets the applier write every table and change log. Its first test puts the place of each event
    into the row, so the table itself says what the answer must be. Do not write such files by hand.
    - How far a partition is applied is what `sink.py` of the applier reads (`LiveTable.applied_offset`): change
      both together. After a `RESTORE` the newest version still has the offsets from before it. A restored version
      that cannot be read is unknown. `test_after_a_restore_the_table_is_as_far_as_the_applier_says` compares both.
    - A decimal of a key keeps every digit: Python rounds to 28, and a JSON number read as a float loses them.

19. **`uses` never leaves out what it cannot follow.** A missing card looks right, so what is unknown on the way is a
    `Doubt`, and a card without a line is one that is proven not to use the column. A job, a table or a file that is not
    known counts as a doubt too.
20. Trino has its own rules for names, each seen in Trino first (`test_trino.py`). DuckDB as the judge of the cards
    (`test_dashboards.py`) is right only for SQL that both read alike.
21. The expected answers of the installed cards in `tests/unit/test_dashboards.py` are written by hand from the SQL.
22. The files are the only dashboards. Metabase's own API could give the questions of people, but it needs a key that
    can read all of them; the key of the portal can only read *From Git*, which holds nothing but these files.

23. **A type is used only for the load that it is of.** Whether a column is text decides what `trim: true` and the like
    did to it, and a source can change a type between two loads. For a silver run, the types of bronze count only when
    `loaded_at` is the same for both tables; do not compare times of files or records instead (clocks differ, a record can
    be missing, and S3 dates a large upload from its start). The bronze files win over a bronze record.
    A partition column is text in silver, whatever the bronze record says. `test_types.py` runs each silver job with and
    without the cleaning steps, so the engine says which columns were cleaned: add a column there for a new type.

24. **Text and JSON are two prints of one answer.** `json_report.py` reads the objects and helpers that the text
    reports read; a new fact goes into the answer first, then into both. Nothing is decided in a printer.
    The format is a contract (README.md, "Answers as data"): add fields freely; renaming, removing or changing
    the meaning of one raises `FORMAT`.
25. **A suggestion is never used.** The answer stays about the name that was asked. A column that no job names may
    exist, so its answer stays `unknown` with a `Note`; "has no column" needs all columns to be known.
26. Everything printed goes through `redact` in `cli.py`. A value of a row is written by `value_fields`: never
    pass a `Decimal` through a float or through arithmetic.

## Gotchas

- Metabase sends a variable as a text, so `dashboards.py` puts a text in its place before it parses. The regular
  expression is the one of `analytics/jobs/publish_dashboards.py`: change both together. The same goes for `metric(name)`,
  which it replaces by the formula of `analytics/metrics`.
- For Trino, the parser drops the unit of `date_trunc`, `date_diff` and `date_add` when it is a column.
  `test_no_function_of_trino_loses_an_argument` finds others.
- delta-rs makes no commit for a merge that changes nothing, so the offset stored in the table can be behind the one
  committed to Kafka. It proves "not applied" only for a change that must alter the table.
- delta-rs writes text as `string_view`. A filter of `pyarrow.dataset` on such a column needs a cast, or it fails as soon
  as a file has statistics.
- The change log is in folders that start with `_`, which `LakeDataset.files` leaves out: use `all_files`.

- The row mark is a suffix of `_source`: it is the last column in the order that breaks ties, so
  it decides only between equal rows. A new use of `_source` in the spec breaks this.

- duckdb-silver does not clean a dictionary of texts and calls it `string` in its result line. No bronze engine writes
  one; from the files its type is `other`, which counts as not known.

- `sqlglot` is limited to one major version: node names (`from_`, `with_`) change between majors.
- `query.py` refuses any clause it does not list, because the parser accepts far more than is handled.
- The tests replace only the connection of duckdb-bronze (`tests/integration/duckdb_file_bronze.py`)
  and the Kafka consumer of cdc-applier (`brokerless_applier.py`).
- A column in a connector's `column.exclude.list` has no source: a value of it in the table is older. Only plain names are
  understood; a pattern makes the columns of the table unknown.
- `connectors.py` renders an instance as `cdc/connectors/cdcctl.py` does; a test compares both.
