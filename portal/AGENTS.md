# AGENTS.md — portal/

For AI coding agents. Human docs, with the screens and what is missing: [README.md](README.md).

## Layout

```
portal/
├── index.html, vite.config.ts   # the build is one file, dist/index.html
├── src/types.ts                 # tables, recipes (gold), requests, APIs: start here
├── src/samples/                 # sample data: sources, rows, and the catalog made from them
├── src/lib/                     # no React: engine (gold tables, SQL), pipeline (rules, masking), lineage, csv
├── src/state.tsx                # requests and drafts in localStorage, the page in location.hash
├── src/ui/                      # shared parts: Wizard, Graph, fields, tables, bars
├── src/pages/                   # one file per screen
└── tests/                       # logic.test.ts, and flows.test.tsx: a person who clicks through each flow
```

## Commands

```bash
make -C portal run
make -C portal lint test-unit
make -C portal format
```

## Invariants — do not break

- `lookups` in `src/lib/engine.ts` follows only ways that give at most one row. Without that, a gold
  table counts sales twice, and nobody sees it.
- Everything shown is calculated: sample gold tables use the same `run` as the ones a person builds.
  Do not write numbers by hand.
- Personal columns are not offered in gold tables and APIs, and a new pipeline asks what to do with them.
- The sample tables are seeded: the same on each visit and in each test.
- Plain words on the screen: "Clean", not "silver", first. A technical word may follow.
- A colour means a stage: grey system, bronze raw, silver clean, gold ready, black app.
- The page says that it is a preview until a backend exists. Do not remove that line earlier.
- No secret in the portal, ever: it is a public file.

## How to extend

- **A screen:** a file in `src/pages/`, a line in `PAGES` (longest route first) and in `MENU` in `src/App.tsx`.
- **A form:** `Wizard` with one decision per step; `problem` says in words what is missing. Keep the draft
  with `useStored`, and let the address follow the choice (`go`).
- **A rule for pipelines:** add it to `Rule` in `src/types.ts`; TypeScript shows the places to complete.
- **Stored state changes shape:** raise the number in `PREFIX` in `src/state.tsx`.

## Gotchas

- `data/` is ignored by Git in the whole repository. That is why the folder is called `samples/`.
- Routes are plain names (`#create-gold-silver-orders`). Column names have `_`, table ids have `-`.
- CI takes the Node version in `.nvmrc` from the runner; the Makefile finds it.
