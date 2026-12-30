# api/: numbers for applications

An application asks one address and gets the same numbers as the [portal](../portal/README.md) and the
[dashboard](../analytics/README.md#dashboards). Each API is one file in Git, with an owner and a version. Why it works this way:
[the design](../docs/detailed-todo/data-api.md).

**It answers only on its own computer.** There are no keys yet, so every program on this computer can ask, and nobody can tell which one
did. It refuses to listen on another address.

## Start it

It needs a query engine, with the [settings of the portal](../portal/README.md): `PORTAL_TRINO_URL`, or `PORTAL_DUCKDB=yes` with
`PORTAL_LAKE_...`. For example with the Trino of a local cluster:

```bash
kubectl -n bi port-forward svc/trino 8080 &
PORTAL_TRINO_URL=http://localhost:8080 make -C api serve
curl 'http://localhost:8200/data/commerce/sales/v1?numbers=net_sales,order_value&split=day:month&currency=BRL'
```

```json
{"api": "commerce/sales", "version": 1, "data_from": "2026-06-30T02:31:00Z",
 "rows": [{"day": "2026-06", "net_sales": "1234.50", "order_value": "61.73"}], "more": false}
```

| Setting | Meaning |
|---|---|
| `DATA_API_PORT` | default 8200 |
| `DATA_API_HOST` | `127.0.0.1` (default), `localhost` or `::1`; another one stops the start |
| `DATA_API_REPOSITORY` | the copy of this repository to read; default: this one |

The files are read once, at the start. After a change, start it again. A mistake in a file stops the start and is named.

## Ask

| In the address | Meaning |
|---|---|
| `numbers=net_sales,order_value` | one or more numbers of the file |
| `split=day:month,channel` | optional. A date can be by `day`, `week` (its Monday) or `month` |
| `currency=BRL`, `channel=web` | optional: only this value of a name in `split_by` |
| `from=2026-01-01`, `to=2026-06-30` | optional: only these days, both included |

- **Money** is a text with two decimals, rounded half up as in the gold tables. A count is a whole number, a share a decimal number.
- **Nothing is `null`**, never 0: a day with only a refund has no average order value.
- **Money needs one currency**, by a filter or a split. Two currencies are never added up.
- **`data_from`** is when the table was written, in UTC. It is `null` when that is not known.
- **At most 1000 rows**, the newest days first. `more` says that there were others.

| Answer | Means |
|---|---|
| 400 | the question is wrong; `error` says what, with the names that are allowed |
| 403 | a web page asked. Only programs may |
| 404 | there is no such API or version |
| 405 | only `GET` is there |
| 410 | this version has ended; or the whole API; `error` says what comes next |
| 503 | the query engine is away or busy, or this API is stopped for now; `error` says which. Try again later |

## An API is one file

[analytics/apis/commerce/sales.yaml](../analytics/apis/commerce/sales.yaml) is the first one. The address follows from its place.

```yaml
title: Sales
description: What was sold, for each day, currency and channel.
owner: data-team
table: gold/commerce/daily_sales                         # one gold table
# instead: commerce/orders                               # only when the whole API ends: another API
# stopped: The refunds of June are missing.               # only while it must give no data: why
versions:
  - version: 1
    numbers: [net_sales, number_of_orders, order_value]  # shared numbers of that table (analytics/metrics)
    split_by: [day, currency, channel]                   # each one allowed for all these numbers
    # old_since: 2027-07-01                              # both together: when this version ends
    # last_day: 2027-09-30                               # answers have the headers Deprecation and Sunset
```

`make -C api check-apis` names each mistake, in seconds; the program uses the same check at its start. **No check sees a split so fine that
one row is one order.** Whoever reviews a file must look for that.

### A version is a promise

What is in a version stays there, with the same name and type. `check-apis` compares the files with `main` and refuses:

- a number or a split that is gone, before the last day of the version;
- a version or a file that is gone, **also after its last day**: its address must never mean something else;
- a version that has ended and changes or comes back. Make a new one;
- another table, another unit of a number, or another type of a split;
- a `last_day` less than 90 days away, or one that comes earlier than it was.

Adding a number or a split is fine. Everything else is a new version beside the old one. When it cannot read `main`, it stops with an
error: `git fetch origin main` helps, or `SINCE=<commit>`.

### The end of an API

Give the newest version `old_since` and `last_day` too, at least 90 days away. No older version may go on longer. `instead` can name
another API: one that exists, and at that moment goes on for longer. An announced end can be taken back until the last day (UTC).

| | Answer |
|---|---|
| until the last day | the numbers, with the headers `Deprecation` and `Sunset` |
| after it | 410: "This API ended on 2027-09-30. Use /data/commerce/orders/v1", or that nothing replaces it, and who the owner is |

- **The file stays for good.** Its table and numbers may go then: nothing looks for them any more. The title, description, owner and
  `instead` may still change.
- **To begin again,** add a new version and take `instead` out. The old versions keep saying 410, and name the new one.

### Stop an API at once

For example because it gives a wrong number. Write in its file why, and start the program again:

```yaml
stopped: "The refunds of June are missing. The data team repairs it."
```

- **Keep the quotes,** because a colon in the sentence breaks the file without them. Run `make -C api check-apis` before you start the program: a
  mistake in one file keeps every API from starting.
- Every question to this API gets 503: "This API is stopped for now. Its owner is data-team. Why: The refunds of
  June are missing. ..." The other APIs go on. A version that has ended keeps saying 410.
- **The sentence is public:** never the name of a person or a customer.
- **When a pull request takes too long:** write the line in the copy that the program reads (`DATA_API_REPOSITORY`) and start it again. Then
  open the pull request with the same line: without it, the next update of that copy starts the API again.
- Take the line out when it is repaired, and start the program again. Both ways need no 90 days. `check-apis` names each API that is
  stopped, so that nobody forgets it.
- **It is for repairs.** An API that will not come back gets a [last day](#the-end-of-an-api).

## Tests

```bash
make -C api lint test-unit        # no Docker
make -C api test-integration      # Docker: Trino and MinIO as in their charts, about 3 GB of memory
```

The integration test writes a small lake with the gold processor. The API, the portal and the card of the dashboard must give the same
numbers there, on Trino and on DuckDB.

## Deployment requirements

None: it is not deployed, and has no image and no chart. Before anybody else can reach it, it needs
[keys, limits and HTTPS](../docs/detailed-todo/data-api.md#in-which-order). In Trino it is
the user `data-api`, which [reads only gold](../k8s/charts/trino/README.md#who-may-do-what), one question at a time.
