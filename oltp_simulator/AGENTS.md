# AGENTS.md — oltp_simulator

Guide for AI agents and developers changing this component. User-facing docs live in [README.md](README.md).

## Purpose

This is a generic OLTP source simulator for the data stack. It generates fake, deterministic data for a fictional
mid-size retailer and spreads it across two engines:

- **PostgreSQL "commerce"** (schemas `crm`, `sales`): customers, addresses, categories, products, prices, orders,
  order_items, payments, refunds.
- **MySQL "operations"** (InnoDB, utf8mb4): warehouses, suppliers, supplier_products, inventory, stock_movements,
  purchase_orders, purchase_order_lines, shipments, shipment_events.

It has three jobs: apply the schema, seed by scale factor, and run a long-lived c/u/d workload on the hot tables. The
bronze ingestion, CDC (Debezium) and silver components read from these databases.

## File tree

```
oltp_simulator/
├── AGENTS.md                     this file
├── README.md                     user docs: ERDs, catalogue, data-quality issues, CLI, deployment requirements
├── Makefile                      component-contract targets: lint, test-unit, test-integration, image, test-image (the image on the test servers, `tests/integration/test_docker.py`), clean (+ sync, format, test)
├── pyproject.toml                package metadata, deps, `oltp-sim` script, pytest/ruff/mypy config
├── .flake8                       flake8 cognitive (CCR001 ≤ 12) and expression (ECE001 ≤ 7) complexity
├── uv.lock                       pinned dependency versions (Faker version affects generated data)
├── Dockerfile                    multi-stage, registry-agnostic image `oltp-simulator`; optional BuildKit secret `extra_ca`
├── .dockerignore                 build-context excludes
├── docker-compose.yml            Postgres 16 (logical WAL) :15432, MySQL 8.0 (ROW binlog, GTID) :13306, seed + simulator profiles
├── .env.example                  placeholder credentials for compose (copy to .env)
├── .gitignore                    ignores .env, venvs, caches, build output
├── config/simulator.yaml         default config, the same as config.DEFAULT_CONFIG (a unit test checks this)
├── docker/postgres/initdb/01-roles.sh  creates `debezium` (REPLICATION), `bronze_reader` and `catalog_reader` roles
├── docker/mysql/initdb/01-users.sh     creates `debezium` (replication grants), `bronze_reader` and `catalog_reader` users
├── src/oltp_simulator/
│   ├── __init__.py               version
│   ├── __main__.py               `python -m oltp_simulator`
│   ├── cli.py                    argparse CLI: schema apply|drop, seed, simulate, stats, scenarios; exit codes 0/1/2
│   ├── config.py                 DEFAULT_CONFIG, DEFAULT_MIX, ${ENV:-default} expansion, strict validation, overrides
│   ├── db.py                     connect_pg (UTC) / connect_mysql (UTC, strict sql_mode), database-exists helpers
│   ├── rng.py                    derive_seed (BLAKE2), Rand helpers, seeded Faker factory, zipf weights
│   ├── stats.py                  row counts, table stats, fingerprints, table formatting
│   ├── checks.py                 cross-db invariants (rows in memory or live DBs)
│   ├── schema/tables.py          table catalogue (db, schema, name, temperature hot/warm/cold)
│   ├── schema/postgres.py        PG enums, DDL, updated_at trigger, REPLICA IDENTITY/publication, drop script
│   ├── schema/mysql.py           MySQL DDL (ON UPDATE CURRENT_TIMESTAMP(6)), apply/drop statements
│   ├── schema/__init__.py        apply/drop orchestration (create DBs, publication dbz_commerce, grants)
│   ├── generators/reference.py   static reference data (categories, brands, cities, warehouses, carriers, ...)
│   ├── generators/messy.py       controlled data-quality defects (documented in README)
│   ├── generators/people.py      customers, addresses (pt_BR + en_US)
│   ├── generators/catalog.py     products, SKUs, SCD2 price history
│   ├── generators/commerce.py    orders, lines, totals, payments, refunds
│   ├── generators/logistics.py   stock allocation, shipments, tracking codes, events
│   ├── generators/operations.py  suppliers, inventory, purchase orders, stock movements
│   ├── seed/plan.py              scale factor to row targets (BASE sizes)
│   ├── seed/dataset.py           DatasetGenerator: phases (catalogue, customers, operations, POs, orders, inventory)
│   ├── seed/ledger.py            Batch, IdSequence, UniqueCodes, RowBuffer, StockLedger/StockMove
│   ├── seed/orders.py            OrderHistory: Payment/Shipment/Cancellation/Refund planners, OrderSnapshot (cut at reference_time), OrderWriter, ShipmentWriter
│   ├── seed/loaders.py           PgLoader (COPY), MySqlLoader (multi-row INSERT / LOAD DATA LOCAL with fallback)
│   ├── seed/runner.py            seed(): reset / if_empty / apply_schema, truncate, sequence reset, ANALYZE
│   ├── workload/context.py       key pools, per-tx Context, op counting, MySQL-then-PG commit
│   ├── workload/scenarios.py     scenarios registered with @scenario
│   └── workload/engine.py        RateLimiter, MixPicker, ProgressReporter, WorkloadStats, Simulator (signals, retries)
└── tests/
    ├── unit/                     fast tests: no DB, Docker or network
    │   ├── conftest.py           shared fixtures (small datasets, fake config)
    │   ├── test_config.py        config parsing, env expansion, validation, yaml == defaults
    │   ├── test_ddl.py           DDL shape: PKs, timestamps, triggers, indexes, catalogue coverage
    │   ├── test_generators.py    determinism, invariants on generated rows, messiness rates
    │   ├── test_workload_logic.py rate limiter, mix picker, stats, error classification
    │   └── test_cli.py           argument parsing and exit codes
    └── integration/              tests against real PG and MySQL servers
        ├── conftest.py           creates/drops throwaway DBs `oltp_it_<pid>_<n>_commerce|_operations`
        ├── test_schema_seed.py   apply/drop, seed counts, idempotence, invariants on DB
        ├── test_workload.py      --once runs, invariants after workload, stats
        ├── test_cdc_publication.py publication with Debezium's signal and heartbeat tables, before and after `schema apply`
        └── test_docker.py        the built image; `make test-image` runs it, and fails without the image
```

