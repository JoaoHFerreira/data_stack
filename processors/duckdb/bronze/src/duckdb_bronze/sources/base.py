"""What every source database implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

import duckdb

from duckdb_bronze import sql
from duckdb_bronze.config import DuckDBOptions, SourceConfig

ALIAS = "src"  # name of the attached source database inside DuckDB
SECRET = "bronze_source"  # noqa: S105 - the name of a DuckDB secret, not a password


class Source(ABC):
    """A source database, attached READ_ONLY to the DuckDB connection under :data:`ALIAS`."""

    #: DuckDB secret/ATTACH type ("postgres", "mysql").
    duckdb_type: ClassVar[str]
    #: DuckDB extension providing the scanner.
    extension: ClassVar[str]

    def __init__(self, config: SourceConfig, options: DuckDBOptions, password: str | None) -> None:
        self.config = config
        self.options = options
        self.password = password

    def attach(self, con: duckdb.DuckDBPyConnection) -> None:
        """Load the extension, apply settings, create the secret and ATTACH the database."""
        from duckdb_bronze import extensions

        extensions.load(con, self.extension)
        for statement in self.settings():
            con.execute(statement)
        con.execute(self.secret_sql())
        con.execute(f"ATTACH '' AS {ALIAS} (TYPE {self.duckdb_type}, SECRET {SECRET}, READ_ONLY)")

    def secret_sql(self) -> str:
        """``CREATE SECRET`` with the connection parameters (keeps the password out of ATTACH)."""
        params = [
            f"TYPE {self.duckdb_type}",
            f"HOST {sql.literal(self.config.host)}",
            f"PORT {self.config.port}",
            f"DATABASE {sql.literal(self.config.database)}",
            f"USER {sql.literal(self.config.user)}",
        ]
        if self.password is not None:
            params.append(f"PASSWORD {sql.literal(self.password)}")
        return f"CREATE OR REPLACE TEMPORARY SECRET {SECRET} ({', '.join(params)})"

    @abstractmethod
    def settings(self) -> list[str]:
        """``SET`` statements run before ATTACH (type mapping, session time zone, ...)."""

    @abstractmethod
    def relation_sql(self, con: duckdb.DuckDBPyConnection) -> str:
        """A DuckDB ``SELECT`` returning the source rows (table or query) with source types."""
