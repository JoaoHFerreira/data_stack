# End-to-end pipeline test

Proves that a real pipeline works in a real cluster: Airflow starts `commerce__lake_daily`, its
jobs read PostgreSQL and MySQL, write bronze, silver and gold, and the result is compared with the
source tables, first in the files, then with SQL through Trino, then on the dashboard in Metabase, and last through the
[data portal](../portal/README.md). The other suites test the parts; this one tests what is between them: image names,
service accounts, secrets, network policies, quotas, S3 settings, the Airflow connection.

The test uses the commands of the [demo](../docs/demo.md), in [demo/](demo/demo.sh), so the demo is tested too.

```mermaid
flowchart LR
  B["demo start<br/>cluster, images, charts, first run"] --> C[compare bronze, silver and gold<br/>with the source tables]
  C --> U["demo break-row, demo run<br/>a rule must reject an order"]
  U --> W[compare again]
  W --> S["demo start again changes nothing"]
  S --> R["ask the data portal for four new tables<br/>merge, let Airflow make them, compare"]
  R --> T[install trino<br/>compare gold again, asked in SQL]
  T --> M[install metabase<br/>compare what the dashboard shows]
  M --> P[start the data portal's server<br/>compare what it shows, try what it must not do]
  P --> D["demo down removes the cluster"]
```

## Run it

```bash
make -C e2e lint test-unit       # no cluster
make -C e2e test-integration     # Docker with about 10 GB of RAM and 40 GB of free disk
KEEP_CLUSTER=1 make -C e2e test-integration   # keep the cluster to look around
```

| Variable | Default | Meaning |
|---|---|---|
| `KEEP_CLUSTER` | `0` | `1` leaves the kind cluster running and prints its `KUBECONFIG` |
| `KIND_CLUSTER` | `data-stack-e2e` | name of the cluster |
| `DAG_TIMEOUT` | `1200` | seconds one DAG run may take |
| `PORTAL_PORT` | `18100` | local port of the data portal's server |
| `REQUESTS_PORT` | `18101` | the same, for the server that takes the requests for new tables |
| `DOCKER_BUILD_ARGS` | empty | extra `docker build` flags for the images (replaced in CI by the image cache) |

## What it checks

1. **The run.** The first failed attempt of any task fails the test, even if a retry could still
   succeed: a retry would hide the failure.
2. **The data.** For each table of the pipeline, the primary keys are compared one by one:

| Dataset | bronze must hold | silver must hold |
|---|---|---|
| `products`, `warehouses`, `categories` | every source row | every source row: their rules fail or warn, never reject |
| `orders` | every source row | the rows whose `grand_total` is not negative |
| `shipment_events` | every source row, repeats included | the rows with `event_id`, `shipment_id`, `event_type` and `event_time`; of the rows with the same last three, only the lowest `event_id` |
| `order_items`, `shipments` | every source row | the rows whose key and other required columns are filled |
| `refunds` | every source row | the same, and a processed refund must have its date |

The seed has events that a carrier sent twice, and the test calculates from the source which row must
stay: a missing event and a repeat left in silver both fail. In the other tables deduplication removes
nothing: its keys are the primary keys, and bronze is one snapshot. The
simulator's workload is off, so the sources do not change between the jobs and the comparison. An
empty source table is a failure. The seed breaks none of the rules that reject rows. `demo break-row` makes the
total of one order negative, so the second run must leave it out of silver and put it in the quarantine. The
other rules are covered by [silver_conformance](../processors/silver_conformance/README.md).

3. **The numbers.** Every measure of every gold table is compared with a value calculated from the source
   rows. The calculation is written in Python from
   [docs/business-rules.md](../docs/business-rules.md) and shares nothing with the SQL of the
   pipeline, so that a mistake in the SQL cannot confirm itself. A missing or unexpected row and a
   difference of one cent both fail.
4. **The columns.** Names, order and types of every silver and gold file are those of its
   [definition](../analytics/README.md).
