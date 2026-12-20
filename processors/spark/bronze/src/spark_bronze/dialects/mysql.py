"""MySQL (and compatible servers) through MySQL Connector/J (``com.mysql:mysql-connector-j``)."""

from __future__ import annotations

from spark_bronze.dialects.base import MAX_DECIMAL_PRECISION, ColumnInfo, Dialect


class MySQLDialect(Dialect):
    name = "mysql"
    default_port = 3306
    driver_class = "com.mysql.cj.jdbc.Driver"
    jdbc_scheme = "mysql"
    quote = "`"
    # These decide the time zone and the types of the result, which the contract fixes.
    protected_properties = frozenset(
        {"connectionTimeZone", "forceConnectionTimeZoneToSession", "tinyInt1isBit", "yearIsDateType"}
    )

    def default_properties(self, tinyint1_as_boolean: bool) -> dict[str, str]:
        return {
            # Stream with a server-side cursor in fetch_size batches; without it the driver
            # loads the whole result into memory.
            "useCursorFetch": "true",
            # '0000-00-00' dates cannot be represented; read them as NULL instead of failing.
            "zeroDateTimeBehavior": "CONVERT_TO_NULL",
            # TIMESTAMP values are instants: have the server send them in UTC and the driver
            # read them as UTC. DATETIME values are wall-clock times and pass through as-is.
            "connectionTimeZone": "UTC",
            "forceConnectionTimeZoneToSession": "true",
            "tinyInt1isBit": "true" if tinyint1_as_boolean else "false",
            # YEAR is a number (2024), not the date 2024-01-01.
            "yearIsDateType": "false",
            "characterEncoding": "UTF-8",
            "tcpKeepAlive": "true",
        }

    @property
    def session_init_statement(self) -> str:
        return "SET SESSION time_zone = '+00:00', SESSION transaction_read_only = ON"

    def override_for(self, column: ColumnInfo) -> str | None:
        type_name = column.type_name.upper()
        if type_name == "TIME":
            return "STRING"  # Spark would read a timestamp on 1970-01-01; TIME can exceed 24h
        if type_name.startswith("DECIMAL") and column.precision > MAX_DECIMAL_PRECISION:
            return "STRING"  # Spark would cut it to decimal(38, 0) and drop the fraction
        if type_name == "BIT" and column.precision > 1:
            return "BIGINT"  # the bit value as a number (Spark's default is a broken binary)
        if type_name == "YEAR":
            return "SMALLINT"
        return None
