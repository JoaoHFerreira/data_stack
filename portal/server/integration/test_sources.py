"""The real PostgreSQL and MySQL, with the schema and the users of the simulator."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import psycopg
import pymysql
import pytest

from conftest import answered, docker
from conftest import away as not_there
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.known import connections
from portal_server.pipelines import read_yaml

ROOT = Path(__file__).resolve().parents[3]
SIMULATOR = ROOT / "oltp_simulator"
OWNER, PASSWORD = "oltp", "test"
READER = "catalog_reader"
DATABASES = {"postgres": "commerce", "mysql": "operations"}
ADDRESS = {kind: f"{kind}://{READER}@{{}}/{name}" for kind, name in DATABASES.items()}
REFUSED = {"postgres": "permission denied", "mysql": "command denied"}


def ask(kind: str, address: str, user: str, *statements: str) -> list[tuple]:
    """The rows of the last statement."""
    host, port = address.split(":")
    options = {"host": host, "port": int(port), "user": user, "password": PASSWORD, "connect_timeout": 3}
    connection = (
        psycopg.connect(**options, dbname="commerce", autocommit=True)
        if kind == "postgres"
        else pymysql.connect(**options, database="operations", autocommit=True)
    )
    with closing(connection), connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)
        return list(cursor.fetchall()) if cursor.description else []


def _until_it_answers(kind: str, address: str, seconds: int = 180) -> None:
    end = time.monotonic() + seconds
    while True:
        try:
            ask(kind, address, OWNER, "SELECT 1")
        except (psycopg.Error, pymysql.Error):
            assert time.monotonic() < end, f"{kind} did not start in {seconds} s"
            time.sleep(1)
        else:
            return


def _run_the_script_of_the_simulator(address: str, script: str) -> None:
    """What docker-entrypoint-initdb.d does when the databases of the simulator start for the first time."""
    container = docker("ps", "--quiet", "--filter", f"publish={address.rsplit(':', 1)[1]}")
    passwords = ("OLTP_DEBEZIUM_PASSWORD", "OLTP_READER_PASSWORD", "OLTP_CATALOG_READER_PASSWORD")
    variables = [part for name in passwords for part in ("--env", f"{name}={PASSWORD}")]
    command = ["docker", "exec", "--interactive", *variables, container, "bash"]
    text = (SIMULATOR / "docker" / script).read_text()
    result = subprocess.run(command, input=text, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def databases(start_tool) -> dict[str, str]:
    """Kind -> address, with the real schema of the simulator."""
    found = {
        "postgres": start_tool(
            "postgres:16",
            5432,
            env={"POSTGRES_USER": OWNER, "POSTGRES_PASSWORD": PASSWORD, "POSTGRES_DB": "commerce"},
            memory="512m",
        ),
        "mysql": start_tool(
            "mysql:8.0",
            3306,
            "--performance-schema=OFF",
            env={
                "MYSQL_ROOT_PASSWORD": PASSWORD,
                "MYSQL_DATABASE": "operations",
                "MYSQL_USER": OWNER,
                "MYSQL_PASSWORD": PASSWORD,
            },
        ),
    }
    for kind, address in found.items():
        _until_it_answers(kind, address)
    _run_the_script_of_the_simulator(found["postgres"], "postgres/initdb/01-roles.sh")
    _run_the_script_of_the_simulator(found["mysql"], "mysql/initdb/01-users.sh")
    settings = {}
    for name, address in (("PG", found["postgres"]), ("MYSQL", found["mysql"])):
        host, port = address.split(":")
        settings |= {f"OLTP_{name}_{key}": value for key, value in (("HOST", host), ("PORT", port))}
        settings |= {f"OLTP_{name}_USER": OWNER, f"OLTP_{name}_PASSWORD": PASSWORD}
    # Without VIRTUAL_ENV: the simulator has a virtual environment of its own.
    environment = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"} | settings
    command = ["uv", "run", "--quiet", "--frozen", "oltp-sim", "schema", "apply", "--no-create-database"]
    result = subprocess.run(
        command, cwd=SIMULATOR, env=environment, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    ask(
        "postgres",
        found["postgres"],
        OWNER,
        "INSERT INTO sales.categories (code, name, slug) VALUES ('A','a','a')",
    )
    return found


@pytest.fixture(scope="module")
def read(databases) -> Callable[..., dict]:
    """The catalog of this repository with the source databases. An address can be replaced."""

    def catalog(**others: str) -> dict:
        addresses = [ADDRESS[kind].format(address) for kind, address in (databases | others).items()]
        settings = {"PORTAL_SOURCES": ",".join(addresses), "PORTAL_SOURCES_PASSWORD": PASSWORD}
        return add_connections(read_catalog(ROOT), connections(settings, ROOT))

    return catalog


@pytest.fixture(scope="module")
def catalog(read) -> dict:
    return read()


def sources(catalog: dict) -> dict[str, dict]:
    tables = [*catalog["tables"], *catalog.get("sourceTables", [])]
    return {table["name"]: table for table in tables if table["layer"] == "source"}


def test_every_table_and_column_of_both_databases_is_there(catalog, databases):
    where = "table_schema IN ('crm', 'sales', 'operations')"
    question = f"SELECT table_schema, table_name, column_name FROM information_schema.columns WHERE {where}"
    expected = {
        (f"{schema}.{table}" if kind == "postgres" else table, column)
        for kind, address in databases.items()
        for schema, table, column in ask(kind, address, OWNER, question)
    }
    shown = {(name, c["name"]) for name, table in sources(catalog).items() for c in table["columns"]}
    assert expected
    assert shown == expected
    assert not_there(catalog) == {}


def test_tables_that_nobody_brought_in_are_marked(catalog):
    known = {table["name"] for table in catalog["tables"] if table["layer"] == "source"}
    new = {table["name"] for table in catalog["sourceTables"]}
    assert {"crm.addresses", "suppliers"} <= new
    assert not known & new
    assert all(table["columns"] for table in sources(catalog).values()), "every table that a pipeline reads"


def test_names_types_keys_and_comments_are_those_of_the_database(catalog):
    columns = {
        f"{name}.{column['name']}": column
        for name, table in sources(catalog).items()
        for column in table["columns"]
    }
    total = columns["sales.orders.grand_total"]
    assert (total["type"], total["stored"]) == ("number", "numeric(12,2)")
    assert columns["sales.orders.placed_at"]["type"] == "date"
    assert columns["sales.orders.order_id"]["key"]
    assert columns["shipments.shipment_id"]["key"]
    assert columns["shipments.status"]["stored"] == "enum", "the values are not shown"
    assert columns["shipments.order_id"]["meaning"] == "commerce.sales.orders.order_id"
    assert "key" not in columns["shipments.order_id"]


def test_the_columns_have_the_order_of_the_database_also_with_lineage(catalog, databases):
    assert "lineage" in answered(catalog)
    question = (
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'sales' AND table_name = 'orders' ORDER BY ordinal_position"
    )
    expected = [name for (name,) in ask("postgres", databases["postgres"], OWNER, question)]
    columns = sources(catalog)["sales.orders"]["columns"]
    # Lineage follows them too, and does not say that it is the only one to know them.
    raw = next(table for table in catalog["tables"] if table["id"] == "bronze-commerce-orders")
    followed = {ref for column in raw["columns"] for ref in column["from"]}
    assert "source-commerce-sales-orders.order_id" in followed
    assert not any(column.get("seenByLineage") for column in columns)
    assert [column["name"] for column in columns] == expected


def _columns_with(tables: dict[str, dict], mark: str) -> set[tuple[str, str]]:
    return {
        (name.rsplit(".", 1)[-1], column["name"])
        for name, table in tables.items()
        for column in table["columns"]
        if column.get(mark)
    }


def test_what_the_platform_marks_as_personal_also_sounds_personal_in_the_source(catalog):
    proposed = _columns_with(sources(catalog), "soundsPersonal")
    definitions = (ROOT / "analytics/tables/silver").rglob("*.yaml")
    marked = _columns_with({path.stem: read_yaml(path, path.name) for path in definitions}, "personal")
    assert marked
    assert marked - proposed == set()


# ------------------------------------------------------------------ rights
def _sql_of_the_readme(user: str) -> dict[str, list[str]]:
    """The statements that the administrator of a real database runs."""
    readme = (ROOT / "portal/README.md").read_text()
    text = readme.partition("### Source databases")[2].partition("\n### ")[0]
    blocks = re.findall(r"^```sql\n(.*?)^```", text, flags=re.M | re.S)
    assert len(blocks) == 2, "one for PostgreSQL, one for MySQL"
    found = {}
    for (kind, database), sql in zip(DATABASES.items(), blocks, strict=True):
        for word, value in ((READER, user), ("<password>", PASSWORD), ("<database>", database)):
            sql = sql.replace(word, value)  # noqa: PLW2901 - one replacement after the other
        found[kind] = [part.strip() for part in sql.split(";") if part.strip()]
    return found


@pytest.fixture(scope="module", params=["simulator", "readme"])
def user(request, databases) -> str:
    """The user that the simulator creates, and the one that the README tells an administrator to create."""
    if request.param == "simulator":
        return READER
    administrator = {"postgres": OWNER, "mysql": "root"}
    for kind, statements in _sql_of_the_readme("readme_reader").items():
        ask(kind, databases[kind], administrator[kind], *statements)
    return "readme_reader"


@pytest.mark.parametrize("kind", ["postgres", "mysql"])
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM {table}",
        "SELECT count(*) FROM {table}",
        "SELECT {column} FROM {table}",
        "INSERT INTO {table} ({column}) VALUES (1)",
        "UPDATE {table} SET {column} = 1",
        "DELETE FROM {table}",
        "DROP TABLE {table}",
    ],
)
def test_no_table_can_be_read_or_changed(databases, user, kind, statement):
    names = {"postgres": ("sales.orders", "order_id"), "mysql": ("shipments", "shipment_id")}
    table, column = names[kind]
    with pytest.raises((psycopg.Error, pymysql.Error), match=REFUSED[kind]):
        ask(kind, databases[kind], user, statement.format(table=table, column=column))


@pytest.mark.parametrize("kind", ["postgres", "mysql"])
def test_nothing_can_be_created(databases, user, kind):
    with pytest.raises((psycopg.Error, pymysql.Error), match=REFUSED[kind]):
        ask(kind, databases[kind], user, "CREATE TABLE made_by_the_portal (id int)")


def test_the_user_of_the_readme_sees_the_same_tables(databases, user, catalog):
    addresses = ",".join(ADDRESS[kind].format(address) for kind, address in databases.items())
    settings = {"PORTAL_SOURCES": addresses.replace(READER, user), "PORTAL_SOURCES_PASSWORD": PASSWORD}
    result = add_connections(read_catalog(ROOT), connections(settings, ROOT))
    assert sources(result) == sources(catalog)


# ------------------------------------------------------------------ away
@pytest.mark.parametrize(("away", "works"), [("postgres", "suppliers"), ("mysql", "crm.addresses")])
def test_one_database_away_while_the_other_works(read, away, works):
    result = read(**{away: "127.0.0.1:1"})
    assert "oltp" in answered(result)
    assert sources(result)[works]["columns"]
    assert [bool(database.get("away")) for database in result["databases"]] == [
        away == "postgres",
        away == "mysql",
    ]


def test_a_database_that_hangs_is_given_up_in_time(read, databases):
    """A paused container accepts the connection and never answers."""
    container = docker("ps", "--quiet", "--filter", f"publish={databases['mysql'].rsplit(':', 1)[1]}")
    docker("pause", container)
    try:
        start = time.monotonic()
        result = read()
        assert time.monotonic() - start < 10
    finally:
        docker("unpause", container)
    assert result["databases"][1]["away"]
    assert sources(result)["crm.addresses"]["columns"]


def test_a_wrong_password_is_said_without_details(databases):
    settings = {
        "PORTAL_SOURCES": ADDRESS["postgres"].format(databases["postgres"]),
        "PORTAL_SOURCES_PASSWORD": "wrong-one",
    }
    result = add_connections(read_catalog(ROOT), connections(settings, ROOT))
    assert not_there(result) == {
        "oltp": "The database commerce does not answer, or does not let the portal in."
    }
