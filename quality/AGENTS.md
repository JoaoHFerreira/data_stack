# AGENTS.md: quality/

For AI coding agents. Human docs: [README.md](README.md).

## Layout

```
quality/
├── Dockerfile                      # image quality-checks: the runner and the checks
├── src/quality_checks/
│   ├── cli.py                      # runs all checks, stores the results, then ends with 0 or 1
│   ├── project.py                  # runs dbt and reads its files
│   ├── verdicts.py                 # the answer of dbt, per table and rule
│   └── results.py                  # the stored file: columns and name of SILVER_JOB_SPEC.md
├── dbt_project.yml, profiles.yml   # tests only; DuckDB in memory with the Delta plugin
├── tables/<domain>.yml             # which tables are read, and the checks on one column
├── checks/<domain>/<rule>.sql      # a rule about several tables: the query returns the wrong rows
└── tests/
    ├── unit/                       # dbt parse against analytics/tables and the jobs of the chart cdc-applier; answers of dbt by hand
    └── integration/                # MinIO in Docker; apply_changes.py writes in the environment of cdc/applier
```

## Commands

```bash
make -C quality check              # all checks on the lake of LAKE_SILVER_URI and AWS_..., nothing stored
make -C quality image test-image   # builds quality-checks, and runs it on a lake
make -C quality lint test-unit     # no Docker
make -C quality test-integration   # Docker, about two minutes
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
7. `duckdb` and `pyarrow` have the versions of `processors/duckdb/silver`; a unit test compares the lock files. An update of one needs the other.
8. **No verdict is not a pass.** A check without an answer makes the exit code 1, and nothing is stored for its table. A result that cannot be
   stored is an error too. A failed check is stored first, and then the exit code is 1.
9. The stored file has the columns and the name of the silver jobs, and `not_null:<column>` and `unique:<column>` are their rule names. A change
   there belongs to all engines. The name of a file in `checks/` is the name of its rule: renaming it cuts its history.
10. The usage statistics of dbt stay off (`send_anonymous_usage_stats`).

## Gotchas

- `dbt test --select <wrong name>` says "nothing to do" and ends with 0. Do not add a selection to `make check` without a guard.
- `dbt show` does not load the tables of a plugin, so it finds no schema. The README has another way to see the rows.
- A missing table is a `Compilation Error` of the check, not a failed check. The exit code is 1 in both cases.
- `BIGINT UNSIGNED` of MySQL is `decimal(20,0)` in the live tables. The test messages are made like that too.
- `unique` of dbt counts keys, not rows. Its `fail_calc` in `tables/` makes it count as the silver jobs do; each new table needs it.
- A query over several tables names the one that it is about: `meta={"about": "<source>.<table>"}`. Without it the runner stops.
- The portal shows `text` and `reason` of the `meta` of such a query. It reads these files without dbt, so `config(...)` holds only literals,
  and a ready test is written as `name` or `{name: {...}}`.
- Every table of the chart cdc-applier needs an entry in `tables/`: a unit test compares the two lists. A table that CDC has not made yet
  makes the run red.
- Do not write with `DeltaStorageHandler`: it leaves an empty file and reports no error. `results.py` uses the S3 client of pyarrow.
- `silver-runner` may write silver, which is more than this needs. It is why models are forbidden.
- On its way in, `dbt-core` brings `text-unidecode`, which offers the Artistic licence or the GPL. We take the first. All else is Apache or MIT.

## Not built

Other links between live tables, allowed values, freshness, and checks on batch tables. They are
part of O17 in [docs/GAPS.md](../docs/GAPS.md).