## Commands (run from `oltp_simulator/`)

```bash
uv sync                                   # install runtime + dev deps (or: make sync)
make lint                                 # ruff format --check, ruff check, flake8 (complexity), mypy
make test-unit                            # == uv run pytest   (unit only, ~3 s, no services)
make test-integration                     # == uv run pytest tests/integration
#   env: TEST_PG_HOST/PORT/USER/PASSWORD (default localhost:5432 test/test)
#        TEST_MYSQL_HOST/PORT/USER/PASSWORD (default 127.0.0.1:3306 test/test)
make image IMAGE_REGISTRY=<registry> IMAGE_TAG=<tag>   # builds <registry>/oltp-simulator:<tag>; default tag dev
make test-image IMAGE_TAG=<tag>           # that image on the same servers: schema, seed, workload, checks
#   behind a TLS-intercepting proxy: DOCKER_BUILD_ARGS="--secret id=extra_ca,src=/path/ca.crt"
make clean                                # remove caches, build output

cp .env.example .env
docker compose up -d postgres mysql       # databases only
#   the profiles below run `${OLTP_SIM_IMAGE:-oltp-simulator:latest}`; `seed` builds it when it is missing
docker compose --profile seed run --rm seed          # schema + seed (scale from env)
docker compose --profile simulate up -d simulator    # long-running workload
docker compose down -v                    # tear down and remove volumes

uv run oltp-sim schema apply              # local CLI against config/simulator.yaml (or OLTP_SIM_CONFIG)
uv run oltp-sim seed --scale 1 --reset
uv run oltp-sim simulate --rate 50 --duration 60     # or --once 500
uv run oltp-sim stats --check             # row counts + cross-db invariants
```

## Conventions

- Python 3.12, `src/` layout. Code style is [docs/code-style.md](../docs/code-style.md): ruff (line length 110,
  C901 ≤ 10, PLR1702 ≤ 3), flake8 CCR001 ≤ 12 / ECE001 ≤ 7 and mypy must pass. Exceptions are inline `noqa` with
  the reason, or in `pyproject.toml` with a comment (TRY003 globally, PLR2004 in tests).
- The order of `Rand` calls in `seed/` and `generators/` is part of the seed contract: a refactor must keep the
  draw sequence, so the same seed still yields byte-identical rows. `PINNED_DIGESTS` in `tests/unit/test_generators.py` holds one
  digest per table and fails otherwise. Update it only for an intended data change or a Faker upgrade, and say why
  in the PR.
- All randomness goes through `rng.derive_seed(base_seed, *labels)` / `Rand`. Never use the global `random` or an
  unseeded Faker.
- Config values come from YAML with `${VAR:-default}`. Passwords are only ever read from env vars.
- SQL is written per engine with native types (PG: uuid, numeric, timestamptz, jsonb, enums; MySQL: DECIMAL,
  DATETIME(6), JSON, ENUM). Timestamps are UTC on both sessions.
- Long SQL strings break before a clause (`FROM`, `WHERE`, `SET`, `VALUES`, `ORDER BY`...), never inside one. When
  only rewrapping, compare `ast.dump` of the old and new file: it must be identical.
- CLI: `--json` prints a machine-readable summary as the last stdout line. Exit codes are 0 ok, 1 runtime error,
  2 config/usage error.

## Invariants (do not break)

