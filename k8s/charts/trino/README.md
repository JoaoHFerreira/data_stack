# trino chart

SQL on the gold tables of the lake, and on the clean (silver) ones without personal columns: one Trino pod, and a Job that tells it which tables exist. **Local
(kind) only, and optional**: it needs about 1.5 GB of memory. `values-aws.yaml` sets `enabled: false` and
renders nothing; what AWS will use is a [proposal](../../../docs/detailed-todo/query-engine.md).

Part of [k8s/](../../README.md); names follow [RUNTIME_CONTRACT.md](../../RUNTIME_CONTRACT.md).

## Install

```bash
helm install trino k8s/charts/trino -n bi -f k8s/charts/trino/values-local.yaml --wait
kubectl -n bi exec -it deploy/trino -- trino --catalog lake --schema gold_commerce
trino:gold_commerce> SELECT currency, sum(net_amount) FROM daily_sales GROUP BY 1;
```

It needs `pipeline-runtime` (the lake settings) and `minio`. With Terraform: `releases = { trino = true }` in
[envs/local](../../../terraform/README.md#local-environment). The tables can be registered before the pipeline has
run: they are empty until then, and a finished run is visible at once.

Values: [values.yaml](values.yaml) (documented defaults), [values-local.yaml](values-local.yaml)
(kind), [values-aws.yaml](values-aws.yaml) (nothing), [values.schema.json](values.schema.json) (unknown top-level
keys are rejected).

## Which tables

`gold/commerce/daily_sales` in the lake is `lake.gold_commerce.daily_sales` in SQL. The list comes from
[analytics/tables](../../../analytics/README.md): every gold table, and every silver table **without a personal column** that is not live. One
column with `personal: true` closes the whole table, because everybody who reaches Trino reads all that is registered
([the decision](../../../docs/CHECKLIST.md#decisions)). In `commerce` this is `orders`, because of `customer_id`. The live tables, which CDC keeps
up to date (`live: true`), are not here: their files are Delta, and this catalog reads Parquet. The Job `catalog-register` makes Trino's list equal to it after
every install and upgrade; how it treats a new column, a changed type or a removed table is
[explained there](../../../analytics/README.md#registration-in-trino). So after a definition changes:

```bash
helm upgrade trino k8s/charts/trino -n bi -f k8s/charts/trino/values-local.yaml --wait
kubectl -n bi logs job/catalog-register        # one JSON line: what was done with each table
```

Trino keeps its list in the lake, below `_catalog/`, so it survives a restart. Losing it costs one `helm upgrade`.

## Who may do what

| User name | May |
|---|---|
| `catalog-register` (the Job) | create and drop tables; not write rows |
| `portal` (the [data portal](../../../portal/README.md#trino)) | read the tables of gold and silver that are registered. No other layer or catalog, and not what other people ask. At most 3 queries at the same time (10 wait), 30 seconds and 100 MB each, and it cannot raise these limits |
| `data-api` (the [numbers for applications](../../../api/README.md)) | the same limits, and only gold. One query at a time (5 wait) |
| anybody else | read, without a limit |

**There is no login.** Trino believes the user name it is given, so this stops mistakes, not people. What protects it is
that only pods of the namespace `bi` can reach it. The pod has the keys of the whole local lake, because MinIO has only
one pair.

The rights are in `files/etc/access-control.json`, the limits in `resource-groups.json` (how many at the same time) and
`session-property-config.json` (time and bytes). Trino looks at the bytes about once a second, so a query that ends
sooner can read a little more.

## Templates

- `templates/trino.yaml`: SA `trino`, the files of `files/etc` as a ConfigMap, Service `trino:8080`, Deployment
- `templates/register.yaml`: SA, ConfigMap and post-install/post-upgrade Job `catalog-register`

## When something is wrong

| You see | Do |
|---|---|
| `helm install` or `upgrade` fails with `catalog-register` | `kubectl -n bi logs job/catalog-register`. Exit code 2: a definition is wrong, and nothing was changed. 1: Trino or the lake did not answer |
| the result line has a table under `unreadable`, or a query says `Unsupported Trino column type` | the file has another type than the definition: run the gold job again ([why](../../../analytics/README.md#registration-in-trino)) |
| a clean table is not there | one of its columns is personal, it is a live table, or nobody described it |
| a table is empty | the pipeline `commerce__lake_daily` has not run yet |
| the pod restarts with `OutOfMemoryError` or `OOMKilled` | raise `resources.limits.memory`; the heap follows it |

## Tests

```bash
make -C k8s test-unit                # the templates
make -C analytics test-integration   # Trino in Docker with these files: the registration, and who may do what
make -C e2e test-integration         # on kind, with the gold files of a real run
```
