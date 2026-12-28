# Recipe: add a table to the nightly pipeline

A table of `commerce` (PostgreSQL) or `operations` (MySQL) is copied to bronze and cleaned to silver each night by
[lake_daily.yaml](../../airflow/dags/domains/commerce/lake_daily.yaml). In a hurry? [The portal](../../portal/README.md) makes a pull
request for a table of its own, with its own pipeline. This page is for the shared pipeline.

**First:** does the table hold personal data (names, addresses, free text, a customer number)? Then stop. What may be copied is a
decision: [AGENTS.md, "Rules"](../../AGENTS.md#rules).

## Change these files

Copy the lines of `categories`, a small PostgreSQL table. For MySQL, copy `bronze_warehouses`. The columns of the source are in
[oltp_simulator/.../schema/](../../oltp_simulator/src/oltp_simulator/schema/).

| # | File | What |
|---|---|---|
| 1 | `airflow/dags/domains/commerce/lake_daily.yaml` | a task `bronze_<table>` and a task `silver_<table>` with `downstream: silver_done`; both have the name of the table in `target` and `run_log`. Add `silver_<table>` to the `upstream` of `check_columns`, and the table to the list at the top |
| 2 | `analytics/tables/silver/commerce/<table>.yaml` | what the table and each column mean, in the order of the source, then the three columns that start with `_` ([format and types](../../analytics/README.md#format)) |
| 3 | `e2e/src/pipeline_e2e/datasets.py` | a `Dataset` with the key. `kept_in_silver`: the rows that no `quarantine` or `drop` rule rejects, written in SQL |
| 4 | [processors/README.md](../../processors/README.md#what-is-in-each-layer) | a line in the table of what each layer has |

- **A key** gets `not_null` and `unique` in the silver job, with `action: fail`.
- **An anchor** (`&small`) is defined once. In a copy write `*small`, also where the original has `&`.
- **A type** in `cast` is one of the [silver spec](../../processors/SILVER_JOB_SPEC.md#types-and-casts), and in the definition one of analytics:
  `int` is `integer`, `string` is `varchar`. `INT UNSIGNED` of MySQL needs `bigint`.
- **Is it also a live table** (`analytics/tables/silver/{sales,operations}/<table>.yaml`)? Then both descriptions end with the sentence
  that says which one to use, as `orders` has it.

## Prove it

```bash
make -C airflow check-pipelines                                        # one line per mistake, in seconds
make lint test-unit COMPONENTS="airflow analytics lineage e2e portal"  # everything that reads these files
make -C airflow test-integration                                       # Docker, as the next three
make -C analytics test-integration
make -C lineage test-integration
make -C portal test-integration
```

These tests do not read the source, so they do not notice a wrong column name or type. The pull request does: `e2e / test` copies the
table on a real cluster and compares its rows and columns.

## Do not change

No test has a number of tables to raise. When one fails, it names what is missing in the four files above. Changing the columns of
`orders` or `shipment_events` is another job: three integration tests build these two by hand
(`analytics/tests/integration/test_check_columns.py`, `lineage/tests/integration/test_columns.py`,
`portal/server/integration/test_run_records.py`).
