"""Job validation: every invalid job is rejected (exit code 2) before any I/O."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from duckdb_bronze.config import (
    DEFAULT_PORTS,
    LocalLocation,
    S3Location,
    load_job_file,
    load_job_text,
    parse_job,
)
from duckdb_bronze.errors import JobValidationError
from duckdb_bronze.sources import SOURCES

BASE: dict[str, Any] = {
    "version": 1,
    "source": {
        "type": "postgres",
        "host": "db.internal",
        "database": "app",
        "user": "reader",
        "password_env": "SOURCE_DB_PASSWORD",
        "table": "public.orders",
    },
    "target": {"path": "s3://lake/bronze/sales/orders"},
}


def job(**changes: Any) -> dict[str, Any]:
    """BASE with dotted-path changes; a value of ``...`` deletes the key."""
    data = copy.deepcopy(BASE)
    for dotted, value in changes.items():
        *parents, leaf = dotted.split("__")
        node = data
        for part in parents:
            node = node.setdefault(part, {})
        if value is ...:
            node.pop(leaf, None)
        else:
            node[leaf] = value
    return data


def problems(data: object) -> str:
    with pytest.raises(JobValidationError) as info:
        parse_job(data)
    assert info.value.exit_code == 2
    return "\n".join(info.value.problems)


def test_minimal_job_gets_the_spec_defaults() -> None:
    parsed = parse_job(BASE)
    assert parsed.source.port == 5432
    assert parsed.target.mode == "overwrite"
    assert parsed.target.compression == "snappy"
    assert parsed.target.partition_by == ()
    assert parsed.target.add_metadata_columns is True
    assert parsed.target.s3.region == "us-east-1"
    assert parsed.target.s3.allow_http is False
    assert parsed.target.location == S3Location("lake", "bronze/sales/orders")
    assert parsed.duckdb.mysql_tinyint1_as_boolean is False
    assert parsed.duckdb.preserve_insertion_order is True


def test_mysql_default_port() -> None:
    assert parse_job(job(source__type="mysql")).source.port == 3306


def test_every_source_type_has_a_default_port_and_an_implementation() -> None:
    assert set(DEFAULT_PORTS) == set(SOURCES)


def test_full_job_is_accepted() -> None:
    data = job(
        source__port=6543,
        source__fetch_size=5000,
        target__mode="append",
        target__compression="zstd",
        target__partition_by=["country", "day"],
        target__add_metadata_columns=False,
        target__s3={"endpoint_url": "http://minio:9000", "region": "eu-west-1", "allow_http": True},
        engine_options={
            "spark": {"partition_column": "id", "num_partitions": 8},
            "rust": {"anything": [1, 2]},
            "duckdb": {
                "memory_limit": "2GB",
                "threads": 2,
                "temp_directory": "/scratch",
                "preserve_insertion_order": False,
                "row_group_size": 100000,
                "row_groups_per_file": 4,
                "file_size_bytes": "256MB",
                "compression_level": 9,
                "write_partition_columns": True,
                "mysql_tinyint1_as_boolean": True,
            },
        },
    )
    parsed = parse_job(data)
    assert parsed.source.port == 6543
    assert parsed.target.partition_by == ("country", "day")
    assert parsed.target.s3.endpoint_url == "http://minio:9000"
    assert parsed.duckdb.file_size_bytes == "256MB"
    assert parsed.duckdb.splits_files
    assert parsed.other_engines == ("spark", "rust")


def test_null_means_not_given() -> None:
    parsed = parse_job(job(source__port=None, target__mode=None, source__password_env=None))
    assert parsed.source.port == 5432
    assert parsed.target.mode == "overwrite"
    assert parsed.source.password_env is None


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"extra": 1}, "extra: unknown key"),
        ({"source__passwrd_env": "X"}, "source.passwrd_env: unknown key"),
        ({"target__partitions": ["a"]}, "target.partitions: unknown key"),
        ({"target__s3": {"endpoint": "http://x"}}, "target.s3.endpoint: unknown key"),
        (
            {"engine_options": {"duckdb": {"memory": "1GB"}}},
            "engine_options.duckdb.memory: unknown key",
        ),
        ({"version": ...}, "version: required"),
        ({"version": 2}, "only version 1"),
        ({"version": "1"}, "version: expected an integer"),
        ({"version": True}, "version: expected an integer"),
        ({"source": ...}, "source: required"),
        ({"target": ...}, "target: required"),
        ({"source": "postgres://x"}, "source: expected a mapping"),
        ({"source__type": ...}, "source.type: required"),
        ({"source__type": "oracle"}, "expected one of postgres, mysql"),
        ({"source__host": ""}, "source.host: expected a non-empty string"),
        ({"source__database": ...}, "source.database: required"),
        ({"source__user": 7}, "source.user: expected a non-empty string"),
        ({"source__port": "5432"}, "source.port: expected an integer"),
        ({"source__port": 0}, "between 1 and 65535"),
        ({"source__port": 70000}, "between 1 and 65535"),
        ({"source__password_env": "1BAD"}, "environment variable NAME"),
        ({"source__password_env": "has-dash"}, "environment variable NAME"),
        ({"source__query": "SELECT 1"}, "exactly one of 'table' or 'query'"),
        ({"source__table": ...}, "exactly one of 'table' or 'query'"),
        ({"source__table": "a.b.c"}, "expected [schema.]table"),
        ({"source__table": "a..b"}, "expected [schema.]table"),
        ({"source__table": ..., "source__query": " ; "}, "source.query: is empty"),
        ({"source__fetch_size": 0}, "source.fetch_size: expected an integer >= 1"),
        ({"target__path": ...}, "target.path: required"),
        ({"target__mode": "upsert"}, "expected one of overwrite, append, error_if_exists"),
        ({"target__compression": "lz4"}, "expected one of snappy, zstd, gzip, none"),
        ({"target__partition_by": "day"}, "expected a list of non-empty strings"),
        ({"target__partition_by": ["a", "a"]}, "contains duplicates"),
        ({"target__add_metadata_columns": "yes"}, "expected true or false"),
        ({"target__path": "gs://lake/x"}, "unsupported scheme gs://"),
        ({"target__path": "s3://lake"}, "needs a prefix after the bucket"),
        ({"target__path": "s3://lake/"}, "needs a prefix after the bucket"),
        ({"target__path": "s3://Lake_Bad/x"}, "invalid S3 bucket name"),
        ({"target__path": "s3://lake/x?versionId=1"}, "cannot have ?query"),
        ({"target__path": "file://otherhost/data"}, "must be local"),
        ({"target__path": "/"}, "refusing to use the filesystem root"),
        ({"target__path": "file:///"}, "refusing to use the filesystem root"),
        ({"target__s3": {"endpoint_url": "http://minio:9000"}}, "set target.s3.allow_http: true"),
        ({"target__s3": {"endpoint_url": "minio:9000"}}, "expected http(s)://host[:port]"),
        (
            {"target__s3": {"endpoint_url": "https://minio:9000/path"}},
            "expected http(s)://host[:port]",
        ),
        ({"target__s3": {"region": ""}}, "target.s3.region: expected a non-empty string"),
        ({"target__s3": {"allow_http": "true"}}, "target.s3.allow_http: expected true or false"),
        ({"engine_options": []}, "engine_options: expected a mapping"),
        ({"engine_options": {"duckdb": "fast"}}, "engine_options.duckdb: expected a mapping"),
        ({"engine_options": {"duckdb": {"memory_limit": "lots"}}}, "expected a size"),
        ({"engine_options": {"duckdb": {"memory_limit": 1024}}}, "expected a non-empty string"),
        ({"engine_options": {"duckdb": {"threads": 0}}}, "threads: expected an integer >= 1"),
        (
            {"engine_options": {"duckdb": {"row_group_size": 0}}},
            "row_group_size: expected an integer >= 1",
        ),
        ({"engine_options": {"duckdb": {"row_groups_per_file": -1}}}, "row_groups_per_file"),
        ({"engine_options": {"duckdb": {"file_size_bytes": "big"}}}, "expected a size"),
        (
            {"engine_options": {"duckdb": {"file_size_bytes": 0}}},
            "file_size_bytes: expected an integer",
        ),
        (
            {"engine_options": {"duckdb": {"compression_level": 3}}},
            "only valid with target.compression: zstd",
        ),
        (
            {
                "target__compression": "zstd",
                "engine_options": {"duckdb": {"compression_level": 30}},
            },
            "between 1 and 22",
        ),
        ({"engine_options": {"duckdb": {"write_partition_columns": 1}}}, "expected true or false"),
    ],
)
def test_invalid_jobs_are_rejected(changes: dict[str, Any], expected: str) -> None:
    assert expected in problems(job(**changes))


def test_a_job_must_be_a_mapping() -> None:
    assert "job: expected a mapping" in problems([BASE])


def test_all_problems_are_reported_together() -> None:
    text = problems(job(extra=1, source__port="x", target__mode="nope"))
    assert "extra: unknown key" in text
    assert "source.port" in text
    assert "target.mode" in text


def test_other_engines_options_are_not_validated() -> None:
    parsed = parse_job(job(engine_options={"spark": "anything", "rust": {"x": 1}}))
    assert parsed.other_engines == ("spark", "rust")


def test_source_uri_for_table_and_query() -> None:
    assert parse_job(BASE).source.uri == "postgres://db.internal:5432/app/public.orders"
    as_query = parse_job(job(source__table=..., source__query="SELECT 1"))
    assert as_query.source.uri == "postgres://db.internal:5432/app/query"


def test_table_parts() -> None:
    assert parse_job(BASE).source.table_parts == ("public", "orders")
    assert parse_job(job(source__table="orders")).source.table_parts == (None, "orders")


def test_query_trailing_semicolons_are_removed() -> None:
    parsed = parse_job(job(source__table=..., source__query="SELECT 1 ;\n"))
    assert parsed.source.query == "SELECT 1"


def test_local_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    relative = parse_job(job(target__path="lake/orders/")).target
    assert relative.location == LocalLocation(tmp_path / "lake" / "orders")
    assert relative.path == "lake/orders"
    uri = parse_job(job(target__path="file:///data/lake/orders")).target
    assert uri.location == LocalLocation(Path("/data/lake/orders"))
    localhost = parse_job(job(target__path="file://localhost/data/x")).target
    assert localhost.location == LocalLocation(Path("/data/x"))


def test_s3_paths() -> None:
    target = parse_job(job(target__path="s3://lake/bronze/x/")).target
    assert target.location == S3Location("lake", "bronze/x")
    assert target.path == "s3://lake/bronze/x"
    assert isinstance(target.location, S3Location)
    assert target.location.uri == "s3://lake/bronze/x"


def test_https_endpoint_needs_no_allow_http() -> None:
    target = parse_job(job(target__s3={"endpoint_url": "https://minio.example:9000/"})).target
    assert target.s3.endpoint_url == "https://minio.example:9000"


def test_yaml_file(tmp_path: Path) -> None:
    path = tmp_path / "job.yaml"
    path.write_text(
        """
