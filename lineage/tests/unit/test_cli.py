from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from stack_lineage.cli import main

PIPELINE = Path(__file__).parents[3] / "airflow/dags/domains/commerce/lake_daily.yaml"
SOURCE_TABLE = "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce.sales.orders"


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str, str]:
    code = main(arguments)
    output = capsys.readouterr()
    return code, output.out, output.err


def test_lake_daily_gives_an_event_per_job(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "events", "--pipeline", str(PIPELINE))
    names = [json.loads(line)["job"]["name"] for line in out.splitlines()]
    first = ["products", "warehouses", "orders", "shipment_events"]
    for_gold = ["categories", "order_items", "refunds", "shipments"]
    assert (code, err) == (0, "")
    assert names == [
        *(
            f"{layer}.commerce.{table}"
            for tables in (first, for_gold)
            for layer in ("bronze", "silver")
            for table in tables
        ),
        *(f"gold.commerce.{table}" for table in ("daily_sales", "product_sales", "delivery_performance")),
    ]


def test_a_column_the_job_names_is_followed_without_any_run(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys, "columns", "silver.commerce.orders", "grand_total", "--pipeline", str(PIPELINE)
    )
    lines = out.splitlines()
    assert code == 0
    assert lines[1].startswith("  <- s3://lake/bronze/commerce/orders  grand_total  [transformation: cast to")
    assert lines[2] == f"     <- {SOURCE_TABLE}  grand_total  [unchanged]"


def test_a_column_the_job_does_not_name_is_unknown(capsys: pytest.CaptureFixture[str]) -> None:
    """``channel`` does exist in silver, but nothing in the job says so."""
    _, out, _ = run(capsys, "columns", "silver.commerce.orders", "channel", "--pipeline", str(PIPELINE))
    assert out.splitlines()[1].startswith("  unknown: the job has no `select`")


def test_variables_replace_the_defaults(capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ("--pipeline", str(PIPELINE), "--var", "lake_silver_uri=s3://other/silver")
    _, out, _ = run(capsys, "columns", "s3://other/silver/commerce/orders", *arguments)
    assert out.startswith("s3://other/silver/commerce/orders\n")


@pytest.mark.parametrize(
    ("template", "problem"),
    [("{{ ds }}", "only Airflow can fill"), ("{{ var.value.lake }}", "--var lake=")],
)
def test_a_template_that_cannot_be_filled_gives_no_lineage(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, template: str, problem: str
) -> None:
    job = json.dumps({"version": 1, "source": {"path": f"{template}/x"}, "target": {"path": "/y"}})
    tasks = [
        {"task_id": "a", "image": "duckdb-silver:{{ tag }}", "arguments": ["--job-json", job]},
        {"task_id": "b", "image": "duckdb-silver:dev", "arguments": ["--job", "/jobs/b.yaml"]},
        {"task_id": "c", "image": "busybox"},
        {"task_id": "d", "image": "duckdb-silver:dev", "cmds": ["python"], "arguments": ["report.py"]},
    ]
    pipeline = tmp_path / "sales" / "p.yaml"
    pipeline.parent.mkdir()
    pipeline.write_text(json.dumps({"tasks": tasks}))
    code, out, err = run(capsys, "events", "--pipeline", str(pipeline))
    assert (code, out) == (0, "")
    first, second = err.splitlines()
    assert "sales__p.a" in first and problem in first
    assert "sales__p.b" in second and "inside the pod" in second


def rendered_job(tmp_path: Path, capsys: pytest.CaptureFixture[str], **blocks: Any) -> tuple[str, str]:
    source = {"type": "mysql", "host": "h", "database": "d", "user": "u", "table": "t"}
    job = {"version": 1, "source": source, "target": {"path": "s3://lake/bronze/t"}, **blocks}
    task = {"task_id": "a", "image": "rust-bronze:dev", "arguments": ["--job-json", json.dumps(job)]}
    pipeline = tmp_path / "p.yaml"
    pipeline.write_text(json.dumps({"tasks": [task]}))
    _, out, err = run(capsys, "events", "--pipeline", str(pipeline))
    return out, err


def test_the_place_of_the_run_record_may_depend_on_the_dag_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = rendered_job(tmp_path, capsys, run_log={"path": "s3://lake/_runs/t/{{ ts_nodash }}"})
    assert json.loads(out)["job"]["name"] == "bronze.t" and err == ""


@pytest.mark.parametrize(
    "template", ["{{ ds }}", "{{ ds | default('x') }}", "{% if ds %}a{% endif %}", "{{ ds[:4] }}"]
)
def test_a_value_of_the_dag_run_is_never_guessed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], template: str
) -> None:
    out, err = rendered_job(tmp_path, capsys, target={"path": f"s3://lake/bronze/{template}"})
    assert out == "" and "a template that only Airflow can fill" in err


