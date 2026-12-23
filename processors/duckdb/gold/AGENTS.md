# AGENTS.md: processors/duckdb/gold

For AI coding agents. Human docs: [README.md](README.md). Contract:
[GOLD_JOB_SPEC.md](../../GOLD_JOB_SPEC.md); shared rules: [processors/AGENTS.md](../../AGENTS.md).

## Layout

```
src/gold_duckdb/
├── cli.py        # --job / --job-json, exit codes, the JSON result line
├── spec.py       # strict parsing into dataclasses; no I/O
├── pipeline.py   # register inputs, run the query, check, store what the rules found, replace the table
├── results.py    # the file of quality.results: name and columns, those of the silver processors
├── storage.py    # pyarrow.fs: read a silver dataset, replace the one gold file
└── errors.py     # one exception per exit status
tests/unit/       # no S3, no Docker; tests/integration/ has both
examples/units_per_shop.yaml  # the smallest useful job
tests/commerce.py # hand-made silver rows, to run the queries and jobs of the commerce pipeline on
```

## Commands

```bash
make lint test-unit test-integration
GOLD_MOTO_PORT=9116 make test-integration   # another port for moto, when 9106 is taken
make image test-image # the built image end to end (CI's image job); test-image fails without an image
make smoke            # the image starts and answers
```

## Invariants

1. The query runs with external access off and the configuration locked. Do not open it: a job is
   text that comes from a pipeline.
2. Nothing is written before every check has passed, and the table is one file with a fixed name.
   A second file or a random name brings back the moment in which a reader counts twice.
3. A Delta folder is refused, never read as Parquet.
4. A result type that Parquet would change without telling (`HUGEINT`) is an error, not a cast made here.
5. The rules mean what they mean in [SILVER_JOB_SPEC.md](../../SILVER_JOB_SPEC.md#rules).
   Change both or neither.
6. The result of the rules is stored before the table is replaced, and also when a rule stops the job. When it
   cannot be stored, a job that passed its rules is an `error` and keeps the previous table; a job that a rule
   stopped stays `failed`, with the reason first.

## How to

- **Change or add a gold table**: the query is in
  [airflow/dags/domains/](../../../airflow/dags/domains/)`<domain>/gold/<table>.sql`, the job in the
  pipeline's YAML. What a measure means is in [docs/business-rules.md](../../../docs/business-rules.md):
  change it there first, with the owner. Then `tests/unit/test_commerce_tables.py`: a rule is a
  check there, and each check also runs on SQL with the mistake it is there to catch. Then the
  definition in [analytics/tables/](../../../analytics/README.md): `test_table_definitions.py` runs the
  pipeline's job and says which column differs. Last, the independent calculation in `e2e/src/pipeline_e2e/gold_check.py`.
- **Add a key to the job**: the spec first, then `spec.py` and its tests.

## Decisions and gotchas

- The table tests run with a session time zone that is not UTC, although the processor sets UTC:
  the query has to be right in any DuckDB.

- `spec.py`, `storage.py` and `results.py` repeat some code of the silver processor. A shared package would have
  to be copied into both images, whose build context is their own folder.
- The stored results have the columns of the silver results, so that one query reads both; a unit test compares the two
  lists. The row counts that gold does not have are NULL, not 0: a gold job does not know how many rows it rejected,
  because it never rejects one.
- `get_table_names()` could compare the query with `inputs`, but it does not see through every
  query; a name that is not an input fails when the query runs.
- DuckDB renames repeated output columns (`a`, `a_1`) without an error: give every column a name.
