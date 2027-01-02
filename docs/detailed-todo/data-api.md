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
- The owner of the API sees which applications still use the old version. Who answers for them, only an admin sees.
- [An API as a whole ends](../../api/README.md#the-end-of-an-api) in the same way, when its newest version does. Its file stays for good, so an address never
  means something else later.
- [One API is stopped at once](#stopping-one-api-at-once) with one line in its file.

## Keys

**No key is built, and today none should be.** Nobody else can reach the API, and a key needs two people: nobody gives one to
themselves. Three things are useful before that, without a key and without a word about people:
[steps 3a to 3c](#in-which-order).

A key is made from 32 random bytes, and looks like `dsk_<number>_<secret>`.

| What | How |
|---|---|
| For whom | one application and one API. A second API is a second key |
| Shown | once, to the person who asked, and not to the one who said yes. Lost means a new one |
| Kept | the number, and a fingerprint (SHA-256) of the secret. Nobody gets the key back from it, also not from a backup |
| Compared | in a time that does not depend on how much of it is right |
| Ends | always, after at most one year. Two keys may work at the same time, so that an application can change without a stop |
| Taken away | works at the next question |
| In the address or the log | never: only in the header, and the log has the number |

A slow fingerprint, as for passwords, is not needed: a password can be guessed and 32 random bytes cannot. `dsk_` lets a scanner find a key
that somebody puts in Git by mistake.

**How somebody gets one.** They ask in the portal: which API, for which application, and why. An approver of the domain of the table says yes
or no. After a yes the person who asked presses *Make the key*; only then it exists, and the page shows it once. So the approver never
sees it, and no secret waits anywhere. A yes that nobody uses ends after 30 days.

The [rule of the portal's database](portal-database.md#what-goes-in-and-what-does-not) stays true: it never holds a key.

```sql
CREATE TABLE portal.api_key (
  key_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  api          text NOT NULL,                 -- commerce/sales: a file in Git, so the server checks it
  application  text NOT NULL CHECK (application <> ''),
  reason       text NOT NULL CHECK (reason <> ''),
  person_id    bigint NOT NULL REFERENCES portal.person,  -- asked, and answers for the application
  asked_at     timestamptz NOT NULL DEFAULT now(),
  allowed      boolean,                       -- empty: nobody has answered yet
  decided_by   bigint REFERENCES portal.person,
  decided_at   timestamptz,
  allowed_until date,                         -- set by the approver: no key of this yes works longer
  fingerprint  bytea UNIQUE CHECK (length(fingerprint) = 32),  -- empty until the key is made
  made_at      timestamptz,
  ends_on      date,
  taken_at     timestamptz,                   -- set: does not work any more
  CHECK (num_nulls(allowed, decided_by, decided_at) IN (0, 3)),
  CHECK ((allowed_until IS NOT NULL) = (allowed IS TRUE)),
  CHECK (allowed_until <= (decided_at AT TIME ZONE 'UTC')::date + 366),
  CHECK (num_nulls(fingerprint, made_at, ends_on) IN (0, 3)),
  CHECK (fingerprint IS NULL OR allowed IS TRUE),
  CHECK (made_at <= decided_at + interval '30 days'),  -- a yes that nobody uses ends
  CHECK (decided_by <> person_id),            -- nobody says yes to themselves
  CHECK (ends_on >= (made_at AT TIME ZONE 'UTC')::date),
  CHECK (ends_on <= allowed_until)
);

-- The API connects as a user of its own, which writes nothing and can read no person.
GRANT SELECT (key_id, api, fingerprint, ends_on, taken_at) ON portal.api_key TO data_api;
```

**When the person who answers for an application leaves,** the key does not stop that day: it would break the application of others.
But the API cannot see that somebody left, because its user reads no person. So the step that sets `left_at` also moves the last day of
their keys to at most 90 days later, and ends a yes that is not used yet. From that day the portal shows the key as "nobody answers for it".
Somebody else may take it over, which an admin writes down: then it works again until the day that the first yes allowed, and no longer.
Whoever said that yes cannot take it over, because the table refuses the same person twice. They ask for a new key, and another approver
answers. After those 90 days the [name of the person](portal-database.md#what-is-kept-about-a-person) is
gone too, so no key lives longer than the name behind it.

### The switch

The owner wants keys later, when the data is more mature, and easy to turn on and off
([decision](../CHECKLIST.md#decisions) of 31 December 2026). So one setting of the server decides, and **without it keys are off**:

| | Off, as now | On, after a yes to [question 53](../QUESTIONS.md#direction) |
|---|---|---|
| Ask for a key, say yes, make one | the portal does not offer it, and the server refuses it | as described above |
| A key that exists | does not work: the API gives no data for it | works until its last day |

Switching it off deletes nothing, so switching it on again brings the keys back that have not ended. The switch is a design, as the keys are.

### When the database is away

The API looks the key up **at each question** and keeps none in its memory. So:

- A key that was taken away stops at the next question. An answer that is already on its way still arrives.
- No database, no data: 503 for everybody, also for a key that worked a second ago. The numbers of every application then depend on that
  small database. That is the price. The other choice, to remember a key for some minutes, would keep a stolen key working for just as long.
- The pages of the portal and the pipelines do not depend on the API.

### Stopping one API at once

For example because it gives a wrong number. One line in [its file](../../api/README.md#stop-an-api-at-once) stops it, and the others go on:

```yaml
stopped: The refunds of June are missing. The data team repairs it.
```

- Every question then gets 503 with this sentence. That is how **every** application hears it, also one that nobody knows. The others go on.
- The sentence is public, as this repository is: **never the name of a person or a customer** in it.
- A version that has ended keeps saying 410, also while the API is stopped.
- It is for repairs, and no way around the 90 days: an API that will not come back gets a `last_day`.
- The line needs no 90 days and may go again at any time: `check-apis` lets it through, because the promise itself stays.
- It is a change in Git, so everybody sees who stopped it and why. It works after a restart of the program, which reads the files once.
- With keys, the portal shows an admin, and nobody else, who answers for each application. **It sends no message:** it keeps no address, so the
  owner of the API asks an admin whom to write to.

### Its own user in the query engine

The API asks Trino as the user `data-api`, and not as `portal`, which can also read silver and has only three places for all pages. It reads
only gold, one question at a time, 30 seconds and 100 MB. **This stops mistakes and no attacker:** our Trino has no login and
[believes the name](../../k8s/charts/trino/README.md#who-may-do-what). What protects it is that only its own namespace can reach it, and that must stay
so when the API is opened. DuckDB on a computer has no users; there only the files of the APIs say what can be asked.

### What is kept about people

**Only an admin sees it**, as the owner [decided](../CHECKLIST.md#decisions). More than the id, the name and the roles: who asked for a key, for which application and why, who said yes or no, and when. **For how long:**
as long as the key works, and one year after it ended, was refused or was never made. Then the [Job for old rows](portal-database.md#what-the-owner-decides) deletes the row; the server itself may delete nothing. When somebody leaves,
their name goes [after 90 days](portal-database.md#what-is-kept-about-a-person). The questions of an
application are counted per key, not per person.

## Why not something else

| Instead | Why not |
|---|---|
| a user in Trino for each application | it can ask everything that Trino shows, and each application writes its own formula |
| a GraphQL server on the lake | every column is offered at once, and the formula is again with the application |
| the semantic layer of a vendor, with its own API | the [comparison of step 1](numbers-access-api.md#1-semantic-layer) chose our own files. One more service for a handful of numbers. Look again when there are more than about 20 APIs |

## In which order

One pull request for each. The numbers are those of the [steps](numbers-access-api.md#3-api-as-a-product).

| Step | What | The proof |
|---|---|---|
| 3a ✅ | the user `data-api` in Trino | on a real Trino it reads gold and is refused silver; a page of the portal does not wait for the API |
| 3b ✅ | `stopped` in the file of an API | that API says why, another one still answers, and `check-apis` allows the line to come and to go |
| 3c ✅ | the APIs in the portal: what each gives, its owner, its versions with their last day, and an example that works | a person sees only the APIs of tables that they may see; the example gives an answer |
| | **From here on it waits:** for the owner's yes to [question 53](../QUESTIONS.md#direction), and a second person | |
| 3d | the table of the keys, and its two users | the API's user can read no name and write nothing; the backup is read back |
| 3e | ask for a key, say yes or no, make it, take it away | nobody says yes to themselves; the secret is in one answer, and in no log and no row |
| 3f | the API asks for a key | no key, an unknown one and an old one get the same words; taken away, it stops at the next question; without the database there is no data |
| 4 | limits for each key | above it there is no data, and the answer says when to try again |
| 6 | the owner sees which applications ask, and which version | two applications are counted apart |
| | **Opening it to other computers** needs 3a, 3d to 4, HTTPS, a chart, and the yes of the owner for exactly that | |

Step 5, ask for access in the portal, is in 3c and 3e.

## What the owner decides

| Question | Recommended |
|---|---|
| ✅ May the portal keep who asked for a key, and who said yes? | yes (2026-12-31), and only an admin sees it |
| Who says yes to a key, and how long does it live at most? | for now nobody (2026-12-31): keys stay [off](#the-switch). Later ([question 53](../QUESTIONS.md#direction)) an [approver](portal-database.md#roles) of the domain, never the person who asks; one year |
| May an API give everything that the shared numbers of a gold table give? | yes. Gold has no personal columns. A split so fine that a row is one person's order is refused when the API is reviewed |
| How long does an old version live after the new one? | at least 90 days |
| May other computers reach the API? | not asked yet: only when the steps before it are done |