version: 1
source:
  type: mysql
  host: db
  database: shop
  user: reader
  query: |
    SELECT * FROM orders WHERE status = 'paid'
target:
  path: /lake/bronze/shop/orders
  partition_by: [status]
"""
    )
    parsed = load_job_file(str(path))
    assert parsed.source.query == "SELECT * FROM orders WHERE status = 'paid'"
    assert parsed.target.partition_by == ("status",)


def test_json_file(tmp_path: Path) -> None:
    path = tmp_path / "job.json"
    path.write_text(json.dumps(BASE))
    assert load_job_file(str(path)).source.table == "public.orders"


@pytest.mark.parametrize(
    ("text", "fmt", "expected"),
    [
        ("version: 1\nversion: 1\n", "yaml", "duplicate key 'version'"),
        ('{"version": 1, "version": 1}', "json", "duplicate key 'version'"),
        ("version: [1\n", "yaml", "not valid YAML"),
        ("{version: 1}", "json", "not valid JSON"),
    ],
)
def test_unparseable_documents(text: str, fmt: str, expected: str) -> None:
    with pytest.raises(JobValidationError) as info:
        load_job_text(text, fmt=fmt)
    assert expected in str(info.value)


def test_missing_job_file(tmp_path: Path) -> None:
    with pytest.raises(JobValidationError) as info:
        load_job_file(str(tmp_path / "nope.yaml"))
    assert "cannot read the file" in str(info.value)


def test_s3_falls_back_to_env_without_an_s3_block(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://generic:9000")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://minio:9000/")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    s3 = parse_job(BASE).target.s3
    assert (s3.endpoint_url, s3.region, s3.allow_http) == ("http://minio:9000", "eu-west-1", True)


def test_s3_env_second_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://generic:9000")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    s3 = parse_job(BASE).target.s3
    assert (s3.endpoint_url, s3.region, s3.allow_http) == (
        "https://generic:9000",
        "eu-central-1",
        False,
    )


def test_s3_job_values_win_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    s3 = parse_job(
        job(
            target__s3={
                "endpoint_url": "https://job:9000",
                "region": "ap-south-1",
                "allow_http": False,
            }
        )
    ).target.s3
    assert (s3.endpoint_url, s3.region, s3.allow_http) == ("https://job:9000", "ap-south-1", False)


def test_s3_partial_block_fills_the_rest_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    s3 = parse_job(job(target__s3={"region": "ap-south-1"})).target.s3
    assert (s3.endpoint_url, s3.region, s3.allow_http) == ("http://env:9000", "ap-south-1", True)


def test_s3_env_http_endpoint_needs_allow_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    assert "AWS_ALLOW_HTTP=true" in problems(BASE)
    monkeypatch.setenv("AWS_ALLOW_HTTP", "yes")
    assert "AWS_ALLOW_HTTP must be true or false" in problems(BASE)


def test_local_target_ignores_s3_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    s3 = parse_job(job(target__path="/tmp/out")).target.s3
    assert s3.endpoint_url is None


def test_run_log_is_a_folder_like_the_target() -> None:
    parsed = parse_job(job(run_log__path="s3://logs/_runs/orders/"))
    assert parsed.run_log == S3Location("logs", "_runs/orders")
    assert parse_job(BASE).run_log is None


@pytest.mark.parametrize(
    ("run_log", "message"),
    [
        ({}, "run_log.path: required"),
        ({"path": "s3://lake/_runs", "mode": "append"}, "run_log.mode: unknown key"),
        ({"path": "s3://lake"}, "run_log.path: needs a prefix"),
        ({"path": "/data/_runs"}, "run_log.path: must be on the same storage"),
        ({"path": "s3://lake/bronze/sales/orders"}, "run_log.path: must be outside target.path"),
        ({"path": "s3://lake/bronze/sales/orders/_runs"}, "run_log.path: must be outside target.path"),
    ],
)
def test_run_log_is_strict(run_log: dict[str, Any], message: str) -> None:
    assert message in problems(job(run_log=run_log))


def test_a_run_log_next_to_the_target_is_accepted() -> None:
    assert parse_job(job(run_log__path="s3://lake/bronze/sales/orders_runs")).run_log is not None
