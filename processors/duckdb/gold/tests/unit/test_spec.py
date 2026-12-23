"""Validation: an invalid job is refused before any I/O, with exit code 2."""

from pathlib import Path

import pytest

from gold_duckdb.errors import InvalidJobError
from gold_duckdb.spec import load_raw, parse_job


def job(**sections):
    return {
        "version": 1,
        "inputs": {"orders": {"path": "/lake/silver/orders"}},
        "query": "SELECT day, count(*) AS n FROM orders GROUP BY day",
        "keys": ["day"],
        "target": {"path": "/lake/gold/orders"},
        **sections,
    }


def with_rule(**rule):
    return job(quality={"rules": [rule]})


def with_results(**results):
    return job(quality={"results": results})


def test_defaults():
    parsed = parse_job(job())
    assert (parsed.compression, parsed.allow_empty, parsed.results) == ("snappy", False, None)
    assert [(rule.name, rule.action) for rule in parsed.rules] == [
        ("not_null:day", "fail"),
        ("unique:day", "fail"),
    ]


def test_rules_use_the_silver_format():
    rules = [
        {"type": "not_null", "columns": ["a", "b"], "action": "warn"},
        {"type": "accepted_values", "column": "c", "values": ["x"]},
        {"type": "range", "column": "n", "min": 0, "inclusive": False},
        {"type": "regex", "column": "c", "pattern": "^x$"},
        {"type": "expression", "name": "sane", "expression": "a <= b"},
    ]
    parsed = parse_job(job(quality={"rules": rules}))
    assert [rule.name for rule in parsed.rules[2:]] == [
        "not_null:a", "not_null:b", "accepted_values:c", "range:n", "regex:c", "sane",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (job(version=2), "version must be 1"),
        (job(typo=1), "unknown key"),
        (job(keys=None), "keys is required"),
        (job(keys=[]), "keys must be a non-empty list"),
        (job(keys=["day", "day"]), "lists a column twice"),
        (job(inputs={}), "inputs must be a non-empty mapping"),
        (job(inputs={"Orders-1": {"path": "/x"}}), "snake_case"),
        (job(inputs={"orders": {}}), "inputs.orders.path is required"),
        (job(inputs={"orders": {"path": "gs://x"}}), "unsupported scheme"),
        (job(inputs={"orders": {"path": "/lake/gold"}}), "must be different"),
        (job(inputs={"a": {"path": "/x"}, "b": {"path": "/x"}}), "must be different"),
        (job(query="SELEC 1"), "syntax error"),
        (job(query="-- nothing"), "exactly one SELECT"),
        (job(query="SELECT 1; SELECT 2"), "exactly one SELECT"),
        (job(query="COPY (SELECT 1) TO '/tmp/x'"), "exactly one SELECT"),
        (job(target={"path": "/g", "mode": "append"}), "unknown key"),
        (job(target={"path": "/g", "compression": "lzo"}), "compression must be one of"),
        (with_results(path="/r", mode="append"), "quality.results: unknown key"),
        (with_results(run_id="day-1"), "quality.results.path is required"),
        (with_results(path="/r", run_id=1), "quality.results.run_id must be a non-empty string"),
        (with_results(path="/lake/silver/orders/r"), "orders and quality.results must be different"),
        (with_results(path="/lake/gold/orders/r"), "target and quality.results must be different"),
        (with_results(path="/lake"), "quality.results must be different"),
        (with_rule(type="unique", columns=["day"]), "duplicate rule name"),
        (with_rule(type="nope"), "mapping with a type"),
        (with_rule(type="range", column="n"), "needs min, max or both"),
        (with_rule(type="range", column="n", min=0, action="drop"), "must be one of fail, warn"),
        (with_rule(type="range", column="n", min=0, action="quarantine"), "must be one of fail, warn"),
        (with_rule(type="expression", expression="n > 0"), "name is required"),
        (job(s3={"endpoint_url": "http://minio:9000"}), "plain http"),
    ],
)
def test_invalid_jobs(raw, message):
    with pytest.raises(InvalidJobError, match=message):
        parse_job(raw)


def test_the_examples_are_valid():
    examples = sorted((Path(__file__).parents[2] / "examples").glob("*.yaml"))
    assert examples
    for path in examples:
        parse_job(load_raw(str(path), None))


def test_job_comes_from_exactly_one_place():
    with pytest.raises(InvalidJobError, match="exactly one of"):
        load_raw(None, None)
    with pytest.raises(InvalidJobError, match="not valid JSON"):
        load_raw(None, "{")


def test_s3_settings_come_from_the_environment_only_for_s3_paths(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://minio:9000")
    monkeypatch.setenv("AWS_REGION", "sa-east-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    assert parse_job(job()).s3.endpoint_url is None

    remote = job(target={"path": "s3://lake/gold/orders"})
    settings = parse_job(remote).s3
    assert (settings.endpoint_url, settings.region) == ("http://minio:9000", "sa-east-1")
    assert settings.allow_http is True
    # The results alone can be on S3 too, and use the same settings.
    assert parse_job(with_results(path="s3://lake/quality/gold")).s3 == settings
    assert parse_job({**remote, "s3": {"endpoint_url": "https://other"}}).s3.endpoint_url == "https://other"
    monkeypatch.setenv("AWS_ALLOW_HTTP", "false")
    with pytest.raises(InvalidJobError, match="plain http"):
        parse_job(remote)
