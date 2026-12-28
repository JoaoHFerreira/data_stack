# Recipe: add a table to the nightly pipeline

A table of `commerce` (PostgreSQL) or `operations` (MySQL) is copied to bronze and cleaned to silver each night by
[lake_daily.yaml](../../airflow/dags/domains/commerce/lake_daily.yaml). In a hurry? [The portal](../../portal/README.md) makes a pull
request for a table of its own, with its own pipeline. This page is for the shared pipeline.

**First:** does the table hold personal data (names, addresses, free text, a customer number)? Then stop. What may be copied is a
decision: [AGENTS.md, "Rules"](../../AGENTS.md#rules).

## Change these files

Copy the tasks of `categories`, a small PostgreSQL table; for MySQL, copy those of `warehouses`. The columns of the source are in
[oltp_simulator/.../schema/](../../oltp_simulator/src/oltp_simulator/schema/), where `{TIMESTAMPS}` stands for `created_at` and
`updated_at`. The user `bronze_reader` can already read every table.

| # | File | What |
|---|---|---|
| 1 | `airflow/dags/domains/commerce/lake_daily.yaml` | a task `bronze_<table>` and a task `silver_<table>` with `downstream: silver_done`. Add `silver_<table>` to the `upstream` of `check_columns`, and a line to the comment at the top. The part "inputs of gold" is for tables that gold reads; others go above it |
| 2 | `analytics/tables/silver/commerce/<table>.yaml` | what the table and each column mean, in the order of the source, then the three columns that start with `_` ([format](../../analytics/README.md#format)) |
| 3 | `e2e/src/pipeline_e2e/datasets.py` | a `Dataset` with the key. Only when a rule has the action `quarantine` or `drop`: `kept_in_silver`, the rows that stay, in SQL |
| 4 | [processors/README.md](../../processors/README.md#what-is-in-each-layer) | a line in the table, and the table out of its last row, "the other tables" |

In the two tasks:
- **Replace every name of the copied table**: in `table`, `target` and `run_log`, and its columns in `transform` and `rules`.
- **Rules:** `not_null` and `unique` on the key, with `action: fail`. More rules are your choice.
- **`cast`:** ids, amounts, dates and MySQL's true/false. A column without a cast keeps the type of bronze.
- **Anchors:** in a copy write `*small`, also where the original has `&small`.
- **A large table** needs another engine: [Choosing an engine](../../README.md#choosing-an-engine).

| In the source | In `cast` | In the definition |
|---|---|---|
| `bigint`, `INT UNSIGNED` | `bigint` | `bigint` |
| `integer`, `smallint` | `int` | `integer` |
| `numeric(12,2)` | `decimal(12,2)` | `decimal(12,2)` |
| `timestamptz`, `DATETIME` | `timestamp` | `timestamp` |
| `text`, `char(3)`, an enum | – | `varchar` |

**Is it also a live table** (in `analytics/tables/silver/sales/` or `operations/`)? Then both descriptions end with the sentence that
says which one to use, as `orders` has it.

## Prove it

```bash
make -C airflow airflow-venv                                           # once; without it, test-unit skips five tests
make -C airflow check-pipelines                                        # one line per mistake, in seconds
make lint test-unit COMPONENTS="airflow analytics lineage e2e portal"  # everything that reads these files
make -C airflow test-integration                                       # Docker, as the next three; minutes each
make -C analytics test-integration
make -C lineage test-integration
make -C portal test-integration
```

No test has a number of tables to raise: a failure names what is missing in the four files. But these tests do not read the source, so
they do not notice a wrong column name or type. The pull request does: `e2e / test` copies the table on a real cluster and compares its
rows and columns.

**Not in this recipe:** other columns for `orders` or `shipment_events`. Three integration tests build these two by hand:
`analytics/tests/integration/test_check_columns.py`, `lineage/tests/integration/test_columns.py` and
`portal/server/integration/test_run_records.py`.
