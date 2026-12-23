"""S3 settings: job values win; unset keys fall back to AWS_* variables (S3 paths only)."""

import pytest

from silver_duckdb.engine_options import ENGINE, OPTIONS
from silver_duckdb.errors import InvalidJobError
from silver_duckdb.spec import parse_job

ENV = ("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ALLOW_HTTP")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def parse(target_s3=None, source_path="s3://lake/bronze/a", target_path="s3://lake/silver/a"):
    target = {"path": target_path}
    if target_s3 is not None:
        target["s3"] = target_s3
    raw = {"version": 1, "source": {"path": source_path}, "target": target}
    return parse_job(raw, ENGINE, OPTIONS)


def triple(s3):
    return (s3.endpoint_url, s3.resolved_region(), s3.allow_http)


def test_no_block_uses_first_choice_env(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://generic:9000")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://minio:9000")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "TRUE")
    job = parse()
    assert triple(job.source.s3) == ("http://minio:9000", "eu-west-1", True)
    assert triple(job.target.s3) == ("http://minio:9000", "eu-west-1", True)


def test_second_choice_env(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://generic:9000")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    assert triple(parse().target.s3) == ("https://generic:9000", "eu-central-1", False)


def test_job_values_win(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    job = parse({"endpoint_url": "https://job:9000", "region": "ap-south-1", "allow_http": False})
    assert triple(job.target.s3) == ("https://job:9000", "ap-south-1", False)


def test_partial_block_fills_from_env(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    assert triple(parse({"region": "ap-south-1"}).target.s3) == ("http://env:9000", "ap-south-1", True)


def test_env_http_endpoint_needs_allow_http(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    with pytest.raises(InvalidJobError, match="AWS_ALLOW_HTTP=true"):
        parse()
    monkeypatch.setenv("AWS_ALLOW_HTTP", "yes")
    with pytest.raises(InvalidJobError, match="AWS_ALLOW_HTTP must be true or false"):
        parse()


def test_local_paths_ignore_env(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    job = parse(source_path="/lake/bronze/a", target_path="/lake/silver/a")
    assert job.source.s3.endpoint_url is None and job.target.s3.endpoint_url is None