1. **Determinism**: same seed + scale + Faker version gives identical data (`test_seed_output_is_pinned`). The
   workload salts its RNG with the DB start state (max ids), so repeated runs never collide on uuids or codes.
2. **Cross-db keys only**: MySQL references PG by business keys (`sku`, `order_number`), never by FK. Every SKU in
   MySQL exists in `sales.products`. Every shipment references an existing order, and its items match the order lines.
3. **Inventory ledger**: `inventory.on_hand` equals the sum of `stock_movements`, and reservations match open orders.
4. **Timestamps**: every table has a PK, `created_at` and `updated_at`. PG maintains `updated_at` through the
   trigger `public.oltp_set_updated_at()` and MySQL through `ON UPDATE CURRENT_TIMESTAMP(6)`. Never set it by hand in
   workload code.
5. **Commit order**: a scenario that touches both DBs commits MySQL first, then PG. There is no distributed
   transaction. Keep that window small and do not add a second cross-db write path.
6. **CDC readiness**: PG tables have `REPLICA IDENTITY FULL` and are in publication `dbz_commerce`. MySQL needs ROW
   binlog, FULL row image and GTID. `apply` resets the publication's table list, so whatever Debezium reads must be
   in that list: the business tables, and `public.debezium_signal` / `public.debezium_heartbeat`
   (`CDC_TABLES` in `schema/postgres.py`) when they exist and the `apply` role owns them.
7. Messiness stays controlled and documented: every defect in `generators/messy.py` has a README row.
8. **A repeated shipment event keeps the `event_time` of the first.** The workload copies the stored row, because
   `CURRENT_TIMESTAMP(6)` in a second statement is a later time. The silver job of `shipment_events` recognises a
   repeat by `shipment_id`, `event_type` and `event_time`.

## How to add a table

1. Add the DDL in `schema/postgres.py` or `schema/mysql.py` (PK, created_at, updated_at, indexes, in-DB FKs). For PG,
   also register its trigger and publication membership.
2. Register it in `schema/tables.py` (db, schema, temperature) and give it a drop order.
3. Generate rows in `generators/*` and emit them from `seed/dataset.py` or `seed/orders.py` (column order must match the loader).
4. Add any cross-db rule to `checks.py`. Extend `tests/unit/test_ddl.py` and `test_generators.py`.
5. Update the README ERD, table catalogue and (if hot) the scenarios table.

## How to add a workload scenario

1. Write a function in `workload/scenarios.py` decorated with `@scenario("name")`. Use `ctx` pools and `ctx.count_op`.
2. Add a weight to `DEFAULT_MIX` in `config.py` **and** to `config/simulator.yaml`, which a test keeps equal.
3. Add a row to the README scenarios table. Cover it with a `--once` integration run.

## Gotchas

- Faker output changes between versions. It is pinned to `>=40,<41` in uv.lock. Bump it on purpose, and expect the
  fingerprints to change.
- MySQL CHECK constraints are evaluated on the INSERT half of `INSERT ... ON DUPLICATE KEY UPDATE`. Inventory
  movements therefore do UPDATE first and INSERT only if no row matched.
- MySQL upsert rowcount is 2 when a row is updated, so op counting is manual (`count_op`).
- Constraint violations (e.g. pymysql 3819) are not connection errors. `engine.is_connection_error` only retries
  MySQL codes 2003/2006/2013/2014/2055/4031 and PG SQLSTATE classes 08/57P.
- `LOAD DATA LOCAL INFILE` needs `local_infile=ON` on the server. Otherwise the loader falls back to batched INSERTs.
- Docker init scripts only run on an empty volume. Use `docker compose down -v` after changing them.
- `catalog_reader` is the user of the data portal: it sees names of tables and columns and may read no row. Never add it
  to `grant_select_to`. In MySQL only `REFERENCES` (or a right on the data itself) shows columns in
  `information_schema`; `SHOW VIEW` and `TRIGGER` show only the names of tables. `portal/server/integration/test_sources.py`
  runs both init scripts and proves what is refused.
- Drop the Debezium replication slot before `schema drop`, or the PG drop will block or fail.
- Docker build behind the agent TLS proxy fails with CERTIFICATE_VERIFY_FAILED unless you pass the CA as the
  `extra_ca` BuildKit secret. Never disable verification.
- Integration tests must use their own `oltp_`-prefixed databases on shared servers and drop them. Never reconfigure
  shared servers. The same prefix and clean-up apply to roles and replication slots they create
  (`test_cdc_publication.py`; a slot left behind keeps WAL until the disk is full).
- The simulator does not create the `public.debezium_*` tables. Created after `apply`, they are published only by
  the next `apply`; owned by another role, they are skipped with a warning (README, "Debezium").
- `stats --check` while the workload runs may show transient mismatches (the commit window from invariant 5).
