from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from stack_lineage.errors import LineageError
from stack_lineage.specs import (
    BRONZE_KEYS,
    CDC_KEYS,
    CDC_TABLE_KEYS,
    GOLD_INPUT_KEYS,
    GOLD_KEYS,
    SILVER_KEYS,
    BronzeJob,
    SilverJob,
    parse_job,
    snake_case,
)

ROOT = Path(__file__).parents[3]


def documented_job(spec: str) -> dict[str, Any]:
    """The first YAML block below "Job file": every key of the spec, with its default."""
    text = re.split(r"^## .*Job(?: file)?$", (ROOT / spec).read_text(), maxsplit=1, flags=re.M)[1]
    job: dict[str, Any] = yaml.safe_load(text.split("```yaml", 1)[1].split("```", 1)[0])
    return job


def unknown_keys(documented: Mapping[str, Any], known: Mapping[str, Any]) -> list[str]:
    missing = [key for key in documented if key not in known]
    for key, block in documented.items():
        if isinstance(block, dict) and known.get(key) is not None:
            missing += [f"{key}.{inner}" for inner in unknown_keys(block, known[key])]
    return missing


def paths(known: Mapping[str, Any]) -> Iterator[str]:
    """`quality`, `quality.results`, `quality.results.path`: every key, with the blocks it is in."""
    for key, block in known.items():
        yield key
        yield from (f"{key}.{inner}" for inner in paths(block or {}))


@pytest.mark.parametrize(
    ("spec", "known"),
    [("processors/BRONZE_JOB_SPEC.md", BRONZE_KEYS), ("processors/SILVER_JOB_SPEC.md", SILVER_KEYS)],
)
def test_every_key_of_the_spec_is_known(spec: str, known: Mapping[str, Any]) -> None:
    """A key added to a spec needs a decision here: does it change where a column comes from?"""
    documented = documented_job(spec)
    assert {"source", "target"} <= set(documented)
    assert unknown_keys(documented, known) == []


def test_every_key_of_the_gold_spec_is_known() -> None:
    documented = documented_job("processors/GOLD_JOB_SPEC.md")
    assert unknown_keys(documented, GOLD_KEYS) == []
    assert all(unknown_keys(item, GOLD_INPUT_KEYS) == [] for item in documented["inputs"].values())
    # The example does not have every key; the table below it does.
    text = (ROOT / "processors/GOLD_JOB_SPEC.md").read_text()
    table = text.split("## Job", 1)[1].split("## Inputs")[0]
    cells = re.findall(r"^\| (`.*?`) \|", table, flags=re.M)
    listed = {name for cell in cells for name in re.findall(r"`(.*?)`", cell)}
    assert {"quality.allow_empty", "quality.results.path"} <= listed
    assert listed - {"inputs.<name>.path"} <= set(paths(GOLD_KEYS))


def test_every_key_of_the_cdc_spec_is_known() -> None:
    documented = documented_job("cdc/CDC_SPEC.md")
    assert unknown_keys(documented, CDC_KEYS) == []
    (table,) = documented["tables"]
    assert {"topic", "target", "changelog"} <= set(table)
    assert unknown_keys(table, CDC_TABLE_KEYS) == []


SILVER = {"version": 1, "source": {"path": "/lake/bronze/a"}, "target": {"path": "/lake/silver/a"}}
BRONZE_SOURCE = {"type": "postgres", "host": "h", "database": "d", "user": "u", "table": "s.t"}
BRONZE = {"version": 1, "source": BRONZE_SOURCE, "target": {"path": "s3://lake/bronze/d/t/"}}


def test_the_layer_is_recognised() -> None:
    assert isinstance(parse_job(SILVER), SilverJob)
    assert isinstance(parse_job(BRONZE), BronzeJob)


@pytest.mark.parametrize(
    "job",
    [
        None,
        {"version": 2, "source": {"path": "x"}},
        {**SILVER, "transformations": {}},
        {**SILVER, "transform": {"concat": ["a", "b"]}},
        {**SILVER, "transform": {"select": "a"}},
        {**SILVER, "quality": {"rules": [{"type": "lookup", "column": "a"}]}},
        {**SILVER, "quality": {"rules": [{"type": "not_null", "columns": ["a"], "when": "b"}]}},
        {**BRONZE, "source": {**BRONZE_SOURCE, "type": "oracle"}},
        {**BRONZE, "source": {**BRONZE_SOURCE, "query": "SELECT 1"}},
        {**BRONZE, "source": {**BRONZE_SOURCE, "mask": ["a"]}},
    ],
)
def test_a_job_that_would_be_misread_is_refused(job: Any) -> None:
    with pytest.raises(LineageError):
        parse_job(job)


def test_dataset_and_job_names() -> None:
    bronze, silver = BronzeJob.parse(BRONZE), SilverJob.parse(SILVER)
    assert str(bronze.source_table()) == "postgres://h:5432/d.s.t"
    assert (bronze.target.namespace, bronze.target.name) == ("s3://lake", "bronze/d/t")
    assert (bronze.name, silver.name) == ("bronze.d.t", "silver.a")
    mysql = BronzeJob.parse({**BRONZE, "source": {**BRONZE_SOURCE, "type": "mysql", "table": "t"}})
    assert str(mysql.source_table()) == "mysql://h:3306/d.t"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("OrderID", "order_id"),
        ("customerName", "customer_name"),
        ("HTTPStatusCode", "http_status_code"),
        ("Preço Unitário (R$)", "preco_unitario_r"),
        ("already_snake", "already_snake"),
        ("Address Line 2", "address_line_2"),
    ],
)
def test_snake_case_matches_the_spec_table(name: str, expected: str) -> None:
    assert snake_case(name) == expected
