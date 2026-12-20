"""What changes from one source database to another.

A :class:`Dialect` knows how to reach a database through JDBC (driver class, URL, driver
properties, the statement run on every new connection) and which column types Spark's
own JDBC mapping gets wrong for the bronze contract, so that the reader can override
them with Spark's ``customSchema`` option.
"""

from __future__ import annotations

import re
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# Parquet (through Spark) stores decimals up to this precision; wider ones become strings.
MAX_DECIMAL_PRECISION = 38

# Keys that Spark's JDBC data source reads itself; a driver property with one of these
# names would be taken as a Spark option instead (compared lower-case).
SPARK_JDBC_OPTIONS = frozenset(
    {
        "url",
        "dbtable",
        "query",
        "driver",
        "partitioncolumn",
        "lowerbound",
        "upperbound",
        "numpartitions",
        "querytimeout",
        "fetchsize",
        "truncate",
        "cascadetruncate",
        "createtableoptions",
        "createtablecolumntypes",
        "customschema",
        "batchsize",
        "isolationlevel",
        "sessioninitstatement",
        "pushdownpredicate",
        "pushdownaggregate",
        "pushdownlimit",
        "pushdownoffset",
        "pushdowntablesample",
        "pushdownjoin",
        "keytab",
        "principal",
        "refreshkrb5config",
        "connectionprovider",
        "prefertimestampntz",
        "hint",
        "user",
        "password",
    }
)


@dataclass(frozen=True)
class ColumnInfo:
    """One result column as the JDBC driver describes it (``ResultSetMetaData``)."""

    name: str
    jdbc_type: int
    type_name: str
    precision: int
    scale: int


class Dialect(ABC):
    """Base class of a source database type (``source.type`` in the job file)."""

    #: ``source.type`` value, also the scheme of ``_source``.
    name: str
    default_port: int
    driver_class: str
    jdbc_scheme: str
    #: Quote character for identifiers, e.g. ``"`` (Postgres) or a backtick (MySQL).
    quote: str
    #: Driver properties the job may not override, because the contract depends on them.
    protected_properties: frozenset[str] = frozenset()

    # ---------------------------------------------------------------- connection

    def jdbc_url(self, host: str, port: int, database: str) -> str:
        if ":" in host and not host.startswith("["):  # IPv6 literal
            host = f"[{host}]"
        return f"jdbc:{self.jdbc_scheme}://{host}:{port}/{urllib.parse.quote(database, safe='')}"

    def driver_properties(self, overrides: Mapping[str, str], tinyint1_as_boolean: bool = True) -> dict[str, str]:
        """Driver properties: the dialect's defaults, then the job's ``connection_properties``."""
        properties = self.default_properties(tinyint1_as_boolean)
        properties.update(overrides)
        return properties

    @abstractmethod
    def default_properties(self, tinyint1_as_boolean: bool) -> dict[str, str]:
        """Driver properties set on every connection unless the job overrides them."""

    @property
    @abstractmethod
    def session_init_statement(self) -> str:
        """SQL run on every new connection: UTC session time zone, read-only session."""

    # --------------------------------------------------------------------- SQL

    def quote_identifier(self, name: str) -> str:
        return f"{self.quote}{name.replace(self.quote, self.quote * 2)}{self.quote}"

    def is_valid_table(self, table: str) -> bool:
        """``[schema.]table``: bare identifiers, or identifiers quoted the dialect's way."""
        quote = re.escape(self.quote)
        part = rf"(?:[A-Za-z_][A-Za-z0-9_$]*|{quote}(?:[^{quote}]|{quote}{quote})+{quote})"
        return re.fullmatch(rf"{part}(?:\.{part})?", table) is not None

    @staticmethod
    def relation(table: str | None, query: str | None) -> str:
        """What goes after ``FROM``: the table as written, or the query as a derived table."""
        if table is not None:
            return table
        assert query is not None
        return f"({strip_query(query)}) AS spark_bronze_query"

    # -------------------------------------------------------------------- types

    def type_overrides(self, columns: Sequence[ColumnInfo]) -> dict[str, str]:
        """Spark SQL types (``customSchema``) for the columns Spark would map badly."""
        overrides = {}
        for column in columns:
            spark_type = self.override_for(column)
            if spark_type is not None:
                overrides[column.name] = spark_type
        return overrides

    @abstractmethod
    def override_for(self, column: ColumnInfo) -> str | None:
        """The Spark SQL type to read ``column`` as, or ``None`` to keep Spark's mapping."""


def strip_query(query: str) -> str:
    """The query without surrounding blanks and trailing semicolons."""
    return query.strip().rstrip(";").rstrip()
