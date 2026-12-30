# quality/: checks on finished tables

[dbt](https://github.com/dbt-labs/dbt-core) asks questions about tables after they were written, and answers with a number: how many
rows are wrong. It uses dbt for its tests only. There are no dbt models, so nothing here writes to the lake.

It checks the eight live tables, those that [CDC](../cdc/README.md) keeps up to date. The pipeline
[commerce__live_checks](../airflow/dags/domains/commerce/live_checks.yaml) runs it each night after their maintenance, and stores the
results. The [portal](../portal/README.md#quality-results) shows them on the page of each table. The checks before the write are part of the silver
jobs ([SILVER_JOB_SPEC.md](../processors/SILVER_JOB_SPEC.md)). Why two ways: [data-quality.md](../docs/detailed-todo/data-quality.md).

## What is checked

| Table | Check | When it finds something |
|---|---|---|
| each of the eight | each row has its key, for example `order_id`, and none is there twice | error |
| *Shipments (live)* and *Shipment events (live)* | each message of a carrier belongs to a parcel that exists | warning |

CDC merges on the key, so an error means a fault, or that something else wrote to the table. Deleted customers stay in *Customers (live)*,
marked as deleted, and their keys count too.

The last check is a warning because the reason is known and [accepted](../cdc/README.md#limitations): MySQL does not report the messages that
it deletes together with their parcel, so they stay in the live table. A message counts 15 minutes after it was written, because the
two tables are written at different moments.

The warning can be wrong for a moment: when a parcel and its messages are deleted while the check runs, or during the first load of
the tables. Run it again before you search for a mistake.

## What a run does

| Result | Exit code, task | Stored | Alert |
|---|---|---|---|
| all good | 0, green | yes, with zeros | no |
| a warning | 0, green, with the number in the log | yes, `status` `ok` | no |
| an error in a key | 1, red | yes, `status` `failed` | `PipelineFailed` |
| a table is missing, the lake does not answer, or a check could not run | 1, red | nothing for that table | `PipelineFailed` |
| the result cannot be stored | 1, red | no | `PipelineFailed` |

It never stops CDC and never changes a table. The results are files in `<lake>/quality/live/`, one per table and run, with the columns of
[Stored results](../processors/SILVER_JOB_SPEC.md#stored-results): `engine` is `dbt`, and the counts of rows are empty. A retry replaces its file.
The pipeline is created paused, like the other two of CDC, because CDC is optional.

## Run it by hand

```bash
export LAKE_SILVER_URI=s3://lake/silver
export AWS_ENDPOINT_URL=http://localhost:9000 AWS_ALLOW_HTTP=true AWS_REGION=us-east-1   # MinIO; leave the first two out on AWS
export AWS_ACCESS_KEY_ID=lake-reader AWS_SECRET_ACCESS_KEY=...                          # a key that only reads is enough
make -C quality check
```

`WARN 2` means two messages without a parcel. The exit code is 1 when a check found an error, and also when a table is missing or
the lake does not answer. A warning keeps exit code 0. `target/run_results.json` has the number of each check.

dbt does not keep the wrong rows, because they can hold personal data, and `dbt show` does not work with the Delta plugin. To look at
them, ask the tables yourself, with the same variables:

```bash
cd quality && uv run python - <<'SQL'
import os, duckdb
from deltalake import DeltaTable
folder = os.environ["LAKE_SILVER_URI"] + "/operations/"
shipments, shipment_events = (DeltaTable(folder + name).to_pyarrow_dataset() for name in ("shipments", "shipment_events"))
print(duckdb.sql("select event_id, shipment_id from shipment_events anti join shipments using (shipment_id) limit 20"))
SQL
```

## Add a check

Which rule belongs here, and which in a pipeline: [the recipe](../docs/recipes/add-a-quality-rule.md).

1. Table not in [tables/](tables/) yet? Add it with its key, checked with `not_null` and `unique`. It needs a
   [description](../analytics/README.md) first.
2. A rule about one column: dbt has [ready tests](https://docs.getdbt.com/docs/build/data-tests), such as `accepted_values`.
3. A rule about several tables: a query in [checks/](checks/) that returns the wrong rows. Its `meta` has the `text` that the portal
   shows, and the `reason` when some wrong rows are expected.

Then add a case to `tests/integration/` that breaks the rule on purpose, and run `make -C quality lint test-unit test-integration`.

## What the trial showed

| Question | Answer |
|---|---|
| Does dbt read Delta on S3 correctly? | yes, with its [Delta plugin](https://github.com/duckdb/dbt-duckdb), which is marked experimental: on tables that cdc-applier wrote, also after deletes and a compaction |
| Is it fast enough? | 1 million parcels and 5 million messages in small columns: 8 seconds for the five checks, on MinIO on the same machine |
| How much memory? | about 730 MB for that. The image with 1 million parcels and 3 million messages, all columns filled: 7 seconds, about 570 MiB (sampled). All eight tables with 14 million rows, all columns filled: 7 seconds, 703 MiB at the peak. It also ended well with a limit of 1 GiB |
| Can it stay green by mistake? | not when a table or the lake is missing. dbt is content when no check fits a name, so `make check` has no way to choose |

Not tried: S3 on AWS. In a cluster it runs beside the appliers in [e2e/observability](../e2e/observability/README.md).

## Deployment requirements

| What | Value |
|---|---|
| Image | `quality-checks`: Python 3.12, user 10001, works with a read-only disk and an `emptyDir` on `/tmp` |
| Arguments | `--run-id`: the same for each attempt of a run, so a retry replaces its files |
| Environment | `LAKE_SILVER_URI`, `LAKE_QUALITY_URI`; the endpoint, region and key of S3 as for the CDC applier |
| CPU, memory | request 250m and 1 GiB, limit 1 and 2 GiB |
| S3 | `GetObject` on `silver/*`, `PutObject` on `quality/*`, `ListBucket`. The pipeline uses `silver-runner` |
| Ports, secrets, databases | none |
