"""portal-database: brings the tables of the portal to the newest form. The server only compares.

Each file of portal/database/changes runs once, in the order of its number, and a file that fails leaves
nothing behind. A file that has run is never edited: a change is a new file.

PORTAL_DATABASE        address without a password, such as postgresql://localhost:5432/portal
PORTAL_OWNER_PASSWORD  the password of portal_owner, who has the tables. The server never gets it
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

CHANGES = Path(__file__).resolve().parents[3] / "database/changes"
NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
ENDS_EARLY = re.compile(r"^\s*(BEGIN|START|COMMIT|END|ROLLBACK|ABORT)\b[^;]*;", re.I | re.M)
"""A file with one of these would not be all or nothing any more. In the body of a function they are right."""
BODY = re.compile(r"\$\$.*?\$\$", re.S)
OWNER = "portal_owner"
THIS_COMPUTER = {"localhost", "127.0.0.1", "::1"}
IN_AN_ADDRESS = {"host", "port", "dbname", "sslmode", "sslrootcert"}
ONE_AT_A_TIME = 7_016_116
"""Any number, as long as every program that changes these tables takes the same lock."""
REMEMBERED = """
CREATE SCHEMA IF NOT EXISTS portal;
CREATE TABLE IF NOT EXISTS portal.schema_change (
  name        text PRIMARY KEY,
  fingerprint text NOT NULL,
  ran_at      timestamptz NOT NULL DEFAULT now()
);
"""


class ChangeError(Exception):
    """The files and the database do not belong together. Nothing was changed."""


@dataclass(frozen=True)
class Change:
    name: str
    sql: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def read_changes(folder: Path = CHANGES) -> list[Change]:
    names = sorted(path.name for path in folder.iterdir())
    if not names:
        raise ChangeError(f"{folder} has no file")
    for number, name in enumerate(names, 1):
        found = NAME.fullmatch(name)
        if not found or int(found[1]) != number:
            raise ChangeError(f"{name}: file {number} must be called {number:04}_<words>.sql")
    changes = [Change(name, (folder / name).read_text(encoding="utf-8")) for name in names]
    for change in changes:
        if found := ENDS_EARLY.search(BODY.sub("", change.sql)):
            raise ChangeError(
                f"{change.name}: {found[1]} is not allowed: a file runs as a whole or not at all"
            )
    return changes


def bring_up_to_date(connection: psycopg.Connection, changes: list[Change]) -> list[str]:
    """The names of the files that ran now."""
    with connection.transaction():
        # Held until the connection ends, so that a second program waits and then finds nothing to do.
        connection.execute("SELECT pg_advisory_lock(%s)", (ONE_AT_A_TIME,))
        connection.execute(REMEMBERED)
        rows = connection.execute("SELECT name, fingerprint FROM portal.schema_change ORDER BY name")
        ran = [(str(name), str(fingerprint)) for name, fingerprint in rows]
    if ran != [(change.name, change.fingerprint) for change in changes[: len(ran)]]:
        raise ChangeError(
            "a file that has run was changed or is gone, or the database is newer than the files"
        )
    new = changes[len(ran) :]
    for change in new:
        with connection.transaction():
            connection.execute(change.sql.encode())
            connection.execute(
                "INSERT INTO portal.schema_change (name, fingerprint) VALUES (%s, %s)",
                (change.name, change.fingerprint),
            )
    return [change.name for change in new]


def read_address(address: str) -> str:
    """Only what is right, and never with the address in the error: a password can be in it."""
    try:
        parts = conninfo_to_dict(address)
    except psycopg.Error:
        parts = {}
    if not {"host", "dbname"} <= set(parts):
        raise ChangeError("PORTAL_DATABASE must look like postgresql://localhost:5432/portal")
    if more := set(parts) - IN_AN_ADDRESS:
        raise ChangeError(f"PORTAL_DATABASE must not have {', '.join(sorted(more))} in it")
    if parts["host"] not in THIS_COMPUTER and parts.get("sslmode") != "verify-full":
        raise ChangeError("a PORTAL_DATABASE on another computer needs sslmode=verify-full")
    return address


def connect(settings: Mapping[str, str]) -> psycopg.Connection:
    address, password = settings.get("PORTAL_DATABASE"), settings.get("PORTAL_OWNER_PASSWORD")
    if not address or not password:
        raise ChangeError("PORTAL_DATABASE and PORTAL_OWNER_PASSWORD are needed")
    return psycopg.connect(
        read_address(address), user=OWNER, password=password, connect_timeout=10, autocommit=True
    )


def main() -> None:
    try:
        changes = read_changes()
        with connect(os.environ) as connection:
            ran = bring_up_to_date(connection, changes)
    except (ChangeError, psycopg.Error) as error:
        sys.exit(f"portal-database: {error}")
    print(f"portal-database: {', '.join(ran) or 'nothing to do'}")


if __name__ == "__main__":
    main()
