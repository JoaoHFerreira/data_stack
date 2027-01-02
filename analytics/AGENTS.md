# AGENTS.md: analytics/

For AI coding agents. Human docs: [README.md](README.md).

## Layout

```
analytics/
├── tables/<layer>/<domain>/<table>.yaml    # what a table and its columns mean, for gold and silver
├── metrics/<domain>/<name>.yaml            # one number that people share: table, formula, splits, rule
├── apis/<domain>/<name>.yaml               # what an application may ask; format, check and program: ../api
├── dashboards/<domain>/<dashboard>.yaml    # a Metabase dashboard: filter, cards with SQL, place and look
├── jobs/
│   ├── register_tables.py       # makes Trino equal to tables/; run by the chart trino
│   ├── publish_dashboards.py    # makes Metabase equal to dashboards/; run by the chart metabase
│   └── check_columns.py         # the columns nobody described; run by the DAG, from the chart pipeline-runtime
├── tools/                       # for people and CI, in no chart or image
│   ├── check_tables.py          # the mistakes in tables/
│   └── check_metrics.py         # the mistakes in metrics/
└── tests/
    ├── lake.py                  # the definitions as the charts pass them to the jobs
    ├── unit/                    # also: the charts hold links to these files (test_chart_files.py)
    └── integration/             # Trino and Metabase in Docker; cdc_table.py writes a Delta table and runs in the environment of cdc/applier
```

## Commands

```bash
make -C analytics check-tables              # mistakes in tables/, one line each; ARGS=--json
make -C analytics check-metrics             # the same for metrics/
make -C analytics lint test-unit            # both checks, then the jobs without Trino and Metabase
make -C analytics test-integration          # the jobs against both in Docker, with the image and settings of their charts
cd analytics && uv run pytest tests/integration/test_check_columns.py   # only the column check: no Docker, seconds
make -C processors/duckdb/gold test-unit    # the definitions against what the gold jobs write
make -C portal test-unit                    # the definitions against the pipelines: tables, keys, personal columns
make -C e2e test-unit                       # the comparison that the end-to-end test does in the lake
```

## Invariants

1. The path of a definition is the path of its files in the lake: `tables/<layer>/<domain>/<table>.yaml`.
   The SQL name comes from it, `<layer>_<domain>.<table>`. Saved questions use that name: renaming is a breaking change.
2. A definition names no query engine and no location: the same file has to serve every engine and bucket.
3. Descriptions summarise [docs/business-rules.md](../docs/business-rules.md) and never add a rule.
4. `columns` is a list in block style, one key per line. In `{name: a, description: b, c}` YAML cuts the
   description at the comma without an error.
5. A column about a person has `personal: true`. If in doubt, mark it: the owner of the data removes a mark. Removing the last mark of
   a silver table opens it for everybody who can use SQL (`register_tables.py`), unless it is `live`.
   Gold tables have no such column.
6. `jobs/` runs from ConfigMaps. `register_tables.py` and `publish_dashboards.py` use the standard library only: their image is a plain Python.
   `check_columns.py` may use what `duckdb-silver` has (pyarrow, yaml), because it runs in that image. The
   charts hold links to them, never copies (`tests/unit/test_chart_files.py`).
