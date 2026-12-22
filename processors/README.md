# processors/: batch bronze, silver and gold jobs

Containers that move data through the lake, started by Airflow with one job file. Bronze and
silver have three engines that accept the same job; gold has one:

| Layer | What it does | Contract | DuckDB | Spark | Rust |
|---|---|---|---|---|---|
| bronze | database table or query to Parquet | [BRONZE_JOB_SPEC.md](BRONZE_JOB_SPEC.md) | [bronze](duckdb/bronze/README.md) | [bronze](spark/bronze/README.md) | [bronze](rust/bronze/README.md) |
| silver | bronze Parquet to curated Parquet | [SILVER_JOB_SPEC.md](SILVER_JOB_SPEC.md) | [silver](duckdb/silver/README.md) | [silver](spark/silver/README.md) | [silver](rust/silver/README.md) |
| gold | several silver tables to one small aggregate | [GOLD_JOB_SPEC.md](GOLD_JOB_SPEC.md) | [gold](duckdb/gold/README.md) | | |

[silver_conformance](silver_conformance/README.md) runs the same silver jobs on the three
engines and compares the results. There is no such suite for bronze.

**When to use.** For scheduled batch loads. Tables that change all day or need deletes
propagated use [CDC](../cdc/README.md) instead. Which engine:
[Choosing an engine](../README.md#choosing-an-engine).

## Run

From the repository root; names are those of `make components`:

```bash
make lint test-unit COMPONENTS="duckdb-bronze duckdb-silver"
make test-integration COMPONENTS=duckdb-silver     # needs local services
make -C processors/duckdb/silver image             # one image
```

Every image takes `--job FILE` or `--job-json '...'`. Job examples are in the specs and in each
engine's README; pipelines that use them are in
[airflow/dags/domains/commerce](../airflow/dags/domains/commerce).
