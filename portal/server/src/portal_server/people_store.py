"""The people and their roles in the database of the portal: every question to it, and nothing about the web.

- Everything that changes something runs one after the other, under one lock, and looks again whether the one
  who asks is still an admin. Else two admins could end each other's role at the same moment.
- The names and ids of people are never in an error or in the log, only their number.
- A question never waits longer than LIMIT, also when the database accepts it and then says nothing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import errors
from psycopg.rows import dict_row

from portal_server.connectors import AwayError, Person
from portal_server.database import Change

log = logging.getLogger("portal_server")

Row = dict[str, Any]
Connection = psycopg.Connection[Row]
APP = "portal_app"
EVERY_DOMAIN = "*"
LIMIT = 6.0
WAIT = 3
"""Seconds to connect, and seconds for one statement or for the lock."""
AT_ONCE = 4
CHANGES_PEOPLE = 7_016_117
"""The lock. Any number, but not the one of database.py."""
AWAY = "The database of the people does not answer, so nobody can sign in or change a role now."
TOO_LATE = f"{AWAY} If you changed something, look at the list before you do it again."
NOT_THE_SAME = (
    "The tables of the people are older or newer than this portal. Run portal-database, or the newest portal."
)
LEFT = "You cannot sign in here any more."

ACTIVE_ADMINS = """
SELECT count(*) AS admins FROM portal.role_grant JOIN portal.person USING (person_id)
WHERE role = 'admin' AND taken_at IS NULL AND left_at IS NULL
"""
# Not now(): that is the moment before waiting for the lock, when the role may not have been given yet.
END_ROLES = (
    "UPDATE portal.role_grant SET taken_by = %s, taken_at = clock_timestamp() WHERE taken_at IS NULL AND "
)
ALL_ROLES = """
SELECT grant_id AS grant, role, domain, granted_at, taken_at,
  person.person_id AS number, person.subject AS id, person.name, person.left_at,
  giver.name AS granted_by, giver.subject AS granted_by_id,
  taker.name AS taken_by, taker.subject AS taken_by_id
FROM portal.role_grant
JOIN portal.person USING (person_id)
LEFT JOIN portal.person AS giver ON giver.person_id = granted_by
LEFT JOIN portal.person AS taker ON taker.person_id = taken_by
ORDER BY taken_at DESC NULLS FIRST, grant_id DESC
"""
WITHOUT_ROLE = """
SELECT person_id AS number, subject AS id, name, first_seen FROM portal.person
WHERE left_at IS NULL
  AND NOT EXISTS (SELECT FROM portal.role_grant WHERE person_id = person.person_id AND taken_at IS NULL)