def write_record(path: Path, job: dict[str, Any], result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"job": job, "result": result}))


def test_a_run_record_is_enough(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    job = {
        "version": 1,
        "source": {"path": "s3://lake/bronze/o"},
        "transform": {"snake_case": True, "trim": True},
        "target": {"path": "s3://lake/silver/o"},
    }
    columns = [
        {"name": "order_id", "type": "string", "source": "OrderID"},
        {"name": "amount", "type": "double", "source": "Amount"},
        {"name": "_ingested_at", "type": "timestamp", "source": "_ingested_at"},
        {"name": "_silver_processed_at", "type": "timestamp", "source": None},
    ]
    run_id = "fd8a2456-081b-4a07-bba8-c1e0c9e126e8"
    result = {"status": "ok", "run_id": run_id, "finished_at": "2026-12-22T00:00:00Z", "columns": columns}
    write_record(tmp_path / "20261222" / f"{run_id}.json", job, result)
    code, out, _ = run(capsys, "events", "--record", str(tmp_path))
    event = json.loads(out)
    assert (code, event["run"]["runId"]) == (0, run_id)
    facets = event["outputs"][0]["facets"]
    subtypes = {
        name: [t["subtype"] for i in entry["inputFields"] for t in i["transformations"]]
        for name, entry in facets["columnLineage"]["fields"].items()
    }
    assert subtypes == {
        "order_id": ["TRANSFORMATION"],
        "amount": ["IDENTITY"],
        "_ingested_at": ["IDENTITY"],
        "_silver_processed_at": [],
    }
    assert "dataStack_lineageGaps" not in facets


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("columns",), "no job"),
        (("columns", "--job", "/does/not/exist.yaml"), "cannot read"),
        (
            ("columns", "silver.commerce.nothing", "--pipeline", str(PIPELINE)),
            "is not a dataset of these jobs",
        ),
        (("columns", "orders", "--pipeline", str(PIPELINE)), "names more than one dataset"),
        (("columns", "--pipeline", str(PIPELINE), "--var", "x"), "NAME=VALUE"),
    ],
)
def test_wrong_requests(capsys: pytest.CaptureFixture[str], arguments: tuple[str, ...], message: str) -> None:
    code, out, err = run(capsys, *arguments)
    assert (code, out) == (1, "")
    assert message in err


def runs_of_one_table(folder: Path, *runs: tuple[str, str, str]) -> None:
    """(status, end, source column of `v`) of each run; the file names say nothing about the order."""
    for number, (status, end, source) in enumerate(runs):
        job = {
            "version": 1,
            "source": {"path": "s3://lake/bronze/o"},
            "transform": {"select": [source], "rename": {source: "v"}},
            "target": {"path": "s3://lake/silver/o"},
        }
        run_id = f"0000000{number}-0000-4000-8000-000000000000"
        result: dict[str, Any] = {
            "status": status,
            "run_id": run_id,
            "finished_at": f"2026-12-{end}T02:20:00Z",
        }
        if status == "ok":
            result["columns"] = [{"name": "v", "type": "string", "source": source}]
        write_record(folder / f"{run_id}.json", job, result)


def test_the_latest_run_that_wrote_answers(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    runs_of_one_table(tmp_path, ("ok", "21", "second"), ("ok", "20", "first"), ("failed", "22", "third"))
    code, out, _ = run(capsys, "columns", "silver.o", "v", "--record", str(tmp_path))
    assert code == 0
    assert "<- s3://lake/bronze/o  second  [unchanged]" in out


def test_a_failed_run_is_an_event_and_no_answer(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    runs_of_one_table(tmp_path, ("failed", "22", "third"))
    _, out, _ = run(capsys, "events", "--record", str(tmp_path))
    event = json.loads(out)
    assert (event["eventType"], event["outputs"]) == ("FAIL", [])
    code, out, err = run(capsys, "columns", "silver.o", "v", "--record", str(tmp_path))
    assert (code, out) == (1, "") and "is not a dataset of these jobs" in err
