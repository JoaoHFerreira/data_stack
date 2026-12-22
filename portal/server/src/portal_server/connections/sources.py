"""The source databases (PostgreSQL, MySQL): the names of their tables and columns, never a row.

PORTAL_SOURCES                      the databases, with commas between them:
                                    postgres://user@host:port/database,mysql://user@host:port/database
                                    with ?ca=/path/ca.pem behind it: only if this file vouches for the server
PORTAL_SOURCES_PASSWORD             the password of the user
PORTAL_SOURCES_<DATABASE>_PASSWORD  the same for one database, such as PORTAL_SOURCES_COMMERCE_PASSWORD

The user needs no right on any row: portal/README.md has the SQL that creates it. Default values, sizes
and numbers of rows are not asked for.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pymysql
from fastapi import APIRouter

from portal_server.catalog import source_table
from portal_server.connections import Additions, AwayError, Json
from portal_server.pipelines import SYSTEMS, SourceTable
from portal_server.words import title_of

log = logging.getLogger("portal_server")

SCHEMES = {"postgres": "postgres", "postgresql": "postgres", "mysql": "mysql"}
PORTS = {"postgres": 5432, "mysql": 3306}
CONNECT_SECONDS = 3
QUERY_SECONDS = 3
WAIT_SECONDS = 8.0
"""For all databases, asked at the same time. Below LIMIT, so that a slow one does not hide the others."""

# Debezium's own tables, which the platform adds to a source: k8s/RUNTIME_CONTRACT.md, section 5.
OF_THE_PLATFORM = {"debezium_signal", "debezium_heartbeat"}

# pg_catalog is open to every user. information_schema would show only tables the user has a right on.
POSTGRES = r"""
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
# The type of an ENUM would list its values, so only its name is taken.
MYSQL = f"""
SELECT /*+ MAX_EXECUTION_TIME({QUERY_SECONDS * 1000}) */ t.table_name, t.table_comment,
       c.column_name, IF(c.data_type IN ('enum', 'set'), c.data_type, c.column_type), c.column_comment,
       c.column_key = 'PRI'
FROM information_schema.tables t
JOIN information_schema.columns c ON c.table_schema = t.table_schema AND c.table_name = t.table_name
WHERE t.table_schema = DATABASE() AND t.table_type = 'BASE TABLE'
ORDER BY t.table_name, c.ordinal_position
"""

NUMBERS = {
    *("tinyint", "smallint", "mediumint", "int", "integer", "bigint"),
    *("numeric", "decimal", "real", "float", "double"),
}
DATES = {"date", "datetime", "timestamp"}

# Words in the name of a column that often mean a person. A proposal: somebody who knows the data decides.
PERSONAL_WORDS = {
    *("person", "customer", "employee", "user", "username", "contact", "recipient", "nickname", "surname"),
    *("email", "mail", "phone", "mobile", "fax", "ip"),
    *("address", "street", "postal", "postcode", "zip", "destination", "location", "latitude", "longitude"),
    *("birth", "birthday", "birthdate", "dob", "gender", "salary", "passport", "ssn", "cpf", "iban", "card"),
}
PERSONAL_NAMES = re.compile(r"(^|_)((first|last|full|middle|family|given)_?name|tax_id|ship_to)(_|$)")

Row = tuple[str, str | None, str, str, str | None, int | bool]


