# Query engine on the lake, and Metabase on gold

**Status: steps 1 to 3 of the [steps](#steps) are built, which is all of the laptop's part; AWS is a proposal.** It covers open point O6 and
[roadmap chapter 4](../ROADMAP.md#chapter-4-usable-data). The gold tables themselves are made by the
[gold jobs](../../processors/GOLD_JOB_SPEC.md); this is about reading them.

**In short.** On AWS, use Athena. On a laptop, use one Trino pod. Metabase reads only gold, through
a small catalog that says which tables exist. For a small company this costs a few dollars a month.
One new fact changes the first recommendation: since December 2026, Athena has two engines,
and we must choose the older one on purpose.

## What the owner decides

| # | Question | Recommendation |
|---|---|---|
| 1 | Who opens the dashboards: a small team, or many users who expect an instant answer? | small team, so Athena. Choose ClickHouse if a dashboard is part of a product or must answer in under a second |
| 2 | Athena, pinned to engine version 3 for now? | yes; look again when the DuckDB engine leaves preview ([why](#athena-has-two-engines-now)) |
| 3 | Is a similar engine on the laptop enough, or must it be the same one? | similar is enough. If it must be the same, use ClickHouse or PostgreSQL in both places |
| 4 | Does Trino start by default on kind? | no, a switch: it needs about 1.5 GB more memory |
| 5 | May Metabase read only gold, and lose its access to the source databases? | yes, after the dashboards have moved (step 6) |
| 6 | May people query silver with SQL? | decided on 2026-12-23: only tables without personal columns. The others hold personal data, and access rules are chapter 5 |
| 7 | How much may one query read on AWS? | 10 GB, about 5 cents; Athena stops the query above it |

## The design

```mermaid
flowchart LR
  S[(silver)] --> J["gold job<br/>(DuckDB, started by Airflow)"] --> G[("gold/commerce/<br/>Parquet")]
  D[table definitions<br/>in Git] --> R[register step]
  R --> C[catalog<br/>laptop: files of Trino<br/>AWS: Glue]
  G --> Q[engine<br/>laptop: Trino<br/>AWS: Athena]
  C --> Q
  Q --> M[Metabase]
```

**Gold** is decided for the first step: a DuckDB job with its own spec, started by Airflow, writes
`daily_sales`, `product_sales` and `delivery_performance` to `gold/commerce/` as Parquet. The same
image runs on the laptop and on AWS, so the numbers never depend on the query engine. Move
gold to a table format (Delta or Iceberg) when one of these is true: silver moves too, gold is
updated instead of rewritten, or people read it [while it is being replaced](#what-was-tested).

**Example.** The file `gold/commerce/daily_sales/part-00000.parquet` becomes the table
`gold_commerce.daily_sales`, and a dashboard card is this query, equal in both places:

```sql
SELECT day, sum(net_amount) FROM gold_commerce.daily_sales WHERE currency = 'BRL' GROUP BY 1 ORDER BY 1
```

**Metabase** uses its official Athena driver on AWS, with the pod's IAM role and no password. On
the laptop it uses its Starburst driver, which also speaks to Trino. Both are in the image we use. Cards made with Metabase's
query builder work on both. Cards written in SQL must stay with SQL that both engines know.
Dashboards do not move between environments by themselves: exporting them is a paid feature.

## Why these engines

| | On a laptop | On AWS, small team | Verdict |
|---|---|---|---|
| **Athena** | does not exist | nothing to operate; pay per query; answers in seconds | **AWS** |
| **Trino** | same SQL family as Athena engine 3; official Metabase driver; 1 GB heap | a server to run, about 61 USD a month | **laptop** |
| ClickHouse | reads our files, with no catalog and little memory | a server to run, about 78 USD a month | best for many users or instant answers |
| Copy gold into PostgreSQL | already there, same everywhere, free | already there | the simplest; but a second copy to load, and no SQL on the lake. The fallback if 1.5 GB is too much |
| DuckDB inside Metabase | no extra pod | possible | community driver, so our own Metabase image to maintain |
| Trino on AWS too | | same engine in both places | pays for a server that is idle most of the day |

### Athena has two engines now

Trino was chosen because Athena is built on it. That is true only for **engine
version 3**. On 1 December 2026 AWS published a preview of a second engine, based on DuckDB:

| | Engine version 3 | DuckDB engine (preview) |
|---|---|---|
| A new workgroup in `us-east-1`, our region | must be chosen | **is the default** |
| Reads Parquet / Iceberg / Delta | yes / yes / yes, read-only | yes / yes / **no** |
| Views | yes | no |
| Limit on bytes per query | enforced | accepted, not enforced |
| Price | 5 USD per TB read | 0.35 USD per DPU-hour |

AWS itself recommends version 3 for production until the new one is final. So Terraform must name the
engine; without that line, Delta tables, views and the cost limit would not work. The change
may later help us: our processors already use DuckDB, so laptop and AWS could share one engine.
Gold as plain Parquet works with both, which is a reason to keep it simple.

## The catalog, and what it means for silver

A catalog is a list: table name, columns, types, folder. Athena needs one, Glue. Trino needs one too,
and keeps it as small files in the bucket. ClickHouse does not.

- **Names** follow the folders: `gold/commerce/daily_sales` is `gold_commerce.daily_sales`. This also
  separates the two orders tables, `silver_commerce.orders` (batch) and `silver_sales.orders` (CDC).
- **Definitions live in Git**, one file per table: columns, types, meaning, owner. The register step
  sends them to Trino or Glue. This is the start of the data contracts of chapter 3. Rejected:
  a Glue crawler, which guesses types, costs money and does not exist on a laptop; and tables in
  Terraform, because a new column would need an infrastructure deployment.
- **Silver may stay mixed for now.** Both engines join batch Parquet with CDC Delta, but each Delta
  table must be registered as Delta. Metabase sees only gold, so the format of silver can change
  later without touching a dashboard.
- **For chapter 3:** Delta fits what we have, but of the two table formats only Iceberg is read by both
  Athena engines. Do not choose the format of all silver before AWS says whether its new engine
  will read Delta.

**Lineage** has a [design of its own](lineage.md), and depends on this in three ways:

1. It names a table by its folder, `s3://<bucket>` and `silver/commerce/orders`. With the naming rule
   above, one can be computed from the other. Change either only together.
2. It adds columns and types to each job's result line. The register step can compare them with the
   definitions; until then it reads the Parquet file.
3. It waits for this engine to follow a dashboard back to its source. A catalog for people, such as
   DataHub, would read Glue or Trino; it does not replace them, and nothing here needs it.

## What was tested

With real writers: silver Parquet from `duckdb-silver` with the jobs of `commerce__lake_daily`, and
Delta from the `cdc-applier`'s own code, including updates and deletes. The input was the simulator's
dataset at scale 1, on a simulated S3 (moto).

| Test | Result |
|---|---|
| Join batch `orders` (Parquet) with CDC `order_items` (Delta), sum per currency | Trino 484, ClickHouse 26.12 and DuckDB 2.0.1 give the same totals |
| Can Athena read our Delta tables? | their protocol is reader 1, writer 2, which is inside AWS's documented limits. Not run on AWS |
| Read a Delta folder as if it were Parquet | **wrong, with no error**: 17,680 rows instead of 5,880, because old files stay in the folder |
| Read gold while it is replaced | **wrong, with no error**: revenue doubled. Our processors write the new file, then delete the old one, and in between both count. This state was made by hand |
| Metabase 0.56.10 (our version then) connected to Trino through its API | it finds the gold table; a query-builder card and a SQL card give the right totals |
| A new column in the file, not in the definition | ignored |
| A column whose type changed | the query fails with a clear message |
| `sum()` of integers written by DuckDB | `COPY` stores it as `double`, Arrow as `decimal(38,0)`. Gold jobs should cast to `bigint` |
| Trino memory: 1 GB heap, limit 1.5 GB | peak about 920 MB with 24 queries at once; ready in 14 to 26 s; the first query took 11 s |
| Trino speed on a tiny gold table | about 0.3 s alone, 2 to 3 s with 24 at once, on 4 shared cores |
| Trino's catalog in the bucket | survives a restart |

The double count lasts from the end of the write to the delete, and gold is written at night,
so it is acceptable now. It is the main reason to move gold to a table format later.

<details>
<summary>How to repeat it</summary>

The image `trinodb/trino:484` with `-Xmx1G` and two catalogs that share one list of tables. (The Metabase
test used the image; the others used the same release outside Docker, under the same memory limit.)

```properties
# etc/catalog/lake.properties
connector.name=hive
hive.metastore=file
hive.metastore.catalog.dir=s3://lake/_catalog
hive.delta-lake-catalog-name=lake_delta
fs.s3.enabled=true

# etc/catalog/lake_delta.properties: the same metastore and S3 lines, and
connector.name=delta_lake
delta.register-table-procedure.enabled=true
```

```sql
CREATE TABLE lake.silver_commerce.orders (order_id bigint, status varchar, currency varchar)
  WITH (external_location = 's3://lake/silver/commerce/orders', format = 'PARQUET');
CALL lake_delta.system.register_table('silver_sales', 'order_items', 's3://lake/silver/sales/order_items');
SELECT o.currency, count(DISTINCT o.order_id), sum(i.quantity), sum(i.line_total)
  FROM lake.silver_commerce.orders o JOIN lake.silver_sales.order_items i ON i.order_id = o.order_id
 WHERE o.status NOT IN ('cancelled', 'refunded') GROUP BY 1;
```

The single `lakehouse` connector of Trino does not work here: it hides `register_table`.

</details>

## Steps

One pull request each. Each is useful even if the next never comes.

- [x] **1. Table definitions** ([analytics/](../../analytics/README.md)). One file per gold table, with names, types and meaning, and a check
  that the files written by the gold job match. *Useful alone:* gold is documented, and a changed type
  stops the pull request. *CI:* unit tests; the check runs in the `e2e` test after the gold jobs.
- [x] **2. Trino on kind** ([k8s/charts/trino](../../k8s/charts/trino/README.md)). A chart, off by default, and the register step. Trino is read-only: it could
  write to Delta, Athena cannot. *Useful alone:* SQL on the lake on a laptop. *CI:* chart tests, and `e2e`
  registers gold and compares a total from Trino with the source database.
- [x] **3. Metabase on gold, on kind** ([analytics/dashboards](../../analytics/README.md#dashboards)). A job adds the connection and one
  dashboard through Metabase's API. *Useful alone:* the first
  dashboard on the lake, also for the [demo](../demo.md). *CI:* `e2e` asks one question through that API and
  compares the answer.
- [ ] **4. Athena in Terraform.** Glue databases, a workgroup with engine 3 and the 10 GB limit, a place
  for results, IAM. *Useful alone:* SQL in the AWS console. *CI:* `terraform test` with mocks: the engine
  is pinned, the limit is set, Metabase's role reads only gold. **Nothing in CI can run
  Athena**; the first proof is the AWS dev deployment (O1).
- [ ] **5. Register in Glue, and Metabase on Athena.** The same definitions, a second target. *CI:* unit
  tests against a simulated Glue. By hand in AWS dev: the queries of step 3, with the same totals.
- [ ] **6. Remove the source databases from Metabase.** Only after its dashboards have moved. *Useful alone:*
  dashboards no longer load the databases that run the business, and personal data is out of
  reach. *CI:* chart tests that the `bi` namespace has no `db-*` secrets.

Later, each to be discussed: silver for analysts, a table format for gold, Athena's DuckDB engine.

## What changes where

| Where | Change |
|---|---|
| Charts | new `trino` (local only), in the namespace `bi`, where MinIO and Metabase are already reachable; a connection job in `metabase` |
| Terraform | new module `query_engine`: Glue databases, Athena workgroup. `lake`: a prefix `athena-results/` that expires after days |
| IAM, `metabase` | today it reads `gold/*`. Add: run queries in its own workgroup, read the Glue databases `gold_*`, write `athena-results/*`. It still cannot read silver |
| IAM, register step | a role of its own that writes the Glue databases `gold_*` |
| [RUNTIME_CONTRACT.md](../../k8s/RUNTIME_CONTRACT.md) | the prefixes `_catalog` (laptop) and `athena-results`; the service accounts `trino` and `catalog-register`; the rule for table names; in step 6, no `db-*` in `bi` |

## Monthly cost on AWS

Prices of `us-east-1` from AWS's public price list, December 2026. Assumed: a dashboard has 8 cards,
gold is small, so every card is billed the minimum of 10 MB, and there is no cache.

| | Small team | Many users |
|---|---|---|
| Dashboards opened per month | 2,000 | 125,000 |
| Queries from dashboards | 16,000: 0.80 USD | 1,000,000: 48 USD |
| Analysts, 500 queries of 1 GB | 2.50 USD | 2.50 USD |
| S3 requests and results (estimate) | under 1 USD | about 15 USD |
| Glue catalog | free below a million tables and requests | about 2 USD (estimate) |
| **Athena, total** | **about 4 USD** | **about 65 USD** |
| ClickHouse instead: one `m7i.large` and 50 GB of disk | 78 USD | 78 USD, without a second copy for failures |
| Trino instead: one `t3.large` | 61 USD | more than one node |

So with small gold tables, cost does not decide between Athena and ClickHouse; **waiting time does**.
Cost decides when tables grow: at 500 MB per card, a million queries cost about 2,400 USD.

## Hard to reverse

- **Table names.** Saved cards, SQL and lineage use them.
- **Dashboards.** A card belongs to one Metabase connection. Changing the engine later means pointing
  each card to the new one, and rewriting those in SQL. This is why question 1 comes first.
- **The table format of silver**, once every engine writes it. This design does not need that decision.

Easy to reverse: the engine on the laptop, the catalog (it is made again from Git), the workgroup, and
gold itself (it is made again from silver).

## What was not verified

- **Athena was not run**; there is no AWS account yet (O1). "Answers in seconds" is an expectation, not a measurement.
- **Metabase's Athena driver** is in our image, but was not connected to anything. Its form
  requires a folder for results, hence `athena-results/`. Whether it works with the DuckDB engine is unknown.
- ClickHouse ran inside Python (`chdb`), not as a server, so its memory as a pod is unknown.
- The charts and the network rules of kind: nothing was run in a cluster.
- Sites of AWS, Metabase and Trino are refused from the machine where this was written. Their
  pages were read through a search tool, not opened. The prices were read directly from the price list.
- The files were small. Memory and speed with large silver tables are unknown.

Sources:
[Athena DuckDB limits](https://docs.aws.amazon.com/athena/latest/ug/duckdb-considerations-limitations.html),
[its table formats](https://docs.aws.amazon.com/athena/latest/ug/duckdb-data-formats.html),
[Athena FAQ](https://aws.amazon.com/athena/faqs/) (default engine, advice for production),
[Delta in Athena](https://docs.aws.amazon.com/athena/latest/ug/delta-lake-tables.html),
[Athena engine 3](https://docs.aws.amazon.com/athena/latest/ug/engine-versions-reference-0003.html),
[Athena prices](https://aws.amazon.com/athena/pricing/),
[AWS price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonAthena/current/us-east-1/index.json),
[Metabase and Athena](https://www.metabase.com/docs/latest/databases/connections/athena),
[Metabase databases](https://www.metabase.com/data-sources),
[Metabase drivers by the community](https://www.metabase.com/docs/latest/developers-guide/community-drivers),
[Trino catalogs](https://trino.io/docs/current/object-storage/metastores.html).
