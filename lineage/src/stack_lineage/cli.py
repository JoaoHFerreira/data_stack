"""Command line. Exit codes: 0 answered, 1 cannot be served, 2 wrong usage."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from stack_lineage.catalog import LineageCatalog
from stack_lineage.connectors import read_connectors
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
from stack_lineage.specs import BronzeJob, CdcTable, GoldJob, Job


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


def _catalog(options: argparse.Namespace) -> LineageCatalog:
    catalog = LineageCatalog(JobArguments.read(options), read_bronze_columns if options.read_lake else None)
    for run in catalog.problems:
        sys.stderr.write(f"unknown lineage: {run.label}: {run.problem}\n")
    return catalog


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

    for command in (columns, events):
        JobArguments.add_to(command)
        command.add_argument(
            "--read-lake",
            action="store_true",
            help="read the column names and types of the tables in the lake",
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