7. The registration only creates and drops tables, which are metadata. It never writes or deletes a file of the lake.
8. It makes Trino equal to Git, also by dropping. Do not add a table by hand: the next deployment removes it.
9. The [portal](../portal/README.md) and other programs find the dashboards of a table by the names after `FROM` and `JOIN`
   ([how](README.md#which-dashboards-use-a-table)): no `WITH` in a card, and tables always as `<layer>_<domain>.<table>`.
10. The publishing works in one collection of Metabase, *From Git*, and never touches another. It finds things by name, so
   a name is used once, and renaming a card makes a new one and removes the old one.
11. A card on money has `WHERE currency = {{currency}}`, and reads only gold (`tests/unit/test_publish_dashboards.py`).
12. The column check reports and does not decide. A finding keeps exit code 0; only `--stop` changes that, and it is off
   until the owner decides. Without a record of a good run the answer is `unknown`, never "no new columns".
13. The report's format is a contract with its readers ([README.md](README.md#the-report)): add keys, do not change them.

14. `tools/check_tables.py` checks the form of a definition, never its meaning. It takes the types, column names and paths
    from `jobs/register_tables.py`, and the owners from the pipelines: do not write them a second time. It refuses all that
    the portal's `_check_definition` refuses, and more; the portal keeps its own check, which only asks whether a file can
    be shown. A new key of the format goes into the checker, the portal and
    `processors/duckdb/gold/tests/unit/test_table_definitions.py` together.

15. A table that CDC keeps up to date has `live: true`, because its files are Delta. The chart `trino` leaves it out, and
    `register_tables.py` refuses it: keep both. A forgotten mark is found three times: `check_tables.py` (by the column
    `_cdc_op`), `tests/unit/test_live_tables.py` (by the jobs of the chart `cdc-applier`) and the catalog of the portal.
16. `tests/unit/test_live_tables.py` compares the live tables with the source tables of `oltp_simulator/`, in names, types and
    order. It fails when a column that sounds personal is not marked. `NOT_PERSONAL` there has the exceptions, each with its
    reason: a new one needs the owner. The two tables of one source name each other, with the titles of the portal.
    A live table of MySQL that can keep rows after a cascaded delete says so; a second one makes a test fail, because only one was accepted.
17. A metric reads one gold table and only adds up: `sum()`, and shares of sums. `tools/check_metrics.py` has the list of what a
    formula may contain (`PARTS`); a wider list needs a reason why the number stays right for every split.
18. The portal runs `tools/check_tables.py` alone, in a copy with few packages. So it must not import `check_metrics.py` or
    `sqlglot`; the other way round is fine.
19. `metric(name)` in a card is found by one regular expression in `jobs/publish_dashboards.py`, and by the same one in
    `lineage/src/stack_lineage/dashboards.py`: a test here compares the two. How a card may split a number is only in
    `tools/check_metrics.py`, because the job has no SQL parser. Everything that reads the SQL of a card for its columns needs
    the metrics too. The names after `FROM` are readable without them.

## How to

- **Add a metric**: only with the owner's yes. The rule comes first, in docs/business-rules.md, then the file in `metrics/`. A card
  then says `metric(name)`; a test refuses a copy of the formula (`tests/unit/test_check_metrics.py`).
- **Add a live table**, or a column to a table that CDC copies: describe it in the same pull request as the change in the source
  or in the chart `cdc-applier`. The type is the one that `cdc/applier/src/cdc_applier/schema.py` writes, so an unsigned
  `BIGINT` of MySQL is `decimal(20,0)`, and a `TINYINT(1)` an integer.
- **Act on a new column**: describe it, or leave it out of the job; the table in
  [README.md](README.md#columns-that-nobody-described) says which. If you mark a column `personal` whose name has no
  word of `PERSONAL_WORDS`, a unit test asks you to add the word. The list of the portal needs it too
  (`portal/server/src/portal_server/connections/oltp.py`; an integration test there says so).
- **Add a silver table**: [the recipe](../docs/recipes/add-a-table.md). **Change one**: with the job, in the same pull request; the
  end-to-end test in CI compares the columns with the real files.
- **Add a gold table**: [the recipe](../docs/recipes/add-a-gold-table.md). **Change one**: with the query, in the same pull request. The
  test says which column differs.
- **Change a dashboard**: edit the YAML. For the look, change the card in a local Metabase, read its
  `visualization_settings` through `GET /api/card/<id>`, and copy them. A dashboard is 24 wide. Then look at it in a
  browser: the tests check numbers, not the look. The keys of a card are those that `_card` and `_placed` in
  `jobs/publish_dashboards.py` read; one it does not read is ignored without an error. The look that several cards
  share is written once, with a YAML anchor.
- **Support a new column type**: add it to `TYPE_NAMES` in `jobs/register_tables.py`, and check how `SHOW CREATE TABLE`
  prints it. The checker knows it then too.

## Decisions and gotchas

- A column that a bronze or silver job leaves out has no definition. That opened `silver/commerce/shipment_events` for SQL on 2026-12-28: its two personal columns are
  gone. `orders` stays closed because of `customer_id`. The connectors of the live tables leave out what
  nothing uses (`column.exclude.list`); what is left about a person is marked.
- The job compares the statement it would send with the answer of `SHOW CREATE TABLE`. If a new Trino version prints
  something differently, every table is "replaced" at each run: harmless, and the integration test fails.
- A table is replaced, not altered. `ALTER TABLE` cannot change a type or the order of columns, and with metadata only
  there is nothing to lose. A query that starts in between fails.
- The definitions are checked against the files by reading every column, not by comparing types: what matters is
  whether Trino can read them.
- The column check reads run records, not files: they hold what each run wrote, also when the next one replaced it, and
  no engine had to change. `columns[].source` of the silver record says which bronze column a silver one comes from, so
  the rules of `rename` and `snake_case` are not repeated here.
- It is a step of the pipeline, not a command of `lineage/`, because a new column goes unnoticed as long as somebody has
  to remember to look. `lineage/` has no image, and the check needs little of it: the two share the format of the record.
- It reads the Delta log itself (the last `metaData` entry), because `duckdb-silver` has no Delta library. The
  integration test lets the sink of `cdc-applier` write the table, with and without a checkpoint. CI does not start it for
  a change in `cdc/`, because that would start the cluster test too: run it after an update of `deltalake`.
- Averages and percentiles of gold rows are not averaged again on a dashboard. A share is calculated from its two sums.
- A query that fails gives HTTP 202 in Metabase 0.56 and 400 in 0.66, so the job reads both.
- Product names are not unique, and empty when the product is not in silver yet: a card on products groups by the code
  or the id too, and shows it in the label.
- A wrong file is refused before anything is sent: `check_dashboards` makes the same bodies as the publishing, so a
  new key of the format is checked by itself.
- The dashboard becomes the home page at the first start only. Later it is the administrator's choice.
- The integration test uses the host's network, so that Trino reaches the S3 of the machine on `127.0.0.1`. Trino is told to call
  itself there too: left alone it can pick the address of another container's network, and hangs when that one is removed.
- `tests/integration/test_portal_user.py` is here because this folder starts Trino with the files of the chart: it proves the
  rights and the limits of the users `portal` and `data-api`. The portal tests its own part in `portal/server/integration/test_trino.py`.
  Two queries start at their own speed: wait for both before you compare their states. Waiting for one made two nightly runs red.
