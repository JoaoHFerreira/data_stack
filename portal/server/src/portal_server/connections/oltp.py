"""The source databases: the names of their tables and columns, never a row.

PORTAL_SOURCES                      the databases, with commas between them:
                                    postgres://user@host:port/database,mysql://user@host:port/database
                                    with ?ca=/path/ca.pem behind it: only if this file vouches for the server
PORTAL_SOURCES_PASSWORD             the password of the user
PORTAL_SOURCES_<DATABASE>_PASSWORD  the same for one database, such as PORTAL_SOURCES_COMMERCE_PASSWORD

The user needs no right on any row: portal/README.md has the SQL that creates it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import parse_qs, unquote, urlsplit

from portal_server import connectors
from portal_server.catalog import source_table
from portal_server.connections import Additions, AwayError, Json
from portal_server.connectors import Address, SourceColumn
from portal_server.connectors.mysql import Mysql
from portal_server.connectors.postgres import Postgres
from portal_server.pipelines import SourceTable
from portal_server.words import title_of

DATABASES: dict[str, Callable[[Address], connectors.Oltp]] = {
    "postgres": Postgres,
    "postgresql": Postgres,
    "mysql": Mysql,
}
WAIT_SECONDS = 8.0
"""For all databases, asked at the same time. Below LIMIT, so that a slow one does not hide the others."""

# Debezium's own tables, which the platform adds to a source: k8s/RUNTIME_CONTRACT.md, section 5.
OF_THE_PLATFORM = {"debezium_signal", "debezium_heartbeat"}

# Words in the name of a column that often mean a person. A proposal: somebody who knows the data decides.
PERSONAL_WORDS = {
    *("person", "customer", "employee", "user", "username", "contact", "recipient", "nickname", "surname"),
    *("email", "mail", "phone", "mobile", "fax", "ip"),
    *("address", "street", "postal", "postcode", "zip", "destination", "location", "latitude", "longitude"),
    *("birth", "birthday", "birthdate", "dob", "gender", "salary", "passport", "ssn", "cpf", "iban", "card"),
    *("locale", "segment", "tags", "preferences", "loyalty", "marketing", "tracking", "items"),
    *("note", "notes", "description", "metadata", "payload"),  # free text and JSON can hold anything
}
PERSONAL_NAMES = re.compile(
    r"(^|_)((first|last|full|middle|family|given)_?name|tax_id|ship_to|provider_reference)(_|$)"
)


class Oltp:
    kind, title = "oltp", "The company systems"

    def __init__(self, databases: Sequence[connectors.Oltp]) -> None:
        self.databases = databases

    def routes(self) -> None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        found, away = self.ask()
        if not found:
            raise AwayError(" ".join(away.values()))
        known = {table["id"] for table in tables}
        names = [database.address.database for database in self.databases]
        databases = [
            {"system": _system(each), **({"away": away[name]} if name in away else {})}
            for name, each in zip(names, self.databases, strict=True)
        ]
        additions = Additions(catalog={"databases": databases, "sourceTables": []})
        for table in found:
            if table["id"] in known:
                columns = {column["name"]: column for column in table["columns"]}
                additions.tables[table["id"]] = {"meaning": table["meaning"], "columns": columns}
            else:
                additions.catalog["sourceTables"].append({**table, "notBroughtIn": True})
        return additions

    def ask(self) -> tuple[list[Json], dict[str, str]]:
        """The tables of the databases that answer, and why the others do not."""
        found: list[Json] = []
        away: dict[str, str] = {}
        pool = ThreadPoolExecutor(max_workers=len(self.databases), thread_name_prefix="source")
        asked = [(database, pool.submit(_tables, database)) for database in self.databases]
        wait([answer for _, answer in asked], timeout=WAIT_SECONDS)
        pool.shutdown(wait=False, cancel_futures=True)
        for database, answer in asked:
            name = database.address.database
            if not answer.done():
                away[name] = f"The database {name} does not answer in time."
            elif isinstance(error := answer.exception(), AwayError):
                away[name] = str(error)
            else:
                found += answer.result()
        return found, away


def _system(database: connectors.Oltp) -> str:
    """As the files of the repository call it: `system` of a source table."""
    return f"{database.title}, database {database.address.database}"


def _tables(database: connectors.Oltp) -> list[Json]:
    name = database.address.database
    found = database.tables()
    if not found:
        raise AwayError(f"The database {name} shows no table to the portal.")
    tables = []
    for table in found:
        if table.name.rsplit(".", 1)[-1] in OF_THE_PLATFORM:
            continue
        shown = source_table(SourceTable(database.title, name, table.name))
        meaning = table.comment or shown["meaning"]
        tables.append({**shown, "meaning": meaning, "columns": [*map(_column, table.columns)]})
    return tables


def _column(column: SourceColumn) -> Json:
    return {
        "name": column.name,
        "title": title_of(column.name),
        "type": column.shown,
        "stored": column.stored,
        "meaning": column.comment,
        "from": [],
        **({"key": True} if column.key else {}),
        **({"soundsPersonal": True} if sounds_personal(column.name) else {}),
    }


def sounds_personal(name: str) -> bool:
    plain = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    return bool(PERSONAL_WORDS & set(re.split(r"[^a-z]+", plain)) or PERSONAL_NAMES.search(plain))


# ------------------------------------------------------------------ settings
def connect(settings: Mapping[str, str]) -> Oltp | None:
    addresses = [part.strip() for part in settings.get("PORTAL_SOURCES", "").split(",") if part.strip()]
    return Oltp([_database(address, settings) for address in addresses]) if addresses else None


def _database(address: str, settings: Mapping[str, str]) -> connectors.Oltp:
    """The errors name no address: somebody may have written a password in it."""
    parts = urlsplit(address)
    make, name, options = DATABASES.get(parts.scheme), parts.path.strip("/"), parse_qs(parts.query)
    if not (make and parts.hostname and parts.username and name):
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
    return make(Address(parts.hostname, parts.port, name, unquote(parts.username), password, ca))
