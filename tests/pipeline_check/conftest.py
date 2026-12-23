import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "airflow"))

import check_pipelines  # noqa: E402
from pipeline_check.repository import Repository  # noqa: E402

BRONZE = {
    "version": 1,
    "source": {
        "type": "postgres",
        "host": "db",
        "database": "people",
        "user": "reader",
        "password_env": "SOURCE_DB_PASSWORD",
        "table": "hr.staff",
    },
    "target": {"path": "{{ var.value.lake_bronze_uri }}/hr/staff"},
}
SILVER = {"version": 1, "source": {"path": "s3://lake/bronze/a"}, "target": {"path": "s3://lake/silver/a"}}
GOLD = {
    "version": 1,
    "inputs": {"a": {"path": "s3://lake/silver/a"}},
    "query": "SELECT 1 AS id FROM a",
    "keys": ["id"],
    "target": {"path": "s3://lake/gold/a"},
}
JOBS = {"bronze": BRONZE, "silver": SILVER, "gold": GOLD}


def task(image="duckdb-bronze", job=None, **settings):
    """A task without a mistake, except for what is given."""
    layer = image.rpartition("-")[2]
    job = JOBS.get(layer, BRONZE) if job is None else job
    return {
        "task_id": "load",
        "operator": "kubernetes_pod",
        "image": f"{image}:dev",
        "service_account_name": f"{layer}-runner",
        "arguments": ["--job-json", job if isinstance(job, str) else json.dumps(job)],
        **settings,
    }


class Checkout:
    """The real repository, with pipelines of the test in place of its own."""

    def __init__(self, folder, capsys):
        self.repository = Repository(ROOT)
        self.repository.domains = folder / "dags/domains"
        self._capsys = capsys

    def write(self, name, content):
        path = self.repository.domains / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else yaml.safe_dump(content, sort_keys=False))
        return path

    def pipeline(self, *tasks, name="hr/daily.yaml", **settings):
        return self.write(name, {"start_date": "2026-01-01", **settings, "tasks": list(tasks)})

    def run(self, *arguments):
        code = check_pipelines.main(list(arguments), self.repository)
        captured = self._capsys.readouterr()
        return code, captured.out + captured.err

    def mistakes(self):
        code, output = self.run()
        *lines, _ = output.splitlines()
        lines = [line for line in lines if not line.startswith("not checked: ")]
        assert code == (1 if lines else 0)
        return lines


@pytest.fixture
def checkout(tmp_path, capsys):
    return Checkout(tmp_path, capsys)
