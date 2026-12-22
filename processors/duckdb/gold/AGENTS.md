# AGENTS.md: processors/duckdb/gold

For AI coding agents. Human docs: [README.md](README.md). Contract:
[GOLD_JOB_SPEC.md](../../GOLD_JOB_SPEC.md); shared rules: [processors/AGENTS.md](../../AGENTS.md).

## Layout

```
src/gold_duckdb/
├── cli.py        # --job / --job-json, exit codes, the JSON result line
├── spec.py       # strict parsing into dataclasses; no I/O
├── pipeline.py   # register inputs, run the query, check, replace the table
├── storage.py    # pyarrow.fs: read a silver dataset, replace the one gold file
└── errors.py     # one exception per exit status
tests/unit/       # no S3, no Docker; tests/integration/ has both
```

## Commands

```bash
make lint test-unit test-integration
make test-docker      # builds duckdb-gold:dev first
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

## Decisions and gotchas

- `spec.py` and `storage.py` repeat some code of the silver processor. A shared package would have
  to be copied into both images, whose build context is their own folder.
- `get_table_names()` could compare the query with `inputs`, but it does not see through every
  query; a name that is not an input fails when the query runs.
- DuckDB renames repeated output columns (`a`, `a_1`) without an error: give every column a name.
