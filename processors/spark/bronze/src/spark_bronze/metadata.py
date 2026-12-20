"""The ``_ingested_at`` and ``_source`` columns added to every row of a run."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

from pyspark.sql import DataFrame
from pyspark.sql import functions as F
from pyspark.sql.types import StringType, TimestampType

from spark_bronze.errors import JobRuntimeError

INGESTED_AT = "_ingested_at"
SOURCE = "_source"
METADATA_COLUMNS = (INGESTED_AT, SOURCE)


def ingestion_timestamp(now: dt.datetime | None = None) -> dt.datetime:
    """The run's ``_ingested_at``: UTC, microsecond precision."""
    now = now or dt.datetime.now(dt.UTC)
    return now.astimezone(dt.UTC)


def check_no_conflict(columns: Iterable[str]) -> None:
    clashes = sorted(set(columns) & set(METADATA_COLUMNS))
    if clashes:
        raise JobRuntimeError(
            f"the source already has column(s) {', '.join(clashes)}; set target.add_metadata_columns: false "
            "or rename them in a query"
        )


def add_metadata_columns(df: DataFrame, source_uri: str, ingested_at: dt.datetime) -> DataFrame:
    check_no_conflict(df.columns)
    return df.withColumns(
        {
            INGESTED_AT: F.lit(ingested_at).cast(TimestampType()),
            SOURCE: F.lit(source_uri).cast(StringType()),
        }
    )
