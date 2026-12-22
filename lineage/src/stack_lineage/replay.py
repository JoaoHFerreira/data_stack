"""Runs a silver job again on a private copy of its bronze rows, to see what happens to each row.

The engine that wrote the table decides, so no rule of the silver spec is written a second time here.
Every copied row carries its place in bronze at the end of ``_source``, the one column that the engine
copies without reading it. ``_source`` comes last in the order that breaks ties, so the mark can only
decide between rows that are equal in everything else.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from stack_lineage.errors import LineageError
from stack_lineage.lake import LakeDataset, LakeFile, type_name
from stack_lineage.specs import INGESTED_AT, SOURCE, SilverJob, lake_dataset

ENGINES = ("duckdb", "spark", "rust")
_MARK = "\x01"
_NAMES_SOURCE = re.compile(rf"(?<![A-Za-z0-9_]){SOURCE}(?![A-Za-z0-9_])")
# What an action becomes in the replay: every rejected row is written with its reason, none stops the job.
_OBSERVED = {"fail": "quarantine", "drop": "quarantine"}

Json = dict[str, Any]


@dataclass(frozen=True)
class SilverEngine:
    """The command of a silver processor: ``<NAME>_SILVER_CMD``, or ``<name>-silver`` on the PATH."""

    name: str
    command: tuple[str, ...]

    @classmethod
    def find(cls, name: str) -> SilverEngine:
        variable = f"{name.upper()}_SILVER_CMD"
        command = tuple(shlex.split(os.environ.get(variable) or f"{name}-silver"))
        if not command or shutil.which(command[0]) is None:
            raise LineageError(f"rows need the {name} silver engine: set {variable} to its command")
        return cls(name, command)

    def run(self, job: Json) -> Json:
        """The result line; a failed job is an answer too."""
        arguments = [*self.command, "--job-json", json.dumps(job)]
        process = subprocess.run(arguments, capture_output=True, text=True, check=False)
        last = process.stdout.strip().rpartition("\n")[2]
        try:
            result = json.loads(last)
        except json.JSONDecodeError:
            result = None
        if not isinstance(result, dict):
            last_words = process.stderr.strip().rpartition("\n")[2]
            raise LineageError(f"{self.name}-silver gave no result line: {last_words}")
        return result


@dataclass(frozen=True, order=True)
class RowId:
    """A bronze row by its place: the file (in path order) and the row in it, both from 0."""

    file: int
    row: int

    def __str__(self) -> str:
        return f"{self.file}.{self.row}"

    @classmethod
    def parse(cls, text: str) -> RowId:
        file, _, row = text.partition(".")
        return cls(int(file), int(row))


class BronzeRows:
    """The bronze dataset, with the files and columns in the order of the silver spec."""

    def __init__(self, dataset: LakeDataset):
        self._dataset = dataset
        self.files: list[LakeFile] = dataset.files()
        if not self.files:
            raise LineageError(f"{dataset.dataset} has no files")
        self._fields = self._read_fields()

    def _read_fields(self) -> dict[str, pa.DataType]:
        """One type per column: the engines refuse a dataset that has two."""
        types: dict[str, pa.DataType] = {}
        for file in self.files:
            partitions = [pa.field(name, pa.string()) for name in file.partitions]
            for field in [*self._dataset.schema(file), *partitions]:
                known = types.setdefault(field.name, field.type)
                if type_name(known) != type_name(field.type):
                    raise LineageError(f"{self._dataset.dataset}: {field.name} has two types")
        return {column.name: types[column.name] for column in self._dataset.columns() or ()}

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._fields)

    def table(self, file: int) -> pa.Table:
        """All columns of the dataset for the rows of one file; NULL where the file lacks one."""
        table = self._dataset.table(self.files[file])
        columns = [
            table[name].cast(kind) if name in table.column_names else pa.nulls(table.num_rows, kind)
            for name, kind in self._fields.items()
        ]
        return pa.table(columns, names=list(self._fields))

    def values(self, row: RowId) -> Json:
        values: Json = _in_utc(self.table(row.file)).slice(row.row, 1).to_pylist()[0]
        return values

    @cached_property
    def ingested(self) -> frozenset[dt.datetime]:
        """The bronze runs that these files hold, by their ``_ingested_at``."""
        if INGESTED_AT not in self.names:
            return frozenset()
        tables = (_in_utc(self.table(file)) for file in range(len(self.files)))
        found = {value for table in tables for value in table[INGESTED_AT].unique().to_pylist()}
        return frozenset(found - {None})

    def write_marked(self, folder: Path, rows: Iterable[RowId] | None = None) -> None:
        """Copies all rows, or only ``rows``, with the place of each at the end of ``_source``."""
        folder.mkdir(parents=True)
        chosen = None if rows is None else set(rows)
        for index in range(len(self.files)):
            table = _marked(self.table(index), index)
            if chosen is not None:
                places = sorted(row.row for row in chosen if row.file == index)
                table = table.take(pa.array(places, pa.int64()))
            pq.write_table(table, folder / f"part-{index:05d}.parquet")


def _in_utc(table: pa.Table) -> pa.Table:
    """``_ingested_at`` as silver has it: microseconds, UTC."""
    if INGESTED_AT not in table.column_names:
        return table
    moment = table[INGESTED_AT].cast(pa.timestamp("us", "UTC"), safe=False)
    return table.set_column(table.column_names.index(INGESTED_AT), INGESTED_AT, moment)


def _marked(table: pa.Table, file: int) -> pa.Table:
    places = pa.array([f"{_MARK}{file}.{row}" for row in range(table.num_rows)], pa.string())
    if SOURCE not in table.column_names:
        return table.append_column(SOURCE, places)
    source = pc.coalesce(table[SOURCE].cast(pa.string()), "")
    marked = pc.binary_join_element_wise(source, places, "")
    return table.set_column(table.column_names.index(SOURCE), SOURCE, marked)


class ReplayedRows:
    """The rows of one output. ``table`` has the original ``_source`` again; ``ids`` says which row it is."""

    def __init__(self, dataset: LakeDataset):
        tables = [table for _, table in dataset.tables()]
        self.ids: list[RowId] = []
        self.table = pa.table({})
        if tables:
            marked = pa.concat_tables(tables)
            pairs = [text.split(_MARK, 1) for text in marked[SOURCE].to_pylist()]
            self.ids = [RowId.parse(place) for _, place in pairs]
            source = pa.array([text or None for text, _ in pairs], pa.string())
            self.table = marked.set_column(marked.column_names.index(SOURCE), SOURCE, source)

    @cached_property
    def index(self) -> dict[RowId, int]:
        return {row: index for index, row in enumerate(self.ids)}

    def row(self, row: RowId) -> pa.Table:
        return self.table.slice(self.index[row], 1)


@dataclass(frozen=True)
class Replayed:
    silver: ReplayedRows
    quarantine: ReplayedRows

    def __contains__(self, row: RowId) -> bool:
        return row in self.silver.index or row in self.quarantine.index


class Replay:
    """Variations of one silver job on the marked copy. Each runs once, when it is first needed."""

    def __init__(self, job: SilverJob, engine: SilverEngine, bronze: BronzeRows, folder: Path):
        _refuse_what_the_mark_changes(job)
        self._job = job
        self._engine = engine
        self._bronze = bronze
        self._folder = folder
        self._runs = 0
        self._all_rows = folder / "bronze"
        bronze.write_marked(self._all_rows)

    @cached_property
    def values(self) -> Replayed:
        """Every bronze row with its silver values: nothing is removed."""

        def change(job: Json) -> None:
            job["source"].pop("where", None)
            job["transform"].pop("filters", None)
            job["quality"] |= {"on_cast_error": "null", "rules": []}
            job.pop("deduplicate", None)

        return self._run(change)

    @cached_property
    def complete(self) -> Replayed:
        """The whole job, with the reason of each rejected row."""
        return self._run(lambda job: None)

    @cached_property
    def before_deduplication(self) -> Replayed:
        def change(job: Json) -> None:
            job.pop("deduplicate", None)
            rules = job["quality"]["rules"]
            job["quality"]["rules"] = [rule for rule in rules if rule["type"] != "unique"]

        return self._run(change)

    def with_filters(self, filters: list[str], row: RowId) -> Replayed:
        """One row through ``where`` and these filters only."""

        def change(job: Json) -> None:
            job.pop("deduplicate", None)
            job["transform"]["filters"] = filters
            job["quality"]["rules"] = []

        folder = self._folder / f"row-{self._runs}"
        self._bronze.write_marked(folder, [row])
        return self._run(change, folder)

    def failure(self) -> str | None:
        """Why the unchanged job fails on these bronze rows, None when it does not."""
        job = self._observing_job()
        for name in ("quality", "deduplicate"):
            job[name] = copy.deepcopy(self._job.raw.get(name))
        quality = job["quality"] or {}
        if quality.get("quarantine"):
            quality["quarantine"] = {"path": str(self._folder / "unchanged-quarantine")}
        quality.pop("results", None)
        job["target"] = {"path": str(self._folder / "unchanged-silver")}
        result = self._engine.run(job)
        return None if result.get("status") == "ok" else str(result.get("error"))

    def _run(self, change: Callable[[Json], None], source: Path | None = None) -> Replayed:
        self._runs += 1
        job = self._observing_job()
        job["source"]["path"] = str(source or self._all_rows)
        silver, quarantine = (self._folder / f"{name}-{self._runs}" for name in ("silver", "quarantine"))
        job["target"] = {"path": str(silver)}
        job["quality"]["quarantine"] = {"path": str(quarantine), "mode": "overwrite"}
        change(job)
        result = self._engine.run(job)
        if result.get("status") != "ok":
            raise LineageError(f"the job cannot be replayed on {self._engine.name}: {result.get('error')}")
        return Replayed(*(ReplayedRows(LakeDataset(lake_dataset(str(p)))) for p in (silver, quarantine)))

    def _observing_job(self) -> Json:
        """The job with its own steps, without limits, and with every rejected row in a quarantine."""
        raw = self._job.raw
        quality = _block(raw, "quality")
        rules = [{**rule, "action": _observed(rule.get("action"))} for rule in quality.get("rules") or ()]
        job = {
            "version": 1,
            "source": {"path": str(self._all_rows), "where": self._job.where},
            "transform": _block(raw, "transform"),
            "quality": {"on_cast_error": _observed(quality.get("on_cast_error")), "rules": rules},
            "audit": {**_block(raw, "audit"), "keep_lineage": True},
        }
        optional = {
            name: copy.deepcopy(raw[name]) for name in ("deduplicate", "engine_options") if raw.get(name)
        }
        return {**job, **optional}


def _block(raw: Mapping[str, Any], name: str) -> Json:
    return copy.deepcopy(dict(raw.get(name) or {}))


def _observed(action: str | None) -> str:
    action = action or "fail"
    return _OBSERVED.get(action, action)


def _refuse_what_the_mark_changes(job: SilverJob) -> None:
    parts = [job.where, *(job.raw.get(name) for name in ("transform", "deduplicate", "quality", "audit"))]
    if _NAMES_SOURCE.search(json.dumps(parts)):
        raise LineageError(f"the job uses `{SOURCE}`, which the replay needs to follow the rows")
