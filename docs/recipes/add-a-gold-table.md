# Recipe: add a gold table to the nightly pipeline

A gold table is one SQL query on clean tables, run each night by
[lake_daily.yaml](../../airflow/dags/domains/commerce/lake_daily.yaml). In a hurry?
[The portal](../../portal/README.md) makes a pull request for a gold table with its own pipeline. This page is for the shared one.

**First, three questions:**
- **What does each number mean?** [business-rules.md](../business-rules.md) says it for sales, refunds, days and deliveries. A table
  that uses those meanings is fine. A new or another meaning is a decision of the owner: ask before you write SQL.
- **Is each clean table it reads there?** If not, [add it first](add-a-table.md). Gold reads no live tables.
- **Personal data?** Never in gold.

## Change these files

The example to copy is `product_sales`, or `delivery_performance` for one without money.

| # | File | What |
|---|---|---|
| 1 | `airflow/dags/domains/commerce/gold/<table>.sql` | the query |
| 2 | `airflow/dags/domains/commerce/lake_daily.yaml` | a task `gold_<table>`, with the `silver_` task of each input in `upstream`, and in the `upstream` of `gold_done` |
| 3 | `analytics/tables/gold/commerce/<table>.yaml` | what the table and each column mean, in the order of the query, then `_gold_processed_at` ([format](../../analytics/README.md#format)) |
| 4 | [business-rules.md](../business-rules.md) | a section ``### `<table>`: one row per ...``, above "All tables", with every number in its table |
| 5 | `e2e/src/pipeline_e2e/gold_check.py` | the same numbers from the **source** rows, in Python and from the business rules, not from your SQL; and a line in `GOLD_TABLES` |
| 6 | `lineage/tests/unit/test_gold.py` | which clean column each column comes from (`EXPECTED`), and which ones choose the rows (`ROWS`), read from your SQL by hand |
| 7 | `processors/duckdb/gold/tests/unit/test_commerce_tables.py` | a check for each rule that the SQL can break, with the mistake it must catch. A clean table or column that is new to gold also goes in `commerce.py` beside it, and in `SILVER_COLUMNS` of file 6 |
| 8 | [analytics/README.md](../../analytics/README.md) and [processors/README.md](../../processors/README.md#what-is-in-each-layer) | the table in the list of gold tables, and at its inputs |

In the SQL:
- **Days and months are UTC**: `placed_at AT TIME ZONE 'UTC'`, as in the examples.
- **Money has a currency** in the key, and a type: `CAST(... AS DECIMAL(18, 2))`. A count is a `BIGINT`.
- **Join before you add up, and an amount counts twice**: an order has several items and refunds. Add up first, then join.

In the task:
- `keys` are the columns that make a row unique: they may not be empty or repeated, and the job checks that itself.
- **Rules:** at least one that would notice a wrong query, with `action: fail`. All of them: [Checks](../../processors/GOLD_JOB_SPEC.md#checks).

## Prove it

```bash
make -C airflow airflow-venv                                                       # once
make -C airflow check-pipelines                                                    # one line per mistake, in seconds
make lint test-unit COMPONENTS="airflow duckdb-gold analytics lineage e2e portal"  # everything that reads these files
make -C airflow test-integration                                                   # Docker, as the next three; minutes each
make -C analytics test-integration
make -C lineage test-integration
make -C portal test-integration
```

A failure names the file that is missing. One is a question for you: when `portal/integration/search.test.tsx` fails, the search now
offers your table first. If it is the better answer, change the expected table there; if not, use other words in file 3. Whether the **numbers** are right is only proven in the pull request: `e2e / test` builds
the table on a real cluster and compares each number with file 5.

**Next, if somebody needs it:** a [shared number](../../analytics/README.md#metrics-one-definition-for-each-number) for a sum that people will
ask for, and a [card on a dashboard](../../analytics/README.md#dashboards), which needs rows of the table in `GOLD` of
`analytics/tests/integration/test_publish_dashboards.py`, or it is tested on an empty table. Both are for another pull request.
