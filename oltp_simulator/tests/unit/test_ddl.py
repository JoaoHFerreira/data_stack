"""DDL rendering: every table has a PK, created_at/updated_at and their maintenance."""

from __future__ import annotations

import re

from oltp_simulator.config import PostgresCdc
from oltp_simulator.schema import mysql as my
from oltp_simulator.schema import postgres as pg
from oltp_simulator.schema.tables import ALL_TABLES, MYSQL_TABLES, PG_TABLES


def _pg_table_block(name: str) -> str:
    m = re.search(rf"CREATE TABLE IF NOT EXISTS {re.escape(name)} \((.*?)\n\);", pg.TABLES_DDL, re.S)
    assert m, name
    return m.group(1)


def test_catalogue_has_nine_tables_per_database() -> None:
    assert len(PG_TABLES) == 9 and len(MYSQL_TABLES) == 9
    assert len({t.name for t in ALL_TABLES}) == 18
    assert {t.temperature for t in ALL_TABLES} == {"hot", "warm", "cold"}


def test_postgres_tables_have_pk_timestamps_and_trigger() -> None:
    script = pg.apply_script()
    for t in PG_TABLES:
        block = _pg_table_block(t.name)
        assert f"{t.pk} " in block and "PRIMARY KEY" in block
        assert "created_at" in block and "updated_at" in block
        assert f"BEFORE UPDATE ON {t.name}" in script


def test_postgres_script_is_idempotent_by_construction() -> None:
    script = pg.apply_script()
    assert script.count("CREATE TABLE IF NOT EXISTS") == len(PG_TABLES)
    assert "CREATE TABLE " not in script.replace("CREATE TABLE IF NOT EXISTS", "")
    assert "CREATE INDEX " not in script.replace("CREATE INDEX IF NOT EXISTS", "")
    assert script.count("EXCEPTION WHEN duplicate_object") == len(pg.ENUMS)
    assert "IS DISTINCT FROM OLD" in script


def test_postgres_uses_native_types() -> None:
    ddl = pg.TABLES_DDL
    for typ in ("uuid", "jsonb", "text[]", "timestamptz", "numeric(12,2)"):
        assert typ in ddl


def test_mysql_tables_are_innodb_utf8mb4_with_on_update() -> None:
    stmts = my.apply_statements()
    assert len(stmts) == len(MYSQL_TABLES)
    for t, ddl in zip(MYSQL_TABLES, stmts, strict=True):
        assert f"CREATE TABLE IF NOT EXISTS {t.name} (" in ddl
        assert f"PRIMARY KEY ({t.pk})" in ddl
        assert "ON UPDATE CURRENT_TIMESTAMP(6)" in ddl
        assert "ENGINE=InnoDB" in ddl and "utf8mb4" in ddl
    joined = "\n".join(stmts)
    for typ in ("DATETIME(6)", "TINYINT(1)", "JSON", "ENUM(", "DECIMAL("):
        assert typ in joined


def test_no_cross_database_foreign_keys() -> None:
    joined = "\n".join(my.apply_statements())
    for target in re.findall(r"REFERENCES (\w+)", joined):
        assert target in {t.name for t in MYSQL_TABLES}


def test_cdc_statements() -> None:
    cdc = PostgresCdc("dbz_commerce", "full", ("debezium", "ghost"))
    stmts = pg.cdc_statements(cdc, existing_publication=False, existing_roles={"debezium"})
    assert sum("REPLICA IDENTITY FULL" in s for s in stmts) == len(PG_TABLES)
    assert any(s.startswith("CREATE PUBLICATION dbz_commerce FOR TABLE crm.customers") for s in stmts)
    assert any("TO debezium" in s for s in stmts) and not any("ghost" in s for s in stmts)
    again = pg.cdc_statements(cdc, existing_publication=True, existing_roles=set())
    assert any(s.startswith("ALTER PUBLICATION dbz_commerce SET TABLE") for s in again)


def test_cdc_publication_takes_the_debezium_tables_it_is_given() -> None:
    cdc = PostgresCdc("dbz_commerce", "full", ())
    for existing in (False, True):
        with_them = pg.cdc_statements(cdc, existing, set(), pg.CDC_TABLES)
        publication = next(s for s in with_them if "PUBLICATION" in s)
        assert publication.endswith("sales.refunds, public.debezium_signal, public.debezium_heartbeat")
        assert not any("debezium" in s for s in with_them if "PUBLICATION" not in s)
        assert not any("debezium_signal" in s for s in pg.cdc_statements(cdc, existing, set()))


def test_drop_scripts() -> None:
    assert "DROP PUBLICATION IF EXISTS dbz_commerce" in pg.drop_script("dbz_commerce")
    drops = my.drop_statements()
    assert (
        drops[0] == "DROP TABLE IF EXISTS `shipment_events`"
        and drops[-1] == "DROP TABLE IF EXISTS `warehouses`"
    )
