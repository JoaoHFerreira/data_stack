"""The expectations of this test must follow the pipeline and the CI registry."""

import json
import re
from pathlib import Path

import duckdb
import pytest
import yaml

from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.gold_check import GOLD_TABLES
from pipeline_e2e.pipeline import pipeline_tasks, registry_components, required_images

CLEAN_TABLES = Path(__file__).resolve().parents[3] / "analytics/tables/silver/commerce"


def gold_jobs():
    """Job JSON of each gold task, by table name, without its query, which is a file."""
    found = {}
    for task in pipeline_tasks():
        if task["labels"]["data-stack.io/layer"] == "gold":
            text = re.sub(r"\{%.*?%\}", "", task["arguments"][1]).replace("{{ query | tojson }}", '""')
            job = json.loads(re.sub(r"\{\{.*?\}\}", "s3://lake", text))
            found[job["target"]["path"].removeprefix("s3://lake/commerce/")] = job
    return found


def jobs(layer):
    """Job JSON of each task of a layer, by dataset name; Jinja expressions become the layer's URI."""
    found = {}
    for task in pipeline_tasks():
        if task["labels"]["data-stack.io/layer"] == layer:
            job = json.loads(re.sub(r"\{\{.*?\}\}", "s3://lake", task["arguments"][1]))
            found[job["target"]["path"].removeprefix("s3://lake/commerce/")] = job
    return found


def test_every_dataset_of_the_pipeline_is_checked():
    names = {dataset.name for dataset in DATASETS}
    assert set(jobs("bronze")) == set(jobs("silver")) == names


def source_table(source):
    """The table of a bronze job; a query may choose columns, but not rows."""
    if "table" in source:
        return source["table"]
    return re.fullmatch(r"SELECT [a-z_, ]+ FROM ([a-z_.]+)", source["query"]).group(1)


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda dataset: dataset.name)
def test_dataset_describes_the_job(dataset):
    source = jobs("bronze")[dataset.name]["source"]
    assert (source["database"], source_table(source)) == (dataset.database, dataset.table)
    silver = jobs("silver")[dataset.name]
    deduplicate = silver.get("deduplicate", {"keys": [dataset.key]})
    if dataset.same_when_equal:  # silver_condition keeps the lowest key
        assert deduplicate == {
            "keys": list(dataset.same_when_equal),
            "order_by": [dataset.key],
            "keep": "earliest",
        }
    else:
        assert deduplicate["keys"] == [dataset.key]
    # A filter would remove rows that kept_in_silver does not know about.
    assert "filters" not in silver["transform"]
    assert "where" not in silver["source"]


def rule_columns(rule):
    if rule["type"] == "expression":  # names in lower case; keywords and literals are not columns
        return re.findall(r"\b[a-z_]+\b", re.sub(r"'[^']*'", "", rule["expression"]))
    return rule.get("columns", [rule.get("column")])


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda dataset: dataset.name)
def test_kept_in_silver_names_the_columns_of_every_rejecting_rule(dataset):
    rules = jobs("silver")[dataset.name]["quality"]["rules"]
    rejecting = [rule for rule in rules if rule["action"] in ("drop", "quarantine")]
    columns = {column for rule in rejecting for column in rule_columns(rule)}
    assert {column for column in columns if column not in dataset.kept_in_silver} == set()
    assert bool(columns) == (dataset.kept_in_silver != "TRUE")


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda dataset: dataset.name)
def test_every_rule_can_be_asked_of_the_described_table(dataset):
    """Without this a wrong column name in a rule is only found when the job runs in a cluster."""
    described = yaml.safe_load((CLEAN_TABLES / f"{dataset.name}.yaml").read_text())
    columns = [f"{column['name']} {column['type']}" for column in described["columns"]]
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE clean ({', '.join(columns)})")
        for rule in jobs("silver")[dataset.name]["quality"]["rules"]:
            asked = rule.get("expression") or ", ".join(rule_columns(rule))
            con.execute(f"SELECT {asked} FROM clean")


@pytest.mark.parametrize("table", GOLD_TABLES, ids=lambda table: table.name)
def test_gold_table_describes_the_job(table):
    job = gold_jobs()[table.name]
    assert tuple(job["keys"]) == table.keys
    assert set(job["inputs"]) == set(table.sources)


def test_every_gold_table_of_the_pipeline_is_checked():
    assert set(gold_jobs()) == {table.name for table in GOLD_TABLES}


def test_ci_runs_this_test_when_an_image_changes():
    depends_on = set(registry_components()["e2e"]["depends_on"])
    assert {source.component for source in required_images()} <= depends_on
    assert {"airflow", "k8s", "oltp-simulator"} <= depends_on
