"""A small JDBC client on the Spark driver JVM, through py4j.

Used before the Spark read for two things Spark does not expose: the source's own
column types (to choose ``customSchema`` overrides) and ``MIN``/``MAX`` of the partition
column (to compute partition bounds). It uses the same driver jars, URL, properties and
session statement as the Spark read, so it sees exactly what Spark will see.
"""

from __future__ import annotations

import decimal
import logging
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from spark_bronze.dialects import ColumnInfo
from spark_bronze.errors import JobRuntimeError

if TYPE_CHECKING:
    from types import TracebackType

    from pyspark.sql import SparkSession

log = logging.getLogger(__name__)

# java.sql.Types codes
_INTEGRAL = {-6, 5, 4, -5}  # TINYINT, SMALLINT, INTEGER, BIGINT
_FRACTIONAL = {6, 7, 8, 2, 3}  # FLOAT, REAL, DOUBLE, NUMERIC, DECIMAL
_DATE = {91}
_TIMESTAMP = {93, 2014}  # TIMESTAMP, TIMESTAMP_WITH_TIMEZONE

Bound = int | str


class JdbcClient:
    """One JDBC connection, opened with :meth:`__enter__` and closed with :meth:`__exit__`."""

    def __init__(
        self,
        spark: SparkSession,
        url: str,
        driver_class: str,
        properties: Mapping[str, str],
        init_statement: str | None,
    ) -> None:
        self._jvm: Any = spark._jvm  # py4j gateway; PySpark has no public accessor
        self._url = url
        self._driver_class = driver_class
        self._properties = properties
        self._init_statement = init_statement
        self._connection: Any = None

    def __enter__(self) -> JdbcClient:
        self._jvm.java.lang.Class.forName(self._driver_class)
        java_properties = self._jvm.java.util.Properties()
        for key, value in self._properties.items():
            java_properties.setProperty(key, value)
        self._connection = self._jvm.java.sql.DriverManager.getConnection(self._url, java_properties)
        if self._init_statement:
            statement = self._connection.createStatement()
            try:
                statement.execute(self._init_statement)
            finally:
                statement.close()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except Exception as close_error:  # noqa: BLE001 - never hide the original error
                log.warning("closing the JDBC connection failed: %s", close_error)
            self._connection = None

    def columns(self, relation: str) -> list[ColumnInfo]:
        """The result columns of ``SELECT * FROM <relation>``, without reading any row."""
        statement = self._connection.createStatement()
        try:
            metadata = statement.executeQuery(f"SELECT * FROM {relation} WHERE 1 = 0").getMetaData()
            return [
                ColumnInfo(
                    name=metadata.getColumnLabel(index),
                    jdbc_type=metadata.getColumnType(index),
                    type_name=metadata.getColumnTypeName(index),
                    precision=metadata.getPrecision(index),
                    scale=metadata.getScale(index),
                )
                for index in range(1, metadata.getColumnCount() + 1)
            ]
        finally:
            statement.close()

    def bounds(self, relation: str, quoted_column: str) -> tuple[Bound, Bound] | None:
        """``MIN``/``MAX`` of a column as Spark partition bounds, or ``None`` if it has no values."""
        statement = self._connection.createStatement()
        try:
            result = statement.executeQuery(
                f"SELECT MIN({quoted_column}), MAX({quoted_column}) FROM {relation} spark_bronze_bounds"
            )
            result.next()
            jdbc_type = result.getMetaData().getColumnType(1)
            if result.getObject(1) is None:
                return None
            return _bound(result, 1, jdbc_type, math.floor), _bound(result, 2, jdbc_type, math.ceil)
        finally:
            statement.close()


def _bound(result: Any, index: int, jdbc_type: int, rounding: Any) -> Bound:
    if jdbc_type in _INTEGRAL or jdbc_type in _FRACTIONAL:
        return int(rounding(decimal.Decimal(result.getString(index))))
    if jdbc_type in _DATE:
        return str(result.getDate(index).toString())
    if jdbc_type in _TIMESTAMP:
        # java.sql.Timestamp prints "yyyy-mm-dd hh:mm:ss.f" in the JVM time zone (UTC),
        # which Spark parses back in the session time zone (also UTC).
        return str(result.getTimestamp(index).toString())
    raise JobRuntimeError(
        f"the partition column has JDBC type {jdbc_type}; "
        "partition_column must be a numeric, date or timestamp column"
    )
