"""PostgreSQL through the pgjdbc driver (``org.postgresql:postgresql``)."""

from __future__ import annotations

from spark_bronze.dialects.base import MAX_DECIMAL_PRECISION, ColumnInfo, Dialect

# Spark reads these as a timestamp on 1970-01-01, which is not what they are.
_TIME_TYPES = frozenset({"time", "timetz"})
_DECIMAL_TYPES = frozenset({"numeric", "decimal"})


class PostgresDialect(Dialect):
    name = "postgres"
    default_port = 5432
    driver_class = "org.postgresql.Driver"
    jdbc_scheme = "postgresql"
    quote = '"'

    def default_properties(self, tinyint1_as_boolean: bool) -> dict[str, str]:
        # pgjdbc streams rows in fetch_size batches only outside autocommit; Spark's
        # Postgres dialect turns autocommit off when fetchsize > 0, which we always set.
        return {
            "ApplicationName": "spark-bronze",
            "tcpKeepAlive": "true",
        }

    @property
    def session_init_statement(self) -> str:
        # pgjdbc already sends the JVM time zone (UTC) at connect time; setting it again
        # keeps the session in UTC whatever the server or database default is.
        return "SET TIME ZONE 'UTC'; SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"

    def override_for(self, column: ColumnInfo) -> str | None:
        type_name = column.type_name.lower()
        if type_name in _TIME_TYPES:
            return "STRING"  # e.g. '13:14:15.5', '13:14:15+02'
        if type_name in _DECIMAL_TYPES and column.precision > MAX_DECIMAL_PRECISION:
            return "STRING"  # Spark would cut it to decimal(38, 0) and drop the fraction
        return None
