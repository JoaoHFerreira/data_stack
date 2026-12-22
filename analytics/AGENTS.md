# AGENTS.md: analytics/

For AI coding agents. Human docs: [README.md](README.md).

## Commands

```bash
make -C analytics lint test-unit            # the job without Trino
make -C analytics test-integration          # the job against Trino in Docker, with k8s/charts/trino/files/etc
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
5. A column about a person has `personal: true`. If in doubt, mark it: the owner of the data removes a mark.
   Gold tables have no such column.
6. `jobs/` uses the standard library only: the chart runs these files from a ConfigMap in a plain Python image. The
   charts hold links to them, never copies (`tests/unit/test_chart_files.py`).
7. The registration only creates and drops tables, which are metadata. It never writes or deletes a file of the lake.
8. It makes Trino equal to Git, also by dropping. Do not add a table by hand: the next deployment removes it.

## How to

- **Add or change a silver table**: with the job, in the same pull request. `make -C portal test-unit` says which
  table has no definition; the end-to-end test in CI compares the columns with the real files.
- **Add or change a gold table**: with the query, in the same pull request; the steps are in
  [the gold processor's AGENTS.md](../processors/duckdb/gold/AGENTS.md#how-to). The test says which column differs.
- **Support a new column type**: add it to `TYPE` in `jobs/register_tables.py`, and check how `SHOW CREATE TABLE` prints it.

## Decisions and gotchas

- The job compares the statement it would send with the answer of `SHOW CREATE TABLE`. If a new Trino version prints
  something differently, every table is "replaced" at each run: harmless, and the integration test fails.
- A table is replaced, not altered. `ALTER TABLE` cannot change a type or the order of columns, and with metadata only
  there is nothing to lose. A query that starts in between fails.
- The definitions are checked against the files by reading every column, not by comparing types: what matters is
  whether Trino can read them.
- `tests/integration/test_portal_user.py` is here because this folder starts Trino with the files of the chart: it proves the
  rights and the limits of the user `portal`. The portal tests its own part in `portal/server/integration/test_trino.py`.
- The integration test uses the host's network, so that Trino reaches the S3 of the machine on `127.0.0.1`.
