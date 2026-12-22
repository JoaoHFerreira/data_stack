# AGENTS.md: lineage/

Instructions for AI coding agents. Human docs: [README.md](README.md). Design and its steps:
[docs/detailed-todo/lineage.md](../docs/detailed-todo/lineage.md). Contracts it reads:
[BRONZE_JOB_SPEC.md](../processors/BRONZE_JOB_SPEC.md),
[SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md).

## Layout

```
src/stack_lineage/
├── specs.py        # the keys of both specs, parsed only as far as lineage needs; dataset and job names
├── sources.py      # job file, pipeline YAML (Airflow templates), run record -> JobRun
├── lake.py         # Parquet datasets on disk or S3: files, columns, hive partitions
├── query.py        # bronze `source.query`: any PostgreSQL/MySQL SELECT (sqlglot)
├── predicate.py    # silver `where`, `filters`, `expression`: the portable subset (sqlglot)
├── bronze.py       # source -> bronze
├── mapping.py      # silver name -> bronze column, from a result line, the bronze files or the job
├── silver.py       # bronze -> silver and quarantine
├── catalog.py      # all jobs together; follows a column through them
├── openlineage.py  # events; report.py: text; cli.py: commands
schemas/            # our facet for what is unknown
tests/openlineage/  # copies of the schemas in OpenLineage's repository (spec/), Apache-2.0
tests/integration/  # runs duckdb-bronze and duckdb-silver on local files
```

## Commands

```bash
make lint test-unit         # no engine, no network
make test-integration       # duckdb-bronze and duckdb-silver, through uv; no database, no Docker
```

`DUCKDB_BRONZE_PYTHON` and `DUCKDB_SILVER_CMD` point the integration tests to environments that exist.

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

## Gotchas

- `sqlglot` is limited to one major version: node names (`from_`, `with_`) change between majors.
- `query.py` refuses any clause it does not list, because the parser accepts far more than is handled.
- The tests replace only the connection of duckdb-bronze (`tests/integration/duckdb_file_bronze.py`).
