"""MySQL, an OLTP database: the names and types of its tables. portal/README.md has the user it needs."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from contextlib import closing

import pymysql

from portal_server.connectors import (
    CONNECT_SECONDS,
    QUERY_SECONDS,
    Address,
    AwayError,
    ShownAs,
    SourceTable,
    names,
)
from portal_server.connectors.names import Row, first_word

log = logging.getLogger("portal_server")

PORT = 3306
# The type of an ENUM would list its values, so only its name is taken.
QUESTION = f"""
SELECT /*+ MAX_EXECUTION_TIME({QUERY_SECONDS * 1000}) */ t.table_name, t.table_comment,
       c.column_name, IF(c.data_type IN ('enum', 'set'), c.data_type, c.column_type), c.column_comment,
       c.column_key = 'PRI'
FROM information_schema.tables t
JOIN information_schema.columns c ON c.table_schema = t.table_schema AND c.table_name = t.table_name
WHERE t.table_schema = DATABASE() AND t.table_type = 'BASE TABLE'
ORDER BY t.table_name, c.ordinal_position
"""
NUMBERS = ("tinyint", "smallint", "mediumint", "int", "bigint", "decimal", "float", "double")
SHOWN_AS: dict[str, ShownAs] = {
    **dict.fromkeys(NUMBERS, "number"),
    **dict.fromkeys(("date", "datetime", "timestamp"), "date"),
}


class Mysql:
    title = "MySQL"

    def __init__(self, address: Address) -> None:
        self.address = address

    def tables(self) -> list[SourceTable]:
        name = self.address.database
        try:
            rows = self._rows()
        except (pymysql.Error, OSError) as error:
            # The driver names the address and the user here, never the password.
            log.warning("MySQL: %s: %s", name, error)
            raise AwayError(f"The database {name} does not answer, or does not let the portal in.") from None
        return names.tables(rows, _shown_as)

    def _rows(self) -> Sequence[Row]:
        with (
            closing(
                pymysql.connect(
                    host=self.address.host,
                    port=self.address.port or PORT,
                    database=self.address.database,
                    user=self.address.user,
                    password=self.address.password,
                    connect_timeout=CONNECT_SECONDS,
                    read_timeout=QUERY_SECONDS,
                    write_timeout=QUERY_SECONDS,
                    ssl_ca=self.address.ca,
                    ssl_verify_identity=bool(self.address.ca),
                )
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(QUESTION)
            return cursor.fetchall()


def _shown_as(stored: str) -> ShownAs:
    """tinyint(1) is how MySQL writes yes or no."""
    return "text" if stored == "tinyint(1)" else SHOWN_AS.get(first_word(stored), "text")
