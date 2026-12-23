"""A request for every table that nobody brought in: the files are right, and the jobs run."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import jinja2
import pyarrow.dataset as ds
import pytest
import yaml

from portal_server.bring_in import plan
from portal_server.catalog import read_catalog
from portal_server.connections import add_connections
from portal_server.connections.known import connections
from portal_server.connectors.airflow_files import AirflowFiles
from portal_server.pipelines import RUN
from portal_server.requests import BringIn, Platform
from test_sources import ADDRESS, PASSWORD, ROOT, SIMULATOR, ask, databases  # noqa: F401 - a fixture

ENGINES = ROOT / "processors/duckdb"
PORTS = {"postgres": "PG", "mysql": "MYSQL"}
# Names of analytics/tables -> what is in the files.
ARROW = {
    "varchar": "string",
    "integer": "int32",
    "bigint": "int64",
    "boolean": "bool",
    "date": "date32[day]",
    "timestamp": "timestamp[us, tz=UTC]",
}


def program(command, cwd, **environment):
    clean = {key: value for key, value in os.environ.items() if key not in ("VIRTUAL_ENV", "PYTHONPATH")}
    return subprocess.run(
        command, cwd=cwd, env=clean | environment, capture_output=True, text=True, check=False, timeout=300
    )


@pytest.fixture(scope="module")
def filled(databases):  # noqa: F811
    settings = {}
    for kind, name in PORTS.items():
        host, port = databases[kind].split(":")
        settings |= {f"OLTP_{name}_HOST": host, f"OLTP_{name}_PORT": port}
        settings |= {f"OLTP_{name}_USER": "oltp", f"OLTP_{name}_PASSWORD": PASSWORD}
    seed = ["uv", "run", "--quiet", "--frozen", "oltp-sim", "seed", "--reset", "--scale", "0.05"]
    result = program(seed, SIMULATOR, **settings)
    assert result.returncode == 0, result.stderr
    return databases


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    """A copy of the files of the repository, as they are now."""
    copy = tmp_path_factory.mktemp("repository")
    names = ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
    listed = subprocess.run(names, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in filter(None, listed.split("\0")):
        if (ROOT / name).is_file():
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, copy / name)
    return copy


@pytest.fixture(scope="module")
def missing(filled):
    """The tables that no pipeline reads, as the pages get them."""
    addresses = ",".join(ADDRESS[kind].format(address) for kind, address in filled.items())
    settings = {"PORTAL_SOURCES": addresses, "PORTAL_SOURCES_PASSWORD": PASSWORD}
    found = add_connections(read_catalog(ROOT), connections(settings, ROOT))["sourceTables"]
    assert {table["system"].split(",")[0] for table in found} == {"PostgreSQL", "MySQL"}
    return found


def short_name(table):
    return table["name"].rpartition(".")[2]


def left_out(table):
    """The last column that is no part of the key: it must not be anywhere."""
    return [column["name"] for column in table["columns"] if not column.get("key")][-1]


def request(table):
    out = left_out(table)
    keys = [column["name"] for column in table["columns"] if column.get("key")]
    unique = [{"kind": "unique", "column": keys[0]}] if len(keys) == 1 else []
    numbers = [c["name"] for c in table["columns"] if c["stored"].startswith(("numeric", "decimal"))]
    return BringIn.model_validate(
        {
            "version": 1,
            "kind": "bring-in",
            "source": table["id"],
            "domain": "commerce",
            "name": short_name(table),
            "meaning": f"One row of {table['name']}",
            "owner": "data-team",
            "refresh": "Every day",
            "readyBy": "06:00",
            "columns": [
                {
                    "name": column["name"],
                    "personal": bool(column.get("soundsPersonal")),
                    "keep": "leave out" if column["name"] == out else "keep",
                }
                for column in table["columns"]
            ],
            "rules": [
                *unique,
                *({"kind": "filled", "column": name} for name in keys),
                *({"kind": "not-negative", "column": name} for name in numbers if name != out),
            ],
        }
    )


@pytest.fixture(scope="module")
def plans(root, missing):
    """Every request, written in the copy."""
    content = read_catalog(root)
    platform = Platform(
        root, content["tables"], content["owners"], content["domains"], lambda: missing, AirflowFiles()
    )
    made = {table["name"]: plan(request(table), platform) for table in missing}
    for file in (file for one in made.values() for file in one.files):
        (root / file.path).write_text(file.content)
    return made


def test_the_checkers_find_no_mistake(root, plans):
    pipelines = program([sys.executable, "airflow/check_pipelines.py", "--json"], root)
    report = json.loads(pipelines.stdout)
    assert report["mistakes"] == []
    assert len(report["pipelines"]) >= len(plans)
    jobs = str(root / "analytics/jobs")
    tables = program([sys.executable, "analytics/tools/check_tables.py", "--json"], root, PYTHONPATH=jobs)
    assert json.loads(tables.stdout)["mistakes"] == []


def test_the_catalog_shows_the_new_tables(root, plans, missing):
    content = read_catalog(root)
    assert content["problems"] == []
    tables = {table["path"]: table for table in content["tables"] if "path" in table}
    for table in missing:
        clean = tables[f"silver/commerce/{short_name(table)}"]
        assert (clean["owner"], clean["described"]) == ("data-team", True)
        personal = {column["name"] for column in clean["columns"] if column.get("personal")}
        assert personal == names_that_sound_personal(table) - {left_out(table)}


def names_that_sound_personal(table):
    return {column["name"] for column in table["columns"] if column.get("soundsPersonal")}


class Variables:
    """Of an Airflow where nobody set one: each has the default that the pipeline gives it."""

    def get(self, _, default):
        return default


def job_of(task):
    template = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(task["arguments"][1])
    return template.render(var={"value": Variables()}, **RUN)


def run(task, lake, databases, extensions):  # noqa: F811
    """The job of a task as Airflow gives it, with the databases of the test and a folder as the lake."""
    layer = task["labels"]["data-stack.io/layer"]
    job = json.loads(job_of(task).replace("s3://lake", str(lake)))
    if layer == "bronze":
        host, port = databases[job["source"]["type"]].split(":")
        job["source"] |= {"host": host, "port": int(port)}
    command = ["uv", "run", "--quiet", "--frozen", f"duckdb-{layer}", "--job-json", json.dumps(job)]
    settings = {"SOURCE_DB_PASSWORD": PASSWORD, "DUCKDB_BRONZE_EXTENSION_DIR": str(extensions)}
    result = program(command, ENGINES / layer, **settings)
    assert result.returncode == 0, f"{task['task_id']}: {result.stdout}{result.stderr[-2000:]}"
    return json.loads(result.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def extensions(tmp_path_factory):
    """What the image of the raw copy has inside, to talk to the databases."""
    folder = tmp_path_factory.mktemp("extensions")
    install = ["duckdb-bronze-extensions", "install", "--dir", str(folder)]
    result = program(["uv", "run", "--quiet", "--frozen", *install], ENGINES / "bronze")
    assert result.returncode == 0, result.stderr
    return folder


@pytest.fixture(scope="module")
def lake(plans, filled, extensions, tmp_path_factory):
    """Both jobs of every pipeline have run."""
    folder = tmp_path_factory.mktemp("lake")

    def both(one):
        raw, clean = yaml.safe_load(one.files[0].content)["tasks"]
        run(raw, folder, filled, extensions)
        run(clean, folder, filled, extensions)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(both, plans.values()))
    return folder


def rows(folder):
    return ds.dataset(folder, format="parquet").count_rows() if folder.exists() else 0


def test_every_row_arrives_with_the_types_of_the_definition(lake, plans, missing, filled):
    for table in missing:
        kind = "postgres" if table["system"].startswith("PostgreSQL") else "mysql"
        ((expected,),) = ask(kind, filled[kind], "oltp", f"SELECT count(*) FROM {table['name']}")
        name = f"commerce/{short_name(table)}"
        assert expected > 0
        assert rows(lake / "bronze" / name) == expected
        assert rows(lake / "silver" / name) + rows(lake / "quarantine" / name) == expected, name
        definition = yaml.safe_load(plans[table["name"]].files[1].content)
        schema = ds.dataset(lake / "silver" / name, format="parquet").schema
        assert {field.name: str(field.type) for field in schema} == {
            column["name"]: arrow_type(column["type"]) for column in definition["columns"]
        }


def arrow_type(defined):
    decimal = re.fullmatch(r"decimal\((\d+),(\d+)\)", defined)
    return f"decimal128({decimal[1]}, {decimal[2]})" if decimal else ARROW[defined]


def test_a_column_that_was_left_out_is_nowhere(lake, missing):
    for table in missing:
        out, name = left_out(table), short_name(table)
        for file in lake.rglob("*.parquet"):
            if name in file.parts:
                assert out not in ds.dataset(file, format="parquet").schema.names
        records = [file.read_text() for file in (lake / "_runs").rglob("*.json") if name in file.parts]
        assert len(records) == 2
        assert not any(f'"{out}"' in record.replace("\\", "") for record in records)
