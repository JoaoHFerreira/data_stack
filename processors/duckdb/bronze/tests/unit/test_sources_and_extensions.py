"""SQL generated for each source database, and the extension helpers."""

from __future__ import annotations

import importlib.util
from typing import Any

import pytest

from duckdb_bronze import extensions
from duckdb_bronze.config import DuckDBOptions, SourceConfig
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.sources import get_source
from duckdb_bronze.sources.mysql import MySQLSource
from duckdb_bronze.sources.postgres import PostgresSource


def config(kind: str, **kw: Any) -> SourceConfig:
    port = 5432 if kind == "postgres" else 3306
    defaults: dict[str, Any] = {
        "type": kind,
        "host": "h",
        "port": port,
        "database": "app",
        "user": "u",
    }
    return SourceConfig(**{**defaults, **kw})


class FakeConnection:
    """Answers the MySQL information_schema lookup."""

    def __init__(self, rows: list[tuple[str, str, int | None]]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    def execute(self, statement: str) -> FakeConnection:
        self.statements.append(statement)
        return self

    def fetchall(self) -> list[tuple[str, str, int | None]]:
        return self.rows


def test_secret_keeps_the_password_out_of_attach() -> None:
    source = get_source(config("postgres", table="t"), DuckDBOptions(), "p'w d")
    assert isinstance(source, PostgresSource)
    statement = source.secret_sql()
    assert "PASSWORD 'p''w d'" in statement
    assert "PORT 5432" in statement
    no_password = get_source(config("postgres", table="t"), DuckDBOptions(), None).secret_sql()
    assert "PASSWORD" not in no_password


def test_postgres_relation_sql() -> None:
    table = PostgresSource(config("postgres", table='we"ird'), DuckDBOptions(), None)
    assert table.relation_sql(None) == 'SELECT * FROM src."public"."we""ird"'  # type: ignore[arg-type]
    schema = PostgresSource(config("postgres", table="sales.orders"), DuckDBOptions(), None)
    assert schema.relation_sql(None) == 'SELECT * FROM src."sales"."orders"'  # type: ignore[arg-type]
    query = PostgresSource(config("postgres", query="SELECT 'a'"), DuckDBOptions(), None)
    assert query.relation_sql(None) == "SELECT * FROM postgres_query('src', 'SELECT ''a''')"  # type: ignore[arg-type]
    assert "SET pg_numeric_as_varchar = true" in table.settings()


def test_mysql_settings() -> None:
    default = MySQLSource(config("mysql", table="t"), DuckDBOptions(), None).settings()
    assert "SET mysql_tinyint1_as_boolean = false" in default
    assert "SET mysql_session_time_zone = '+00:00'" in default
    as_bool = MySQLSource(
        config("mysql", table="t"), DuckDBOptions(mysql_tinyint1_as_boolean=True), None
    )
    assert "SET mysql_tinyint1_as_boolean = true" in as_bool.settings()


def test_mysql_table_reads_wide_decimals_as_text_and_timestamps_as_instants() -> None:
    con = FakeConnection([("id", "bigint", 19), ("big", "decimal", 40), ("small", "decimal", 10),
                          ("ts", "timestamp", None)])  # fmt: skip
    source = MySQLSource(config("mysql", table="orders"), DuckDBOptions(), None)
    relation = source.relation_sql(con)  # type: ignore[arg-type]
    assert "TABLE_SCHEMA = ''app'' AND TABLE_NAME = ''orders''" in con.statements[0]
    assert "CAST(`big` AS CHAR) AS `big`" in relation
    assert "`small`," in relation and "CAST(`small`" not in relation
    assert "FROM `app`.`orders`" in relation
    assert relation.startswith('SELECT * REPLACE (CAST("ts" AS TIMESTAMPTZ) AS "ts") FROM (')


def test_mysql_table_in_another_schema_and_missing_table() -> None:
    source = MySQLSource(config("mysql", table="other.orders"), DuckDBOptions(), None)
    relation = source.relation_sql(FakeConnection([("id", "int", 10)]))  # type: ignore[arg-type]
    assert relation == "SELECT * FROM mysql_query('src', 'SELECT `id` FROM `other`.`orders`')"
    with pytest.raises(JobRuntimeError, match="not found"):
        source.relation_sql(FakeConnection([]))  # type: ignore[arg-type]


def test_mysql_query_is_passed_through() -> None:
    source = MySQLSource(
        config("mysql", query="SELECT * FROM t WHERE s = 'x'"), DuckDBOptions(), None
    )
    expected = "SELECT * FROM mysql_query('src', 'SELECT * FROM t WHERE s = ''x''')"
    assert source.relation_sql(None) == expected  # type: ignore[arg-type]


def test_extension_config_is_local_and_signed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(extensions.DIR_ENV, "/opt/duckdb/extensions")
    config_ = extensions.base_config()
    assert config_["autoinstall_known_extensions"] is False
    assert config_["allow_unsigned_extensions"] is False
    assert config_["extension_directory"] == "/opt/duckdb/extensions"
    monkeypatch.delenv(extensions.DIR_ENV)
    assert "extension_directory" not in extensions.base_config()


def test_pypi_extension_file_is_found_in_the_installed_wheel() -> None:
    if importlib.util.find_spec("duckdb_extension_httpfs") is None:
        pytest.skip("extension wheels not installed (uv sync installs them with the dev group)")
    path = extensions.pypi_extension_file("httpfs")
    assert path.name == "httpfs.duckdb_extension"
    assert extensions.duckdb_version() in str(path)


def test_pypi_extension_file_explains_a_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(
        extensions.ExtensionError, match="pip install duckdb-extension-mysql-scanner"
    ):
        extensions.pypi_extension_file("mysql_scanner")


def test_missing_extension_has_a_fix_it_hint(tmp_path: Any) -> None:
    import duckdb

    con = duckdb.connect(config=extensions.base_config(str(tmp_path)))
    with pytest.raises(extensions.ExtensionError, match="duckdb-bronze-extensions install"):
        extensions.load(con, "mysql_scanner")