@dataclass(frozen=True)
class Database:
    kind: str
    host: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)
    ca: str | None = None

    @property
    def system(self) -> str:
        """As the files of the repository call it: `system` of a source table."""
        return f"{SYSTEMS[self.kind]}, database {self.name}"

    def rows(self) -> Sequence[Row]:
        rows = self._postgres() if self.kind == "postgres" else self._mysql()
        if not rows:
            raise AwayError(f"The database {self.name} shows no table to the portal.")
        return rows

    def _postgres(self) -> Sequence[Row]:
        options = f"-c statement_timeout={QUERY_SECONDS}s -c default_transaction_read_only=on"
        with psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=self.name,
            user=self.user,
            password=self.password,
            connect_timeout=CONNECT_SECONDS,
            options=options,
            application_name="data-portal",
            sslmode="verify-full" if self.ca else None,
            sslrootcert=self.ca,
        ) as connection:
            return connection.execute(POSTGRES).fetchall()

    def _mysql(self) -> Sequence[Row]:
        with (
            closing(
                pymysql.connect(
                    host=self.host,
                    port=self.port,
                    database=self.name,
                    user=self.user,
                    password=self.password,
                    connect_timeout=CONNECT_SECONDS,
                    read_timeout=QUERY_SECONDS,
                    write_timeout=QUERY_SECONDS,
                    ssl_ca=self.ca,
                    ssl_verify_identity=bool(self.ca),
                )
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(MYSQL)
            return cursor.fetchall()


def connect(settings: Mapping[str, str], repository: Path) -> Sources | None:  # noqa: ARG001 - its shape
    addresses = [part.strip() for part in settings.get("PORTAL_SOURCES", "").split(",") if part.strip()]
    return Sources([_database(address, settings) for address in addresses]) if addresses else None


def _database(address: str, settings: Mapping[str, str]) -> Database:
    """The errors name no address: somebody may have written a password in it."""
    parts = urlsplit(address)
    kind, name, options = SCHEMES.get(parts.scheme), parts.path.strip("/"), parse_qs(parts.query)
    if not (kind and parts.hostname and parts.username and name):
        raise ValueError("PORTAL_SOURCES: write each database as postgres://user@host:port/database")
    if parts.password is not None:
        raise ValueError("PORTAL_SOURCES: no password in an address. It goes in PORTAL_SOURCES_PASSWORD")
    if set(options) - {"ca"}:
        raise ValueError(f"PORTAL_SOURCES: the only option of a database is ca ({name})")
    own = f"PORTAL_SOURCES_{re.sub(r'[^A-Z0-9]', '_', name.upper())}_PASSWORD"
    password = settings.get(own) or settings.get("PORTAL_SOURCES_PASSWORD")
    if not password:
        raise ValueError(f"{own} or PORTAL_SOURCES_PASSWORD is missing")
    ca = options.get("ca", [None])[0]
    return Database(
        kind, parts.hostname, parts.port or PORTS[kind], name, unquote(parts.username), password, ca
    )


class Sources:
    name = "sources"

    def __init__(self, databases: Sequence[Database]) -> None:
        self.databases = databases

    def read(self, tables: Sequence[Json]) -> Additions:
        found, away = self._ask()
        if not found:
            raise AwayError(" ".join(away.values()))
        known = {table["id"] for table in tables}
        additions = Additions(
            catalog={
                "databases": [
                    {"system": each.system, **({"away": away[each]} if each in away else {})}
                    for each in self.databases
                ],
                "sourceTables": [],
            }
        )
        for database, rows in found:
            for table in _tables(database, rows):
                if table["id"] in known:
                    columns = {column["name"]: column for column in table["columns"]}
                    additions.tables[table["id"]] = {"meaning": table["meaning"], "columns": columns}
                else:
                    additions.catalog["sourceTables"].append({**table, "notBroughtIn": True})
        return additions

    def routes(self) -> APIRouter | None:
        return None

    def _ask(self) -> tuple[list[tuple[Database, Sequence[Row]]], dict[Database, str]]:
        """The rows of the databases that answer, and why the others do not."""
        found, away = [], {}
        pool = ThreadPoolExecutor(max_workers=len(self.databases), thread_name_prefix="source")
        asked = [(database, pool.submit(database.rows)) for database in self.databases]
        wait([answer for _, answer in asked], timeout=WAIT_SECONDS)
        pool.shutdown(wait=False, cancel_futures=True)
        for database, answer in asked:
            if not answer.done():
                away[database] = f"The database {database.name} does not answer in time."
            elif error := answer.exception():
                away[database] = _reason(database, error)
            else:
                found.append((database, answer.result()))
        return found, away


def _reason(database: Database, error: BaseException) -> str:
    if isinstance(error, AwayError):
        return str(error)
    if isinstance(error, (psycopg.Error, pymysql.Error, OSError)):
        # The drivers name the address and the user here, never the password.
        log.warning("sources: %s: %s", database.name, error)
        return f"The database {database.name} does not answer, or does not let the portal in."
    raise error


def _tables(database: Database, rows: Iterable[Row]) -> Iterable[Json]:
    for name, group in groupby(rows, key=lambda row: row[0]):
        if name.rsplit(".", 1)[-1] in OF_THE_PLATFORM:
            continue
        described = list(group)
        table = source_table(SourceTable(SYSTEMS[database.kind], database.name, name))
        comment = described[0][1]
        yield {**table, "meaning": comment or table["meaning"], "columns": [*map(_column, described)]}


def _column(row: Row) -> Json:
    _, _, name, stored, comment, key = row
    return {
        "name": name,
        "title": title_of(name),
        "type": _shown_as(stored),
        "stored": stored,
        "meaning": comment or "",
        "from": [],
        **({"key": True} if key else {}),
        **({"soundsPersonal": True} if sounds_personal(name) else {}),
    }


def _shown_as(stored: str) -> str:
    """tinyint(1) is how MySQL writes yes or no; `integer[]` is a list."""
    word = re.split(r"\W", stored.lower(), maxsplit=1)[0]
    if stored.endswith("[]") or stored == "tinyint(1)":
        return "text"
    if word in NUMBERS:
        return "number"
    return "date" if word in DATES else "text"


def sounds_personal(name: str) -> bool:
    plain = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    return bool(PERSONAL_WORDS & set(re.split(r"[^a-z]+", plain)) or PERSONAL_NAMES.search(plain))
