"""Compare the lake with the source tables: bronze, silver and quarantine key by key, gold measure
by measure.

It also compares the columns of silver and gold with the table definitions, and checks the stored
quality results of the silver and gold jobs, the run records and the reports about new columns.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg
import pyarrow.dataset as ds
import pymysql
from pyarrow.fs import FileSelector, S3FileSystem

from pipeline_e2e.columns import Columns, compare_columns, written_columns
from pipeline_e2e.datasets import (
    DATASETS,
    Dataset,
    key_differences,
    records_problem,
    report_problem,
    results_problem,
)
from pipeline_e2e.gold_check import GOLD_TABLES, Row, compare_gold
from pipeline_e2e.pipeline import written_tables


class KeySource(Protocol):
    def keys(self, dataset: Dataset, condition: str) -> list[Any]: ...


class KeyLake(Protocol):
    def keys(self, layer: str, dataset: Dataset) -> list[Any]: ...


class ResultLake(Protocol):
    def quality_results(self, layer: str) -> list[dict[str, str]]: ...


class SourceDatabases:
    """The two source databases, read as `bronze_reader` like the bronze jobs do."""

    def __init__(self, environment: Mapping[str, str], tables: Sequence[Dataset] = DATASETS) -> None:
        self._tables = tables
        host = environment.get("SOURCE_HOST", "127.0.0.1")
        self._connections: dict[str, Any] = {
            "commerce": psycopg.connect(
                host=host,
                port=int(environment["COMMERCE_PORT"]),
                dbname="commerce",
                user="bronze_reader",
                password=environment["COMMERCE_PASSWORD"],
            ),
            "operations": pymysql.connect(
                host=host,
                port=int(environment["OPERATIONS_PORT"]),
                database="operations",
                user="bronze_reader",
                password=environment["OPERATIONS_PASSWORD"],
            ),
        }

    def keys(self, dataset: Dataset, condition: str) -> list[Any]:
        with self._connections[dataset.database].cursor() as cursor:
            cursor.execute(f"SELECT {dataset.key} FROM {dataset.table} WHERE {condition}")
            return [key for (key,) in cursor.fetchall()]

    def rows(self, dataset: str) -> list[Row]:
        """The rows of a table that silver keeps, which are the ones gold is built from."""
        table = next(item for item in self._tables if item.name == dataset)
        with self._connections[table.database].cursor() as cursor:
            cursor.execute(f"SELECT * FROM {table.table} WHERE {table.silver_condition}")
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

    def columns(self, dataset: Dataset) -> set[str]:
        with self._connections[dataset.database].cursor() as cursor:
            cursor.execute(f"SELECT * FROM {dataset.table} WHERE FALSE")
            return {column[0] for column in cursor.description}


class Lake:
    """The Parquet datasets of the lake, addressed by layer."""

    def __init__(self, environment: Mapping[str, str]) -> None:
        self._bucket = environment["LAKE_BUCKET"]
        self._files = S3FileSystem(
            endpoint_override=environment["AWS_ENDPOINT_URL_S3"],
            access_key=environment["AWS_ACCESS_KEY_ID"],
            secret_key=environment["AWS_SECRET_ACCESS_KEY"],
            region=environment.get("AWS_REGION", "us-east-1"),
        )

    def keys(self, layer: str, dataset: Dataset) -> list[Any]:
        table = self.dataset(f"{layer}/commerce/{dataset.name}").to_table(columns=[dataset.key])
        return table.column(dataset.key).to_pylist()

    def quality_results(self, layer: str) -> list[dict[str, str]]:
        columns = ["run_id", "target", "status"]
        return self.dataset(f"quality/{layer}").to_table(columns=columns).to_pylist()

    def run_records(self, layer: str) -> list[dict[str, Any]]:
        return self._json_below(f"_runs/{layer}")

    def column_reports(self) -> list[dict[str, Any]]:
        return self._json_below("quality/columns/commerce")

    def _json_below(self, folder: str) -> list[dict[str, Any]]:
        files = self._files.get_file_info(FileSelector(f"{self._bucket}/{folder}", recursive=True))
        return [self._json(file.path) for file in files if file.is_file]

    def _json(self, path: str) -> dict[str, Any]:
        with self._files.open_input_stream(path) as stream:
            return json.loads(stream.read())

    def gold(self, name: str) -> list[Row]:
        return self.dataset(f"gold/commerce/{name}").to_table().to_pylist()

    def columns(self, layer: str, name: str) -> Columns:
        return written_columns(self.dataset(f"{layer}/commerce/{name}").schema, layer)

    def dataset(self, path: str) -> ds.Dataset:
        """The Parquet files below a path of the bucket; FileNotFoundError when there is no folder."""
        return ds.dataset(f"{self._bucket}/{path}", filesystem=self._files, format="parquet")


@dataclass(frozen=True)
class LayerResult:
    dataset: str
    layer: str
    count: int
    problem: str | None
    counted: str = "rows"


def compare_layers(source: KeySource, lake: KeyLake) -> Iterator[LayerResult]:
    """Bronze must hold every source row, silver every row its rules do not reject, once."""
    for dataset in DATASETS:
        for layer, condition in (("bronze", "TRUE"), ("silver", dataset.silver_condition)):
            yield _compare_layer(source, lake, dataset, layer, condition)
        if dataset.rejects_rows:
            yield _compare_quarantine(source, lake, dataset)


def _compare_layer(
    source: KeySource, lake: KeyLake, dataset: Dataset, layer: str, condition: str
) -> LayerResult:
    try:
        found = lake.keys(layer, dataset)
    except FileNotFoundError as error:
        return LayerResult(dataset.name, layer, 0, f"no dataset in the lake: {error}")
    return LayerResult(
        dataset.name, layer, len(found), key_differences(source.keys(dataset, condition), found)
    )


def _compare_quarantine(source: KeySource, lake: KeyLake, dataset: Dataset) -> LayerResult:
    """The rows that silver leaves out. No files means that the last run rejected nothing."""
    try:
        found = lake.keys("quarantine", dataset)
    except FileNotFoundError:
        found = []
    rejected = source.keys(dataset, f"NOT ({dataset.kept_in_silver})")
    problem = key_differences(rejected, found) if rejected or found else None
    return LayerResult(dataset.name, "quarantine", len(found), problem)


def check_results(lake: ResultLake, layer: str, tables: Collection[str]) -> LayerResult:
    """What the rules of every job of the layer found must be stored, and be good."""
    try:
        rows = lake.quality_results(layer)
    except FileNotFoundError as error:
        return LayerResult(layer, "quality", 0, f"no quality results in the lake: {error}")
    return LayerResult(layer, "quality", len(rows), results_problem(layer, tables, rows))


def _check_records(lake: Lake, layer: str) -> LayerResult:
    try:
        records = lake.run_records(layer)
    except FileNotFoundError as error:
        return LayerResult(layer, "_runs", 0, f"no run records in the lake: {error}")
    return LayerResult(layer, "_runs", len(records), records_problem(layer, records))


def _check_reports(lake: Lake) -> LayerResult:
    try:
        reports = lake.column_reports()
    except FileNotFoundError as error:
        return LayerResult("columns", "quality", 0, f"no column report in the lake: {error}")
    return LayerResult("columns", "quality", len(reports), report_problem(reports), "reports")


def check_lake() -> bool:
    """Print one line per dataset and layer; True when all of them are right."""
    source, lake = SourceDatabases(os.environ), Lake(os.environ)
    results = [
        *compare_layers(source, lake),
        *(LayerResult(name, "gold", rows, problem) for name, rows, problem in compare_gold(source, lake)),
        *(
            LayerResult(name, f"{layer} definition", columns, problem, "columns")
            for layer in ("silver", "gold")
            for name, columns, problem in compare_columns(lake, layer, written_tables(layer))
        ),
        check_results(lake, "silver", {dataset.name for dataset in DATASETS}),
        check_results(lake, "gold", {table.name for table in GOLD_TABLES}),
        *(_check_records(lake, layer) for layer in ("bronze", "silver")),
        _check_reports(lake),
    ]
    for result in results:
        print(f"{result.layer}/{result.dataset}: {result.problem or f'ok, {result.count} {result.counted}'}")
    return not any(result.problem for result in results)
