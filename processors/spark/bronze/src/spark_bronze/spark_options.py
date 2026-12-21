"""``engine_options.spark``: tuning that only this engine understands.

Validated as strictly as the rest of the job (unknown keys are exit code 2). The README's
"engine_options reference" documents every option; keep the two in sync.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from spark_bronze.errors import JobValidationError
from spark_bronze.fields import Fields

SPARK_OPTION_KEYS = (
    "partition_column",
    "lower_bound",
    "upper_bound",
    "num_partitions",
    "predicates",
    "query_timeout",
    "session_init_statement",
    "connection_properties",
    "custom_schema",
    "tinyint1_as_boolean",
    "max_records_per_file",
    "coalesce",
    "cores",
    "driver_memory",
    "spark_conf",
)

DEFAULT_DRIVER_MEMORY = "1g"

# Spark settings the processor manages itself: overriding them would break the contract
# (time zone, timestamp encoding) or the way the session starts.
PROTECTED_SPARK_CONF = frozenset(
    {
        "spark.master",
        "spark.driver.memory",
        "spark.driver.extraClassPath",
        "spark.driver.extraJavaOptions",
        "spark.sql.session.timeZone",
        "spark.sql.parquet.outputTimestampType",
    }
)

_MEMORY_RE = re.compile(r"^[1-9][0-9]*[kmgt]?$", re.IGNORECASE)


@dataclass(frozen=True)
class SparkOptions:
    partition_column: str | None = None
    lower_bound: int | str | None = None
    upper_bound: int | str | None = None
    num_partitions: int | None = None
    predicates: tuple[str, ...] = ()
    query_timeout: int | None = None
    session_init_statement: str | None = None
    connection_properties: Mapping[str, str] = field(default_factory=dict)
    custom_schema: str | None = None
    tinyint1_as_boolean: bool | None = None
    max_records_per_file: int | None = None
    coalesce: int | None = None
    cores: int | None = None
    driver_memory: str = DEFAULT_DRIVER_MEMORY
    spark_conf: Mapping[str, str] = field(default_factory=dict)

    @property
    def has_explicit_bounds(self) -> bool:
        return self.lower_bound is not None


def parse_spark_options(raw: Any, path: str = "engine_options.spark") -> SparkOptions:
    fields = Fields({} if raw is None else raw, path, SPARK_OPTION_KEYS)
    options = SparkOptions(
        partition_column=fields.string("partition_column"),
        lower_bound=fields.bound("lower_bound"),
        upper_bound=fields.bound("upper_bound"),
        num_partitions=fields.integer("num_partitions", minimum=1),
        predicates=fields.str_list("predicates"),
        query_timeout=fields.integer("query_timeout", minimum=0),
        session_init_statement=fields.string("session_init_statement"),
        connection_properties=fields.str_mapping("connection_properties"),
        custom_schema=fields.string("custom_schema"),
        tinyint1_as_boolean=fields.boolean("tinyint1_as_boolean", default=True)
        if fields.has("tinyint1_as_boolean")
        else None,
        max_records_per_file=fields.integer("max_records_per_file", minimum=1),
        coalesce=fields.integer("coalesce", minimum=1),
        cores=fields.integer("cores", minimum=1),
        driver_memory=fields.string("driver_memory", default=DEFAULT_DRIVER_MEMORY) or DEFAULT_DRIVER_MEMORY,
        spark_conf=fields.str_mapping("spark_conf"),
    )
    _check_partitioning(options, fields)
    _check_session(options, fields)
    return options


def _check_partitioning(options: SparkOptions, fields: Fields) -> None:
    if (options.lower_bound is None) != (options.upper_bound is None):
        raise JobValidationError(f"{fields.path}: set both lower_bound and upper_bound, or neither")
    if options.partition_column is None:
        for key in ("lower_bound", "num_partitions"):
            if fields.has(key):
                raise JobValidationError(f"{fields.where(key)}: needs partition_column")
    elif options.predicates:
        raise JobValidationError(f"{fields.path}: partition_column and predicates cannot be combined")
    bounds = (options.lower_bound, options.upper_bound)
    if all(isinstance(bound, int) for bound in bounds) and bounds[0] > bounds[1]:  # type: ignore[operator]
        raise JobValidationError(
            f"{fields.path}: lower_bound must be <= upper_bound, got {bounds[0]} > {bounds[1]}"
        )
    if isinstance(bounds[0], int) != isinstance(bounds[1], int) and options.lower_bound is not None:
        raise JobValidationError(f"{fields.path}: lower_bound and upper_bound must be of the same kind")


def _check_session(options: SparkOptions, fields: Fields) -> None:
    if not _MEMORY_RE.match(options.driver_memory):
        raise JobValidationError(
            f"{fields.where('driver_memory')}: must be a JVM memory size such as 512m or 2g, "
            f"got {options.driver_memory!r}"
        )
    for key in options.spark_conf:
        if not key.startswith("spark."):
            raise JobValidationError(
                f"{fields.where('spark_conf')}.{key}: Spark settings start with 'spark.'"
            )
        if key in PROTECTED_SPARK_CONF:
            raise JobValidationError(
                f"{fields.where('spark_conf')}.{key}: is managed by the processor"
                + (" (use driver_memory)" if key == "spark.driver.memory" else "")
                + (" (use cores)" if key == "spark.master" else "")
            )
