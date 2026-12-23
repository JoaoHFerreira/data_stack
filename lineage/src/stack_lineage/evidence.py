"""Compares the rows of a replay with the rows that are really in the lake."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from stack_lineage.errors import LineageError
from stack_lineage.lake import LakeDataset, LakeFile
from stack_lineage.specs import INGESTED_AT, PROCESSED_AT
from stack_lineage.suggest import did_you_mean, near

_SIDE = "__side"


@dataclass(frozen=True)
class StoredRow:
    """A row of the lake: where it is, and its values."""

    file: LakeFile
    number: int  # in the file, from 0
    values: Mapping[str, Any]

    def is_copy_of(self, other: StoredRow) -> bool:
        """The same row, perhaps written again by a later run."""
        ours, theirs = ({**row.values, PROCESSED_AT: None} for row in (self, other))
        return repr(ours) == repr(theirs)  # repr: NaN is not equal to itself


class StoredTable:
    """All rows of a dataset of the lake, with the place of each."""

    def __init__(self, dataset: LakeDataset):
        self.dataset = dataset.dataset
        read = list(dataset.tables())
        self._files = [(file, table.num_rows) for file, table in read]
        self._partitions = {name for file, _ in read for name in file.partitions}
        self.table = self._together([table for _, table in read])

    def _together(self, tables: list[pa.Table]) -> pa.Table:
        try:
            return pa.concat_tables(tables, promote_options="default") if tables else pa.table({})
        except pa.ArrowTypeError as exc:
            raise LineageError(f"{self.dataset}: its files have different types: {exc}") from None

    @property
    def is_empty(self) -> bool:
        return not self._files

    @cached_property
    def ingested(self) -> frozenset[Any]:
        """The bronze runs that the rows come from, by their ``_ingested_at``."""
        known = INGESTED_AT in self.table.column_names
        return frozenset(self.table[INGESTED_AT].unique().to_pylist()) if known else frozenset()

    def rows_like(self, row: pa.Table) -> list[StoredRow]:
        """The rows equal to ``row`` in every column, except the time of the silver run."""
        if self.is_empty:
            return []
        expected = self._as_stored(row)
        names = expected.column_names
        with self._refusing_nested_columns():
            mask = matching(self.table, {name: expected[name][0] for name in names})
        return list(self._stored(mask))

    def rows_with(self, key: Mapping[str, str]) -> list[StoredRow]:
        return [] if self.is_empty else list(self._stored(matching(self.table, typed_key(self.table, key))))

    def has_exactly(self, rows: pa.Table) -> bool:
        """Whether both hold the same rows, each as many times, whatever the order."""
        stored, expected = self.table.num_rows, rows.num_rows
        if stored != expected or not stored:
            return bool(stored == expected)
        theirs = self._as_stored(rows)
        ours = self.table.select(theirs.column_names)
        both = pa.concat_tables([_with_side(ours, 1), _with_side(theirs, -1)])
        with self._refusing_nested_columns():
            difference = both.group_by(theirs.column_names).aggregate([(_SIDE, "sum")])
        sums = difference[f"{_SIDE}_sum"].unique().to_pylist()
        return bool(sums == [0])

    @contextlib.contextmanager
    def _refusing_nested_columns(self) -> Iterator[None]:
        try:
            yield
        except pa.ArrowNotImplementedError:
            raise LineageError(f"{self.dataset} has nested columns, which are not compared") from None

    def _as_stored(self, rows: pa.Table) -> pa.Table:
        """``rows`` with the stored types; partition columns are text, as in the folder names."""
        names = [name for name in self.table.column_names if name != PROCESSED_AT]
        if set(names) != {name for name in rows.column_names if name != PROCESSED_AT}:
            raise LineageError(f"{self.dataset} has other columns than the job gives")
        columns = [self._stored_column(name, rows[name]) for name in names]
        return pa.table(columns, names=names)

    def _stored_column(self, name: str, column: pa.ChunkedArray) -> pa.ChunkedArray:
        if name not in self._partitions:
            return column.cast(self.table.schema.field(name).type)
        text = column.cast(pa.string())
        return pc.if_else(pc.equal(text, ""), pa.scalar(None, pa.string()), text)

    def _stored(self, mask: pa.ChunkedArray) -> Iterator[StoredRow]:
        for index in pc.indices_nonzero(mask.combine_chunks()).to_pylist():
            file, number = self._place(index)
            yield StoredRow(file, number, self.table.slice(index, 1).to_pylist()[0])

    def _place(self, index: int) -> tuple[LakeFile, int]:
        for file, rows in self._files:
            if index < rows:
                return file, index
            index -= rows
        raise IndexError(index)


def _with_side(table: pa.Table, side: int) -> pa.Table:
    return table.append_column(_SIDE, pa.array([side] * table.num_rows, pa.int64()))


def matching(table: pa.Table, values: Mapping[str, pa.Scalar]) -> pa.ChunkedArray:
    """The rows that have these values; NULL is equal to NULL, and NaN to NaN."""
    mask = pa.chunked_array([pa.array([True] * table.num_rows, pa.bool_())])
    for name, value in values.items():
        mask = pc.and_(mask, _equal(table[name], value))
    return mask


def _equal(column: pa.ChunkedArray, value: pa.Scalar) -> pa.ChunkedArray:
    if not value.is_valid:
        return pc.is_null(column)
    if pa.types.is_floating(value.type) and value.as_py() != value.as_py():
        return pc.fill_null(pc.is_nan(column), False)
    return pc.fill_null(pc.equal(column, value), False)


def no_such_column(name: str, columns: Sequence[str]) -> LineageError:
    found = near(name, columns)
    hint = f".{did_you_mean(found)}" if found else ""
    return LineageError(f"there is no column {name}: {', '.join(columns)}{hint}", found)


def typed_key(table: pa.Table, key: Mapping[str, str]) -> dict[str, pa.Scalar]:
    """The values of the command line in the types of the columns."""
    unknown: Sequence[str] = [name for name in key if name not in table.column_names]
    if unknown:
        raise no_such_column(unknown[0], table.column_names)
    values = {}
    for name, text in key.items():
        kind = table.schema.field(name).type
        try:
            values[name] = pa.scalar(text, pa.string()).cast(kind)
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            raise LineageError(f"{text!r} is not a value of {name}, which is {kind}") from None
    return values