5. **The quality results.** Each silver and gold job stored what its rules found, with status `ok` and the
   id of the DAG run ([how to query them](../airflow/README.md#quality-results)).
6. **The run records.** Each bronze and silver job left a record of its run, which
   [lineage](../lineage/README.md) reads. An engine that cannot write one only logs a warning.
   The task `check_columns` read those records, and its report says that every bronze and silver column
   is [described](../analytics/README.md#columns-that-nobody-described).
7. **The demo.** Every step for the batch pipeline runs. A second `demo start` starts no other DAG run, and
   `demo down` leaves no cluster. The unit tests run the same scripts with stand-ins for Docker, kind, Helm
   and kubectl, for what a cluster test cannot show: a missing tool, a failure in the middle, a cluster
   with the same name that belongs to somebody else.
8. **SQL.** The `trino` chart is installed and upgraded: the second registration must change no table, and Trino must be
   able to read every column. Then every row that Trino returns, and the total per currency that it adds up, are compared
   with the same calculation from the source rows. A clean table must give every row, and one with a personal column must not be there.
9. **The dashboard.** The `metabase` chart is installed with the dashboards on gold, and upgraded: the second publishing must
   find the same administrator, connection and cards, and no card may give an error. Then the test logs in, chooses each
   currency, and compares the orders and net sales that the dashboard shows with the source rows.

10. **The data portal.** The [server](../portal/README.md) runs next to the cluster, with the settings its README names and
   every key, user and password read from the Secrets of the charts. It is asked over HTTP, as its pages do. Each line of the
   log is one subject:

| Line | What must be true | What breaks it |
|---|---|---|
| `connections` | all tools but Prometheus answer, and every file can be read | a wrong key, user or password in a chart |
| `lake` | each bronze, silver and gold table has the rows of the sources, a size, and is fresh | the policy of `lake-reader` misses a layer |
| `clean rows`, `gold rows` | a clean and a gold table show rows, without a personal column or `_record_hash` | the same, or a definition that no longer says `personal` |
| `quality` | every check of each clean and gold table has a result, of the run that rejected the broken order | the policy misses `quality/`; the results are those of an earlier run |
| `airflow` | the last run is the one in Airflow's database, and each table's step is done | the user `portal` is not there, or may not read runs |
| `trino` | orders and net sales per currency are those of the source rows | the user `portal` may not read gold |
| `metabase` | the link is the dashboard that was published | the key does not see the collection *From Git* |
| `source databases` | the source tables have the columns that they have in both databases | `catalog_reader` is not there, or misses `REFERENCES` |
| `lineage` | no column ends in "we cannot tell" or in "if it is text", each gold table leads to its source tables, and `_record_hash` of the products is answered from the record of this run | the policy misses `_runs/silver/`; an engine writes a record that does not fit its job, or files without the statistics of `_ingested_at` |
| `rights` | the lake refuses to write, and to read `quarantine/` and `_runs/bronze/`; Airflow to start a run, Metabase to rename a dashboard, Trino to show other people's queries, and both databases to show a row | one right too many. A wrong password is not taken for a refusal |

11. **Tables that somebody asks for.** Before Trino is installed, a second server of the portal gets four requests, as its
   pages send them: bring in `addresses` (PostgreSQL), `purchase_orders` and `suppliers` (MySQL), and combine the last two into
   `purchases_per_country`. The script merges each branch that the portal makes, switches the new pipelines on, and waits.
   The cluster mounts a copy of the repository, so your files and branches do not change. Then:

| Line | What must be true |
|---|---|
| `rows` | the raw and the clean table have every row of the source, by primary key |
| `left out` | a column that the person left out is in neither of them |
| `numbers` | the combined table has the purchase orders and amounts calculated from the source rows |
| `definitions` | names, order and types of the columns are those that the portal wrote down |
| `portal` | the requests are *accepted*, the tables are in the catalog, and nobody is offered to bring them in again |

   The combined table must run once, by itself, and only after both of its tables are there.

The key for Metabase is the only one that no chart makes: the test makes it as the portal's README says.
Prometheus is not in this cluster, and the pages of the portal are not opened.

On failure the test prints pods, node resources, warning events, task states, DAG import errors and
the logs of the task pods, which include the logs of the processor pods, and of the portal's server.

## Limits

The pipeline `commerce__lake_daily` and four that the portal wrote, on MinIO and kind. The merge is done by the script in a
local copy: GitHub and git-sync are not part of it. CDC has its own test, [cdc/](cdc/README.md), and so have the
alerts, [observability/](observability/README.md). The look of the dashboard and AWS (IRSA, RDS, S3) are not covered. The
Airflow values differ from `values-local.yaml` in two settings, explained in
[values-airflow.yaml](values-airflow.yaml).

## Deployment requirements

None: this component is a test. It has no image and is never deployed.
