# Silver job spec (v1)

Every silver processor (`processors/<engine>/silver/`) does the same thing: read a
**bronze** Parquet dataset, curate it (rename, clean, type, filter, deduplicate,
validate) and write it as a **silver** Parquet dataset. The engine changes; the job file,
the CLI, the semantics and the result do not. The same job gives the same rows, column
names and types on every engine; the few unavoidable differences are listed in
[Engine differences](#engine-differences). Airflow only starts the container
(`kubernetes_pod` in the DAG factory) and passes the job.

The conventions are the ones of [`BRONZE_JOB_SPEC.md`](BRONZE_JOB_SPEC.md) (CLI, exit
codes, logs, result line, strict validation, `s3:` block, credentials, paths,
`engine_options`, file names, safe overwrite). This document repeats them where silver
adds something.

Contents: [CLI](#cli) · [Job file](#job-file) · [Pipeline](#pipeline) ·
[Source](#source) · [Transform](#transform) · [Types and casts](#types-and-casts) ·
[Filters and the portable SQL subset](#filters-and-the-portable-sql-subset) ·
[Deduplicate](#deduplicate) · [Quality](#quality) · [Audit](#audit) ·
[Target](#target) · [Result](#result) · [Stored results](#stored-results) ·
[Run log](#run-log) · [Engine differences](#engine-differences) · [Examples](#examples)

## CLI

```
<entrypoint> --job /path/to/job.yaml      # YAML or JSON file
<entrypoint> --job-json '{"version": 1, ...}'
```

Exactly one of `--job` / `--job-json`. Exit codes:

| code | meaning |
|------|---------|
| 0 | success |
| 1 | runtime failure: I/O, a column that does not exist, an unsupported cast, a SQL error, **or a quality gate that failed** |
| 2 | invalid job (unknown key, missing field, bad value, inconsistent options), detected before any I/O |

Logs go to stderr. The **last line of stdout** is always a single JSON object (see
[Result](#result)): `"status": "ok"` on success, `"failed"` when a quality gate stopped
the job, `"error"` for any other runtime failure, `"invalid"` for exit code 2.

## Job file

Every key, with its default. Only `version`, `source.path` and `target.path` are
required.

```yaml
version: 1                          # required, must be 1

source:
  path: s3://lake/bronze/sales/orders   # required: bronze dataset (directory)
  where: "ingest_date >= '2026-12-01'"  # optional: SQL predicate on bronze columns
  s3:                               # optional, only read for s3:// paths
    endpoint_url: http://minio:9000 # optional: MinIO, LocalStack, moto
    region: us-east-1               # optional, see "Credentials"
    allow_http: false               # optional, default false

transform:                          # optional, every step optional
  select: [OrderID, Customer, Amount]   # bronze names to keep, in this order (default: all)
  exclude: [DebugPayload]           # bronze names to drop (not together with select)
  rename: {OrderID: order_id}       # bronze name -> silver name
  snake_case: false                 # snake_case every column not in rename
  trim: false                       # true (every string column) | [columns]
  empty_to_null: false              # true | [columns]
  null_values: []                   # strings that mean NULL, e.g. ["N/A", "NULL", "-"]
  lowercase: []                     # [columns]
  uppercase: []                     # [columns]
  cast: {}                          # column -> type | {type: ..., options}
  defaults: {}                      # column -> value used when the value is NULL
  filters: []                       # SQL boolean expressions; keep rows where all are TRUE

deduplicate:                        # optional
  keys: [order_id]                  # required in the block
  order_by: [_ingested_at]          # optional, default [_ingested_at]
  keep: latest                      # optional: latest (default) | earliest

quality:                            # optional
  on_cast_error: fail               # fail (default) | drop | quarantine | null
  rules: []                         # see "Quality"
  max_rejected_rows: null           # optional: fail if more rows are rejected
  max_rejected_ratio: null          # optional: fail if rejected / rows_in is greater (0..1)
  quarantine:                       # required when any action is quarantine
    path: s3://lake/quarantine/sales/orders
    mode: append                    # append (default) | overwrite
  results:                          # optional: keep what every rule found, see "Stored results"
    path: s3://lake/quality/silver
    run_id: scheduled__2026-12-19   # optional: the caller's name for this run

audit:                              # optional
  processed_at: true                # add _silver_processed_at
  keep_lineage: true                # keep _ingested_at and _source from bronze
  record_hash: false                # add _record_hash
  record_hash_columns: null         # default: every business column

target:
  path: s3://lake/silver/sales/orders   # required
  mode: overwrite                   # overwrite (default) | overwrite_partitions | append | merge | error_if_exists
  merge_keys: null                  # merge only; default deduplicate.keys
  partition_by: []                  # hive-style col=value directories
  compression: snappy               # snappy (default) | zstd | gzip | none
  s3: {}                            # as source.s3; also used for the other paths the job writes

run_log:                            # optional: keep a record of each run, see "Run log"
  path: s3://lake/_runs/silver/sales/orders

engine_options:                     # optional: tuning that only one engine understands
  duckdb: {}                        # each engine validates its own entry strictly
  spark: {}                         # and ignores the entries of the other engines
  rust: {}
```

Rules that apply everywhere:

- **Unknown keys anywhere are an error** (exit 2), so typos never pass silently. The only
  exception is `engine_options`: an engine validates its own entry strictly and ignores
  the others. Each engine's README lists the options it accepts.
- `null` for an optional key means "not set" (the default).
- Types are checked: a list where a list is expected, a positive integer where a count is
  expected, a string for a path, etc. YAML `on`/`off`/`yes`/`no` are booleans in YAML 1.1;
  quote them (`"yes"`) when they are values (e.g. in `true_values`).
- **Column references**: `select`, `exclude` and `rename` keys use **bronze** names.
  Everything else (`rename` values and every later step) uses **silver** names, i.e. the
  names after renaming.
- Paths: a local path, a `file://` URI or `s3://bucket/prefix`. A trailing `/` is ignored.
  `source.path`, `target.path`, `quality.quarantine.path`, `quality.results.path` and
  `run_log.path` must be different locations, none inside another (exit 2).

### Credentials

Never in the job file. S3 uses the **AWS default credential chain** of each engine's
SDK: the env vars `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional
`AWS_SESSION_TOKEN` (local MinIO, CI), or web identity (`AWS_ROLE_ARN` +
`AWS_WEB_IDENTITY_TOKEN_FILE`, i.e. IRSA on EKS), or the instance/container role. No
static keys are needed in the cloud. Endpoint, region and plain-http come from the job or the environment, see below.

### S3 settings from the environment

For an `s3://` source or target, each `source.s3` / `target.s3` key the job leaves out (or the whole block) falls
back to the standard AWS variables, and a key set in the job always wins:

| Key | Fallback, in order | Default |
|---|---|---|
| `endpoint_url` | `AWS_ENDPOINT_URL_S3`, then `AWS_ENDPOINT_URL` | AWS S3 |
| `region` | `AWS_REGION`, then `AWS_DEFAULT_REGION` | `us-east-1` |
| `allow_http` | `AWS_ALLOW_HTTP` (`true` / `false`) | `false` |

Empty variables count as unset. An endpoint taken from the environment is validated like
a job value (a plain-http one needs `allow_http` or `AWS_ALLOW_HTTP=true`, exit 2).
Local paths ignore these variables. Credentials still come from the standard AWS chain.

### Pipeline

The steps always run in this order; a step that is not configured is skipped.

```mermaid
flowchart LR
  R[read bronze<br/>source.where] --> S[select / exclude<br/>rename / snake_case]
  S --> C[trim · null_values<br/>empty_to_null<br/>lowercase · uppercase]
  C --> T[cast<br/>flag cast failures]
  T --> D[defaults]
  D --> F[filters]
  F --> Q1[row rules<br/>+ cast failures]
  Q1 --> DD[deduplicate]
  DD --> Q2[unique rules]
  Q2 --> G[thresholds]
  G --> A[audit columns]
  A --> W[write target<br/>+ quarantine]
  W --> K[store results]
  G -. failed .-> K
```

1. **read** the bronze dataset; apply `source.where`.
2. **select / exclude**, then **rename**, then **snake_case**.
3. **clean** string columns: `trim`, then `null_values`, then `empty_to_null`, then
   `lowercase` / `uppercase`.
4. **cast** to the target types. A value that cannot be converted becomes NULL and the row
   is flagged with a cast failure for that column.
5. **defaults** fill NULLs (never a NULL that comes from a flagged cast failure, unless
   `on_cast_error: null`).
6. **filters**: keep rows where every expression is TRUE. A row flagged with a cast
   failure is never removed by a filter (it goes on to the quality step, so bad data is
   never dropped silently).
7. **row rules**: cast failures and every rule except `unique` are evaluated; each row
   gets its outcome (kept, warned, dropped, quarantined, or job failure).
8. **deduplicate** the surviving rows.
9. **unique rules** on the deduplicated rows.
10. **thresholds** (`max_rejected_rows`, `max_rejected_ratio`).
11. **audit** columns, then **write** the target and the quarantine.
12. **results** (`quality.results`): stored after the new files are written and before the
    old ones are deleted.

Nothing is written when the job fails at any step (exit 1), with one exception: a job that a
gate stopped (step 10, a `fail` rule included) still stores its results.

## Source

| key | type | default | meaning |
|-----|------|---------|---------|
| `path` | string | required | bronze dataset directory |
| `where` | string | none | SQL predicate (portable subset) on **bronze** column names, applied right after reading. Rows where it is not TRUE are not read (`rows_in` does not count them). Use it on partition columns to read one slice (Airflow templates such as `{{ ds }}` work) |
| `s3` | mapping | `{}` | `endpoint_url` (string), `region` (string), `allow_http` (bool, default false) |

The dataset is every file whose name ends in `.parquet` under `path`, recursively. Files
and directories whose name starts with `_` or `.` are ignored (Spark's `_SUCCESS`, temporary write prefixes).

- **Hive partitions**: directories named `col=value` add a column `col` whose values are
  **strings** (no type inference, so `01` stays `"01"`); cast them in `transform.cast`.
  `__HIVE_DEFAULT_PARTITION__` reads as NULL. Values are URL-decoded (`%2F` → `/`).
  Partition columns come after the file columns.
- **Schema**: the union of the files' schemas by column name. A column missing from a file
  is NULL for that file's rows; the same column with different types in different files
  is an error (exit 1). Column order: the columns of the first file (files sorted by
  their path relative to `source.path`), then the columns that only appear in later
  files, in alphabetical order.
- **Lineage**: bronze adds `_ingested_at` (timestamp) and `_source` (string). They are
  optional in the input.
- **Timestamps** of any unit or time zone are read as `timestamp(µs, UTC)`; timestamps
  without a time zone are taken as UTC.
- No Parquet file at all under `path`: exit 1 (`source path has no parquet files`). A
  dataset with files but 0 rows is fine.

## Transform

### select, exclude, rename, snake_case

| key | type | default | meaning |
|-----|------|---------|---------|
| `select` | list of bronze names | all | keep only these columns, in this order |
| `exclude` | list of bronze names | none | drop these columns; not together with `select` (exit 2) |
| `rename` | map bronze → silver | `{}` | explicit renames, applied after select/exclude |
| `snake_case` | bool | false | convert every column that is not a key of `rename` (and does not start with `_`) to snake_case |

`_ingested_at` and `_source` are controlled only by `audit.keep_lineage`: naming them in
`select`, `exclude` or `rename` is an error (exit 2). A column named in `select`,
`exclude` or `rename` that does not exist is an error (exit 1). Two columns ending up
with the same name is an error (exit 1).

**snake_case** algorithm (every engine implements exactly this):

1. Unicode NFKD, then drop every non-ASCII character (`Preço` → `Preco`).
2. Insert `_` between a lowercase letter or digit and an uppercase letter
   (`orderId` → `order_Id`), and between an uppercase run and an uppercase letter followed
   by a lowercase one (`HTTPStatus` → `HTTP_Status`).
3. Replace every run of characters other than `[A-Za-z0-9]` by `_`, strip leading and
   trailing `_`, lowercase.
4. An empty result is an error (exit 1).

| input | output |
|-------|--------|
| `OrderID` | `order_id` |
| `customerName` | `customer_name` |
| `HTTPStatusCode` | `http_status_code` |
| `Preço Unitário (R$)` | `preco_unitario_r` |
| `already_snake` | `already_snake` |
| `Address Line 2` | `address_line_2` |

### Cleaning: trim, null_values, empty_to_null, lowercase, uppercase

Apply to **string** columns only. `true` means every string business column (never
`_source`); a list names columns, and a non-string column in the list is an error
(exit 1). In this order:

| key | type | default | meaning |
|-----|------|---------|---------|
| `trim` | bool or list | false | remove leading and trailing whitespace: space, tab, `\n`, `\r`, `\v` (U+000B), `\f` (U+000C) and no-break space (U+00A0) |
| `null_values` | list of strings | `[]` | in **every** string business column, a value equal (case-sensitive, after trim) to one of these becomes NULL |
| `empty_to_null` | bool or list | false | `''` becomes NULL |
| `lowercase` | list | `[]` | Unicode lowercase |
| `uppercase` | list | `[]` | Unicode uppercase; a column in both lists is an error (exit 2) |

Casting a string to a number, boolean, date or timestamp always ignores surrounding
whitespace, whether `trim` is set or not.

### cast

`cast` maps a silver column name to a type, or to a mapping with `type` and options.
Columns not listed keep their bronze type. See [Types and casts](#types-and-casts).

```yaml
cast:
  order_id: bigint
  amount: "decimal(12,2)"
  price_brl: {type: "decimal(12,2)", decimal_separator: ",", thousands_separator: "."}
  ordered_at: {type: timestamp, format: "%d/%m/%Y %H:%M"}
  birth_date: {type: date, format: "%d/%m/%Y"}
  is_active: {type: boolean, true_values: ["S", "Sim"], false_values: ["N", "Não"]}
```

| option | for types | default | meaning |
|--------|-----------|---------|---------|
| `type` | all | required | `string`, `int`, `bigint`, `double`, `decimal(p,s)` (1 ≤ p ≤ 38, 0 ≤ s ≤ p), `boolean`, `date`, `timestamp`. Spaces inside `decimal( 12 , 2 )` are allowed; nothing else (no aliases) |
| `format` | `date`, `timestamp` | ISO grammar | strftime-style pattern, see below |
| `decimal_separator` | `int`, `bigint`, `double`, `decimal` | `.` | one character |
| `thousands_separator` | `int`, `bigint`, `double`, `decimal` | none | one character, removed before parsing; for `double`/`decimal` it must differ from `decimal_separator` (so `thousands_separator: "."` needs `decimal_separator: ","`) |
| `true_values` / `false_values` | `boolean` | see below | strings (compared case-insensitively after trimming); setting one replaces that default list |

An option on the wrong type is an error (exit 2).

### defaults

`defaults` maps a silver column to a scalar (string, number or boolean) that replaces
NULL. The value is converted to the column's type after the cast step using the
[cast rules](#types-and-casts) from string (dates and timestamps as ISO strings, e.g.
`"1970-01-01"`); a value that cannot be converted is an error (exit 1). A NULL produced
by a flagged cast failure is **not** filled (the row goes to the quality policy), except
with `on_cast_error: null`, where filling it is the point.

### filters

A list of SQL boolean expressions over silver column names, evaluated after casting and
defaults. A row is kept when **every** expression is TRUE; FALSE or NULL removes it.
Removed rows are counted in `rows_filtered` (they are intentional, not rejections). A row
flagged with a cast failure is never removed by a filter. See
[the portable SQL subset](#filters-and-the-portable-sql-subset).

## Types and casts

Silver types and their Parquet/Arrow representation (the same on every engine):

| type | Arrow / Parquet |
|------|-----------------|
| `string` | utf8 (`BYTE_ARRAY` UTF8) |
| `int` | int32 |
| `bigint` | int64 |
| `double` | float64 |
| `decimal(p,s)` | decimal128(p, s) |
| `boolean` | bool |
| `date` | date32 |
| `timestamp` | timestamp(µs, UTC) (`INT64` `TIMESTAMP(MICROS, isAdjustedToUTC=true)`) |

Columns that are not cast keep their bronze type (unsigned integers stay `uint8`..`uint64`),
except that every timestamp becomes `timestamp(µs, UTC)` (nanoseconds rounded to the
nearest microsecond) and every string a plain utf8 (no large/view strings). Every output column is
nullable, in silver and quarantine, whatever the bronze schema says.

### Cast failures

A cast **fails** when the input is not NULL and the rules below do not produce a value.
A failed value becomes NULL, the row is flagged `cast_failed:<column>`, and
`quality.on_cast_error` decides what happens: `fail` (default) stops the job, `drop` and
`quarantine` reject the row, `null` keeps the row with NULL (the failures are still
counted in the result). NULL input is never a failure.

### Rules, by source → target

The grammars below are applied to the string with surrounding whitespace removed;
`[0-9]` means ASCII digits only.

| target | from string | from other types |
|--------|-------------|------------------|
| `string` | unchanged | integers: decimal digits (`-42`); decimal: plain notation with exactly `s` fraction digits (`12.50`, `-0.50`); boolean: `true`/`false`; date: `YYYY-MM-DD`; timestamp: `YYYY-MM-DDTHH:MM:SS.ffffffZ`. **double/float: not supported** (exit 1; cast to `decimal(p,s)` first) |
| `int`, `bigint` | `^[+-]?[0-9]+$` (after removing `thousands_separator`), within range (int: −2³¹…2³¹−1, bigint: −2⁶³…2⁶³−1). `42.0`, `1e3`, `4 2` fail | integers: range-checked. double, float, decimal: must be integral (`42.0` ok, `42.5` fails) and within range. boolean: 1/0 |
| `double` | `^[+-]?([0-9]+(\.[0-9]*)?\|\.[0-9]+)([eE][+-]?[0-9]+)?$` (after applying the separators), parsed to the nearest double; a result that overflows to ±∞ fails. `NaN`, `inf`, `1,5` (without `decimal_separator: ","`) fail | numbers: nearest double. boolean: 1.0/0.0 |
| `decimal(p,s)` | `^[+-]?([0-9]+(\.[0-9]*)?\|\.[0-9]+)$` (no exponent), **rounded half away from zero** to `s` digits; fails if it needs more than `p − s` integer digits | integers, decimals: rounded half away from zero, overflow fails. double: rounded to `s` digits, overflow fails (see [differences](#engine-differences)). boolean: not supported |
| `boolean` | case-insensitive: true = `true`, `t`, `yes`, `y`, `1`; false = `false`, `f`, `no`, `n`, `0`; or `true_values` / `false_values`. Anything else fails | integers: 1 → true, 0 → false, other values fail |
| `date` | default: `^[0-9]{4}-[0-9]{2}-[0-9]{2}$` and a real calendar date (`2026-02-30` fails); or `format` | timestamp: its UTC date. Others: not supported |
| `timestamp` | default ISO grammar below, or `format`; the result is converted to UTC | date: midnight UTC. timestamp: same instant. Others: not supported |

"Not supported" is a runtime error (exit 1) naming the column and the two types, because
the source type is only known after reading.

**Default timestamp grammar** (no `format`): a date `YYYY-MM-DD`, optionally followed by
`T` or one space and `HH:MM`, optionally `:SS`, optionally `.` and 1–9 fraction digits,
optionally a zone `Z`, `±HH`, `±HHMM` or `±HH:MM`. Without a zone the value is UTC. More
than 6 fraction digits are truncated to microseconds. Hours 00–23, minutes and seconds
00–59 (no leap seconds); zone offsets up to ±18:00.

```
2026-12-19                    -> 2026-12-19T00:00:00.000000Z
2026-12-19 08:30              -> 2026-12-19T08:30:00.000000Z
2026-12-19T08:30:15.5Z        -> 2026-12-19T08:30:15.500000Z
2026-12-19T08:30:15-03:00     -> 2026-12-19T11:30:15.000000Z
2026-12-19 8:30               -> cast failure (hour needs two digits)
```

**`format`** patterns: these directives; every other character is literal (a `%`
followed by anything else is an error, exit 2):

| directive | matches | notes |
|-----------|---------|-------|
| `%Y` | 4 digits | year; **required** in every format |
| `%m` | 1–2 digits | month 1–12 (default 1) |
| `%d` | 1–2 digits | day (default 1), checked against the calendar |
| `%H` | 1–2 digits | hour 0–23 (default 0); timestamp only |
| `%M` | 1–2 digits | minute 0–59 (default 0); timestamp only |
| `%S` | 1–2 digits | second 0–59 (default 0); timestamp only |
| `%f` | 1–9 digits | fraction of a second, truncated to µs; timestamp only |
| `%z` | `Z`, `±HH`, `±HHMM`, `±HH:MM` | zone offset; timestamp only |
| `%%` | `%` | |

The whole (trimmed) value must match the pattern; each directive may appear once.
Example: `{type: timestamp, format: "%d/%m/%Y %H:%M"}` turns `19/12/2026 08:30` into
`2026-12-19T08:30:00.000000Z` and `31/02/2026 08:30` into a cast failure.

## Filters and the portable SQL subset

`source.where`, `transform.filters` and `expression` rules are SQL text that each engine
parses with its own SQL parser. Write them in this subset, which means the same thing on
DuckDB, Spark SQL and DataFusion:

- **Identifiers**: bare column names made of `[a-z0-9_]`, starting with a letter or `_`
  (snake_case). Names are matched exactly. No quoting (quoting differs between engines).
- **Literals**: `'single-quoted strings'` (`''` for a quote), integers, decimals
  (`12.5`), `TRUE`, `FALSE`, `NULL`, `DATE '2026-12-19'`,
  `TIMESTAMP '2026-12-19 08:30:00'` (UTC).
- **Operators**: `=`, `<>`, `<`, `<=`, `>`, `>=`, `AND`, `OR`, `NOT`, `IS [NOT] NULL`,
  `[NOT] IN (...)`, `[NOT] BETWEEN ... AND ...`, `[NOT] LIKE` (with `%` and `_`), `+`,
  `-`, `*`, `||` (string concatenation), parentheses.
- **Functions**: `lower`, `upper`, `trim`, `length` (characters), `substring(s, start,
  len)` (1-based), `coalesce`, `abs`, `round(x, n)`, `CAST(x AS <type>)` with the SQL
  names `VARCHAR`, `INT`, `BIGINT`, `DOUBLE`, `DECIMAL(p,s)`, `BOOLEAN`, `DATE`,
  `TIMESTAMP`, and `CASE WHEN ... THEN ... ELSE ... END`.
- **Not portable**, do not use: `/` (integer division differs; multiply instead or
  `CAST(x AS DOUBLE)` first), `%`, regex operators, `ILIKE`, double-quoted or
  back-quoted identifiers, engine-specific functions, date arithmetic with intervals,
  `CAST` of strings (use `transform.cast`, whose rules are defined here), subqueries.

Anything outside the subset may work on one engine and fail or differ on another. A SQL
error is a runtime error (exit 1).

## Deduplicate

| key | type | default | meaning |
|-----|------|---------|---------|
| `keys` | non-empty list of silver names | required | business key; one row is kept per distinct key |
| `order_by` | non-empty list of column names | `[_ingested_at]` | the kept row is the one with the greatest (`latest`) or smallest (`earliest`) values, compared column by column in this order |
| `keep` | `latest` \| `earliest` | `latest` | |

- NULL is the smallest value when ordering (so `latest` never prefers a NULL `updated_at`).
- NULLs in `keys` are values like any other: rows whose key is NULL form one group.
- **Ties** (same values in every `order_by` column) are broken by comparing the remaining
  output columns in output order, with the same direction, so the result is deterministic
  and the same on every engine. Rows that are entirely identical are interchangeable.
- Runs after the row rules, so a key keeps its latest **valid** row. Removed rows are
  counted in `rows_deduplicated`.
- A column in `keys` or `order_by` that does not exist is an error (exit 1); in particular
  the default `_ingested_at` must exist (or set `order_by`).

## Quality

```yaml
quality:
  on_cast_error: quarantine
  rules:
    - {type: not_null, columns: [order_id, customer_id], action: quarantine}
    - {type: unique, columns: [order_id], action: fail}
    - {type: accepted_values, column: status, values: [new, paid, shipped, cancelled], action: drop}
    - {type: range, column: amount, min: 0, max: 100000, action: quarantine}
    - {type: range, column: ordered_at, min: "2020-01-01", inclusive: true, action: warn}
    - {type: regex, column: email, pattern: '^[^@ ]+@[^@ ]+\.[a-z]{2,}$', action: quarantine}
    - {type: expression, name: shipped_after_order, expression: "shipped_at >= ordered_at", action: warn}
  max_rejected_ratio: 0.05
  quarantine: {path: s3://lake/quarantine/sales/orders, mode: append}
  results: {path: s3://lake/quality/silver, run_id: scheduled__2026-12-19}
```

### Rules

Every rule has `type` (required), `action` (optional, default `fail`) and `name`
(optional, required for `expression`). The default name, used in the result and in
`_rejection_reason`, is `<type>:<columns joined by ",">` (e.g. `not_null:order_id`,
`unique:order_id,line`). Names must be unique within the job (exit 2). Every rule
except `not_null` **passes on NULL** (as SQL `CHECK` does); combine with `not_null`.

| type | keys | a row violates the rule when |
|------|------|------------------------------|
| `not_null` | `columns` (non-empty list) | any of the columns is NULL (one rule per column is reported separately as `not_null:<column>`, unless `name` is set) |
| `unique` | `columns` (non-empty list) | another row of the deduplicated output has the same values in all `columns` (rows with a NULL in any of them are ignored). **All** rows of a duplicated group violate it |
| `accepted_values` | `column`, `values` (non-empty list of scalars) | the value is not in `values` (compared after converting `values` to the column type; strings are case-sensitive) |
| `range` | `column`, `min` and/or `max` (scalar; dates/timestamps as ISO strings), `inclusive` (bool, default true) | value < `min` or value > `max` (`<=`/`>=` when `inclusive: false`) |
| `regex` | `column` (string column), `pattern` | the value does **not** contain a match of `pattern` (search semantics: anchor with `^…$` for a full match) |
| `expression` | `name`, `expression` (portable SQL) | the expression is FALSE (NULL passes) |

Note: for `not_null` with several columns and no `name`, each column is its own rule
(`not_null:a`, `not_null:b`) in the result.

**Regex patterns** must use the common subset of RE2 (DuckDB), `java.util.regex` (Spark)
and Rust `regex` (DataFusion): literals, `.`, classes `[...]`, `[^...]`, `|`, groups,
`?`, `*`, `+`, `{n,m}`, `^`, `$`. No look-around or back-references. Write `[0-9]` and
`[A-Za-z]`: `\d` and `\w` are Unicode-aware in Rust but ASCII in Java and RE2.

### Actions

| action | effect on a violating row | counted in |
|--------|---------------------------|------------|
| `fail` | the row stays in the flow (like `warn`) so that every rule, `unique` included, is evaluated and reported; then the job stops with exit 1 and no data is written | the result's `quality` |
| `quarantine` | removed from the output, written to `quality.quarantine.path` | `rows_rejected`, `rows_quarantined` |
| `drop` | removed from the output, written nowhere | `rows_rejected` |
| `warn` | kept | the result's `quality` |

`on_cast_error` accepts `fail`, `drop`, `quarantine` and `null` (keep the row, value NULL);
cast failures are reported as rules named `cast_failed:<column>`.

When a row violates several rules, the most severe action wins:
`fail` > `quarantine` > `drop` > `warn`. Cast failures and row rules are evaluated
together (step 7); `unique` rules after deduplication (step 9) on the rows that are still
in the output.

### Thresholds

| key | type | meaning |
|-----|------|---------|
| `max_rejected_rows` | integer ≥ 0 | the job fails (exit 1) when `rows_rejected` is greater |
| `max_rejected_ratio` | number 0..1 | the job fails (exit 1) when `rows_rejected / rows_in` is greater (0 when `rows_in` is 0) |

### Quarantine

| key | type | default | meaning |
|-----|------|---------|---------|
| `path` | string | required if any action (or `on_cast_error`) is `quarantine` | where rejected rows go |
| `mode` | `append` \| `overwrite` | `append` | `overwrite` replaces the previous run's quarantine files, also when this run quarantines nothing |

A quarantine row has the silver output columns (typed; a failed cast is NULL there),
including the audit columns, plus **`_rejection_reason`** (string): the names of every
rule the row violated, joined by `"; "`: cast failures first (in output column order),
then the row rules in declaration order, then the `unique` rules in declaration order
(warn rules included). Example:
`cast_failed:amount; not_null:customer_id`. The quarantine is never partitioned, uses
`target.compression` and `target.s3`, and follows the file naming below. Files are only
written when there is at least one quarantined row.

### Keeping the results

`quality.results` keeps what every rule found in every run, so that a `warn` is more than a
line in a log and a table can be compared with its past. The file is described in
[Stored results](#stored-results).

| key | type | default | meaning |
|-----|------|---------|---------|
| `path` | string | required in the block | directory that keeps the results; every job can use the same one |
| `run_id` | string | a new id in each process | the caller's name for the run, the same for each attempt: a retry replaces the result of the attempt before it. In Airflow: `"{{ run_id }}"` |

## Audit

| key | type | default | meaning |
|-----|------|---------|---------|
| `processed_at` | bool | true | add `_silver_processed_at`: timestamp(µs, UTC), the same value for every row of the run (the run's start time) |
| `keep_lineage` | bool | true | keep bronze's `_ingested_at` and `_source` when present |
| `record_hash` | bool | false | add `_record_hash` |
| `record_hash_columns` | list | every business column | columns hashed, in this order; only with `record_hash: true` |

**Output column order**: business columns (the `select` order, else the bronze order;
bronze partition columns last), then `_ingested_at`, `_source`, `_silver_processed_at`,
`_record_hash`. Business columns are every column except those four.

**`_record_hash`** is the lowercase hex SHA-256 of the UTF-8 string made of the
canonical text of each hashed column, joined by U+001F (unit separator); NULL is U+001E.
Column names are not part of the hash. Canonical text, identical on every engine:

| type | canonical text |
|------|----------------|
| string | the value |
| integers | decimal digits, `-` sign |
| decimal | plain notation, exactly `s` fraction digits (`12.50`) |
| boolean | `true` / `false` |
| date | `YYYY-MM-DD` |
| timestamp | `YYYY-MM-DDTHH:MM:SS.ffffffZ` (UTC) |
| double / float | the first of 15, 16 or 17 significant digits, correctly rounded (C `%.14e` / `%.15e` / `%.16e`), that parses back to the same double, trailing zeros removed, in normalised scientific notation (for normal doubles this is the shortest round-trip text; subnormals can be longer: `5e-324` → `4.94065645841247e-324`, `1e-310` → `9.99999999999997e-311`): `<d>[.<digits>]e<exp>`: `0.1` → `1e-1`, `150.0` → `1.5e2`, `-0.0` and `0.0` → `0e0`, `NaN`, `Infinity`, `-Infinity`. Floats are widened to double first |
| binary | lowercase hex |

Other types (lists, structs, maps) cannot be hashed (exit 1). Use the hash to detect
changed rows between runs (`old._record_hash <> new._record_hash`).

## Target

| key | type | default | meaning |
|-----|------|---------|---------|
| `path` | string | required | silver dataset |
| `mode` | enum | `overwrite` | see below |
| `merge_keys` | non-empty list | `deduplicate.keys` | `merge` only (exit 2 elsewhere); exit 2 when neither is set |
| `partition_by` | list of silver names | `[]` | hive-style `col=value` directories; columns must be `string`, `int`, `bigint`, `date` or `boolean` (exit 1 otherwise) |
| `compression` | enum | `snappy` | `snappy`, `zstd`, `gzip`, `none` |
| `s3` | mapping | `{}` | as `source.s3` |

### Modes

- **overwrite**: after a successful run, `target.path` holds only this run's files. New
  files are written first; the previous files are deleted only after every new file is
  written, so a failed run never leaves a half-replaced dataset (readers that list the
  directory during the short swap may see both).
- **overwrite_partitions**: requires `partition_by` (exit 2). Like overwrite, but only the
  partitions that receive rows in this run are replaced; other partitions are untouched.
- **append**: add new files with unique names; never touch existing files.
- **error_if_exists**: fail (exit 1) if `target.path` already holds any file.
- **merge**: upsert into the existing silver dataset by `merge_keys`. The union of the
  existing rows and this run's rows is deduplicated by `merge_keys` with the
  `deduplicate.order_by` / `keep` rules (default `_ingested_at`, latest); when the
  `order_by` values are equal the **incoming** row wins. The result replaces the dataset with the overwrite
  procedure. Existing rows keep their `_silver_processed_at`. The existing dataset must
  have the same column names (any order) and types as this run's output, else exit 1;
  when the target does not exist yet, merge behaves as overwrite.

  **Cost**: plain Parquet cannot update in place, so every merge **reads and rewrites the
  whole silver dataset** (O(dataset), not O(batch)), also with `partition_by`. That is
  fine for small and medium tables loaded daily; for large or hot tables (frequent
  updates, deletes, CDC) use the CDC pipeline in `cdc/`, which applies changes to a table
  format (Delta/Iceberg/Hudi) instead.

### Files

- Names: `part-<5-digit index>-<run uuid>.parquet`, under `col=value/` directories when
  partitioned; the index counts from `00000` within the run. Engines may leave marker
  files that start with `_` (e.g. `_SUCCESS`), which readers ignore.
- **Partition values** are written as their canonical text (see `_record_hash`), NULL and
  the empty string as `__HIVE_DEFAULT_PARTITION__` (both read back as NULL), and these characters percent-encoded (`%XX`, uppercase
  hex): control characters, `"`, `#`, `%`, `'`, `*`, `/`, `:`, `=`, `?`, `\`, `{`, `[`,
  `]`, `^`, U+007F. Partition columns are not stored inside the files.
- **0 rows**: overwrite and error_if_exists (unpartitioned) write one file with the schema and 0 rows;
  partitioned, nothing is written (and overwrite removes the old files). append and
  merge with 0 incoming rows write nothing.

## Result

The last line of stdout, a single JSON object. On success:

```json
{"status": "ok", "engine": "duckdb", "layer": "silver", "mode": "overwrite",
 "rows_in": 1000, "rows_filtered": 10, "rows_deduplicated": 25, "rows_rejected": 7,
 "rows_quarantined": 4, "rows_out": 958, "rows_total": 958,
 "quality": [
   {"rule": "cast_failed:amount", "action": "quarantine", "violations": 3},
   {"rule": "not_null:customer_id", "action": "quarantine", "violations": 1},
   {"rule": "accepted_values:status", "action": "drop", "violations": 3},
   {"rule": "unique:email", "action": "warn", "violations": 2}],
 "source": "s3://lake/bronze/sales/orders",
 "target": "s3://lake/silver/sales/orders",
 "files": ["part-00000-<uuid>.parquet"],
 "quarantine": {"path": "s3://lake/quarantine/sales/orders", "files": ["part-00000-<uuid>.parquet"]},
 "started_at": "2026-12-19T22:17:32Z", "finished_at": "2026-12-19T22:17:35Z",
 "run_id": "<uuid>", "processed_at": "2026-12-19T22:17:32.123456Z",
 "columns": [{"name": "order_id", "type": "bigint", "source": "OrderID"},
             {"name": "_silver_processed_at", "type": "timestamp", "source": null}]}
```

| key | meaning |
|-----|---------|
| `rows_in` | rows read (after `source.where`) |
| `rows_filtered` | removed by `transform.filters` |
| `rows_deduplicated` | removed by `deduplicate` |
| `rows_rejected` | removed by quality (`drop` + `quarantine`), cast failures included |
| `rows_quarantined` | the part of `rows_rejected` written to the quarantine |
| `rows_out` | rows of this run in the output. **Always** `rows_in = rows_filtered + rows_deduplicated + rows_rejected + rows_out` |
| `rows_total` | rows in the target after the run when known without an extra read (overwrite, merge), else `null` |
| `quality` | one entry per cast-checked column and per rule, in evaluation order (casts, row rules, unique rules), with `violations` (rows violating it, before actions; `warn` rows included). Cast entries are listed only for columns in `transform.cast`; their `action` is `on_cast_error` |
| `files` | files written, relative to `target.path` (merge and overwrite: the whole new dataset) |
| `quarantine` | `null` when no quarantine is configured |
| `run_id` | the uuid in the file names of this run: one per process, so each retry has its own. It is not `quality.results.run_id`, which is the caller's name for the run, the same for each attempt |
| `processed_at` | the exact `_silver_processed_at` of this run, `YYYY-MM-DDTHH:MM:SS.ffffffZ`; `null` when `audit.processed_at` is false |
| `columns` | every output column in order, partition columns included: `name`, `type` as written, and `source`, the **bronze** name of the column it comes from (`null` for `_silver_processed_at` and `_record_hash`). A `type` is one of the [silver types](#types-and-casts) or, for a column that is not cast, `tinyint`, `smallint`, `utinyint`, `usmallint`, `uint`, `ubigint`, `float`, `binary` or `other` |

On failure the line has `status` (`failed` for a quality gate, `error` for other runtime
failures, `invalid` for exit 2), `engine`, `layer`, `error` (message), `run_id`,
`started_at` and `finished_at` unless the job is `invalid`, and, for `failed`, the row counts known
so far and `quality`:

```json
{"status": "failed", "engine": "spark", "layer": "silver", "run_id": "<uuid>",
 "started_at": "2026-12-19T22:17:32Z", "finished_at": "2026-12-19T22:17:35Z",
 "error": "quality gate failed: not_null:order_id (action fail): 2 violations",
 "rows_in": 1000, "quality": [{"rule": "not_null:order_id", "action": "fail", "violations": 2}]}
```

## Stored results

With `quality.results`, a run writes one small Parquet file to `quality.results.path`, with one
row for each entry of the result line's `quality`: every cast-checked column and every rule,
also those without violations. The directory is one table, and one query reads it:
`SELECT * FROM read_parquet('<path>/*.parquet')`.

| column | type | value |
|--------|------|-------|
| `run_id` | string | `quality.results.run_id`, else the run's own uuid |
| `started_at` | timestamp | start of the run, the value of `_silver_processed_at` |
| `engine` | string | `duckdb`, `spark` or `rust`; `dbt` for the checks on live tables |
| `target` | string | `target.path`, as in the result line: which table this is about |
| `status` | string | `ok`, or `failed` when a gate stopped the job |
| `error` | string | the gate's message when `failed`, else NULL |
| `rule`, `action`, `violations` | string, string, bigint | the entry of `quality` |
| `rows_in`, `rows_filtered`, `rows_deduplicated`, `rows_rejected`, `rows_quarantined`, `rows_out` | bigint | the row counts of the result line. They belong to the run and repeat on each of its rows: do not sum them over rules |

- **File name**: `result-<hash>.parquet`, where the hash is the first 32 hex digits of the SHA-256
  of `target` + U+001F + `run_id`. So runs never overwrite each other, jobs that share the
  directory and the `run_id` (the tasks of one DAG run) do not collide, and a retry, which has
  the same `run_id`, replaces its file instead of counting twice.
- **What is kept is what the rules decided.** A run that stops with status `error` or `invalid` has no
  verdict and stores nothing, so it does not replace the result of an earlier attempt either.
  A job without casts and rules has no entry in `quality` and stores nothing.
- **When the result cannot be stored**, a job that passed its gates fails like on any other write
  error: status `error`, exit 1, its new files deleted, the old ones untouched, so it can be
  retried in every mode. A result that is lost quietly would be the problem this block solves.
  A job that a gate stopped keeps status `failed` and its message, which then ends with
  `; its result could not be stored: <reason>`.
- The file uses `target.s3` and `target.compression`. The result line does not change.
- Gold jobs store results with the same columns and file names, in a directory of their own
  ([what differs](GOLD_JOB_SPEC.md#stored-results)): change both specs together.
- The nightly checks on live tables ([quality/](../quality/README.md)) write the same columns and file names, with `engine`
  `dbt` and empty row counts, to `<lake>/quality/live`. They have a copy of the columns: change it too.
- To know which run of a job made a result, see [Run log](#run-log): both keep the same
  `quality.results.run_id`.

## Run log

The result line is lost with the task log. With `run_log`, the same block as in the
[bronze spec](BRONZE_JOB_SPEC.md#run-log), a run also writes `<run_log.path>/<run_id>.json`:

```json
{"job": {"version": 1, "...": "..."}, "result": {"status": "ok", "run_id": "<uuid>", "...": "..."}}
```

- `job` is the job as it was given. It holds no password, because the job file never does.
- `result` is the result line without `files` and `quarantine.files`: the folder of a hive partition
  holds a value of a row, and records are kept longer than data.
- A run writes its record when it ends with status `ok` or `failed`, like its stored results. With status
  `error` or `invalid` it writes none: the error text of an engine can quote a row.
- It is written last. If only this write fails, the engine logs a warning and the outcome of the
  run does not change.
- `run_log.path` is on the same kind of storage (S3 or local) as `target.path`, whose `s3` settings it
  uses. Otherwise: exit 2.
- Each run has its own file and nothing deletes them. A pipeline puts Airflow's `{{ ts_nodash }}` in
  the path to say which DAG run a record belongs to.
- An image built before this block existed refuses it as an unknown key (exit 2): deploy the images
  first, then use it in a pipeline.

[Stored results](#stored-results) and the run log answer different questions and share nothing but
the run: the first is a table of what the rules found, one row per rule, where a retry replaces its
file; the second says which job wrote which files and columns, one record per attempt. They join on
the `quality.results.run_id` inside `job`. What the records are for: [lineage/](../lineage/README.md).

## Engine differences

The conformance suite [`processors/silver_conformance/`](silver_conformance/) runs the same jobs on
DuckDB, Spark and Rust silver and compares each with reviewed golden files. What is known to differ:

| area | difference | how to avoid it |
|------|------------|-----------------|
| double → `decimal(p,s)` | values whose binary double sits on a rounding half (e.g. `1.005`, stored as 1.00499999…) round to `1.01` on Spark (shortest decimal digits first) and `1.00` on DuckDB/DataFusion (binary value) | keep decimals as strings or decimals in bronze, or cast to `double` |
| regex rules | each engine's regex library (see [Rules](#rules)) | use the documented subset |
| SQL outside the subset | anything | use the subset |
| `lowercase` / `uppercase` | special Unicode cases (e.g. `ß`, Turkish dotted I) can differ | ASCII and common accented letters are identical |
| file count and row order | engines split files differently and do not guarantee row order | never rely on file names or order; sort when reading |
| Parquet physical encodings | e.g. decimal as INT64 vs FIXED_LEN_BYTE_ARRAY | logical types (the table above) are identical |

## Examples

### Minimal: rename to snake_case, trim, type

```yaml
version: 1
source: {path: /lake/bronze/crm/customers}
transform:
  snake_case: true
  trim: true
  empty_to_null: true
  cast: {customer_id: bigint, signup_date: date, is_vip: boolean}
target: {path: /lake/silver/crm/customers}
```

### Full: orders from a Brazilian ERP, merged daily into S3

```yaml
version: 1
source:
  path: s3://lake/bronze/erp/orders
  where: "ingest_date = '2026-12-19'"
  s3: {endpoint_url: "http://minio:9000", allow_http: true}
transform:
  exclude: [RawPayload]
  rename: {NumPedido: order_id, VlrTotal: amount, DtPedido: ordered_at}
  snake_case: true
  trim: true
  null_values: ["N/A", "NULL", "-"]
  empty_to_null: true
  lowercase: [email]
  uppercase: [uf]
  cast:
    order_id: bigint
    amount: {type: "decimal(12,2)", decimal_separator: ",", thousands_separator: "."}
    ordered_at: {type: timestamp, format: "%d/%m/%Y %H:%M:%S"}
    is_paid: {type: boolean, true_values: ["S"], false_values: ["N"]}
  defaults: {status: unknown}
  filters: ["status <> 'test'"]
deduplicate: {keys: [order_id], order_by: [ordered_at, _ingested_at]}
quality:
  on_cast_error: quarantine
  rules:
    - {type: not_null, columns: [order_id, ordered_at], action: quarantine}
    - {type: accepted_values, column: uf, values: [SP, RJ, MG, RS, PR, SC, BA], action: warn}
    - {type: range, column: amount, min: 0, action: quarantine}
    - {type: unique, columns: [order_id], action: fail}
  max_rejected_ratio: 0.02
  quarantine: {path: s3://lake/quarantine/erp/orders}
audit: {record_hash: true}
target:
  path: s3://lake/silver/erp/orders
  mode: merge
  partition_by: [uf]
  compression: zstd
  s3: {endpoint_url: "http://minio:9000", allow_http: true}
engine_options:
  spark: {shuffle_partitions: 16}
  duckdb: {threads: 4, memory_limit: 2GB}
  rust: {target_partitions: 4}
```

### Airflow: bronze then silver

```yaml
tasks:
  - task_id: bronze_orders
    operator: kubernetes_pod
    image: duckdb-bronze:latest
    arguments: ["--job-json", '{"version": 1, "source": {...}, "target": {"path": "s3://lake/bronze/erp/orders"}}']
    secrets:
      - {secret: erp-db, key: password, env: SOURCE_DB_PASSWORD}
  - task_id: silver_orders
    operator: kubernetes_pod
    upstream: bronze_orders
    image: duckdb-silver:latest
    arguments: ["--job", "/jobs/erp/orders.yaml"]
    volumes:
      - {name: jobs, mount_path: /jobs, pvc: silver-jobs, read_only: true}
```

On EKS the pods get S3 access from their service account (IRSA); with MinIO add the
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` secrets as in the bronze example.
