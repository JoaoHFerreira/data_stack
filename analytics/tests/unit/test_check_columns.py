"""The column check on small lakes made by hand: what is new, missing, not described and unknown."""

import json

import pytest

import check_columns
from check_columns import main, sounds_personal
from lake import ANALYTICS, definition

RUN = "20261221T021700"
SALES = {
    "silver/shop/sales": definition({"id": "bigint", "amount": "decimal(18,2)", "_ingested_at": "timestamp"})
}
BRONZE = {"id": "int", "amount": "decimal(18,2)", "_ingested_at": "timestamp"}
SILVER = {
    "id": ("bigint", "id"),
    "amount": ("decimal(18,2)", "amount"),
    "_ingested_at": ("timestamp", "_ingested_at"),
}


class SmallLake:
    """A lake on disk with the domain `shop`, as the jobs and the CDC applier leave it."""

    def __init__(self, root):
        self.root = root

    def record(self, layer, table, columns, *, run=RUN, **result):
        """`job` in the result is the rest of the job; every other key goes to the result line."""
        job = {"version": 1, "target": {"path": f"s3://lake/{layer}/shop/{table}"}, "source": {}}
        job |= result.pop("job", {})
        line = {"status": "ok", "run_id": "a", "finished_at": "2026-12-21T02:18:00Z", "columns": columns}
        line |= result
        path = self.root / f"_runs/{layer}/shop/{table}/{run}/{line['run_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"job": job, "result": line}))

    def bronze(self, table="sales", columns=None, **options):
        listed = [{"name": name, "type": kind} for name, kind in (columns or BRONZE).items()]
        self.record("bronze", table, listed, **options)

    def silver(self, table="sales", columns=None, exclude=(), reads=None, **options):
        listed = [
            {"name": name, "type": kind, "source": source}
            for name, (kind, source) in (columns or SILVER).items()
        ]
        source = {"path": f"s3://lake/bronze/shop/{reads or table}/"}
        job = {"source": source, "transform": {"exclude": list(exclude)}}
        self.record("silver", table, listed, job=job, **options)

    def commit(self, table, version, *entries):
        path = self.root / "silver" / table / "_delta_log" / f"{version:020}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(entry) for entry in entries))


@pytest.fixture
def lake(tmp_path):
    return SmallLake(tmp_path / "lake")


@pytest.fixture
def check(lake, tmp_path, capsys):
    """Runs the command and gives its exit code, the tables of the report by name, and the lines."""

    def run(*options, definitions=SALES, run=RUN):
        file = tmp_path / "tables.json"
        file.write_text(json.dumps(definitions))
        chosen = ["--run", run] if run else []
        code = main([str(file), "--domain", "shop", "--lake", str(lake.root), *chosen, *options])
        out = capsys.readouterr().out
        return code, {table["table"]: table for table in json.loads(out)["tables"]} if out else {}

    return run


def schema_of(*names):
    fields = [{"name": name, "type": "long", "nullable": True, "metadata": {}} for name in names]
    return {"metaData": {"schemaString": json.dumps({"type": "struct", "fields": fields})}}


def test_a_described_table_is_not_reported(lake, check, caplog):
    lake.bronze()
    lake.silver()
    code, tables = check("--stop")
    assert code == 0
    assert {name: table["status"] for name, table in tables.items()} == {
        "bronze.shop.sales": "described",
        "silver.shop.sales": "described",
    }
    assert caplog.messages == []


def test_a_new_column_is_reported_with_its_table_and_whether_it_sounds_personal(lake, check, caplog):
    lake.bronze(columns=BRONZE | {"customer_phone": "string", "points": "int"})
    lake.silver(
        columns=SILVER | {"customer_phone": ("string", "customer_phone"), "points": ("int", "points")}
    )
    code, tables = check()
    assert code == 0, "a finding is a report, not a failure"
    for name in ("bronze.shop.sales", "silver.shop.sales"):
        table = tables[name]
        assert table["status"] == "differs"
        assert table["new"] == [
            {"name": "customer_phone", "type": "string"},
            {"name": "points", "type": "int"},
        ]
        assert table["sounds_personal"] == ["customer_phone"]
    said = (
        "silver.shop.sales: new column customer_phone (string) is not described, and its name sounds personal"
    )
    assert said in caplog.messages
    assert "silver.shop.sales: new column points (int) is not described" in caplog.messages


