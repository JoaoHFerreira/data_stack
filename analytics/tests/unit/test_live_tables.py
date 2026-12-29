"""The descriptions of the live tables against what CDC writes: the tables of cdc-applier, the columns of the
source databases, and a decision on each column whose name sounds personal."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from check_columns import read_definitions, sounds_personal
from lake import ANALYTICS, CHARTS

SCHEMAS = ANALYTICS.parent / "oltp_simulator/src/oltp_simulator/schema"
SILVER = {
    path.removeprefix("silver/"): table
    for path, table in read_definitions(ANALYTICS / "tables").items()
    if path.startswith("silver/")
}
LIVE = {name: table for name, table in SILVER.items() if table.get("live")}
COPIES = {name: name.replace(name.split("/")[0], "commerce") for name in LIVE}
PAIRS = {name: copy for name, copy in COPIES.items() if copy in SILVER}
"""Live table -> the nightly copy of the same source table."""
# How cdc/applier/src/cdc_applier/schema.py stores a type of the databases. The first match wins.
STORED = {
    r"bigint unsigned": "decimal(20,0)",
    r"bigint|int unsigned": "bigint",
    r"int|integer|smallint|tinyint": "integer",
    r"timestamptz|datetime": "timestamp",
    r"date": "date",
    r"boolean": "boolean",
    r"text\[]": "array(varchar)",
    r"text|uuid|char|varchar|json|jsonb|crm|sales|{_enum": "varchar",
}
DECIMAL = re.compile(r"(?:numeric|decimal)(\(\d+,\d+\))")
ADDED = {
    "_source": "varchar",
    "_silver_processed_at": "timestamp",
    "_cdc_op": "varchar",
    "_cdc_position": "varchar",
    "_cdc_source_ts": "timestamp",
}
ADDED_BY_SOFT_DELETE = {"_deleted": "boolean", "_deleted_at": "timestamp"}
NOT_PERSONAL = {("operations/inventory", "bin_location"): "a shelf in our own warehouse"}
"""Columns that sound personal and are not, and why. The owner of the data agrees with each line."""


def written_by_cdc() -> dict[str, dict[str, Any]]:
    """The tables in the jobs of the applier, by `<domain>/<table>`."""
    jobs = yaml.safe_load((CHARTS / "cdc-applier/values.yaml").read_text())["jobs"].values()
    return {
        table["target"]["path"].partition("/silver/")[2]: table
        for job in jobs
        for table in job["spec"]["tables"]
    }


WRITTEN = written_by_cdc()


def create_statement(topic: str) -> str:
    """The columns of a table of the simulator, as its files write them. A topic ends in schema and table."""
    schema, table = topic.split(".")[-2:]
    file, name = ("mysql.py", table) if schema == "operations" else ("postgres.py", f"{schema}.{table}")
    text = (SCHEMAS / file).read_text()
    timestamps = text.partition('TIMESTAMPS = """')[2].partition('"""')[0]
    statement = text.partition(f"CREATE TABLE IF NOT EXISTS {name} (")[2].partition("\n)")[0]
    return statement.replace("{TIMESTAMPS}", timestamps)


def stored_as(kind: str) -> str:
    if size := DECIMAL.match(kind):
        return f"decimal{size[1]}"
    return next(name for pattern, name in STORED.items() if re.match(rf"(?:{pattern})(?![a-z\[])", kind))


def source_columns(topic: str) -> dict[str, str]:
    lines = re.findall(r"^ +([a-z]\w*) +(\S.*)$", create_statement(topic), flags=re.M)
    return {name: stored_as(kind.lower()) for name, kind in lines}


def left_out() -> set[str]:
    """`<schema>.<table>.<column>` of each column that a connector does not send."""
    files = (ANALYTICS.parent / "cdc/connectors/instances").rglob("*.env")
    text = "\n".join(file.read_text() for file in files)
    lists = re.findall(r"^config\.column\.exclude\.list=(.+)$", text, flags=re.M)
    return {name for line in lists for name in line.split(",")}


LEFT_OUT = left_out()


def sent_columns(topic: str) -> dict[str, str]:
    table = ".".join(topic.split(".")[-2:])
    return {name: kind for name, kind in source_columns(topic).items() if f"{table}.{name}" not in LEFT_OUT}


def marked(table: dict[str, Any]) -> set[str]:
    return {column["name"] for column in table["columns"] if column.get("personal")}


def undecided(tables: dict[str, Any]) -> list[tuple[str, str]]:
    """Columns that sound personal, are not marked, and of which nobody wrote why."""
    return [
        (table, column["name"])
        for table, content in tables.items()
        for column in content["columns"]
        if sounds_personal(column["name"]) and not column.get("personal")
        if (table, column["name"]) not in NOT_PERSONAL
    ]


def test_every_table_of_cdc_is_described_and_says_that_it_is_live():
    """And no other. A live table without the mark would be registered in Trino as Parquet."""
    assert set(LIVE) == set(WRITTEN)


@pytest.mark.parametrize("name", sorted(WRITTEN))
def test_the_columns_are_those_of_the_source_and_of_cdc(name):
    table = WRITTEN[name]
    expected = sent_columns(table["topic"]) | ADDED
    if table.get("delete_mode") == "soft":
        expected |= ADDED_BY_SOFT_DELETE
    assert len(expected) > len(ADDED), "the table of the simulator was not found"
    described = {column["name"]: column["type"] for column in LIVE[name]["columns"]}
    assert list(described.items()) == list(expected.items())


@pytest.mark.parametrize("name", sorted(WRITTEN))
def test_the_key_is_the_one_of_the_source(name):
    statement = create_statement(WRITTEN[name]["topic"])
    in_the_line = re.findall(r"^ +(\w+) .*\bPRIMARY KEY\b", statement, flags=re.M)
    of_its_own = re.findall(r"^ +PRIMARY KEY \((\w+)\)", statement, flags=re.M)
    assert LIVE[name]["keys"] == in_the_line + of_its_own


def test_a_live_table_that_mysql_deletes_from_in_silence_says_so():
    """MySQL does not report what a foreign key deletes or empties: cdc/README.md, Limitations."""
    of_mysql = [name for name, table in WRITTEN.items() if ".operations_mysql." in table["topic"]]
    in_silence = re.compile(r"ON (DELETE|UPDATE) (CASCADE|SET NULL)")
    silent = {name for name in of_mysql if in_silence.search(create_statement(WRITTEN[name]["topic"]))}
    accepted = {"operations/shipment_events"}  # docs/CHECKLIST.md, Decisions
    assert silent == accepted
    for name in silent:
        assert "can stay after" in LIVE[name]["description"], name


def test_a_column_that_sounds_personal_is_marked_or_has_a_reason():
    assert undecided(LIVE) == []


def test_a_column_without_its_mark_is_found():
    email = {"name": "email", "type": "varchar", "description": "E-mail address"}
    assert undecided({"sales/customers": {"columns": [email]}}) == [("sales/customers", "email")]


def test_a_reason_is_for_a_column_that_exists_and_is_not_marked():
    for table, name in NOT_PERSONAL:
        (column,) = [column for column in LIVE[table]["columns"] if column["name"] == name]
        assert "personal" not in column


def test_a_column_that_is_marked_in_the_nightly_copy_is_marked_here_too():
    for name, copy in PAIRS.items():
        assert marked(SILVER[copy]) <= marked(LIVE[name]), name


def test_the_personal_columns_that_nothing_uses_never_leave_the_source():
    """Decided by the owner: docs/CHECKLIST.md. A name with a mistake would leave out nothing."""
    unused = {
        "sales.orders": "shipping_address_id billing_address_id ship_to_city ship_to_postal_code"
        " notes metadata",
        "sales.payments": "provider_reference card_last4",
        "crm.customers": "email first_name last_name phone tax_id birth_date tags preferences",
        "operations.shipments": "tracking_code recipient_name destination_city destination_postal_code items",
        "operations.shipment_events": "location description carrier_payload",
    }
    assert {f"{table}.{name}" for table, names in unused.items() for name in names.split()} == LEFT_OUT
    topics = {".".join(table["topic"].split(".")[-2:]): table["topic"] for table in WRITTEN.values()}
    for table, names in unused.items():
        assert set(names.split()) <= set(source_columns(topics[table])), table


def test_two_tables_of_the_same_source_say_which_one_to_use():
    """The titles are those of the data portal: the name, and (live) behind the one of CDC."""
    assert PAIRS
    for name, copy in PAIRS.items():
        title = name.split("/")[1].capitalize().replace("_", " ")
        advice = f"For reports, use {title}. For the state of this minute, use {title} (live)."
        for path in (name, copy):
            assert SILVER[path]["description"].endswith(advice), path
