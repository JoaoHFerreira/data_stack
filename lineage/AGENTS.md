# AGENTS.md: lineage/

Instructions for AI coding agents. Human docs: [README.md](README.md). Design and its steps:
[docs/detailed-todo/lineage.md](../docs/detailed-todo/lineage.md). Contracts it reads:
[BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md),
[SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md), [CDC_SPEC.md](../cdc/CDC_SPEC.md).

## Layout

```
src/stack_lineage/
├── specs.py        # the keys of the specs, parsed only as far as lineage needs; dataset and job names
├── sources.py      # job file, pipeline YAML (Airflow templates), run record, applier job -> JobRun
├── connectors.py   # which table is behind a topic: the Debezium connectors of cdc/connectors
├── lake.py         # Parquet datasets on disk or S3: files, columns, hive partitions
├── delta.py        # the columns of a Delta table, from its transaction log
├── query.py        # bronze `source.query`: any PostgreSQL/MySQL SELECT (sqlglot)
├── predicate.py    # silver `where`, `filters`, `expression`: the portable subset (sqlglot)
├── bronze.py       # source -> bronze
├── mapping.py      # silver name -> bronze column, from a result line, the bronze files or the job
├── silver.py       # bronze -> silver and quarantine
├── cdc.py          # source -> silver Delta table and change log, through the applier
├── catalog.py      # all jobs together; follows a column through them
├── openlineage.py  # events; report.py: text; cli.py: commands
├── replay.py       # rows: marked copy of bronze, the silver job run again on it (the engine's command)
├── evidence.py     # rows: compares a replay with the silver and quarantine that exist
├── rows.py         # rows: the outcome of one bronze row, and whether the lake confirms it
├── follow.py       # rows: from any dataset's key to the jobs; row_report.py: text
schemas/            # our facet for what is unknown
tests/openlineage/  # copies of the schemas in OpenLineage's repository (spec/), Apache-2.0
tests/integration/  # runs duckdb-bronze, duckdb-silver and cdc-applier on local files
```

## Commands

```bash
make lint test-unit         # no engine, no network
make test-integration       # duckdb-bronze, duckdb-silver, cdc-applier, through uv; no database, Kafka or Docker
```

`DUCKDB_BRONZE_PYTHON`, `DUCKDB_SILVER_CMD` and `CDC_APPLIER_PYTHON` point the integration tests to
environments that exist.
`LINEAGE_ENGINES=duckdb,spark,rust` runs `test_every_row_has_the_fate_that_its_note_says` on the other
silver engines too; they need `SPARK_SILVER_CMD` and `RUST_SILVER_CMD`. Do it after a change to `replay.py`.

## Used as a library

The portal server imports this package (`portal/server/src/portal_server/connections/lineage.py`):
`PipelineReader`, `LineageCatalog` (`find_dataset`, `output`, `trace`), the types of `model.py` and
`LineageError`. It also puts some reasons and transformation descriptions into plain words by their text, so
after a change to them or to those names run `make -C portal test-unit test-integration`. A change in `src/`
or `pyproject.toml` makes CI test the portal too.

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
10. A record of a run that did not end `ok` is an event, never an answer: that run wrote nothing
    (`JobRun.wrote`). Among records of the same table the latest `finished_at` answers.
11. In a pipeline, a value of the DAG run (`{{ ds }}`) makes the job unknown, except inside `run_log` and
    `quality.results`.
12. A connector property that is not in `connectors.py` makes its tables unknown: a transform or a mask
    changes what a topic holds. `test_every_property_of_the_templates_is_known` fails when a template
    gets a new one.

## Gotchas

- The row mark is a suffix of `_source`: it is the last column in the order that breaks ties, so
  it decides only between equal rows. A new use of `_source` in the spec breaks this.

- `sqlglot` is limited to one major version: node names (`from_`, `with_`) change between majors.
- `query.py` refuses any clause it does not list, because the parser accepts far more than is handled.
- The tests replace only the connection of duckdb-bronze (`tests/integration/duckdb_file_bronze.py`)
  and the Kafka consumer of cdc-applier (`brokerless_applier.py`).
- `connectors.py` renders an instance as `cdc/connectors/cdcctl.py` does; a test compares both.
