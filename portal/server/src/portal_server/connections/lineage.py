"""Lineage: the columns a column comes from, and the ones that decide which rows are there.

`stack-lineage` (lineage/) answers; this module only puts its answers in the names of the portal. It reads
the files of the repository: the pipelines, the jobs of the applier that keeps the live tables, and the
connectors that say which table of a company system is behind them. So it is always on, without settings.

A job often copies every column without naming one. Which columns a table has is then taken from its
definition in analytics/tables, which has all of them (a job of analytics/ reports each night where the
lake differs), or from the lake connection. The columns of the company system are no proof for a live
table: a new one arrives with the first change of a row, and one that was removed stays.

Some steps of a job change only text, and the job does not say which columns are text. The lake does, with
the types of the raw table, but only of the load that the clean table was made from: a column may have had
another type in another load. Without that, the answer says "if it is text".

What is still not known is asked of the lake, when it is connected: the record of the run that wrote the table
(connections/run_records.py). Such an answer carries the time of that run, `fromRun`. When the job file was
changed since, the record is no answer: the column stays unknown, and the reason says so.

Which cards of analytics/dashboards use a column is answered for gold, and for another table that a card
reads. For an earlier column, the page finds the cards through the columns that are made from it.

Each table is asked about by its path. A table the tool has no answer for says so, and a column it cannot
prove carries the reason: unknown is never turned into "starts here".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from stack_lineage.catalog import ColumnTrace, LineageCatalog
from stack_lineage.connectors import read_connectors
from stack_lineage.dashboards import Card, DashboardReader, Metrics
from stack_lineage.errors import LineageError
from stack_lineage.model import Column, Dataset, InputField, OutputLineage, Transformation
from stack_lineage.sources import JobRun, PipelineReader, read_cdc_jobs
from stack_lineage.specs import SilverJob
from stack_lineage.usage import Usage, UsageFinder

from portal_server.connections import Additions, AwayError, Connection
from portal_server.connections.run_records import BROKEN, Record, RunRecords, same_job
from portal_server.connectors.object_store import Store
from portal_server.dashboards import dashboard_files
from portal_server.pipelines import APPLIER

Json = dict[str, Any]
PIPELINES = "airflow/dags/domains"
METRICS = "analytics/metrics"
INSTALLED_CONNECTORS = "k8s/charts/kafka/values.yaml"
NOT_COVERED = "the lineage tool does not follow this table"
CHANGED = "the job was changed after its last run, {:%d %b %Y, %H:%M} UTC"
# The reasons of the tool that a business user would not understand, in plain words.
PLAIN = {
    "the job has no `select`, and neither a result line nor the bronze files were given": (
        "the job does not list the columns it keeps, and nobody has written down which ones there are"
    ),
    "the job names no columns, and neither a result line nor the bronze files were given": (
        "the job copies the columns without naming them, and nobody has written down which ones there are"
    ),
    "the query has a `*` or an expression without alias": (
        "the job does not name every column it copies, and nobody has written down which ones there are"
    ),
    "it hashes every column, and not all are known": (
        "it is made from every column, and not all of them are known"
    ),
    "bronze may not have this column": "the raw table may not have this column",
    "the columns of the table are not known": "nobody has written down which columns the table has",
    (
        "the job names no columns, and the Delta table was not read (--read-lake); if it has this column,"
        " it is a copy of the source column with the same name"
    ): (
        "every column of the company system is copied under its own name, "
        "and only the lake says which ones have arrived"
    ),
    "a job reads this column, and the job that writes the table does not make it": (
        "the job that writes it gives no column with this name"
    ),
}
STEPS = {
    "trim": "spaces at the ends removed",
    "empty_to_null": "empty text becomes no value",
    "null_values": "words that mean empty become no value",
    "lowercase": "made lower case",
    "uppercase": "made upper case",
    "default for NULL": "a value filled in where there is none",
    "sha256": "turned into a code that hides it (sha256)",
}
NOT_PROVEN = re.compile(r"(.*) if it is a string, its type is not known")
ROWS = {
    "source.where": "a filter keeps only some rows",
    "filter": "a filter keeps only some rows",
    "deduplicate key": "rows with the same value are kept once",
    **dict.fromkeys(("WHERE", "HAVING", "QUALIFY"), "a filter keeps only some rows"),
    **dict.fromkeys(("JOIN ON", "JOIN USING"), "rows of two tables are put together by it"),
    **dict.fromkeys(("GROUP BY", "GROUP BY ALL"), "there is one row for each of its values"),
    "deduplicate order; a tie is decided by the other columns": "says which of two copies of a row stays",
}


# What a query did with a value, when the tool gives no steps.
KINDS = {
    "TRANSFORMATION": "calculated from it",
    "AGGREGATION": "calculated over many rows",
    "CONDITIONAL": "only decides which value or which rows count",
}


class Lineage:
    kind, title = "lineage", "Lineage"
    after_others = True
    """The lake knows the columns of tables that nobody has described."""

    def __init__(self, repository: Path, records: RunRecords | None = None) -> None:
        self._repository, self._records = repository, records

    def read(self, tables: Sequence[Json]) -> Additions:
        # Read again on each visit, like the files: it takes a fraction of a second.
        runs, unread = self._jobs()
        answers = _Answers(runs, unread, tables)
        if self._records:
            answers.add_records(self._records.read(answers.jobs_with_unknowns()))
        answers.add_cards(self._repository)
        return Additions(answers.news)

    def routes(self) -> APIRouter | None:
        return None

    def _jobs(self) -> tuple[list[JobRun], dict[str, list[str]]]:
        """The jobs of all pipelines, and what could not be read, per pipeline."""
        runs: list[JobRun] = []
        unread: dict[str, list[str]] = {}
        reader = PipelineReader()
        for path in sorted((self._repository / PIPELINES).glob("*/[!_]*.yaml")):
            pipeline = f"{path.parent.name}__{path.stem}"
            try:
                found = reader.read(path)
            except LineageError as error:
                unread[pipeline] = [self._text(error)]
                continue
            runs += found
            for run in found:
                if run.problem:
                    task = run.label.removeprefix(f"{pipeline}.")
                    unread.setdefault(pipeline, []).append(f"{task}: {run.problem}")
        if unread and not runs:
            raise AwayError("The lineage tool cannot read any pipeline.")
        return runs + self._live_jobs(unread), unread

    def _live_jobs(self, unread: dict[str, list[str]]) -> list[JobRun]:
        """What the CDC applier writes, one entry per table."""
        applier = self._repository / APPLIER
        try:
            runs = read_cdc_jobs(applier)
        except LineageError:
            return []  # the catalog has no live table then, and says why when the file is there
        problem = ""
        try:
            runs = read_cdc_jobs(applier, read_connectors(self._repository / INSTALLED_CONNECTORS))
        except LineageError as error:
            problem = self._text(error)
        for run in runs:
            if reason := problem or run.problem:
                job = run.label.removeprefix(f"{applier}.").split(": ")[0]
                unread[f"cdc-applier {job}"] = [reason]
        return [] if problem else runs

    def _text(self, error: LineageError) -> str:
        return str(error).replace(f"{self._repository}/", "")


class _Answers:
    def __init__(self, runs: Sequence[JobRun], unread: dict[str, list[str]], tables: Sequence[Json]):
        self._unread = unread
        self._tables = {table["id"]: table for table in tables}
        self._by_path = {table["path"]: table for table in tables if "path" in table}
        self._runs = {run.job.target.name: run for run in runs if run.job}
        self._catalog = LineageCatalog(runs, self._described_columns, self._raw_types)
        self.news: dict[str, Json] = {}
        for table in self._by_path.values():
            self._table(table)

    def jobs_with_unknowns(self) -> dict[str, Mapping[str, Any]]:
        """Path of a clean table in the lake -> its job, which keeps records and leaves a column unknown."""
        jobs = {}
        for path, table in self._by_path.items():
            run = self._runs.get(path)
            asked = table["layer"] == "silver" and "lake" in table and self._unknown(table)
            if asked and run and run.job and run.job.raw.get("run_log"):
                jobs[path] = run.job.raw
        return jobs

    def add_records(self, records: Mapping[str, Record | str]) -> None:
        for path, record in records.items():
            table, run = self._by_path[path], self._runs[path]
            assert run.job is not None, "only tables with a job are asked about"
            if isinstance(record, Record) and same_job(record.job, run.job.raw):
                self._from_run(table, run.job.target, replace(run, result=record.result), record.ended)
                continue
            why = record if isinstance(record, str) else CHANGED.format(record.ended)
            for column in self._unknown(table).values():
                column["unknown"] += f"; {why}"

    def add_cards(self, repository: Path) -> None:
        """Which cards of the dashboards use each column of the tables that dashboards read."""
        cards, unread = self._cards(repository)
        read = {dataset.name for card in cards for dataset in card.lineage.inputs}
        asked = [
            table
            for path, table in self._by_path.items()
            if unread or table["layer"] == "gold" or path in read
        ]
        for table in (table for table in asked if "lineage" not in self._of(table["id"])):
            dataset = self._catalog.find_dataset(table["path"])
            for name in list(self._of(table["id"])["columns"]):
                finder = UsageFinder(self._catalog, cards, dataset, name)
                used = [_use(card, usage) for card, usage in finder.cards() if usage.is_used or usage.doubts]
                self._column(table, name).update({"cards": used + unread} if used or unread else {})

    def _cards(self, repository: Path) -> tuple[list[Card], list[Json]]:
        """And the files that cannot be read: their cards can use every column."""
        cards: list[Card] = []
        unread: list[Json] = []
        folder = repository / METRICS
        metrics = Metrics(folder if folder.is_dir() else None)
        for path in dashboard_files(repository):
            try:
                cards += DashboardReader(self._catalog, metrics=metrics).read(path)
            except LineageError:
                unread.append({"name": path.relative_to(repository).as_posix(), "use": "unknown"})
        return cards, unread

    def _from_run(self, table: Json, dataset: Dataset, run: JobRun, ended: datetime) -> None:
        catalog = LineageCatalog(({**self._runs, dataset.name: run}).values(), self._described_columns)
        for name, column in self._unknown(table).items():
            step = catalog.trace(dataset, name, exists=True)
            if step.unknown is not None:
                column["unknown"] += f"; {BROKEN}"
                continue
            self._follow(table, step)
            if "unknown" not in column:
                column["fromRun"] = ended.isoformat()

    def _unknown(self, table: Json) -> dict[str, Json]:
        """Not the columns that are only in the definition: no run wrote them."""
        missing = {column["name"] for column in table["columns"] if column.get("missing")}
        columns = self._of(table["id"])["columns"]
        return {
            name: column for name, column in columns.items() if "unknown" in column and name not in missing
        }

    def _described_columns(self, dataset: Dataset, _job: Any) -> list[Column] | None:
        table = self._by_path.get(dataset.name)
        if table is None or not table["described"]:
            return None
        return [Column(column["name"]) for column in table["columns"] if not column.get("missing")]

    def _raw_types(self, job: SilverJob, _run: JobRun) -> dict[str, str]:
        """What the raw columns are in the lake, when the clean table there was made from that same load."""
        raw, clean = self._by_path.get(job.source.name, {}), self._by_path.get(job.target.name, {})
        loads = [table.get("lake", {}).get("loaded") for table in (raw, clean)]
        if loads[0] is None or loads[0] != loads[1]:
            return {}
        return {column["name"]: column["stored"] for column in raw["columns"] if "stored" in column}

    def _table(self, table: Json) -> None:
        news = self._of(table["id"])
        try:
            dataset = self._catalog.find_dataset(table["path"])
        except LineageError:
            news["lineage"] = self._why_not(table)
            return
        output = self._catalog.output(dataset)
        assert output is not None, "find_dataset names only datasets that a job writes"
        self._columns(table, dataset, output)
        self._rows(table, output)

    def _columns(self, table: Json, dataset: Dataset, output: OutputLineage) -> None:
        gaps = {gap.column: gap.reason for gap in reversed(output.gaps) if gap.scope == "columns"}
        has_all = table["described"] or "lake" in table
        if None in gaps and not has_all:
            self._of(table["id"])["columnsUnknown"] = _plain(gaps[None])
        for column in table["columns"]:
            name, missing = column["name"], column.get("missing", False)
            self._ask(table, dataset, name, exists=has_all and not missing)
            if missing and "unknown" in self._column(table, name):
                self._set_unknown(table, name, "it is not in the files of the lake")
        if not table["columns"]:
            named = [name for name in dict.fromkeys([*output.columns, *gaps]) if name]
            for name in (name for name in named if not name.startswith("_")):
                self._ask(table, dataset, name, exists=False)

    def _why_not(self, table: Json) -> str:
        unread = self._unread.get(table.get("madeBy", {}).get("pipeline", ""))
        if not unread:
            return NOT_COVERED
        return f"{NOT_COVERED}; it cannot read these jobs of the pipeline: {'; '.join(unread)}"

    def _rows(self, table: Json, output: OutputLineage) -> None:
        deciders = []
        for found in output.row_inputs:
            source = self._input_table(table, found.dataset)
            if source is None:
                continue
            self._ask(source, found.dataset, found.column, exists=True)
            deciders.append({"column": f"{source['id']}.{found.column}", "why": _why_it_decides(found)})
        news = self._of(table["id"])
        news["rowDeciders"] = deciders
        unknown = [_plain(gap.reason) for gap in output.gaps if gap.scope == "rows"]
        if len(deciders) < len(output.row_inputs):
            unknown.append("a job reads a table that the portal does not list")
        if unknown:
            news["rowsUnknown"] = list(dict.fromkeys(unknown))

    def _ask(self, table: Json, dataset: Dataset, name: str, exists: bool) -> None:
        """``exists``: the table has the column, says a job that reads it, its definition or the lake."""
        try:
            step = self._catalog.trace(dataset, name, exists=exists)
        except LineageError:
            self._set_unknown(table, name, "the job that writes it gives no column with this name")
            return
        self._follow(table, step)

    def _follow(self, table: Json, step: ColumnTrace) -> None:
        column = self._column(table, step.column)
        if step.unknown is not None:
            self._set_unknown(table, step.column, _plain(step.unknown))
        elif step.output is None:
            if table["layer"] != "source":
                self._set_unknown(table, step.column, "the lineage tool finds no job that writes it")
        elif not step.parents:
            column.pop("unknown", None)
            column["generated"] = True
        else:
            self._parents(table, step)

    def _parents(self, table: Json, step: ColumnTrace) -> None:
        refs, hows = [], []
        personal = self._is_personal(table, step.column)
        for found, parent in step.parents:
            source = self._input_table(table, found.dataset)
            if source is None:
                self._set_unknown(table, step.column, "it is made from a table that the portal does not list")
                return
            refs.append(f"{source['id']}.{found.column}")
            hows.append(_how(found.how))
            if personal:
                self._column(source, found.column)["personal"] = True
            self._follow(source, parent)
        column = self._column(table, step.column)
        column.pop("unknown", None)
        column["from"] = refs
        column["how"] = ", ".join(dict.fromkeys(hows))

    def _input_table(self, reader: Json, dataset: Dataset) -> Json | None:
        """The table of the portal that a dataset of the tool is, among the ones `reader` reads."""
        if found := self._by_path.get(dataset.name):
            return found
        # A table of a source system is `database.schema.table` to the tool, and `schema.table` to the portal.
        inputs = [self._tables[table_id] for table_id in reader["inputs"] if table_id in self._tables]
        of_systems = [table for table in inputs if table["layer"] == "source"]
        matching = [table for table in of_systems if f".{dataset.name}".endswith(f".{table['name']}")]
        return max(matching, key=lambda table: len(table["name"]), default=None)

    def _of(self, table_id: str) -> Json:
        return self.news.setdefault(table_id, {"columns": {}})

    def _is_new(self, table: Json, name: str) -> bool:
        return all(column["name"] != name for column in table["columns"])

    def _is_personal(self, table: Json, name: str) -> bool:
        listed = any(column["name"] == name and column.get("personal") for column in table["columns"])
        return listed or bool(self._of(table["id"])["columns"].get(name, {}).get("personal"))

    def _column(self, table: Json, name: str) -> Json:
        columns = self._of(table["id"])["columns"]
        if name not in columns:
            columns[name] = {"seenByLineage": True} if self._is_new(table, name) else {}
        return columns[name]

    def _set_unknown(self, table: Json, name: str, reason: str) -> None:
        column = self._column(table, name)
        if "from" not in column:
            column["unknown"] = reason


def _use(card: Card, usage: Usage) -> Json:
    """`shows`: a number or a name on the card is made of it; `decides`: only which ones, or which rows."""
    use = "shows" if usage.values else "decides" if usage.is_used else "unknown"
    return {"dashboard": card.dashboard, "name": card.name, "use": use}


def _plain(reason: str) -> str:
    for technical, plain in PLAIN.items():
        reason = reason.replace(technical, plain)
    return reason


def _how(how: Transformation) -> str:
    """What was done to the value, in plain words. A step without a translation is shown as the tool says."""
    if how.subtype == "IDENTITY":
        return "unchanged"
    if how.subtype is None:
        return f"maybe changed: {_steps(how.description)}" if how.description else "we cannot tell how"
    return _steps(how.description) or KINDS.get(how.subtype, how.subtype.lower().replace("_", " "))


def _steps(description: str) -> str:
    if not description:
        return ""
    unsure = NOT_PROVEN.fullmatch(description.rsplit(", cast to ", 1)[-1])
    if unsure is None:
        return ", ".join(_step(step) for step in description.split(", "))
    # "cast to T, empty_to_null if it is a string, ...": the condition holds for the steps after the cast.
    steps = description.removesuffix(" if it is a string, its type is not known").split(", ")
    sure = [_step(step) for step in steps if step.startswith("cast to ")]
    maybe = [_step(step) for step in steps if not step.startswith("cast to ")]
    return ", ".join([*sure, f"if it is text: {', '.join(maybe)}"])


def _step(step: str) -> str:
    if step.startswith("cast to "):
        return f"changed to the type {step.removeprefix('cast to ')}"
    return STEPS.get(step, step)


def _why_it_decides(found: InputField) -> str:
    text = found.how.description
    if rule := re.fullmatch(r"rule (.+) \((drop|quarantine)\)", text):
        return f"a row that breaks the check {rule[1]} is set aside"
    if text.startswith("cast failure"):
        return "a row is set aside when this value cannot be converted"
    kind = (found.how.subtype or "").lower()
    return ROWS.get(text) or text or f"the query uses it to choose rows ({kind})"


def connect(settings: Mapping[str, str], repository: Path) -> Connection:
    lake = settings.get("PORTAL_LAKE_URI")
    return Lineage(repository, RunRecords(Store(settings, lake)) if lake else None)
