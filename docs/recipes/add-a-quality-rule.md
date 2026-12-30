# Recipe: add a quality rule

A rule asks something of each row, for example "the price is never negative", and says what happens when the answer is no.

**First, who decides?**

| The change | Who |
|---|---|
| a new rule with `warn` or `fail`; a rule on a live table; `quarantine` or `drop` on a table that no gold table reads ([which](../../processors/README.md#what-is-in-each-layer)) | nobody has to be asked |
| **`quarantine` or `drop` on a table that gold reads** | **the owner, before it is built.** Which rows count is part of what a number means, so the rule also gets its line in [business-rules.md](../business-rules.md) |
| making a rule weaker, or taking one away | **the owner** |

That is also so when a rule stops the night. Repair the data or the query first; if that does not work, tell the owner the same day. Until
then people see old numbers, and not wrong ones.

## Where does it belong?

| The table | The rule goes in | When it finds something |
|---|---|---|
| clean or gold, made each night | its task in `airflow/dags/domains/commerce/lake_daily.yaml`, under `rules` | **before** the write, so a wrong row can be kept out |
| **live**, made by CDC | [quality/](../../quality/README.md#add-a-check): `tables/<domain>.yml` for one column, `checks/` for several tables | **after** the write, once a night: it reports, and stops nothing |

A rule about several nightly tables has no place yet. A gold table can hold one, when it already reads both.

## What happens to the rows

| `action` | The wrong row | The night |
|---|---|---|
| `warn` | stays in the table | goes on. The portal shows the number |
| `quarantine` | is kept apart, with the reason | goes on, but stops this table when more than `max_rejected_ratio` of its rows are wrong |
| `drop` | is gone, and nobody can look at it. No rule here uses it | as `quarantine` |
| `fail` | nothing is written, and yesterday's table stays | **the gold tables that need it are not made** |

**`quarantine` and `drop` change the numbers in gold**: an order that is kept apart is not in the sales. So start with `warn`, look at the
number for some days ([how](../../airflow/README.md#quality-results)), and then make it stricter: the number also shows the owner how many
rows it is about. In gold there are only `fail` and `warn`.

## Change these files

| # | File | When |
|---|---|---|
| 1 | the task or the file of the first table | always. Types and keys: [Rules](../../processors/SILVER_JOB_SPEC.md#rules). Copy one that is there |
| 2 | the same task | the first `quarantine` of a table: also `quarantine` and `max_rejected_ratio`, as `silver_refunds` has them |
| 3 | `e2e/src/pipeline_e2e/datasets.py` | `quarantine` or `drop`: `kept_in_silver`, the rows that **stay**, in SQL on the source |
| 4 | [business-rules.md](../business-rules.md) | `quarantine` or `drop` on a table that gold reads: which rows are not in gold, as the refund without a date has it |
| 5 | `quality/tests/integration/test_live_tables.py` | a live table: the column in the invented rows (`Tables.rows`, `parcel` or `receive`), the name of the rule among the stored ones (`CHECKS` is their number), and a case that breaks it on purpose, written beside CDC as `write_beside_the_applier` does |
| 6 | `portal/server/tests/test_repository.py` | a live table: the same name in `test_the_checks_on_live_tables_have_the_names_that_quality_stores` |

- **An empty value passes** every rule except `not_null`. Add that one when a value must be there.
- `unique` alone does not find an empty key, so a key has both.
- `expression` needs a `name`, which the portal shows, and only [SQL that the three engines share](../../processors/SILVER_JOB_SPEC.md#filters-and-the-portable-sql-subset).

## Prove it

```bash
make -C airflow check-pipelines                              # a wrong type, action or key, in seconds
make lint test-unit COMPONENTS="airflow duckdb-gold e2e portal"   # a wrong column, and file 3
make -C quality lint test-unit test-integration              # a live table only; Docker, two minutes
make -C portal test-integration                              # a live table only: the portal can say it in words; Docker
```

**What these do not tell:** how many real rows break the rule, and whether the engine of the table understands the SQL. In the pull
request, `e2e / test` runs it on a cluster with invented data. A `warn` never makes anything red, so read its number after the first night.
