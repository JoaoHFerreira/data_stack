"""Read the source table or query through Spark's JDBC data source.

Before the read, one JDBC connection (see :mod:`spark_bronze.jdbc`) fetches the source's
column types, to override the ones Spark maps badly (``customSchema``), and, for a
parallel read without explicit bounds, ``MIN``/``MAX`` of the partition column.
"""

from __future__ import annotations

import datetime as dt
import itertools
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from spark_bronze.errors import JobValidationError, describe
from spark_bronze.jdbc import Bound, JdbcClient
from spark_bronze.job import Job

if TYPE_CHECKING:
    from pyspark.sql import DataFrame, SparkSession

log = logging.getLogger(__name__)

_ISO_DATE_LENGTH = len("YYYY-MM-DD")


@dataclass(frozen=True)
class Partitioning:
    """How the read is split into Spark partitions (one JDBC query each)."""

    column: str | None = None
    lower: Bound | None = None
    upper: Bound | None = None
    num_partitions: int | None = None
    predicates: tuple[str, ...] = ()

    def describe(self) -> str:
        if self.predicates:
            on = f" on {self.column} in [{self.lower}, {self.upper}]" if self.column else ""
            return f"{len(self.predicates)} predicate partition(s){on}"
        if self.column is None:
            return "a single partition"
        return f"{self.num_partitions} partition(s) on {self.column} in [{self.lower}, {self.upper}]"


def driver_properties(job: Job, password: str | None) -> dict[str, str]:
    """Driver connection properties, credentials included."""
    dialect = job.source.dialect
    tinyint1 = True if job.spark.tinyint1_as_boolean is None else job.spark.tinyint1_as_boolean
    properties = dialect.driver_properties(job.spark.connection_properties, tinyint1_as_boolean=tinyint1)
    properties["user"] = job.source.user
    if password is not None:
        properties["password"] = password
    return properties


def session_init_statement(job: Job) -> str:
    return job.spark.session_init_statement or job.source.dialect.session_init_statement


