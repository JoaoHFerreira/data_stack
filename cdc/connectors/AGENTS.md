# AGENTS.md: cdc/connectors

Human docs: [README.md](README.md). Parent: [../AGENTS.md](../AGENTS.md).

## Commands

```bash
python3 cdc/connectors/cdcctl.py render cdc/connectors/instances/sales/commerce_pg.env
CONNECT_URL=http://localhost:18083 python3 cdc/connectors/cdcctl.py apply --wait 60 <instance.env>
make -C cdc test-unit        # includes connectors/tests/test_cdcctl.py
```

## Invariants

- `cdcctl.py` is **standard library only** (it runs in CI jobs, Kubernetes Jobs and
  Airflow bash tasks with no venv). Python ≥ 3.9.
- Rendering is strict: unknown variables in an instance file, missing required variables
  (empty default in `*.defaults.env`), `{{VAR}}` cycles and duplicate keys are all errors (exit 2).
- Every template variable has a documented default line in `<template>.defaults.env`.
  `test_template_variables_are_documented` enforces it.
- Secrets are only `${env:CDC_*}` / `${file:…}` references: never a literal password in
  an instance file or template.
- Converter and type settings (`JsonConverter` with schemas, `decimal.handling.mode=precise`,
  `time.precision.mode=adaptive_time_microseconds`, `tombstones.on.delete=true`) are what
  `cdc_applier` parses. Changing them needs applier changes and new fixtures
  (`applier/tests/unit/fixtures/`).
- `slot.drop.on.stop=false`: a connector restart must not lose its position.

## Extending

- New variable: placeholder in `templates/<t>.json` + documented default in
  `<t>.defaults.env` + test.
- New template (e.g. SQL Server): `templates/sqlserver.json` + `.defaults.env`; `cdcctl`
  finds it by name (`TEMPLATE=sqlserver`); add a setup SQL file and an applier position function.
- New instance: `instances/<domain>/<source>.env`, named after the domain folders used
  by Airflow and silver paths.

## Gotchas

- `config.column.exclude.list` holds the personal columns that nothing uses (the owner, 2026-12-29). Taking one away needs the
  owner. Write plain names, no patterns: lineage refuses a pattern. The same change belongs in `analytics/tables`, and
  `make -C k8s sync-connectors` copies the file.

- Connect keeps the offsets of deleted connectors. Reset them before re-creating a connector
  with the same name (the e2e `register()` does STOPPED → DELETE offsets → resume).
- `reset-offsets` only works on a STOPPED connector (Connect ≥ 3.6 REST API).
- Postgres `filtered` publication mode needs table ownership. The simulator setup uses
  `disabled` and a DBA-created publication.
- MySQL `bigint.unsigned.handling.mode=long` overflows on real data: keep `precise`.
