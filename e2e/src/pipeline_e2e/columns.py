"""The columns of the gold files against the table definitions in analytics/tables."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import zip_longest
from pathlib import Path
from typing import Protocol

import pyarrow as pa
import yaml

DEFINITIONS = Path(__file__).resolve().parents[3] / "analytics/tables/gold/commerce"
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


class ColumnLake(Protocol):
    def gold_columns(self, name: str) -> Columns: ...


def written_columns(schema: pa.Schema) -> Columns:
    """Names and types of a Parquet file, with the type names of the definitions."""
    return [(field.name, _type_name(field.type)) for field in schema]


def _type_name(kind: pa.DataType) -> str:
    if pa.types.is_decimal(kind):
        return f"decimal({kind.precision},{kind.scale})"
    # A type that no definition can have keeps the name pyarrow gives it, so it is reported.
    return _TYPES.get(kind, str(kind))


def compare_columns(lake: ColumnLake) -> Iterator[tuple[str, int, str | None]]:
    """(table, columns, problem) of each defined table; the problem is None when they are the same."""
    for path in sorted(DEFINITIONS.glob("*.yaml")):
        definition = yaml.safe_load(path.read_text())
        defined = [(column["name"], column["type"]) for column in definition["columns"]]
        try:
            written = lake.gold_columns(path.stem)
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