ORDER BY person_id DESC
"""


class OutdatedError(AwayError):
    """The database answers, but its tables are not the ones of these files."""


class LeftError(Exception):
    """This person may not come in, or is not known any more."""


class NotAdminError(Exception):
    """Only an admin may do this."""


class RefusedError(Exception):
    """It is not possible, with a sentence that says why."""


@dataclass(frozen=True)
class Known:
    """Somebody with a session. The number is not enough: in a restored backup it can be another person."""

    number: int
    id: str


class PeopleStore:
    def __init__(self, address: str, password: str, changes: Sequence[Change], first_admin: str = "") -> None:
        self._address, self._password, self._first_admin = address, password, first_admin
        self._changes = [{"name": change.name, "fingerprint": change.fingerprint} for change in changes]
        self._pool = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="people")

    async def ask[**P, T](self, work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Away from the loop that answers all pages. What has not started in time never starts."""
        asked = asyncio.wrap_future(self._pool.submit(work, *args, **kwargs))
        try:
            return await asyncio.wait_for(asked, LIMIT)
        except TimeoutError:
            raise AwayError(TOO_LATE) from None

    def check(self) -> None:
        with self._open():
            pass

    def arrive(self, person: Person) -> Known:
        """Somebody proved who they are. The one place where a person is written down."""
        first_admin = False
        with self._change() as database:
            found = database.execute(
                "SELECT person_id, left_at FROM portal.person WHERE subject = %s", (person.id,)
            ).fetchone()
            # Before their name is written.
            if found and found["left_at"]:
                raise LeftError
            name = person.name or person.id
            if found:
                database.execute(
                    "UPDATE portal.person SET name = %s WHERE person_id = %s", (name, found["person_id"])
                )
            else:
                sql = "INSERT INTO portal.person (subject, name) VALUES (%s, %s) RETURNING person_id"
                found = _one(database, sql, person.id, name)
            number = found["person_id"]
            if person.id == self._first_admin and not _admins(database):
                sql = "INSERT INTO portal.role_grant (person_id, role) VALUES (%s, 'admin')"
                first_admin = database.execute(sql, (number,)).rowcount == 1
        if first_admin:
            log.info("person %s is the first admin, from PORTAL_FIRST_ADMIN", number)
        return Known(number, person.id)

    def about(self, asker: Known) -> Row:
        """The own name, id and open roles."""
        with self._open() as database:
            return _about(database, asker)

    def list_roles(self, asker: Known) -> list[Row]:
        with self._open() as database:
            _must_be_admin(database, asker)
            return database.execute(ALL_ROLES).fetchall()

    def list_without_role(self, asker: Known) -> list[Row]:
        with self._open() as database:
            _must_be_admin(database, asker)
            return database.execute(WITHOUT_ROLE).fetchall()

    def must_be_admin(self, asker: Known) -> None:
        with self._open() as database:
            _must_be_admin(database, asker)

    def give(self, asker: Known, number: int, role: str, domain: str) -> None:
        with self._change(asker) as database:
            _must_be_here(database, number)
            given = database.execute(
                "INSERT INTO portal.role_grant (person_id, role, domain, granted_by) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (person_id, role, domain) WHERE taken_at IS NULL DO NOTHING RETURNING grant_id",
                (number, role, domain, asker.number),
            ).fetchone()
            if not given:
                raise RefusedError("This person has this role already.")
        log.info(
            "person %s gave person %s the role %s in %s (%s)",
            asker.number,
            number,
            role,
            domain,
            given["grant_id"],
        )

    def take(self, asker: Known, grant: int) -> None:
        with self._change(asker) as database:
            taken = _end_roles(database, asker, "grant_id = %s", grant)
            if not taken:
                raise RefusedError("This role has ended already.")
            _keep_an_admin(database)
        _log_taken(asker, taken)

    def left(self, asker: Known, number: int) -> None:
        """Says that somebody left. All their roles end with it."""
        with self._change(asker) as database:
            _must_be_here(database, number)
            taken = _end_roles(database, asker, "person_id = %s", number)
            database.execute(
                "UPDATE portal.person SET left_at = clock_timestamp() WHERE person_id = %s", (number,)
            )
            _keep_an_admin(database)
        _log_taken(asker, taken)
        log.info("person %s said that person %s left", asker.number, number)

    @contextmanager
    def _change(self, asker: Known | None = None) -> Iterator[Connection]:
        """One transaction, alone. With somebody who asks, only when they are an admin at this moment."""
        with self._open() as database, database.transaction():
            database.execute("SELECT pg_advisory_xact_lock(%s)", (CHANGES_PEOPLE,))
            if asker:
                _must_be_admin(database, asker)
            yield database

    @contextmanager
    def _open(self) -> Iterator[Connection]:
        try:
            with psycopg.connect(
                self._address,
                user=APP,
                password=self._password,
                connect_timeout=WAIT,
                options=f"-c statement_timeout={WAIT}s -c lock_timeout={WAIT}s",
                autocommit=True,
                row_factory=dict_row,
            ) as database:
                self._compare(database)
                yield database
        except psycopg.Error as error:
            raise _away(error) from None

    def _compare(self, database: Connection) -> None:
        try:
            ran = database.execute(
                "SELECT name, fingerprint FROM portal.schema_change ORDER BY name"
            ).fetchall()
        except (errors.InsufficientPrivilege, errors.UndefinedTable):
            raise OutdatedError(NOT_THE_SAME) from None
        if ran != self._changes:
            raise OutdatedError(NOT_THE_SAME)


def _away(error: psycopg.Error) -> AwayError:
    # Not its text: a detail of PostgreSQL can have the row in it, and so a name.
    log.error("the database of the people: %s %s", type(error).__name__, error.sqlstate or "")
    return AwayError(AWAY)


def _one(database: Connection, sql: Any, *values: object) -> Row:
    found = database.execute(sql, values).fetchone()
    if found is None:
        raise RuntimeError("this statement always gives a row")
    return found


def _about(database: Connection, asker: Known) -> Row:
    sql = "SELECT name FROM portal.person WHERE person_id = %s AND subject = %s AND left_at IS NULL"
    person = database.execute(sql, (asker.number, asker.id)).fetchone()
    if person is None:
        raise LeftError
    roles = (
        "SELECT role, domain FROM portal.role_grant WHERE person_id = %s AND taken_at IS NULL ORDER BY 1, 2"
    )
    return {
        "number": asker.number,
        "id": asker.id,
        "name": person["name"],
        "roles": database.execute(roles, (asker.number,)).fetchall(),
    }


def _must_be_admin(database: Connection, asker: Known) -> None:
    if all(role["role"] != "admin" for role in _about(database, asker)["roles"]):
        raise NotAdminError


def _must_be_here(database: Connection, number: int) -> None:
    sql = "SELECT left_at FROM portal.person WHERE person_id = %s"
    person = database.execute(sql, (number,)).fetchone()
    if person is None:
        raise RefusedError("Nobody has this number.")
    if person["left_at"]:
        raise RefusedError("This person has left.")


def _end_roles(database: Connection, asker: Known, which: Any, value: int) -> list[Row]:
    sql: Any = f"{END_ROLES}{which} RETURNING grant_id, person_id, role, domain"
    return database.execute(sql, (asker.number, value)).fetchall()


def _admins(database: Connection) -> int:
    return int(_one(database, ACTIVE_ADMINS)["admins"])


def _keep_an_admin(database: Connection) -> None:
    """After the change and before its end, so that a refusal takes it back."""
    if not _admins(database):
        raise RefusedError("This is the last admin. Make somebody else admin first.")


def _log_taken(asker: Known, taken: Sequence[Row]) -> None:
    for role in taken:
        log.info(
            "person %s took from person %s the role %s in %s (%s)",
            asker.number,
            role["person_id"],
            role["role"],
            role["domain"],
            role["grant_id"],
        )
