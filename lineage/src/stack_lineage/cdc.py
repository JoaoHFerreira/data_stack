"""Column lineage of a CDC table: from the source table, through a topic, to the Delta table.

The applier copies every column under its own name and adds the reserved ones (cdc/CDC_SPEC.md,
"Output"). So the only questions are which table is behind the topic, and which columns exist.
"""

from __future__ import annotations

from collections.abc import Sequence

from stack_lineage.model import (
    DIRECT,
    IDENTITY,
    INDIRECT,
    TRANSFORMATION,
    WINDOW,
    Column,
    Dataset,
    Gap,
    InputField,
    JobLineage,
    OutputLineage,
    Transformation,
)
from stack_lineage.specs import CDC_METADATA, CDC_SOFT_DELETE, CdcTable

_COPIED = Transformation(DIRECT, IDENTITY)
_IN_EVENT = Transformation(DIRECT, TRANSFORMATION, "in the JSON of the change event")
_LATEST = Transformation(INDIRECT, WINDOW, "primary_key: the latest change of each key stays")
_UNKNOWN_COLUMNS = (
    "the job names no columns, and the Delta table was not read (--read-lake); if it has this column,"
    " it is a copy of the source column with the same name"
)
_LEFT_OUT = "the connector does not send this column (column.exclude.list); a value in the table is older"
# CDC_SPEC.md, "Change log": the columns that tell about the message, not about the row.
_EVENT_COLUMNS = (
    *(("_topic", "string"), ("_partition", "int"), ("_offset", "bigint"), ("_kafka_timestamp", "timestamp")),
    *(("op", "string"), ("position", "string"), ("source_ts", "timestamp"), ("gtid", "string")),
    *(("lsn", "bigint"), ("key", "string"), ("value", "string"), ("_ingested_at", "timestamp")),
    ("_ingest_date", "string"),
)


class CdcLineage:
    """``columns``: the columns of the Delta table, if known."""

    def __init__(self, job: CdcTable, columns: Sequence[Column] | None = None):
        self._job = job
        self._columns = None if columns is None else tuple(columns)

    def resolve(self) -> JobLineage:
        table = self._table()
        outputs = [table]
        if self._job.changelog is not None:
            outputs.append(self._change_log(self._job.changelog))
        lineage = JobLineage(
            self._job.name, self._job.layer, self._job.inputs, tuple(outputs), is_stream=True
        )
        if self._columns is not None:
            lineage.input_schema = tuple(Column(name) for name in self._source_names)
        return lineage

    @property
    def _source_names(self) -> tuple[str, ...]:
        if self._columns is None:
            return self._job.named_columns
        return tuple(column.name for column in self._columns if column.name not in CDC_METADATA)

    @property
    def _generated_names(self) -> tuple[str, ...]:
        if self._columns is None:
            absent = () if self._job.marks_deleted else CDC_SOFT_DELETE
            return tuple(name for name in CDC_METADATA if name not in absent)
        return tuple(column.name for column in self._columns if column.name in CDC_METADATA)

    def _table(self) -> OutputLineage:
        table, unknown = self._job.source.table, self._job.source.unknown or ""
        output = OutputLineage(
            self._job.target, dict.fromkeys(self._generated_names, ()), schema=self._columns
        )
        gaps = [Gap("rows", reason) for reason in self._job.missing_rows]
        if table is None:
            gaps += [Gap("columns", unknown, name) for name in self._source_names]
        else:
            sent = [name for name in self._source_names if name not in self._job.source.left_out]
            gaps += [Gap("columns", _LEFT_OUT, name) for name in self._source_names if name not in sent]
            copies = {name: (InputField(table, name, _COPIED),) for name in sent}
            output.columns = copies | output.columns
            output.row_inputs = tuple(InputField(table, name, _LATEST) for name in self._job.primary_key)
        if self._columns is None:
            gaps.append(Gap("columns", self._unknown_columns() if table else unknown))
            output.other_column = lambda name: self._copy_of(table, name)
        output.gaps = tuple(gaps)
        return output

    def _unknown_columns(self) -> str:
        left_out = self._job.source.left_out
        return _UNKNOWN_COLUMNS + (f". The connector leaves out {', '.join(left_out)}" if left_out else "")

    def _copy_of(self, table: Dataset | None, name: str) -> tuple[InputField, ...] | None:
        if name in CDC_METADATA:
            return ()  # reserved: the source cannot have it
        if name in self._job.source.left_out:
            return None
        return None if table is None else (InputField(table, name, _COPIED),)

    def _change_log(self, dataset: Dataset) -> OutputLineage:
        """One row per message: ``value`` holds the whole row, before and after the change."""
        columns: dict[str, tuple[InputField, ...]] = {name: () for name, _ in _EVENT_COLUMNS}
        del columns["key"], columns["value"]
        gaps = [Gap("columns", "it holds the key of the source table, which the job does not name", "key")]
        table = self._job.source.table
        if table is None:
            gaps.append(Gap("columns", self._job.source.unknown or "", "value"))
        elif self._columns is None:
            gaps.append(
                Gap("columns", "it holds every column of the source table; not all are known", "value")
            )
        else:
            columns["value"] = tuple(
                InputField(table, name, _IN_EVENT)
                for name in self._source_names
                if name not in self._job.source.left_out
            )
        schema = tuple(Column(name, kind) for name, kind in _EVENT_COLUMNS)
        return OutputLineage(dataset, columns, gaps=tuple(gaps), schema=schema)
