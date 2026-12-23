"""Command line. Exit codes: 0 answered, 1 cannot be served, 2 wrong usage."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from stack_lineage.catalog import LineageCatalog
from stack_lineage.connectors import read_connectors
from stack_lineage.dashboards import Card, DashboardReader, TableDefinitions
from stack_lineage.errors import LineageError
from stack_lineage.follow import RowFollower
from stack_lineage.lake import LakeDataset
from stack_lineage.live_report import live_lines
from stack_lineage.live_rows import DEFAULT_LOOK_BACK, LiveRows
from stack_lineage.model import Column, Dataset
from stack_lineage.openlineage import job_event, run_event
from stack_lineage.replay import ENGINES
from stack_lineage.report import dataset_lines, row_lines, trace_lines
from stack_lineage.row_report import answer_lines
from stack_lineage.sources import JobRun, PipelineReader, read_cdc_jobs, read_job_file, read_records
from stack_lineage.specs import BronzeJob, CdcTable, GoldJob, Job, SilverJob
from stack_lineage.usage import UsageFinder
from stack_lineage.usage_report import usage_lines


class JobArguments:
    """The options that say which jobs to read, shared by every command."""

    @staticmethod
    def add_to(parser: argparse.ArgumentParser) -> None:
        group = parser.add_argument_group("jobs", "at least one; each can be repeated")
        group.add_argument("--pipeline", type=Path, action="append", default=[], help="pipeline YAML")
        group.add_argument("--job", type=Path, action="append", default=[], help="job file (YAML or JSON)")
        group.add_argument("--record", type=Path, action="append", default=[], help="run record, or a folder")
        group.add_argument(
            "--cdc",
            type=Path,
            action="append",
            default=[],
            help="values of the cdc-applier chart, or a job file of the applier",
        )
        parser.add_argument(
            "--connectors",
            type=Path,
            action="append",
            default=[],
            help="the connectors behind --cdc: values of the kafka chart, an instance file, or rendered JSON",
        )
        parser.add_argument(
            "--var", action="append", default=[], metavar="NAME=VALUE", help="Airflow variable of a pipeline"
        )

    @staticmethod
    def read(options: argparse.Namespace) -> list[JobRun]:
        variables = dict(_name_and_value(text, "--var") for text in options.var)
        runs = [run for path in options.pipeline for run in PipelineReader(variables).read(path)]
        runs += [read_job_file(path) for path in options.job]
        connectors = [found for path in options.connectors for found in read_connectors(path)]
        runs += [run for path in options.cdc for run in read_cdc_jobs(path, connectors)]
        records = [run for path in options.record for run in read_records(path)]
        runs += sorted(records, key=lambda run: run.finished_at)  # the latest wins, as it does in the lake
        if not runs:
            raise LineageError("no job: give --pipeline, --job, --record or --cdc")
        return runs


def _name_and_value(text: str, option: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not separator or not name:
        raise LineageError(f"{option} needs NAME=VALUE, not {text!r}")
    return name, value


def read_bronze_columns(dataset: Dataset, job: Job) -> Sequence[Column] | None:
    """The schema of the files in the lake: names and types only, no row is read."""
    if isinstance(job, CdcTable | GoldJob):
        return LakeDataset(dataset, job.raw.get("s3")).columns()
    block = job.raw.get("target" if isinstance(job, BronzeJob) else "source") or {}
    return LakeDataset(dataset, block.get("s3")).columns()


def same_load_types(silver: LakeDataset, bronze: LakeDataset) -> Mapping[str, str]:
    """The types of the bronze columns, or none: bronze may not hold the load that silver was made from."""
    loaded = silver.loaded_at()
    if loaded is None or loaded != bronze.loaded_at():
        return {}
    return {column.name: column.type for column in bronze.columns() or () if column.type}


class ColumnSources:
    """The columns of a table: from the lake, else their names from its definition; each only if given."""

    def __init__(self, options: argparse.Namespace):
        folder: Path | None = getattr(options, "tables", None)
        self.definitions = TableDefinitions(folder) if folder else None
        self._read_lake: bool = options.read_lake
        self._writers: dict[Dataset, set[str | None]] = {}  # a folder of records asks many times

    def columns(self, dataset: Dataset, job: Job) -> Sequence[Column] | None:
        found = read_bronze_columns(dataset, job) if self._read_lake else None
        return self.definitions.columns(dataset) if found is None and self.definitions else found

    def raw_types(self, job: SilverJob, run: JobRun) -> Mapping[str, str]:
        """Of the bronze columns that this run read. Its record holds only the types that it wrote."""
        if not self._read_lake or run.result is None:
            return {}
        silver = LakeDataset(job.target, job.raw["target"].get("s3"))
        if job.target not in self._writers:
            self._writers[job.target] = {file.run_id for file in silver.files()}
        if self._writers[job.target] != {run.result.get("run_id")}:
            return {}
        return same_load_types(silver, LakeDataset(job.source, job.raw["source"].get("s3")))


def _catalog(options: argparse.Namespace) -> LineageCatalog:
    sources = ColumnSources(options)
    catalog = LineageCatalog(JobArguments.read(options), sources.columns, sources.raw_types)
    for run in catalog.problems:
        sys.stderr.write(f"unknown lineage: {run.label}: {run.problem}\n")
    return catalog


def _cards(options: argparse.Namespace, catalog: LineageCatalog) -> list[Card]:
    reader = DashboardReader(catalog, ColumnSources(options).definitions)
    return [card for path in options.dashboards for card in reader.read(path)]


def print_events(options: argparse.Namespace) -> Iterator[str]:
    now = dt.datetime.now(dt.UTC)
    for resolved in _catalog(options).resolved:
        result = resolved.run.result
        event = job_event(resolved.lineage, now) if result is None else run_event(resolved.lineage, result)
        yield json.dumps(event, ensure_ascii=False)


def print_columns(options: argparse.Namespace) -> Iterator[str]:
    catalog = _catalog(options)
    if options.dataset is None:
        for resolved in catalog.resolved:
            yield from dataset_lines(resolved.lineage.outputs[0])
        return
    dataset = catalog.find_dataset(options.dataset)
    output = catalog.output(dataset)
    assert output is not None
    if options.column is None:
        yield from dataset_lines(output)
        return
    yield from trace_lines(catalog.trace(dataset, options.column))
    yield from row_lines(output)


def print_cards(options: argparse.Namespace) -> Iterator[str]:
    if not options.dashboards:
        raise LineageError("no dashboard: give --dashboards")
    catalog = _catalog(options)
    cards = _cards(options, catalog)
    if options.card is None:
        for card in cards:
            yield from dataset_lines(card.output)
        return
    output = _card_named(options.card, cards).output
    unknown = [gap.column for gap in output.gaps if gap.scope == "columns" and gap.column]
    names = [options.column] if options.column else [*output.columns, *unknown]
    for name in names:
        yield from trace_lines(catalog.trace_output(output, name))
    if not names:
        yield from dataset_lines(output)
        return
    yield from row_lines(output)


def _card_named(name: str, cards: Sequence[Card]) -> Card:
    found = [card for card in cards if name in (card.name, f"{card.dashboard}/{card.name}")]
    if len(found) != 1:
        names = ", ".join(f"{card.dashboard}/{card.name}" for card in found or cards)
        raise LineageError(f"{name} is {'more than one card' if found else 'not a card'}: {names}")
    return found[0]


def print_usage(options: argparse.Namespace) -> Iterator[str]:
    catalog = _catalog(options)
    dataset = catalog.find_dataset(options.dataset, inputs_too=True)
    output = catalog.output(dataset)
    if options.column and output is not None:
        catalog.trace_output(output, options.column)  # raises when the table certainly has no such column
    finder = UsageFinder(catalog, _cards(options, catalog), dataset, options.column)
    yield f"{dataset}  {options.column}" if options.column else str(dataset)
    if options.column and not (_is_listed(options, dataset) or finder.names_the_column()):
        yield "  nothing names this column: check that the table has it"
    yield from usage_lines(finder, with_cards=bool(options.dashboards))


def _is_listed(options: argparse.Namespace, dataset: Dataset) -> bool:
    definitions = ColumnSources(options).definitions
    listed = definitions.columns(dataset) if definitions else None
    return options.column in [column.name for column in listed or ()]


def print_rows(options: argparse.Namespace) -> Iterator[str]:
    key = dict(_name_and_value(text, "the key") for text in options.key)
    # The lake is read anyway to follow a row, so its columns need no permission.
    options.read_lake = True
    catalog = _catalog(options)
    dataset = catalog.find_dataset(options.dataset, inputs_too=True)
    live = LiveRows(catalog, options.look_back)
    follower = RowFollower(catalog, options.engine, options.work_dir)
    if follower.reads(dataset) or not live.tables_of(dataset):
        for answer in follower.follow(options.dataset, key):
            yield from answer_lines(answer, follower)
    for live_answer in live.follow(dataset, key):
        yield from live_lines(live_answer)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stack-lineage", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    columns: Any = commands.add_parser("columns", help="where the columns of a dataset come from")
    columns.add_argument("dataset", nargs="?", help="for example silver.commerce.orders; default: all")
    columns.add_argument("column", nargs="?", help="follow this column back to the source")
    columns.set_defaults(command=print_columns)

    events: Any = commands.add_parser("events", help="print one OpenLineage event per job, as JSON lines")
    events.set_defaults(command=print_events)

    rows: Any = commands.add_parser(
        "row", help="follow one row to its source, or say why it is not in silver"
    )
    rows.add_argument("dataset", help="where the key is from: a silver table, a bronze one or a source table")
    rows.add_argument("key", nargs="+", metavar="COLUMN=VALUE", help="in the names of that dataset")
    rows.add_argument("--engine", choices=ENGINES, help="default: the one of the pipeline or the run record")
    rows.add_argument("--work-dir", type=Path, help="where to put the temporary copy of the bronze rows")
    rows.add_argument(
        "--look-back",
        type=int,
        default=DEFAULT_LOOK_BACK,
        metavar="VERSIONS",
        help="versions of a CDC table to read for a row that is gone (default: %(default)s)",
    )
    rows.set_defaults(command=print_rows)
    JobArguments.add_to(rows)

    cards: Any = commands.add_parser("card", help="where the numbers of a dashboard card come from")
    cards.add_argument(
        "card", nargs="?", help='its name, for example "Net sales"; default: all, one step back'
    )
    cards.add_argument("column", nargs="?", help="only this column of the card")
    cards.set_defaults(command=print_cards)

    usage: Any = commands.add_parser("uses", help="which tables and dashboard cards use a table or a column")
    usage.add_argument("dataset", help="for example silver.commerce.orders, or a table of a source database")
    usage.add_argument("column", nargs="?", help="default: whatever reads the table")
    usage.set_defaults(command=print_usage)

    for command in (cards, usage):
        command.add_argument(
            "--dashboards",
            type=Path,
            action="append",
            default=[],
            help="a dashboard file, or a folder with them",
        )

    for command in (columns, events, cards, usage):
        JobArguments.add_to(command)
        command.add_argument(
            "--read-lake",
            action="store_true",
            help="read the column names and types of the tables in the lake",
        )
        command.add_argument(
            "--tables",
            type=Path,
            help="folder with the table definitions: the columns of tables that are not read from the lake",
        )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    try:
        for line in options.command(options):
            sys.stdout.write(f"{line}\n")
    except LineageError as exc:
        sys.stderr.write(f"stack-lineage: {exc}\n")
        return 1
    return 0
