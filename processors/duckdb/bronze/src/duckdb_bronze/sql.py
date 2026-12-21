"""Quoting helpers. Every identifier and literal put into SQL text goes through here."""

from __future__ import annotations


def ident(name: str) -> str:
    """Quote a DuckDB (and PostgreSQL) identifier: ``a"b`` -> ``"a""b"``."""
    return '"' + name.replace('"', '""') + '"'


def literal(value: str) -> str:
    """Quote a DuckDB string literal. DuckDB literals have no backslash escapes."""
    return "'" + value.replace("'", "''") + "'"


def mysql_ident(name: str) -> str:
    """Quote a MySQL identifier: ``a`b`` -> ```a``b```."""
    return "`" + name.replace("`", "``") + "`"


def mysql_literal(value: str) -> str:
    """Quote a MySQL string literal (backslash escapes are on by default in MySQL)."""
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"
