"""PostgreSQL, an OLTP database: the names and types of its tables. portal/README.md has the user it needs."""

from __future__ import annotations

import logging

import psycopg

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

PORT = 5432
# pg_catalog is open to every user. information_schema would show only tables the user has a right on.
QUESTION = r"""
SELECT n.nspname || '.' || c.relname, obj_description(c.oid, 'pg_class'),
       a.attname, format_type(a.atttypid, a.atttypmod), col_description(c.oid, a.attnum),
       coalesce(a.attnum = ANY (i.indkey), false)
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_catalog.pg_index i ON i.indrelid = c.oid AND i.indisprimary
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\_%'
ORDER BY n.nspname, c.relname, a.attnum
"""
SHOWN_AS: dict[str, ShownAs] = {
    **dict.fromkeys(("smallint", "integer", "bigint", "numeric", "real", "double"), "number"),
    **dict.fromkeys(("date", "timestamp"), "date"),
}


class Postgres:
    title = "PostgreSQL"

    def __init__(self, address: Address) -> None:
        self.address = address

    def tables(self) -> list[SourceTable]:
        name = self.address.database
        try:
            rows = self._rows()
        except (psycopg.Error, OSError) as error:
            # The driver names the address and the user here, never the password.
            log.warning("PostgreSQL: %s: %s", name, error)
            raise AwayError(f"The database {name} does not answer, or does not let the portal in.") from None
        return names.tables(rows, _shown_as)

    def _rows(self) -> list[Row]:
        options = f"-c statement_timeout={QUERY_SECONDS}s -c default_transaction_read_only=on"
        with psycopg.connect(
            host=self.address.host,
            port=self.address.port or PORT,
            dbname=self.address.database,
            user=self.address.user,
            password=self.address.password,
            connect_timeout=CONNECT_SECONDS,
            options=options,
            application_name="data-portal",
            sslmode="verify-full" if self.address.ca else None,
            sslrootcert=self.address.ca,
        ) as connection:
            return connection.execute(QUESTION).fetchall()


def _shown_as(stored: str) -> ShownAs:
    """`integer[]` is a list."""
    return "text" if stored.endswith("[]") else SHOWN_AS.get(first_word(stored), "text")
