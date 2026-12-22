# lineage/: where a column or a row comes from

`stack-lineage` is a command line tool. It reads the jobs of the batch pipelines
([bronze spec](../processors/BRONZE_JOB_SPEC.md), [silver spec](../processors/SILVER_JOB_SPEC.md))
and says which bronze and source columns are behind each column of the lake. It has no server and
sends nothing. Why it works this way: [the lineage design](../docs/detailed-todo/lineage.md).

When the inputs do not prove an answer, it prints **unknown** and the reason. It never guesses.

## Run

```bash
cd lineage
uv run stack-lineage columns silver.commerce.orders grand_total \
  --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

```text
s3://lake/silver/commerce/orders  grand_total
  <- s3://lake/bronze/commerce/orders  grand_total  [transformation: cast to decimal(12,2), empty_to_null if it is a string, its type is not known]
     <- postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders  grand_total  [unchanged]
rows decided by:
  s3://lake/bronze/commerce/orders  grand_total  [rule range:grand_total (quarantine)]
  s3://lake/bronze/commerce/orders  order_id  [deduplicate key]
  ...
```

The last part lists the columns that do not give the value but decide which rows are there.

## Which jobs, and how much is known

| Option | What it reads | What it can answer |
|---|---|---|
| `--pipeline FILE` | a pipeline YAML; Airflow Variables take the default written in it, or `--var NAME=VALUE` | the columns the job names |
| `--job FILE` | one job file | the same |
| `--read-lake` with one of them | also the column names and types of the bronze files, never a row | every column |
| `--record FILE_OR_FOLDER` | `{"job": ..., "result": ...}` of a run, when the result line lists `columns` | every column, as it was in that run |

Most jobs have no `select`, so the job alone does not list the columns it keeps: the others are
`unknown` until one of the last two options is used. With `--read-lake`, the tool needs read access to bronze,
and takes the S3 settings and credentials that the engines take.

Other reasons for `unknown`:

- a bronze `query` that uses an unqualified column in a join, `SELECT *` over two tables, a function
  the SQL parser does not know, `LATERAL`, a recursive `WITH`;
- a filter outside the portable SQL subset of the silver spec, because the engines read it
  differently;
- a job with a key this tool does not know, or a template that only Airflow can fill, such as `{{ ds }}`.

`append` and `merge` tables also hold rows of earlier runs. The answer is about the job that is
given; for older rows, use the record of their run. Tables written by CDC are not covered.

## OpenLineage events

```bash
uv run stack-lineage events --read-lake --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
```

One JSON event per line: a `RunEvent` for a `--record`, a `JobEvent` for a job that was not run. They
carry `schema` and `columnLineage` 1-2-0, and are checked in the tests against the schemas that
OpenLineage publishes. A reader that knows only
`fields` (DataHub, OpenMetadata and Marquez today) loses the columns that decide the rows, which are
in `dataset`.

What is unknown is left out of `columnLineage` and listed in a facet of our own,
`dataStack_lineageGaps` ([schema](schemas/DataStackLineageGapsDatasetFacet.json)). A generated
column, such as `_silver_processed_at`, is there with no input: "from no column" and "unknown" are
different answers.

## Deployment requirements

None: it is not deployed and has no image. To run it: Python and `uv`, and with `--read-lake`
read access to the bronze prefix (`s3:ListBucket`, `s3:GetObject`).
