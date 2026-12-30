# AGENTS.md: api/

Instructions for AI coding agents. Human docs: [README.md](README.md). The contract is
[the design](../docs/detailed-todo/data-api.md): change the page and the code together.

## Layout

```
src/data_api/
├── __main__.py   # settings and start: only on this computer
├── app.py        # GET /data/<domain>/<name>/v<version>; each refusal; the order of the checks
├── asked.py      # the address -> a `Recipe` of the portal; everything that the file does not name is refused
├── values.py     # money as text, whole counts, times in UTC
├── promise.py    # what an application would lose, against another commit
└── check.py      # the command check-apis: portal_server/api_checks.py, then promise.py
tests/unit/       # an engine that remembers the SQL, and a copy of the files that a test can break
tests/integration/  # the same numbers as the portal and the card, on Trino and DuckDB
```

## Commands

```bash
make -C api check-apis                 # SINCE=<commit>, default origin/main; in CI HEAD^1
make -C api lint test-unit
make -C api test-integration           # Docker
```

## Invariants

1. **No calculation here.** The SQL comes from `portal_server/questions.py`, the formulas from `analytics/metrics`, the engines from
   `portal_server/connectors`. `portal_server/api_checks.py` reads and checks the files, because the portal asks it too before it proposes a new one. The portal's server is a dependency by path; `ci/components.toml` runs these tests when it changes.
2. **Only this computer** until there are keys (step 3 of the design). `ONLY_HERE`, `HOSTS` and `NoWebPage` belong together.
3. What a file does not name is a 400, also a parameter given twice, and never reaches the engine. An answer has no SQL, no
   formula and no message of the engine.
4. Money is text, rounded here: Trino and DuckDB divide differently. Do not send the numbers of the portal's own answer: they are floats.
5. `data_from` comes from `_gold_processed_at` of the table, never from the clock, and is asked before the numbers.
6. One question at a time (`AT_THE_SAME_TIME`), as the user `data-api` (`USER` in `__main__.py`), which reads only gold. The user is no setting, here and in the portal.
7. `check-apis` never passes when it could not compare: a commit that cannot be read, or a name whose unit or type is not known, is exit code 2.
   In CI the parent of the merge commit is `main`; `_component.yml` fetches two commits for it.
8. **Time makes no mistake.** A file that nobody touched must stay right: one mistake stops the program, and with it every API. So a version that
   has ended is compared with no table, number or owner, and the day on which `instead` ends counts only when somebody writes it.

9. An API with `stopped` answers 503 before anything reads the question or asks the engine. Its file is checked like any other. No check
   can see whether the sentence names a person: whoever reviews it must look.

## Gotchas

- The lake and the containers of the integration test are the portal's: `gold_lake.py`, `write_gold.py` and `containers.py` in
  `portal/server/integration` (`pythonpath` in `pyproject.toml`).
- `uv.lock` started as a copy of the portal's, so that both programs calculate with the same packages. **Update both together, in one pull
  request**, also when Dependabot opens one for a single folder.
- Trino keeps six decimals of a division and DuckDB about fifteen. After rounding to cents they differ only when the third
  to sixth decimals are 5000 or 4999 and the rest decides.
- A push of several commits straight to `main` compares only with the last one. Pull requests compare with all of `main`.

## What is next

Keys, limits, the page in the portal: [the steps](../docs/detailed-todo/numbers-access-api.md#3-api-as-a-product).
