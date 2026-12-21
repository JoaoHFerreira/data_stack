"""Job file validation (spec v1): everything here is exit code 2, before any I/O."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from spark_bronze.errors import JobValidationError
from spark_bronze.job import load_job_file, load_job_json, parse_job


def invalid(document: dict, match: str) -> None:
    with pytest.raises(JobValidationError, match=match):
        parse_job(document)


# ----------------------------------------------------------------- valid jobs


def test_minimal_job_gets_the_spec_defaults(job_doc):
    job = parse_job(job_doc())
    assert job.source.port == 5432
    assert job.source.fetch_size == 10_000
    assert job.target.mode == "overwrite"
    assert job.target.compression == "snappy"
    assert job.target.partition_by == ()
    assert job.target.add_metadata_columns is True
    assert job.target.s3.region == "us-east-1"
    assert job.target.s3.endpoint_url is None
    assert job.target.location.uri == "s3a://lake/bronze/sales/orders"
    assert job.spark.driver_memory == "1g"


def test_mysql_default_port_and_source_uri(job_doc):
    job = parse_job(job_doc(source={"type": "mysql", "table": "shop.orders"}))
    assert job.source.port == 3306
    assert job.source.uri == "mysql://db.internal:3306/app/shop.orders"


def test_query_source_uri_ends_with_query(job_doc):
    job = parse_job(job_doc(source={"table": ..., "query": "SELECT 1 AS x;  "}))
    assert job.source.uri == "postgres://db.internal:5432/app/query"
    assert job.source.relation == "(SELECT 1 AS x) AS spark_bronze_query"


def test_full_job_from_the_spec(job_doc):
    job = parse_job(
        job_doc(
            source={"port": 6543, "fetch_size": 500},
            target={
                "mode": "append",
                "compression": "zstd",
                "partition_by": ["country"],
                "add_metadata_columns": False,
                "s3": {"endpoint_url": "http://minio:9000", "region": "eu-west-1", "allow_http": True},
            },
            engine_options={"spark": {"partition_column": "id", "num_partitions": 8}, "duckdb": {}, "rust": {"x": 1}},
        )
    )
    assert (job.source.port, job.source.fetch_size) == (6543, 500)
    assert job.target.mode == "append"
    assert job.target.s3.endpoint_url == "http://minio:9000"
    assert job.spark.partition_column == "id"
    assert job.spark.num_partitions == 8


def test_other_engines_entries_are_ignored(job_doc):
    job = parse_job(job_doc(engine_options={"duckdb": {"threads": 4, "anything": True}, "future_engine": None}))
    assert job.spark.partition_column is None


@pytest.mark.parametrize("table", ["orders", "public.orders", '"Mixed Case"."My Table"', "s_1.t$2"])
def test_valid_postgres_table_names(job_doc, table):
    assert parse_job(job_doc(source={"table": table})).source.table == table


def test_valid_mysql_quoted_table(job_doc):
    assert parse_job(job_doc(source={"type": "mysql", "table": "`my db`.`order`"})).source.table


# --------------------------------------------------------------- invalid jobs


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"version": ...}, r"version: is required"),
        ({"version": 2}, r"version: must be 1"),
        ({"version": True}, r"version: must be 1"),
        ({"source": ...}, r"source: is required"),
        ({"target": ...}, r"target: is required"),
        ({"extra": 1}, r"extra: unknown key"),
        ({"sourc": {}}, r"sourc: unknown key \(did you mean 'source'\?\)"),
        ({"source": {"hots": "x"}}, r"source.hots: unknown key \(did you mean 'host'\?\)"),
        ({"target": {"partitionBy": ["a"]}}, r"target.partitionBy: unknown key"),
        ({"target": {"s3": {"endpoint": "x"}}}, r"target.s3.endpoint: unknown key \(did you mean 'endpoint_url'\?\)"),
        ({"engine_options": {"spark": {"num_partition": 2}}}, r"engine_options.spark.num_partition: unknown key"),
        ({"source": {"type": "oracle"}}, r"source.type: must be one of postgres, mysql"),
        ({"source": {"type": ...}}, r"source.type: is required"),
        ({"source": {"host": ...}}, r"source.host: is required"),
        ({"source": {"database": ""}}, r"source.database: must be a non-empty string"),
        ({"source": {"user": 7}}, r"source.user: must be a non-empty string"),
        ({"source": {"port": "5432"}}, r"source.port: must be an integer"),
        ({"source": {"port": True}}, r"source.port: must be an integer"),
        ({"source": {"port": 70000}}, r"source.port: must be <= 65535"),
        ({"source": {"fetch_size": 0}}, r"source.fetch_size: must be >= 1"),
        ({"source": {"table": ...}}, r"exactly one of 'table' or 'query'"),
        ({"source": {"query": "SELECT 1"}}, r"exactly one of 'table' or 'query'"),
        ({"source": {"table": ..., "query": " ; "}}, r"source.query: is empty"),
        ({"source": {"table": "orders; DROP TABLE x"}}, r"source.table: .* is not a \[schema.\]table name"),
        ({"source": {"table": "a.b.c"}}, r"source.table: .* is not a \[schema.\]table name"),
        ({"source": {"password_env": "not-a-name"}}, r"source.password_env: .* is not an environment variable"),
        ({"source": {"password": "secret"}}, r"source.password: unknown key"),
        ({"target": {"path": ...}}, r"target.path: is required"),
        ({"target": {"mode": "upsert"}}, r"target.mode: must be one of overwrite, append, error_if_exists"),
        ({"target": {"compression": "lz4"}}, r"target.compression: must be one of"),
        ({"target": {"partition_by": "country"}}, r"target.partition_by: must be a list"),
        ({"target": {"partition_by": ["a", "a"]}}, r"target.partition_by: has duplicate"),
        ({"target": {"add_metadata_columns": "yes"}}, r"target.add_metadata_columns: must be true or false"),
        ({"target": {"s3": {"endpoint_url": "http://minio:9000"}}}, r"is plain http; set target.s3.allow_http"),
        ({"target": {"s3": {"endpoint_url": "minio:9000"}}}, r"target.s3.endpoint_url: must be http\(s\)://"),
        ({"target": {"s3": "nope"}}, r"target.s3: must be a mapping"),
        ({"engine_options": []}, r"engine_options: must be a mapping"),
    ],
)
def test_invalid_jobs(job_doc, changes, match):
    invalid(job_doc(**changes), match)


def test_mysql_table_with_postgres_quotes_is_rejected(job_doc):
    invalid(job_doc(source={"type": "mysql", "table": '"orders"'}), r"quote unusual names with `")


@pytest.mark.parametrize(
    ("path", "match"),
    [
        ("s3://lake", r"is a whole bucket"),
        ("s3://lake/", r"is a whole bucket"),
        ("s3:///prefix", r"has no bucket"),
        ("gs://lake/x", r"unsupported scheme 'gs'"),
        ("s3a://lake/x", r"unsupported scheme 's3a'"),
        ("file://otherhost/data", r"names a remote host"),
        ("/", r"filesystem root"),
        ("s3://lake/x?versionId=1", r"query string"),
    ],
)
def test_invalid_target_paths(job_doc, path, match):
    invalid(job_doc(target={"path": path}), match)


# -------------------------------------------------------------- spark options


@pytest.mark.parametrize(
    ("spark", "match"),
    [
        ({"lower_bound": 1}, r"set both lower_bound and upper_bound"),
        ({"lower_bound": 1, "upper_bound": 10}, r"lower_bound: needs partition_column"),
        ({"num_partitions": 4}, r"num_partitions: needs partition_column"),
        ({"partition_column": "id", "num_partitions": 0}, r"num_partitions: must be >= 1"),
        ({"partition_column": "id", "lower_bound": 10, "upper_bound": 1}, r"lower_bound must be <= upper_bound"),
        ({"partition_column": "id", "lower_bound": 1, "upper_bound": "2024-01-01"}, r"must be of the same kind"),
        ({"partition_column": "id", "predicates": ["id < 5"]}, r"cannot be combined"),
        ({"predicates": "id < 5"}, r"predicates: must be a list"),
        ({"lower_bound": True, "upper_bound": 1, "partition_column": "id"}, r"lower_bound: must be an integer"),
        ({"driver_memory": "lots"}, r"driver_memory: must be a JVM memory size"),
        ({"cores": 0}, r"cores: must be >= 1"),
        ({"coalesce": -1}, r"coalesce: must be >= 1"),
        ({"query_timeout": "10s"}, r"query_timeout: must be an integer"),
        ({"spark_conf": {"sql.shuffle.partitions": 4}}, r"Spark settings start with 'spark.'"),
        ({"spark_conf": {"spark.driver.memory": "4g"}}, r"is managed by the processor \(use driver_memory\)"),
        ({"spark_conf": {"spark.sql.session.timeZone": "America/Sao_Paulo"}}, r"is managed by the processor"),
        ({"spark_conf": {"spark.x": [1]}}, r"must be a string, number or boolean"),
        ({"connection_properties": {"password": "x"}}, r"credentials never go in the job file"),
        ({"connection_properties": {"fetchsize": "1"}}, r"fetchsize: is not a driver property"),
        ({"tinyint1_as_boolean": False}, r"tinyint1_as_boolean: only applies to mysql"),
        ({"custom_schema": ""}, r"custom_schema: must be a non-empty string"),
        ("fast", r"engine_options.spark: must be a mapping"),
    ],
)
def test_invalid_spark_options(job_doc, spark, match):
    invalid(job_doc(engine_options={"spark": spark}), match)


def test_mysql_protected_driver_properties(job_doc):
    doc = job_doc(
        source={"type": "mysql"}, engine_options={"spark": {"connection_properties": {"tinyInt1isBit": False}}}
    )
    invalid(doc, r"tinyInt1isBit: is managed by the processor for mysql")


def test_spark_options_parsed(job_doc):
    job = parse_job(
        job_doc(
            source={"type": "mysql"},
            engine_options={
                "spark": {
                    "partition_column": "created_at",
                    "lower_bound": dt.date(2024, 1, 1),
                    "upper_bound": dt.datetime(2024, 12, 31, 23, 0),
                    "num_partitions": 4,
                    "tinyint1_as_boolean": False,
                    "connection_properties": {"sslMode": "REQUIRED", "connectTimeout": 5000},
                    "spark_conf": {"spark.sql.shuffle.partitions": 8, "spark.sql.ansi.enabled": False},
                    "cores": 2,
                    "driver_memory": "768m",
                }
            },
        )
    )
    options = job.spark
    assert (options.lower_bound, options.upper_bound) == ("2024-01-01", "2024-12-31 23:00:00")
    assert options.tinyint1_as_boolean is False
    assert options.connection_properties == {"sslMode": "REQUIRED", "connectTimeout": "5000"}
    assert options.spark_conf == {"spark.sql.shuffle.partitions": "8", "spark.sql.ansi.enabled": "false"}


# --------------------------------------------------------------- credentials


def test_password_comes_from_the_named_env_var(job_doc):
    job = parse_job(job_doc())
    assert job.password({"SOURCE_DB_PASSWORD": "s3cret"}) == "s3cret"
    assert job.password({"SOURCE_DB_PASSWORD": ""}) == ""


def test_missing_password_env_var_is_an_invalid_job(job_doc):
    with pytest.raises(JobValidationError, match="environment variable SOURCE_DB_PASSWORD is not set"):
        parse_job(job_doc()).password({})


def test_no_password_env_means_no_password(job_doc):
    assert parse_job(job_doc(source={"password_env": ...})).password({}) is None


# ------------------------------------------------------------------- loading


def test_load_yaml_and_json_files(tmp_path: Path):
    yaml_file = tmp_path / "job.yaml"
    yaml_file.write_text("version: 1\nsource: {type: postgres}\n", encoding="utf-8")
    assert load_job_file(yaml_file)["source"] == {"type": "postgres"}
    json_file = tmp_path / "job.json"
    json_file.write_text('{"version": 1}', encoding="utf-8")
    assert load_job_file(json_file) == {"version": 1}


@pytest.mark.parametrize(
    ("content", "match"),
    [("version: [1", "not valid YAML/JSON"), ("- a\n- b\n", "mapping at the top level"), ("", "mapping")],
)
def test_bad_job_files(tmp_path: Path, content, match):
    path = tmp_path / "job.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(JobValidationError, match=match):
        load_job_file(path)


def test_missing_job_file(tmp_path: Path):
    with pytest.raises(JobValidationError, match="cannot read job file"):
        load_job_file(tmp_path / "nope.yaml")


@pytest.mark.parametrize(("text", "match"), [("{version: 1}", "not valid JSON"), ("[1]", "mapping")])
def test_bad_job_json(text, match):
    with pytest.raises(JobValidationError, match=match):
        load_job_json(text)


# ------------------------------------------------------------------ S3 env fallback


def _s3(document: dict) -> tuple:
    s3 = parse_job(document).target.s3
    return (s3.endpoint_url, s3.region, s3.allow_http)


def test_s3_env_fallback_without_block(job_doc, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://generic:9000")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://minio:9000/")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    assert _s3(job_doc()) == ("http://minio:9000", "eu-west-1", True)


def test_s3_env_second_choices(job_doc, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://generic:9000")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    assert _s3(job_doc()) == ("https://generic:9000", "eu-central-1", False)


def test_s3_job_values_win_over_env(job_doc, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    doc = job_doc(target={"s3": {"endpoint_url": "https://job:9000", "region": "ap-south-1", "allow_http": False}})
    assert _s3(doc) == ("https://job:9000", "ap-south-1", False)


def test_s3_partial_block_fills_from_env(job_doc, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "true")
    assert _s3(job_doc(target={"s3": {"region": "ap-south-1"}})) == ("http://env:9000", "ap-south-1", True)


def test_s3_env_http_endpoint_needs_allow_http(job_doc, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    invalid(job_doc(), "AWS_ALLOW_HTTP=true")
    monkeypatch.setenv("AWS_ALLOW_HTTP", "yes")
    invalid(job_doc(), "AWS_ALLOW_HTTP: must be true or false")


def test_local_target_ignores_s3_env(job_doc, monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://env:9000")
    assert _s3(job_doc(target={"path": str(tmp_path)}))[0] is None
