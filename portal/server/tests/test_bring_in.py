"""A request becomes files, or a sentence that says why not."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from portal_server.bring_in import plan
from portal_server.catalog import read_catalog
from portal_server.connectors.airflow_files import AirflowFiles
from portal_server.pipelines import read_jobs, way_in
from portal_server.requests import BringIn, Platform, RequestError
from portal_server.silver_types import silver_type
from portal_server.words import schedule_text

SOURCE = "source-shop-crm-people"
SYSTEM = "PostgreSQL, database shop"
PIPELINE = """
schedule: "17 2 * * *"
tasks:
  - task_id: bronze_stock
    operator: kubernetes_pod
    image: "duckdb-bronze:dev"
    secrets: [{secret: db-shop-reader, key: password, env: WORD}]
    arguments:
      - --job-json
      - >-
        {"source": {"type": "postgres", "host": "shop.sources", "port": 5432, "database": "shop",
                    "user": "reader", "password_env": "WORD", "table": "sales.stock", "fetch_size": 5},
         "target": {"path": "s3://lake/bronze/shop/stock"}}
"""


def column(name, stored="text", **more):
    return {"name": name, "stored": stored, "meaning": "", **more}


COLUMNS = [
    column("person_id", "bigint", key=True),
    column("Full Name", soundsPersonal=True, meaning="As in the passport"),
    column("mail"),
    column("debt", "numeric(12,2)"),
    column("notes", "jsonb"),
]


@pytest.fixture
def root(repository) -> Path:
    (repository / "airflow/dags/domains/shop/stock.yaml").write_text(PIPELINE)
    return repository


def platform(root, columns=COLUMNS, system=SYSTEM, name="crm.people"):
    table = {"id": SOURCE, "name": name, "system": system, "columns": columns}
    content = read_catalog(root)
    return Platform(
        root, content["tables"], ["sales-team"], content["domains"], lambda: [table], AirflowFiles()
    )


def request(columns=COLUMNS, **more):
    asked = {item["name"]: {"name": item["name"]} for item in columns}
    for name, answer in more.pop("answers", {}).items():
        asked[name] = {"name": name, **answer}
    values = {
        "version": 1,
        "kind": "bring-in",
        "source": SOURCE,
        "domain": "shop",
        "name": "people",
        "meaning": "One person",
        "owner": "sales-team",
        "refresh": "Every day",
        "readyBy": "06:00",
        "columns": [*asked.values()],
    }
    return BringIn.model_validate({**values, **more})


def files_of(root, asked, **more):
    pipeline, definition = plan(asked, platform(root, **more)).files
    tasks = yaml.safe_load(pipeline.content)["tasks"]
    return [json.loads(task["arguments"][1]) for task in tasks], yaml.safe_load(definition.content)


def test_the_portal_reads_back_what_it_wrote(root):
    """The catalog finds the table with its owner, its key and its personal column."""
    asked = request(answers={"Full Name": {"personal": True}, "notes": {"keep": "leave out"}})
    for file in plan(asked, platform(root)).files:
        path = root / file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file.content)
    assert read_jobs(root).problems == []
    content = read_catalog(root)
    assert not any("people" in problem for problem in content["problems"])
    tables = {table["id"]: table for table in content["tables"]}
    clean = tables["silver-shop-people"]
    assert (clean["owner"], clean["meaning"]) == ("sales-team", "One person")
    assert clean["inputs"] == ["bronze-shop-people"]
    assert tables["bronze-shop-people"]["inputs"] == [SOURCE]
    columns = {item["name"]: item for item in clean["columns"]}
    assert [name for name, item in columns.items() if item.get("personal")] == ["full_name"]
    assert [name for name, item in columns.items() if item.get("key")] == ["person_id"]
    assert columns["full_name"]["meaning"] == "As in the passport"
    assert columns["mail"]["meaning"] == "Mail, as the source has it"


def test_a_job_reaches_the_database_as_the_others_do(root):
    (raw, _), _ = files_of(root, request())
    assert raw["source"].pop("query").startswith('SELECT "person_id", "Full Name"')
    way = way_in(root, SYSTEM)
    assert raw["source"] == way.source
    assert way.source["host"] == "shop.sources"
    assert set(way.source) == {"type", "host", "port", "database", "user", "password_env"}
    assert (way.secret.name, way.secret.key, way.secret.variable) == ("db-shop-reader", "password", "WORD")


def test_a_column_that_is_left_out_is_not_even_read(root):
    (raw, clean), definition = files_of(root, request(answers={"notes": {"keep": "leave out"}}))
    assert raw["source"]["query"] == ('SELECT "person_id", "Full Name", "mail", "debt" FROM "crm"."people"')
    assert "notes" not in json.dumps([clean, definition])


def test_names_are_quoted_for_the_database(root):
    columns = [column('a"b; DROP TABLE x --', key=True)]
    (raw, _), _ = files_of(root, request(columns), columns=columns, name='c"r.peo"ple')
    assert raw["source"]["query"] == 'SELECT "a""b; DROP TABLE x --" FROM "c""r"."peo""ple"'


def test_the_clean_table_has_plain_names_and_one_type_per_column(root):
    (_, clean), definition = files_of(root, request())
    assert clean["transform"]["rename"] == {"Full Name": "full_name"}
    assert clean["transform"]["cast"] == {
        "person_id": "bigint",
        "full_name": "string",
        "mail": "string",
        "debt": "decimal(12,2)",
        "notes": "string",
    }
    types = {item["name"]: item["type"] for item in definition["columns"]}
    assert (types["person_id"], types["full_name"], types["debt"]) == ("bigint", "varchar", "decimal(12,2)")
    assert [*types][-3:] == ["_ingested_at", "_source", "_silver_processed_at"]


def test_rules_set_rows_aside(root):
    rules = [
        {"kind": "unique", "column": "person_id"},
        {"kind": "filled", "column": "Full Name"},
        {"kind": "not-negative", "column": "debt"},
        {"kind": "email", "column": "mail"},
        {"kind": "filled", "column": "Full Name"},
    ]
    (_, clean), _ = files_of(root, request(rules=rules))
    quality = clean["quality"]
    assert [(rule["type"], rule.get("column") or rule["columns"][0]) for rule in quality["rules"]] == [
        *[("unique", "person_id"), ("not_null", "full_name"), ("range", "debt"), ("regex", "mail")]
    ]
    assert {rule["action"] for rule in quality["rules"]} == {"quarantine"}
    assert quality["quarantine"]["mode"] == "overwrite"


def test_what_a_reviewer_must_look_at(root):
    answers = {"mail": {"personal": True}, "notes": {"keep": "leave out"}}
    rules = [{"kind": "filled", "column": "mail"}]
    result = plan(request(answers=answers, rules=rules, meaning="One\nperson"), platform(root))
    assert result.title == "Bring in crm.people"
    for line in (
        "One row is: One person",
        "stay readable:** `mail`.",
        "says that they are not:** `Full Name`.",
        "left out:** `notes`.",
        "`mail` is never empty",
        "Every day at 05:",
    ):
        assert line in result.body


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ({"answers": {"Full Name": {"keep": "mask"}}}, "mask"),
        ({"domain": "Shop"}, "domain"),
        ({"columns": []}, "columns"),
        ({"readyBy": "25:00"}, "readyBy"),
        ({"version": 2}, "version"),
        ({"password": "x"}, "password"),
    ],
)
def test_the_shape_of_a_request(more, why):
    with pytest.raises(ValueError, match=why):
        request(**more)


NOBODY = [*COLUMNS, column("new one")]


@pytest.mark.parametrize(
    ("asked", "real", "why"),
    [
        ({"domain": "moon"}, {}, "no domain moon"),
        ({"owner": "nobody"}, {}, "nobody is not a team"),
        ({"name": "orders"}, {}, "has a table orders already"),
        ({"name": "daily"}, {}, "There is a file airflow/dags/domains/shop/daily.yaml already"),
        ({"source": "source-shop-sales-orders"}, {}, "in the platform already"),
        ({"source": "source-shop-gone"}, {}, "No company system has this table"),
        ({}, {"system": "MySQL, database moon"}, "No pipeline reads MySQL, database moon yet"),
        ({}, {"columns": NOBODY}, "Nobody looked at `new one`"),
        ({"columns": NOBODY}, {"columns": COLUMNS}, "no column `new one` now"),
        ({"columns": [*COLUMNS[:1], column("person_id")]}, {}, "Nobody looked at"),
        ({"answers": {"person_id": {"keep": "leave out"}}}, {}, "Keep `person_id`"),
        ({"readyBy": None}, {}, "when it must be ready"),
        ({"rules": [{"kind": "filled", "column": "gone"}]}, {}, "rule about `gone`"),
        ({"rules": [{"kind": "email", "column": "debt"}]}, {}, r"does not fit: it is a decimal\(12,2\)"),
        ({"rules": [{"kind": "not-negative", "column": "mail"}]}, {}, "does not fit: it is a varchar"),
    ],
)
def test_what_cannot_be_built_is_refused_in_words(root, asked, real, why):
    with pytest.raises(RequestError, match=why):
        plan(request(**asked), platform(root, **real))


@pytest.mark.parametrize(
    ("columns", "why"),
    [
        ([column("id", key=True), column("Photo", "bytea")], "`Photo` holds binary data"),
        ([column("id", key=True), column("_source")], "`_source` cannot be a name"),
        ([column("id", key=True), column("名")], "`名` cannot be a name"),
        (
            [column("id", key=True), column("Town Name"), column("town-name")],
            "`Town Name`, `town-name`",
        ),
        ([column("town")], "has no key"),
    ],
)
def test_a_column_that_no_clean_table_can_have(root, columns, why):
    with pytest.raises(RequestError, match=why):
        plan(request(columns), platform(root, columns=columns))


def test_without_a_key_a_column_that_is_never_twice_the_same_is_one(root):
    columns = [column("Code"), column("town")]
    asked = request(columns, rules=[{"kind": "unique", "column": "Code"}])
    _, definition = files_of(root, asked, columns=columns)
    assert definition["keys"] == ["code"]


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ({"readyBy": "00:10"}, r"Every day at 23:[1-3]\d UTC"),
        ({"refresh": "Every hour", "readyBy": None}, r"Every hour, at minute \d+"),
        ({"refresh": "Every week"}, r"Every Monday at 05:\d\d UTC"),
    ],
)
def test_when_it_runs(root, more, says):
    pipeline, _ = plan(request(**more), platform(root)).files
    schedule = yaml.safe_load(pipeline.content)["schedule"]
    assert re.fullmatch(says, schedule_text(schedule))


@pytest.mark.parametrize(
    ("database", "stored", "expected"),
    [
        ("postgres", "smallint", "int"),
        ("postgres", "timestamp(3) with time zone", "timestamp"),
        ("postgres", "double precision", "double"),
        ("postgres", "character varying(20)", "string"),
        ("postgres", "integer[]", "string"),
        ("postgres", "bytea[]", "string"),
        ("postgres", "numeric", "string"),
        ("postgres", "numeric(50,2)", "string"),
        ("postgres", "numeric(3,-2)", "string"),
        ("postgres", "uuid", "string"),
        ("postgres", "bytea", None),
        ("mysql", "tinyint(1)", "boolean"),
        ("mysql", "tinyint unsigned", "int"),
        ("mysql", "int unsigned", "bigint"),
        ("mysql", "decimal(14,4) unsigned", "decimal(14,4)"),
        ("mysql", "datetime(6)", "timestamp"),
        ("mysql", "year", "int"),
        ("mysql", "enum", "string"),
        ("mysql", "time", "string"),
        ("mysql", "mediumblob", None),
        ("mysql", "binary(16)", None),
    ],
)
def test_the_type_of_a_clean_column(database, stored, expected):
    assert silver_type(database, stored) == expected
