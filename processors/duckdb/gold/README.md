# DuckDB gold processor

`duckdb-gold` reads several silver Parquet datasets, runs one SQL query, checks the result and
replaces one gold table with it. The job format, and why there is only this engine, are in
[GOLD_JOB_SPEC.md](../../GOLD_JOB_SPEC.md).

**When to use.** For a table that a report or a dashboard reads: totals per day, product or
warehouse. Cleaning and typing belong to [silver](../silver/README.md). What is in each layer
today: [processors/README.md](../../README.md).

## Quick start

```bash
cd processors/duckdb/gold
uv sync --all-groups
uv run duckdb-gold --job examples/units_per_shop.yaml    # edit the /lake/ paths first
```

With the image (`make image` first):

```bash
docker run --rm -v "$PWD/lake:/lake" -v "$PWD/examples:/jobs" duckdb-gold:dev --job /jobs/units_per_shop.yaml
```

The last line of stdout is the JSON result; exit codes are 0 (ok), 1 (failed or error) and 2
(invalid job).

## How it works

```mermaid
flowchart LR
  I[silver files] -->|pyarrow, read as needed| D[DuckDB in memory:<br/>query, then checks]
  D -->|what each check found| R[(quality/gold)]
  D -->|all checks pass| W[write one Parquet file<br/>over the previous one]
```

DuckDB only computes. pyarrow does all the reading and writing, with one code path for disk and S3,
so the image needs no DuckDB extension and downloads nothing at run time (the reasons are in the
[silver README](../silver/README.md#why-pyarrow-for-io)). The query runs with external access off
and the configuration locked: it can read the declared inputs and nothing else.

With `quality.results` in the job, what each check found is stored too, also when a check stopped the job
([Stored results](../../GOLD_JOB_SPEC.md#stored-results)). How to query them:
[airflow/README.md](../../../airflow/README.md#quality-results).

## Deployment requirements

| | |
|---|---|
| Image | `duckdb-gold` (`make image`), numeric non-root user, no writable path needed |
| Command | `--job FILE` or `--job-json JSON`; one job, then the pod ends. No ports |
| Environment | `AWS_REGION`, and for MinIO `AWS_ENDPOINT_URL_S3` and `AWS_ALLOW_HTTP` (ConfigMap `lake-config`) |
| Secrets | none on AWS (IRSA); locally `lake-s3-credentials` |
| Service account | `gold-runner` |
| S3 | list and get on the silver prefix; list, get and put on the gold prefix; put on `quality/gold/`. No delete |
| CPU, memory | 250m and 512 Mi are enough for the tables of `commerce`. The result must fit in memory; the inputs are read as needed |

## Development

```bash
make lint
make test-unit          # job validation, checks, replacement of the table, and the SQL of the gold tables
make test-integration   # S3 (moto, or TEST_S3_ENDPOINT) and the image if it exists
make test-image         # the built image (run make image first); fails without it, as in CI
```