def test_a_renamed_column_is_one_new_and_one_missing(lake, check):
    lake.bronze(columns={"id": "int", "total": "decimal(18,2)", "_ingested_at": "timestamp"})
    lake.silver(
        columns={
            "id": ("bigint", "id"),
            "total": ("decimal(18,2)", "total"),
            "_ingested_at": ("timestamp", "_ingested_at"),
        }
    )
    _, tables = check()
    silver = tables["silver.shop.sales"]
    assert ([column["name"] for column in silver["new"]], silver["missing"]) == (["total"], ["amount"])


def test_a_bronze_column_is_described_where_silver_keeps_it(lake, check):
    lake.bronze(columns={"SaleID": "int", "amount": "decimal(18,2)", "_ingested_at": "timestamp"})
    lake.silver(columns=SILVER | {"id": ("bigint", "SaleID")})
    _, tables = check()
    assert tables["bronze.shop.sales"]["status"] == "described"


def test_a_column_that_stays_in_bronze(lake, check):
    """Excluded by name: somebody has decided. Left out in another way: nobody has seen it."""
    lake.bronze(columns=BRONZE | {"notes": "string", "tax_id": "string"})
    lake.silver(exclude=["notes"])
    _, tables = check()
    bronze = tables["bronze.shop.sales"]
    assert (bronze["left_out"], [column["name"] for column in bronze["new"]]) == (["notes"], ["tax_id"])
    assert tables["silver.shop.sales"]["status"] == "described"


def test_a_table_that_nobody_described_is_said_once(lake, check, caplog):
    lake.bronze()
    lake.silver()
    lake.bronze("people")
    lake.silver("people", columns=SILVER | {"email": ("string", "email")})
    _, tables = check()
    assert tables["silver.shop.people"]["status"] == "not_described"
    assert tables["silver.shop.people"]["new"] == []
    assert tables["bronze.shop.people"]["status"] == "not_described"
    said = [message for message in caplog.messages if message.startswith("silver.shop.people")]
    assert said == [
        "silver.shop.people: nobody described this table: no silver/shop/people.yaml; "
        "these columns sound personal: email"
    ]


@pytest.mark.parametrize(
    ("prepare", "reason"),
    [
        (lambda lake: None, f"there is no record of the job that writes it in run {RUN}"),
        (
            lambda lake: lake.silver(run="20261220T021700"),
            f"there is no record of the job that writes it in run {RUN}",
        ),
        (lambda lake: lake.silver(status="failed"), f"the job that writes it failed in run {RUN}"),
        (lambda lake: lake.record("silver", "sales", None), "the run record lists no columns"),
        (lambda lake: lake.record("silver", "sales", [{"type": "int"}]), "cannot be read"),
    ],
    ids=["no-record", "record-of-another-run", "failed", "old-image", "broken-record"],
)
def test_without_a_good_record_the_answer_is_unknown(lake, check, prepare, reason):
    lake.bronze()
    prepare(lake)
    code, tables = check()
    assert code == 0
    assert {table["status"] for table in tables.values()} == {"unknown"}
    assert reason in tables["silver.shop.sales"]["reason"]
    assert check("--stop")[0] == 3, "unknown is not 'no new columns'"


def test_the_last_attempt_of_the_run_counts(lake, check):
    lake.bronze()
    lake.silver(run_id="b", finished_at="2026-12-21T02:30:00Z", columns=SILVER | {"late": ("int", "late")})
    lake.silver(run_id="c", finished_at="2026-12-21T02:20:00Z")
    lake.silver(run_id="d", finished_at="2026-12-21T02:40:00Z", status="failed", columns=None)
    _, tables = check()
    assert (tables["silver.shop.sales"]["run_id"], len(tables["silver.shop.sales"]["new"])) == ("b", 1)


def test_without_a_run_the_newest_one_is_checked(lake, check):
    lake.bronze()
    lake.silver(run="20261220T021700", run_id="old", columns=SILVER | {"x": ("int", "x")})
    lake.silver(run_id="new")
    _, tables = check(run=None)
    assert tables["silver.shop.sales"]["run_id"] == "new"


