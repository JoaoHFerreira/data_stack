"""The checks against the table definitions and the jobs of cdc-applier. dbt only reads its files here."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest
import yaml

from quality_checks.project import DbtProject

PROJECT = Path(__file__).resolve().parents[2]
ROOT = PROJECT.parent
LAKE = "s3://lake/silver"  # as the jobs of the chart cdc-applier say it


@pytest.fixture(scope="module")
def manifest(tmp_path_factory):
    answer = DbtProject(PROJECT).run(
        "parse", tmp_path_factory.mktemp("parse"), {**os.environ, "LAKE_SILVER_URI": LAKE}
    )
    assert answer.exit_code == 0, answer.text
    return answer.read("manifest.json")


@pytest.fixture(scope="module")
def sources(manifest):
    return {f"{one['source_name']}/{one['name']}": one for one in manifest["sources"].values()}


def definition(name: str) -> dict:
    return yaml.safe_load((ROOT / f"analytics/tables/silver/{name}.yaml").read_text())


def test_a_table_is_read_where_the_applier_writes_it(sources):
    values = yaml.safe_load((ROOT / "k8s/charts/cdc-applier/values.yaml").read_text())
    written = {table["target"]["path"] for job in values["jobs"].values() for table in job["spec"]["tables"]}
    assert sources
    for source in sources.values():
        assert source["meta"]["delta_table_path"] in written


def test_the_columns_are_those_of_the_description(sources):
    for name, source in sources.items():
        described = definition(name)
        assert described["live"] is True, name
        assert set(source["columns"]) <= {column["name"] for column in described["columns"]}, name


def test_the_key_of_each_table_is_there_and_unique(manifest, sources):
    checked = {
        (
            one["depends_on"]["nodes"][0],
            one["column_name"],
            one["test_metadata"]["name"],
            one["config"]["severity"],
        )
        for one in manifest["nodes"].values()
        if one.get("test_metadata")
    }
    for name, source in sources.items():
        (key,) = definition(name)["keys"]
        for check in ("not_null", "unique"):
            assert (source["unique_id"], key, check, "ERROR") in checked, f"{name}: {check} {key}"


def test_a_key_that_is_there_twice_counts_with_all_its_rows(manifest):
    """SILVER_JOB_SPEC.md, `unique`. The results of all engines are read together."""
    unique = [
        one for one in manifest["nodes"].values() if one.get("test_metadata", {}).get("name") == "unique"
    ]
    assert unique
    assert {one["config"]["fail_calc"] for one in unique} == {"coalesce(sum(n_records), 0)"}


def test_a_query_says_in_plain_words_what_it_asks(manifest):
    """The portal shows them. A warning also says why it is not an error."""
    queries = [one for one in manifest["nodes"].values() if not one.get("test_metadata")]
    assert queries
    for one in queries:
        assert one["config"]["meta"]["text"], one["name"]
        assert one["config"]["severity"].upper() == "ERROR" or one["config"]["meta"]["reason"], one["name"]


def test_dbt_writes_no_table_and_keeps_no_row(manifest):
    kinds = {node["resource_type"] for node in manifest["nodes"].values()}
    assert kinds == {"test"}
    assert not any(node["config"]["store_failures"] for node in manifest["nodes"].values())


def test_the_engine_has_the_version_that_writes_the_nightly_tables():
    """Dependabot updates each folder by itself, so they could part."""

    def versions(folder: Path) -> dict[str, str]:
        packages = tomllib.loads((folder / "uv.lock").read_text())["package"]
        return {one["name"]: one["version"] for one in packages if one["name"] in ("duckdb", "pyarrow")}

    assert versions(PROJECT) == versions(ROOT / "processors/duckdb/silver")


def test_dbt_does_not_report_to_its_makers():
    project = yaml.safe_load((PROJECT / "dbt_project.yml").read_text())
    assert project["flags"]["send_anonymous_usage_stats"] is False
