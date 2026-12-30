# An API as a product

**Status: one API is built, in [api/](../../api/README.md), only for its own computer.** Keys, limits and the page in the portal are still a design:
the [steps](numbers-access-api.md#3-api-as-a-product). No speed was measured.

**In short.** An application asks one address and gets the same numbers as the dashboard and the portal. Each API is one file in Git
with an owner, a version and a promise. A key belongs to one application, ends by itself, and is never stored.

## One API is one file

```yaml
# analytics/apis/commerce/sales.yaml
title: Sales
description: What was sold, for each day and channel.
owner: data-team
table: gold/commerce/daily_sales       # one gold table
# instead: commerce/orders             # only when the whole API ends
versions:
  - version: 1
    numbers: [net_sales, number_of_orders, order_value]   # only shared numbers of that table
    split_by: [day, currency, channel]                    # each one allowed for all these numbers
    # old_since: 2027-07-01            # both together: when it ends
    # last_day: 2027-09-30
```

- **Only [shared numbers](../../analytics/README.md#metrics-one-definition-for-each-number)**, so nobody writes a formula for an API. No
  rows, no SQL, and no way to name a column that is not in the file.
- **No personal columns.** Gold has none, and an API cannot name another layer.
- **A known limit:** a split so fine that one row is one order is stopped only by the person who reviews the file. No check finds it. So
  the first API has a small `split_by`, without the country.
- `make check-apis` finds mistakes, in the same way as `check-metrics`, also in CI.

## The address

```text
GET /data/commerce/sales/v1?numbers=net_sales,order_value&split=day:month,channel&currency=BRL&from=2026-01-01&to=2026-06-30
Authorization: Bearer <key>
```

```json
{
  "api": "commerce/sales", "version": 1,
  "data_from": "2026-06-30T02:31:00Z",
  "rows": [{"day": "2026-06", "channel": "web", "net_sales": "1234.50", "order_value": "61.73"}],
  "more": false
}
```

| Rule | Because |
|---|---|
| Money is a text with two decimals, rounded half up as in gold | many languages read `1234.50` as a number that is a little different, and Trino and DuckDB divide differently |
| No value is `null`, never 0 | a month without orders has no average |
| Money needs one currency, or a split by it. Otherwise 400 | two currencies are never added up |
| `data_from` is when the table was written, `null` when that is not known | an application can see that data is old |
| What the file does not name is a 400, also a name given twice | a misspelled filter would otherwise give the number of everything |
| At most 1000 rows, and `more` says that there were others | an API is for numbers. Somebody who needs all rows needs another product |
| Only `GET`, and nothing can be changed | a stolen key can read, and nothing else |

| Answer | Means |
|---|---|
| 400 | the question is wrong; a sentence says what, with the names that are allowed |
| 401 | no key, an unknown one, or one that has ended. **The same words for all three** |
| 403 | the key is for another API |
| 404 | there is no such API or version, for somebody with a right key |
| 410 | this version, or the whole API, has ended; the answer names what comes next |
| 429 | too many questions; `Retry-After` says when to try again |
| 503 | the query engine or the database of the keys is away. Never data without a check |

**The calculation is the one of the portal** (`shared_numbers.py`, `questions.py`), in a program of its own. So the numbers cannot differ,
and an application that asks too much does not slow down the pages. It uses no cookie, and its answers have no permission for
web pages of other addresses: a key in a page would be public.

## Versions

**A version is a promise about the form:** what is there stays there, with the same name and type.

| Change | New version? |
|---|---|
| a new number or split | no |
| a number or split goes away, or gets another name, type or unit | **yes** |
| a number gets another meaning | a new number with a new name, so the old one keeps its meaning |
| a business rule changes, and with it the gold table | no version can hide that: the table has only the new values. The owner of each key is told before |

- A check in CI compares the file with `main`: something that disappears from a version stops the pull request, and so
  does a version that disappears, also after its last day.
- Two versions run next to each other. The old one gets `old_since` and a `last_day`, **at least 90 days** away. Until then each of its answers says
  so in the headers `Deprecation` and `Sunset`. After it: 410, and not another version without a word.
- The owner of the API sees which applications still use the old version, and who answers for them.
- [An API as a whole ends](../../api/README.md#the-end-of-an-api) in the same way, when its newest version does. Its file stays for good, so an address never
  means something else later.
- **Still open, for the design of the keys:** stop one API at once, and tell its applications.

## Keys

A key is made from 32 random bytes, and looks like `dsk_<number>_<secret>`.

| What | How |
|---|---|
| For whom | one application and one API. A second API is a second key |
| Shown | once, to the person who asked. Lost means a new one |
| Kept | the number, and a fingerprint (SHA-256) of the secret. Nobody gets the key back from it, also not from a backup |
| Compared | in a time that does not depend on how much of it is right |
| Ends | always, after at most one year. Two keys may work at the same time, so that an application can change without a stop |
| Taken away | works at the next question |
| In the address or the log | never: only in the header, and the log has the number |

A slow fingerprint, as for passwords, is not needed: a password can be guessed and 32 random bytes cannot. `dsk_` lets a scanner find a key
that somebody puts in Git by mistake.

The [rule of the portal's database](portal-database.md#what-goes-in-and-what-does-not) stays true: it never holds a key.

```sql
CREATE TABLE portal.api_key (
  key_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  api          text NOT NULL,                 -- commerce/sales: a file in Git, so the server checks it
  application  text NOT NULL CHECK (application <> ''),
  person_id    bigint NOT NULL REFERENCES portal.person,  -- who answers for the application
  given_by     bigint NOT NULL REFERENCES portal.person,
  fingerprint  bytea NOT NULL UNIQUE CHECK (length(fingerprint) = 32),
  given_at     timestamptz NOT NULL DEFAULT now(),
  ends_on      date NOT NULL,
  taken_at     timestamptz,                   -- set: does not work any more
  CHECK (given_by <> person_id),              -- nobody gives a key to themselves
  CHECK (ends_on > (given_at AT TIME ZONE 'UTC')::date),
  CHECK (ends_on <= (given_at AT TIME ZONE 'UTC')::date + 366)
);
```

**When the person who answers for an application leaves,** the key does not stop that day: it would break the application of others.
Somebody else takes it over within 90 days, which an admin writes down, or it ends then. From the first day the portal shows the key as
"nobody answers for it", with its last day. After those 90 days the [name of the person](portal-database.md#what-is-kept-about-a-person) is
gone too, so no key lives longer than the name behind it.

**A second person is needed.** Nobody gives a key to themselves, so with one maintainer no key can be given, as also no access to a
closed table.

## Why not something else

| Instead | Why not |
|---|---|
| a user in Trino for each application | it can ask everything that Trino shows, and each application writes its own formula |
| a GraphQL server on the lake | every column is offered at once, and the formula is again with the application |
| the semantic layer of a vendor, with its own API | the [comparison of step 1](numbers-access-api.md#1-semantic-layer) chose our own files. One more service for a handful of numbers. Look again when there are more than about 20 APIs |

## In which order

The [steps](numbers-access-api.md#3-api-as-a-product) stay. What each one needs first:

- **Step 2, one API,** needs only the semantic layer. It answers on its own computer only, because there are no keys yet.
- **Step 3, keys,** needs the portal's database, so also the [answer about people](portal-database.md#what-is-kept-about-a-person).
- **Listening for others** needs keys, limits and HTTPS.

## What the owner decides

| Question | Recommended |
|---|---|
| Who says yes to a key? | an [approver](portal-database.md#roles) of the domain, never the person who asks |
| May an API give everything that the shared numbers of a gold table give? | yes. Gold has no personal columns. A split so fine that a row is one person's order is refused when the API is reviewed |
| How long does a key live at most, and an old version after the new one? | one year, and 90 days |
