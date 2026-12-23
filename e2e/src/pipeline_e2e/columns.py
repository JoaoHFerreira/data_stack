"""The columns of the silver and gold files against the table definitions in analytics/tables."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from itertools import zip_longest
from pathlib import Path
from typing import Protocol

import pyarrow as pa
import yaml

from pipeline_e2e.pipeline import written_tables

DEFINITIONS = Path(__file__).resolve().parents[3] / "analytics/tables"
Columns = list[tuple[str, str]]
_TYPES = {
    pa.string(): "varchar",
    pa.int32(): "integer",
    pa.int64(): "bigint",
    pa.float64(): "double",
    pa.bool_(): "boolean",
    pa.date32(): "date",
    pa.timestamp("us", tz="UTC"): "timestamp",
}


# Silver keeps the small and unsigned integers of the source, and the engines store them in different
# widths. A definition names the type that holds every value. Gold has no such types.
_SILVER_TYPES = _TYPES | {
    pa.int8(): "integer",
    pa.int16(): "integer",
    pa.uint8(): "integer",
    pa.uint16(): "integer",
    pa.uint32(): "bigint",
}


class ColumnLake(Protocol):
    def columns(self, layer: str, name: str) -> Columns: ...


def written_columns(schema: pa.Schema, layer: str) -> Columns:
    """Names and types of a Parquet file, with the type names of the definitions."""
    names = _SILVER_TYPES if layer == "silver" else _TYPES
    return [(field.name, _type_name(field.type, names)) for field in schema]


def _type_name(kind: pa.DataType, names: Mapping[pa.DataType, str]) -> str:
    if pa.types.is_decimal(kind):
        return f"decimal({kind.precision},{kind.scale})"
    # A type that no definition can have keeps the name pyarrow gives it, so it is reported.
    return names.get(kind, str(kind))


def compare_columns(lake: ColumnLake, layer: str) -> Iterator[tuple[str, int, str | None]]:
    """(table, columns, problem) of each table of the pipeline; the problem is None when they are the same.

    Other pipelines, such as those that the portal proposes, do not run in this test."""
    for name in sorted(written_tables(layer)):
        path = DEFINITIONS / layer / "commerce" / f"{name}.yaml"
        definition = yaml.safe_load(path.read_text())
        defined = [(column["name"], column["type"]) for column in definition["columns"]]
        try:
            written = lake.columns(layer, path.stem)
        except FileNotFoundError as error:
            yield path.stem, 0, f"no dataset in the lake: {error}"
            continue
        yield path.stem, len(written), _first_difference(defined, written)


def _first_difference(defined: Columns, written: Columns) -> str | None:
    for position, (wanted, found) in enumerate(zip_longest(defined, written), start=1):
        if wanted != found:
            return f"column {position}: defined as {_text(wanted)}, the file has {_text(found)}"
    return None


def _text(column: tuple[str, str] | None) -> str:
    return " ".join(column) if column else "nothing"
