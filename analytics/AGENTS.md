# AGENTS.md: analytics/

For AI coding agents. Human docs: [README.md](README.md).

## Commands

```bash
make -C processors/duckdb/gold test-unit    # the definitions against what the gold jobs write
make -C e2e test-unit                       # the comparison that the end-to-end test does in the lake
```

This folder is not a component: it has no Makefile, only definitions.

## Invariants

1. The path of a definition is the path of its files in the lake: `tables/<layer>/<domain>/<table>.yaml`.
   The SQL name comes from it, `<layer>_<domain>.<table>`. Saved questions use that name: renaming is a breaking change.
2. A definition names no query engine and no location: the same file has to serve every engine and bucket.
3. Descriptions summarise [docs/business-rules.md](../docs/business-rules.md) and never add a rule.
4. `columns` is a list in block style, one key per line. In `{name: a, description: b, c}` YAML cuts the
   description at the comma without an error.

## How to

- **Add or change a gold table**: with the query, in the same pull request; the steps are in
  [the gold processor's AGENTS.md](../processors/duckdb/gold/AGENTS.md#how-to). The test says which column differs.