def quote_ddl_name(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def merge_custom_schema(
    user_schema: str | None, user_columns: Iterable[str], overrides: Mapping[str, str]
) -> str | None:
    """The ``customSchema`` option: the job's own entries, then the automatic overrides of
    the columns the job does not mention (column names compare case-insensitively)."""
    mentioned = {name.lower() for name in user_columns}
    automatic = [
        f"{quote_ddl_name(name)} {spark_type}"
        for name, spark_type in overrides.items()
        if name.lower() not in mentioned
    ]
    parts = ([user_schema.strip()] if user_schema else []) + automatic
    return ", ".join(parts) or None


def jdbc_options(
    job: Job, properties: Mapping[str, str], custom_schema: str | None, partitioning: Partitioning
) -> dict[str, str]:
    """Every option of the Spark JDBC read, as strings."""
    source = job.source
    options = dict(properties)
    options.update(
        {
            "url": source.jdbc_url,
            "dbtable": source.relation,
            "driver": source.dialect.driver_class,
            "fetchsize": str(source.fetch_size),
            "sessionInitStatement": session_init_statement(job),
            # timestamp without time zone -> TIMESTAMP_NTZ (Parquet isAdjustedToUTC=false);
            # timestamptz / MySQL TIMESTAMP stay instants (isAdjustedToUTC=true).
            "preferTimestampNTZ": "true",
        }
    )
    if job.spark.query_timeout is not None:
        options["queryTimeout"] = str(job.spark.query_timeout)
    if custom_schema:
        options["customSchema"] = custom_schema
    if partitioning.column is not None and not partitioning.predicates:
        options.update(
            {
                "partitionColumn": partitioning.column,
                "lowerBound": str(partitioning.lower),
                "upperBound": str(partitioning.upper),
                "numPartitions": str(partitioning.num_partitions),
            }
        )
    return options


def read_source(spark: SparkSession, job: Job, password: str | None) -> tuple[DataFrame, Partitioning]:
    source = job.source
    dialect = source.dialect
    properties = driver_properties(job, password)
    user_columns = _custom_schema_columns(spark, job.spark.custom_schema)

    log.info("connecting to %s (%s)", source.uri, source.jdbc_url)
    with JdbcClient(
        spark, source.jdbc_url, dialect.driver_class, properties, session_init_statement(job)
    ) as client:
        columns = client.columns(source.relation)
        overrides = dialect.type_overrides(columns)
        if overrides:
            log.info("reading as other types: %s", ", ".join(f"{k} {v}" for k, v in overrides.items()))
        partitioning = _partitioning(job, client, spark.sparkContext.defaultParallelism)
    log.info("reading with %s", partitioning.describe())

    options = jdbc_options(
        job, properties, merge_custom_schema(job.spark.custom_schema, user_columns, overrides), partitioning
    )
    if partitioning.predicates:
        url, table = options.pop("url"), options.pop("dbtable")
        df = spark.read.jdbc(url, table, predicates=list(partitioning.predicates), properties=options)
    else:
        df = spark.read.format("jdbc").options(**options).load()
    return df, partitioning


def _partitioning(job: Job, client: JdbcClient, default_partitions: int) -> Partitioning:
    options = job.spark
    if options.predicates:
        return Partitioning(predicates=options.predicates)
    if options.partition_column is None:
        return Partitioning()
    num_partitions = options.num_partitions or default_partitions
    column = options.partition_column
    quoted = job.source.dialect.quote_identifier(column)
    if options.has_explicit_bounds:
        assert options.lower_bound is not None and options.upper_bound is not None
        bounds: tuple[Bound, Bound] | None = (options.lower_bound, options.upper_bound)
    else:
        bounds = client.bounds(job.source.relation, quoted)
        if bounds is None:
            log.info("%s has no values (empty result?): reading in a single partition", column)
            return Partitioning()
        log.info("computed bounds of %s: [%s, %s]", column, *bounds)
    assert bounds is not None
    lower, upper = bounds
    if isinstance(lower, int) and isinstance(upper, int):
        return Partitioning(column, lower, upper, num_partitions)
    # Spark cannot partition on TIMESTAMP_NTZ (PostgreSQL timestamp, MySQL DATETIME), so date
    # and timestamp columns are split into range predicates here, the way Spark would.
    predicates = range_predicates(quoted, str(lower), str(upper), num_partitions)
    return Partitioning(column, lower, upper, num_partitions, predicates)


def range_predicates(quoted_column: str, lower: str, upper: str, num_partitions: int) -> tuple[str, ...]:
    """``num_partitions`` WHERE clauses covering every row, like Spark's own column partitioning:
    the first also takes NULLs and values below ``lower``, the last values above ``upper``."""
    cuts = _range_cuts(lower, upper, num_partitions)
    if not cuts:
        return ("1 = 1",)
    first = f"{quoted_column} < '{cuts[0]}' OR {quoted_column} IS NULL"
    middle = [_between(quoted_column, low, high) for low, high in itertools.pairwise(cuts)]
    last = f"{quoted_column} >= '{cuts[-1]}'"
    return (first, *middle, last)


def _between(quoted_column: str, low: str, high: str) -> str:
    return f"{quoted_column} >= '{low}' AND {quoted_column} < '{high}'"


def _range_cuts(lower: str, upper: str, num_partitions: int) -> list[str]:
    is_date = len(lower) == _ISO_DATE_LENGTH and len(upper) == _ISO_DATE_LENGTH
    start, end = dt.datetime.fromisoformat(lower), dt.datetime.fromisoformat(upper)
    if end < start:
        raise JobValidationError(f"engine_options.spark: lower_bound {lower} is after upper_bound {upper}")
    stride = (end - start) / max(num_partitions, 1)
    literal = _date_literal if is_date else _timestamp_literal
    cuts: list[str] = []
    for index in range(1, num_partitions):
        text = literal(start + stride * index)
        if text > (cuts[-1] if cuts else literal(start)):
            cuts.append(text)
    return cuts


def _date_literal(moment: dt.datetime) -> str:
    return moment.date().isoformat()


def _timestamp_literal(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S.%f")


def _custom_schema_columns(spark: SparkSession, ddl: str | None) -> list[str]:
    """Column names of the job's ``custom_schema`` (parsed by Spark, no I/O)."""
    if not ddl:
        return []
    jvm: Any = spark._jvm  # py4j gateway; PySpark has no public accessor
    struct_type = jvm.org.apache.spark.sql.types.StructType
    try:
        return list(struct_type.fromDDL(ddl).fieldNames())
    except Exception as exc:  # noqa: BLE001 - any parse failure in the JVM is an invalid job
        raise JobValidationError(
            f"engine_options.spark.custom_schema: is not a Spark DDL schema: {describe(exc)}"
        ) from None
