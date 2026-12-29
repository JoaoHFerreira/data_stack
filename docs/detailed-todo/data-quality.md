# Data quality: our own framework or a tool?

**Status: a proposal.** Of the [steps](#steps) the first is built, and the second has begun: [dbt tests](../../quality/README.md) each night on the keys of
the live tables. The stored results of each rule exist too
([what is stored](../../processors/SILVER_JOB_SPEC.md#stored-results)). Words such as `max_ratio`, `mask` and
`column_types` are proposals, not keys that work today.

## In short

**Use both, and draw the line at the write.**

- **Before the write: keep our silver jobs, and extend them a little.** Removing duplicates,
  rejecting rows and masking change the data. No tool we found does that on DuckDB, Spark and
  Rust. We need two additions: a limit for missing values, and masking.
- **After the write: use a tool, dbt tests.** Checks on finished tables (references,
  freshness, the CDC tables) are standard work, and dbt has them ready. We should not write them.
- **Against repetition: one shared rules file per domain.** The DAG factory expands it into the
  full job, so the engines do not change.

**Where a tool is better than what we built.** If silver ran only on DuckDB, dbt would be the
better choice for all of it, and we could retire our own DuckDB job. Three engines are the reason
to keep our own code, and the price is real: every new rule is written three times. If you ever
drop to one engine, open this question again.

```mermaid
flowchart LR
  R["Shared rules and column types<br/>(one file per domain)"] -->|DAG factory expands| J["Full silver job"]
  DB[(Sources)] --> B[Bronze]
  B --> S["Silver job, three engines:<br/>deduplicate, reject, limit, mask"]
  J --> S
  S --> T[(Silver tables)]
  S --> Q[(Quarantine, masked)]
  DB --> C["CDC applier:<br/>same mask"] --> D[(CDC Delta tables)]
  T --> K["dbt tests, after the write:<br/>keys, references, freshness, counts"]
  D --> K
  K --> H[(Quality results)]
  S --> H
```

## What the owner decides

Decided, for checks after the write: a tool, and it is dbt (questions 1 and 2, [2026-12-28](../CHECKLIST.md#decisions)). Before the write,
question 1 is still open, as are the others.

| # | Question | Recommendation |
|---|---|---|
| 1 | Own framework, tool, or both? | both, split as above |
| 2 | Which tool for finished tables? | dbt, tests only, no dbt models. Not Soda, because of its licence and its older DuckDB |
| 3 | Which personal columns does the platform need? | only what a report uses; [a proposal per column](#proposal-per-column) is below |
| 4 | Hash with a key, or a table of tokens? | hash with a key: no extra service, and joins still work |
| 5 | May bronze keep personal data in clear? | yes for columns silver needs, with few readers and an expiry. The other columns should not leave the source |
| 6 | How fast must a person be deleted everywhere, old copies included? | ask whoever answers for privacy. With today's settings old copies last up to 30 days, and the CDC change log has no end |
| 7 | Move gold to dbt as well? | not now: our gold job, being built in another branch, checks before it writes. Decide again before it gains many features |

## What the tables need

Counted from the 18 simulator tables (255 columns), the four silver jobs in
[lake_daily.yaml](../../airflow/dags/domains/commerce/lake_daily.yaml) and the eight
[CDC](../../cdc/README.md) tables, when this was written.

| Need | How common | Today |
|---|---|---|
| Deduplication | 2 of 4 silver jobs | **covered** |
| Key present and unique | all 18 tables have a primary key | **partly**: 4 of 4 jobs check presence, 3 of 4 uniqueness; the other relies on deduplication |
| Accepted values | 18 columns in 10 tables | **partly**: rule exists, used in 1 job |
| Ranges, for example no negative money | 20 decimal columns in 11 tables | **partly**: rule exists, used in 1 job |
| Share of missing values per column | 57 nullable columns in 14 tables | **missing**: `not_null` is all or nothing |
| Personal data masked | 28 columns in 8 tables | **missing**: a column can only be left out |
| Reference between tables | 26 references in 15 tables, 6 of them across the two databases | **missing** |
| Freshness | all 18 tables have `updated_at` | **missing** |
| Row count compared with the last run | every table | **missing** |
| Comparison with the source | every table | **missing** in production; only a test does it |
| Schema change | every table | **partly**: a missing or badly typed column fails. A new source column passes into silver; the task `check_columns` reports it, and does not stop it |
| Any check on CDC tables | 8 tables | **missing**: none has a check |
| History of results | every job | being built in another branch |

The jobs also repeat themselves. Both jobs that reject rows carry the same quarantine block and
the same 1% limit. The gold branch doubles the number of silver jobs, and three of its four new
ones carry that block too.

## Personal data

*This is technical advice, not legal advice on LGPD or GDPR. Have the choices checked by someone
who can give it.*

### Where it is now

| Table | Columns | Copies in clear |
|---|---|---|
| customers | email, first_name, last_name, phone, tax_id, birth_date | CDC table |
| orders | ship_to_city, ship_to_postal_code, notes | CDC table and change log; not in bronze or silver |
| payments | card_last4, provider_reference | CDC table |
| shipments | recipient_name, destination_city, destination_postal_code, tracking_code | CDC table |
| shipment_events | location (weak: a place, not an address) | CDC table; not in bronze or silver |
| addresses | recipient_name, street, street_number, complement, district, city, postal_code | not in the lake |
| suppliers | contact_name, contact_email, phone, tax_id | not in the lake |
| refunds | notes | not in the lake |

The bronze jobs of orders, refunds, shipments and shipment events name their columns, without these. CDC rows also
pass through Kafka, where they stay for seven days.

### Ways to protect it

| Way | Joins | What it does not do |
|---|---|---|
| Remove the column | no | nothing: this is the safest way. Bringing it back needs a new load |
| Hash with a secret key (HMAC-SHA256) | yes, if every pipeline uses the same key and cleans the value first (trim, lowercase) | whoever has the key can test guesses |
| Token from a lookup table | yes | needs a protected service that all engines call |
| Keep a part, for example 3 digits of a postal code | only as a group | a small group can still point to one person |
| Access control | yes | the data stays in clear for everyone allowed, and today access is per folder, not per column |

**A hash without a key does not protect.** The possible values are few, so all of them can be
tried. At the speed measured on this machine, every valid CPF takes about five minutes and every
postal code about half a minute.

A keyed hash is still treated as personal data while someone can link it back (GDPR
[recital 26](https://gdpr-info.eu/recitals/no-26/); LGPD art. 13 has a similar definition). It
lowers the risk; it does not remove the duties.

### Where to mask

1. **At the source, by removing.** Columns nobody reads should not enter the lake. Batch: the
   bronze job selects columns with a query. CDC: Debezium's `column.exclude.list`, which also
   keeps them out of Kafka and the change log.
2. **In the silver job and the CDC applier, by masking.** Quarantine gets the same mask. Rules run
   before it, on the real value.
3. **Not with Debezium's own hash.** It is a salted hash with the
   [salt in the property name](https://github.com/debezium/debezium/blob/main/documentation/modules/ROOT/pages/connectors/postgresql.adoc),
   so the secret would sit in the connector's configuration, and its values would not match the
   batch tables.

**The key** lives in a Kubernetes Secret, one per environment, read as an environment variable,
never in a job file. If it is lost or changed, new hashes no longer match old ones and the tables
must be rebuilt from bronze.

### Proposal per column

| Column | Proposal |
|---|---|
| notes, names, phone, birth_date, card_last4 | remove at the source |
| email, tax_id, tracking_code | hash: count and join, never read |
| postal codes | keep the first 3 digits |
| city, location | keep |
| provider_reference | keep only if finance matches payments with the provider; otherwise remove |

The nightly bronze and silver tables of orders and shipment events do not hold the columns that nothing uses: city, postal code, address ids, `location`
and `description` ([decided](../CHECKLIST.md#decisions)). For customers, addresses and the live tables, the table above is still a proposal.

### Deleting a person

Find the person by `customer_id`; no hash is needed for that. Then:

| Place | What happens today |
|---|---|
| Batch bronze and silver | the next full load overwrites them; old S3 versions stay 30 days |
| Quarantine | expires after 30 days |
| CDC tables | `customers` uses soft delete: the row is marked, but **the personal values stay**. The other tables delete the row when the source does; old files go after about a week, old S3 versions after 30 more days |
| CDC change log | keeps before and after values, with no expiry |
| Kafka | gone after seven days |

So masking alone is not enough: deleting needs its own step for the CDC tables and the change log.

## The options compared

| Option | Our three engines | Changes rows | Reads Parquet / Delta | Installed size | Licence; what is paid | Activity | Leaving it |
|---|---|---|---|---|---|---|---|
| **Extend our spec** | yes | yes: rejects, masks, stops before the write | yes / no | nothing new | ours | ours to maintain | – |
| **[dbt](https://github.com/dbt-labs/dbt-core) + [dbt-duckdb](https://github.com/duckdb/dbt-duckdb)** | DuckDB only here | only with SQL we write | yes / yes, through a plugin marked experimental | 340 MB, 670 MB with Delta | Apache-2.0; hosting and interface are paid | high; version 2 is a rewrite | easy for tests |
| **[Soda Core](https://github.com/sodadata/soda-core)** | beside them | no, counts only | yes / through a view we build | 90 MB, 430 MB with Delta | [Elastic 2.0](https://github.com/sodadata/soda-core/blob/main/LICENSE), not open source by the usual definition; alerts, history and failed rows are paid | high | easy |
| **[Great Expectations](https://github.com/great-expectations/great_expectations)** | beside them | no, lists failing rows | yes, through pandas / not tried | 350 MB | Apache-2.0; hosted service is paid | high; [new steward in 2026](https://www.fivetran.com/press/fivetran-to-become-steward-of-the-great-expectations-open-source-community-and-gx-core-project) | easy |
| **[Pandera](https://github.com/pandera-dev/pandera)** | Spark, and DuckDB through Ibis | can drop invalid rows | through a dataframe | 400 MB with DuckDB | MIT | high | medium: rules are Python code |
| **[PyDeequ](https://github.com/awslabs/python-deequ)** | Spark only | marks rows | through Spark | needs Spark | Apache-2.0 | moderate | medium |
| **[Pointblank](https://github.com/posit-dev/pointblank)** | DuckDB, Spark | splits good and bad rows | yes / not tried | 470 MB | MIT; sends Slack messages for free | high, mainly one maintainer | easy |
| **[LakeLogic](https://pypi.org/project/lakelogic/)** | DuckDB, Spark | quarantines and masks | not tried | 720 MB | Apache-2.0 | first release in 2026, few users | hard: it replaces the silver job |

All of them can run in a pod started by Airflow. LakeLogic is closest to what we built, but it has
no Rust and is too young to depend on. DQX is for Databricks only. Two more were ruled out:

- **[Presidio](https://github.com/microsoft/presidio)** finds personal data inside free text. Our
  personal columns are known by name, and the free-text ones should be removed. The installed
  version has no recognizer for Brazilian documents.
- **Delta constraints** refuse the whole write when one row is bad. In the CDC applier, one bad row
  would stop the table.

### What the trial showed

The real `orders` job, one million made-up rows with duplicates and bad values, plus a 2% limit on
missing `shipping_address_id` and two masked columns. DuckDB only, on one 4-core machine.

| | Our job, extended | dbt | Soda |
|---|---|---|---|
| Configuration | today's job plus 1 rule and 1 mask block | 46 lines in 7 files, with SQL by hand | 20 lines, checks only |
| Time | 4–6 s (without the change: 4–5 s) | 5–6 s | under 1 s, checks only |
| Rejected row | quarantine, with the reason, masked | the same, because we wrote that SQL | counted, not moved |
| Too many missing values | stops, **nothing written** | test fails, **but the table was already replaced** | fails after the write |
| Mask key | stays in memory | derived key ended up in dbt's `target/` files | no masking |

The kept and quarantined rows from our job and dbt were identical. Great Expectations failed on
every check through DuckDB; through pandas it took 10 s and more memory.

On copies of CDC tables in Delta, with two customers removed on purpose, dbt and Soda both found the
38 orders without a customer. dbt needed 18 lines for eight tests and three freshness checks. dbt
runs with the DuckDB version we use; Soda requires an older one. A single hand-written query gave the
same answer faster, but then we would own the runner, the tests and the docs.

## `orders` after the change

The domain's shared file says what each kind of column needs:

```yaml
# _silver.yaml (proposal)
job:
  quality:
    max_rejected_ratio: 0.01
    quarantine: {path: "<quarantine>/commerce/{table}", mode: overwrite}
  target: {path: "<silver>/commerce/{table}", mode: overwrite, compression: zstd}
column_types:
  key:         {cast: bigint, rules: [{type: not_null, action: fail}, {type: unique, action: fail}]}
  required:    {rules: [{type: not_null, action: fail}]}
  amount:      {cast: "decimal(12,2)", rules: [{type: range, min: 0, action: quarantine}]}
  code:        {uppercase: true}
  time:        {cast: timestamp}
  unused:      {exclude: true}
  postal_code: {mask: {type: partial, keep_start: 3}}
```

The table only says what is special about it:

```yaml
orders:
  columns: {order_id: key, customer_id: required, placed_at: [required, time], grand_total: amount,
            currency: code, ship_to_country: code, ship_to_postal_code: postal_code,
            notes: unused, metadata: unused}
  job:
    transform: {trim: [coupon_code], empty_to_null: true, cast: {customer_id: bigint}}
    deduplicate: {keys: [order_id], order_by: [updated_at, _ingested_at]}
    quality:
      rules:
        - {type: accepted_values, column: status, action: warn,
           values: [pending, paid, processing, shipped, delivered, cancelled, refunded]}
        - {type: not_null, columns: [shipping_address_id], max_ratio: 0.02, action: fail}   # new
    audit: {record_hash: true}
```

A prototype of about 30 lines expanded three of the four jobs (not `shipment_events`), before the
two new features. No setting of today's jobs was lost. It added a `unique` check on `order_id`, and
the default limit and quarantine for the two small tables.

The pod still receives the full job, so a failed run can be read and repeated without the shared
file.

## The contract change

In [SILVER_JOB_SPEC.md](../../processors/SILVER_JOB_SPEC.md), for all three engines together. A job
that uses neither key writes the same data as today.

| Change | Meaning |
|---|---|
| `max_ratio` on a rule | allowed share of violating rows, 0 to 1, over the rows left after `filters`. Only with `fail` or `warn` |
| `passed` in each quality result | true or false: with a limit, violations above zero no longer mean failure |
| `mask`: column → `hash` or `partial` | applied after rules and deduplication, before audit and write, to silver and quarantine. NULL stays NULL |
| mask key from the environment | missing key: exit 2, nothing read |

Two traps the prototype showed:

- **A limit judges the table, not the row.** At first, a row with a missing address and a negative
  total escaped quarantine, because `fail` outranks `quarantine`. A rule with `max_ratio` must not
  take part in that ranking.
- **`_record_hash` must use the masked values.** Otherwise it is a hash without a key over the
  personal data.

**Proof.** New cases in the [conformance suite](../../processors/silver_conformance/README.md), same
golden files for all engines: below and above the limit; a row that breaks both a limit and a
quarantine rule; hash compared with values the suite computes itself; partial, NULL and accented
text; masked quarantine; `_record_hash`; no key; and `merge` on a hashed key. `partial` on a merge
key is refused, because different rows would become one. The applier runs the same hash vectors.

## Steps

One pull request each, most valuable first. Each is useful alone.

| # | Step | What you get |
|---|---|---|
| 1 | Correct the `shipment_events` key (done) | repeated events are removed |
| 2 | dbt tests as a component and an Airflow task: CDC tables first, then references and freshness. Start by proving Delta on S3 with a large table | first checks on CDC, and on links between tables |
| 3 | Remove unused personal columns at the source, batch and CDC | less to protect, everywhere |
| 4 | Shared rules file, expanded by the DAG factory. A test fails if a column marked personal reaches silver without a mask or an explicit "keep" | less repetition; new tables start with the right checks |
| 5 | `max_ratio` and `passed`, in the spec, three engines and the suite | the missing-values limit |
| 6 | `mask`, in the spec, three engines, the suite and the applier | personal data masked in silver |
| 7 | Delete a person: a tested procedure that includes CDC tables and the change log | requests can be answered |
| 8 | Row count and source comparison, as custom dbt tests | silent loss is noticed |

Alerts are not in this list: a failed check fails its Airflow task, and the alerting work takes it
from there. dbt's results must be copied into the same results table as the silver jobs; that is
part of step 2.

## What is hard to reverse

- **Masking.** Once bronze and its old versions expire, the original value exists only in the source.
- **The key.** Changing it means rebuilding every table that holds a hash.
- **Removing a CDC column.** Bringing it back needs a new snapshot, and its history is lost.
- **Keys in the spec.** Three engines and every job depend on them.

Easy to reverse: dbt tests (revert #134 and what was built on it) and the shared file (commit the expanded jobs).

## Found on the way

- **`silver_shipment_events` deduplicated by `event_id`, but a repeated webhook arrives with a new
  `event_id`** (corrected). The key is now `shipment_id, event_type, event_time`, and the first event
  received stays. The configuration alone was not enough: the simulator's workload gave a repeated event
  a later `event_time`, so it now copies the event it repeats. A key without `event_time` is wrong: a
  shipment has several real `in_transit` events, often with the same place and text.
- **Do not deduplicate people by dropping rows.** Keeping one customer per email would leave 23
  orders without a customer. That needs a table that maps old ids to the one kept.

## What was not verified

- The extension ran only on DuckDB. Spark and Rust are expected to work, because `sha256` exists in
  both, but were not run. Nothing ran in a cluster or against S3.
- dbt's Delta plugin was tried on local disk and on MinIO ([results](../../quality/README.md#what-the-trial-showed)), not on AWS.
- The status of dbt version 2 and whether it runs our DuckDB tests: sources disagree, so start with
  version 1.
- The vendor sites of dbt, Soda and DuckDB were not reachable; those facts come from GitHub, PyPI and
  the installed packages. The Great Expectations news and the legal texts were read only as search
  results.
- Pandera, PyDeequ, Pointblank, LakeLogic and DQX were judged from their pages and packages, not run
  on our data.
