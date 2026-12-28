# AGENTS.md: quality/

For AI coding agents. Human docs: [README.md](README.md).

## Layout

```
quality/
├── dbt_project.yml, profiles.yml   # tests only; DuckDB in memory with the Delta plugin
├── tables/<domain>.yml             # which tables are read, and the checks on one column
├── checks/<domain>/<rule>.sql      # a rule about several tables: the query returns the wrong rows
└── tests/
    ├── project.py                  # runs dbt and reads its answer
    ├── unit/                       # dbt parse against analytics/tables and the jobs of the chart cdc-applier
    └── integration/                # MinIO in Docker; apply_changes.py writes in the environment of cdc/applier
```

## Commands

```bash
make -C quality check              # all checks on the lake of LAKE_SILVER_URI and AWS_...
make -C quality lint test-unit     # no Docker
make -C quality test-integration   # Docker, about half a minute
```

## Invariants

1. **Tests only.** No models, seeds or snapshots: dbt never writes to the lake. A unit test checks it, and the integration tests use a key
   that can only read.
2. **Counts, never rows.** `store_failures` stays off. A test looks for a personal value in all files that dbt writes.
3. A failed check on a key is an error. A known and accepted limit is a warning, with the reason in the file.
4. Meaning and personal marks stay in `analytics/tables`. Here are only names, paths and checks; unit tests compare them.
5. `threads: 1`. The plugin loads a table again each time that a query names it, under the same name.
6. In a check with two live tables, name the parent first and leave out rows of the child that are newer than 15 minutes. The order in the
   file is the order in which dbt reads the tables.
7. `duckdb` and `pyarrow` have the versions of `processors/duckdb/silver`.
8. The usage statistics of dbt stay off (`send_anonymous_usage_stats`).

## Gotchas

- `dbt test --select <wrong name>` says "nothing to do" and ends with 0. Do not add a selection to `make check` without a guard.
- `dbt show` does not load the tables of a plugin, so it finds no schema. The README has another way to see the rows.
- A missing table is a `Compilation Error` of the check, not a failed check. The exit code is 1 in both cases.
- `BIGINT UNSIGNED` of MySQL is `decimal(20,0)` in the live tables. The test messages are made like that too.
- The file `tests/project.py` must not be called `dbt.py`: it would hide the package.
- On its way in, `dbt-core` brings `text-unidecode`, which offers the Artistic licence or the GPL. We take the first. All else is Apache or MIT.

## Not built

A task in Airflow, an image, results that the portal can show, the other six live tables, freshness, and checks on batch tables. They are
part of O17 in [docs/GAPS.md](../docs/GAPS.md).
