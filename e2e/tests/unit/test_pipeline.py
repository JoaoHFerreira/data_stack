"""The expectations of this test must follow the pipeline and the CI registry."""

import json
import re

import pytest

from pipeline_e2e.datasets import DATASETS
from pipeline_e2e.pipeline import pipeline_tasks, registry_components, required_images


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


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda dataset: dataset.name)
def test_dataset_describes_the_job(dataset):
    source = jobs("bronze")[dataset.name]["source"]
    assert (source["database"], source["table"]) == (dataset.database, dataset.table)
    silver = jobs("silver")[dataset.name]
    assert silver.get("deduplicate", {"keys": [dataset.key]})["keys"] == [dataset.key]
    # A filter would remove rows that kept_in_silver does not know about.
    assert "filters" not in silver["transform"]
    assert "where" not in silver["source"]


@pytest.mark.parametrize("dataset", DATASETS, ids=lambda dataset: dataset.name)
def test_kept_in_silver_names_the_columns_of_every_rejecting_rule(dataset):
    rules = jobs("silver")[dataset.name]["quality"]["rules"]
    rejecting = [rule for rule in rules if rule["action"] in ("drop", "quarantine")]
    columns = {column for rule in rejecting for column in rule.get("columns", [rule.get("column")])}
    assert {column for column in columns if column not in dataset.kept_in_silver} == set()
    assert bool(columns) == (dataset.kept_in_silver != "TRUE")


def test_ci_runs_this_test_when_an_image_changes():
    depends_on = set(registry_components()["e2e"]["depends_on"])
    assert {source.component for source in required_images()} <= depends_on
    assert {"airflow", "k8s", "oltp-simulator"} <= depends_on