def test_stop_is_a_choice(lake, check):
    lake.bronze()
    lake.silver(columns=SILVER | {"x": ("int", "x")})
    assert [check()[0], check("--stop")[0]] == [0, 3]


def test_a_missing_column_or_an_undescribed_table_does_not_stop(lake, check):
    lake.bronze()
    lake.silver(columns={"id": ("bigint", "id"), "_ingested_at": ("timestamp", "_ingested_at")})
    lake.commit("online/people", 0, schema_of("id"))
    # `amount` is in bronze and silver did not keep it.
    lake.bronze(columns={"id": "int", "_ingested_at": "timestamp"})
    code, tables = check("--stop")
    assert (code, tables["silver.shop.sales"]["missing"]) == (0, ["amount"])


def test_a_cdc_table_is_read_from_its_log(lake, check):
    lake.commit("online/people", 0, {"protocol": {}}, schema_of("id"))
    lake.commit("online/people", 1, {"commitInfo": {}}, schema_of("id", "birth_date"))
    lake.commit("online/people", 2, {"add": {}})
    _, tables = check(definitions=SALES | {"silver/online/people": definition({"id": "bigint"})})
    people = tables["silver.online.people"]
    assert (people["kind"], people["new"], people["sounds_personal"]) == (
        "cdc",
        [{"name": "birth_date", "type": "bigint"}],
        ["birth_date"],
    )


def test_a_cdc_table_without_a_schema_in_its_log_is_unknown(lake, check):
    lake.commit("online/people", 7, {"add": {}})
    assert check()[1]["silver.online.people"]["status"] == "unknown"


def test_the_report_is_kept_in_the_lake(lake, check):
    lake.bronze()
    lake.silver()
    lake.commit("online/people", 0, schema_of("id"))
    check("--save")
    report = json.loads((lake.root / "quality/columns/shop" / f"{RUN}.json").read_text())
    assert (report["version"], report["domain"], report["run"]) == (1, "shop", RUN)
    assert report["summary"] == {
        "described": 2,
        "differs": 0,
        "not_described": 1,
        "unknown": 0,
        "new_columns": 0,
        "missing_columns": 0,
    }


def test_wrong_usage_is_not_a_finding(lake, check, monkeypatch):
    assert check(definitions={})[0] == 2
    assert check(definitions={"silver/shop/sales": {}})[0] == 2
    assert check("--save", run=None)[0] == 2
    monkeypatch.delenv("LAKE_BUCKET", raising=False)
    assert main([str(ANALYTICS / "tables"), "--domain", "shop"]) == 2


def test_a_lake_that_cannot_be_read_is_a_failure(lake, check):
    (lake.root / "_runs/silver").mkdir(parents=True)
    (lake.root / "_runs/silver/shop").write_text("a file, not a folder")
    assert check()[0] == 1


def test_the_places_of_the_lake_come_from_lake_config():
    environment = {
        "LAKE_BUCKET": "b",
        "LAKE_SILVER_URI": "s3://other/silver",
        "LAKE_QUALITY_URI": "s3://b/quality",
        "AWS_REGION": "us-east-1",
    }
    lake = check_columns.Lake(environment)
    assert (lake.runs, lake.silver, lake.quality) == ("s3://b/_runs", "s3://other/silver", "s3://b/quality")


@pytest.mark.parametrize(
    "name",
    [
        *("customer_id", "shipping_address_id", "ship_to_city", "ship_to_postal_code", "location", "notes"),
        *("email", "first_name", "phone", "tax_id", "birth_date", "card_last4", "recipient_name"),
        *(
            "destination_city",
            "tracking_code",
            "description",
            "contactEmail",
            "FirstName",
            "addresses",
            "clientIP",
        ),
    ],
)
def test_names_that_sound_personal(name):
    assert sounds_personal(name)


@pytest.mark.parametrize(
    "name", ["capacity", "product_name", "warehouse_id", "status", "message", "page", "sku"]
)
def test_names_that_do_not(name):
    assert not sounds_personal(name)


def test_every_column_that_is_marked_personal_sounds_personal():
    definitions = check_columns.read_definitions(ANALYTICS / "tables")
    marked = [c["name"] for table in definitions.values() for c in table["columns"] if c.get("personal")]
    assert marked
    assert [name for name in marked if not sounds_personal(name)] == []
