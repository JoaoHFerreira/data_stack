"""The type of a column of a company system in a clean table: processors/SILVER_JOB_SPEC.md, "Types"."""

from __future__ import annotations

import re

NUMBERS = ("int", "bigint", "double", "decimal")
BINARY = re.compile(r"bytea|.*blob|(var)?binary|bit|geometry|.*point|.*linestring|.*polygon|geomcollection")
# What is not here arrives in the raw copy as a text (processors/duckdb/bronze/README.md, "Type mapping").
_POSTGRES = {
    **dict.fromkeys(("smallint", "integer"), "int"),
    "bigint": "bigint",
    **dict.fromkeys(("real", "double"), "double"),
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp",
}
_MYSQL = {
    **dict.fromkeys(("tinyint", "smallint", "mediumint", "int", "year"), "int"),
    "bigint": "bigint",
    **dict.fromkeys(("float", "double"), "double"),
    "date": "date",
    **dict.fromkeys(("datetime", "timestamp"), "timestamp"),
}
_TYPES = {"postgres": _POSTGRES, "mysql": _MYSQL}
_DECIMAL = re.compile(r"(?:numeric|decimal)\((\d+),(\d+)\)")
_MOST_DIGITS = 38


def silver_type(database: str, stored: str) -> str | None:
    """The type for `cast` in a silver job, of a type as `postgres` or `mysql` calls it. None: it is
    no text and no number, so no clean table can hold it."""
    stored = stored.lower()
    word = re.split(r"\W", stored, maxsplit=1)[0]
    if stored.endswith("[]"):
        return "string"
    if database == "mysql" and stored == "tinyint(1)":
        return "boolean"
    if found := _DECIMAL.match(stored):
        digits, scale = int(found[1]), int(found[2])
        return f"decimal({digits},{scale})" if scale <= digits <= _MOST_DIGITS else "string"
    if BINARY.fullmatch(word) and not (database == "postgres" and word != "bytea"):
        return None
    if word == "int" and "unsigned" in stored:
        return "bigint"
    return _TYPES[database].get(word, "string")


def defined_type(silver: str) -> str:
    """The same type, as analytics/tables writes it."""
    return {"int": "integer", "string": "varchar"}.get(silver, silver)
