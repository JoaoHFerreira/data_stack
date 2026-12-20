"""Spark settings of a run and target locations."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from spark_bronze.job import parse_job
from spark_bronze.session import S3_CREDENTIALS_PROVIDER, jars_dir, spark_conf
from spark_bronze.storage import join, parent, parse_location


def conf_for(job_doc, **changes) -> dict[str, str]:
    return spark_conf(parse_job(job_doc(**changes)), "/opt/jars/", "/opt/log4j2.properties")


def test_base_settings(job_doc):
    conf = conf_for(job_doc, target={"path": "/lake/orders"})
    assert conf["spark.master"] == "local[*]"
    assert conf["spark.driver.memory"] == "1g"
    assert conf["spark.driver.extraClassPath"] == "/opt/jars/*"
    assert "-Duser.timezone=UTC" in conf["spark.driver.extraJavaOptions"]
    assert "-Dlog4j2.configurationFile=file:/opt/log4j2.properties" in conf["spark.driver.extraJavaOptions"]
    assert conf["spark.sql.session.timeZone"] == "UTC"
    assert conf["spark.sql.parquet.outputTimestampType"] == "TIMESTAMP_MICROS"
    assert conf["spark.ui.enabled"] == "false"
    assert not any(key.startswith("spark.hadoop.fs.s3a.") for key in conf)
    assert conf["spark.hadoop.fs.file.impl"] == "org.apache.hadoop.fs.RawLocalFileSystem"


def test_s3_settings_default_aws(job_doc):
    conf = conf_for(job_doc)
    assert conf["spark.hadoop.fs.s3a.aws.credentials.provider"] == S3_CREDENTIALS_PROVIDER
    assert conf["spark.hadoop.fs.s3a.endpoint.region"] == "us-east-1"
    assert "spark.hadoop.fs.s3a.endpoint" not in conf
    assert "spark.hadoop.fs.s3a.path.style.access" not in conf
    assert "spark.hadoop.fs.file.impl" not in conf  # S3A's disk buffer needs the checksummed local FS


def test_s3_settings_for_minio(job_doc):
    conf = conf_for(
        job_doc, target={"s3": {"endpoint_url": "http://minio:9000/", "allow_http": True, "region": "sa-east-1"}}
    )
    assert conf["spark.hadoop.fs.s3a.endpoint"] == "http://minio:9000"
    assert conf["spark.hadoop.fs.s3a.path.style.access"] == "true"
    assert conf["spark.hadoop.fs.s3a.connection.ssl.enabled"] == "false"
    assert conf["spark.hadoop.fs.s3a.endpoint.region"] == "sa-east-1"
    https = conf_for(job_doc, target={"s3": {"endpoint_url": "https://s3.internal"}})
    assert https["spark.hadoop.fs.s3a.connection.ssl.enabled"] == "true"


def test_engine_options_shape_the_session(job_doc):
    conf = conf_for(
        job_doc,
        engine_options={
            "spark": {"cores": 2, "driver_memory": "2g", "spark_conf": {"spark.hadoop.fs.s3a.endpoint.region": "x"}}
        },
    )
    assert conf["spark.master"] == "local[2]"
    assert conf["spark.driver.memory"] == "2g"
    assert conf["spark.hadoop.fs.s3a.endpoint.region"] == "x"  # the job's spark_conf wins


def test_jars_dir_from_env():
    assert jars_dir({"SPARK_BRONZE_JARS": "/x"}) == "/x"
    assert jars_dir({}) == "/opt/spark-bronze/jars"


# ------------------------------------------------------------------ locations


@pytest.mark.parametrize(
    ("path", "scheme", "uri"),
    [
        ("s3://lake/bronze/orders", "s3", "s3a://lake/bronze/orders"),
        ("s3://lake/bronze/orders/", "s3", "s3a://lake/bronze/orders"),
        ("/data/lake/orders/", "file", "file:///data/lake/orders"),
        ("/data/lake/../lake/orders", "file", "file:///data/lake/orders"),
        ("file:///data/lake/orders", "file", "file:///data/lake/orders"),
        ("file://localhost/data/x", "file", "file:///data/x"),
    ],
)
def test_parse_location(path, scheme, uri):
    location = parse_location(path)
    assert (location.scheme, location.uri) == (scheme, uri)
    assert location.is_s3 == (scheme == "s3")


def test_relative_local_paths_resolve_against_the_working_dir(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert parse_location("lake/orders").uri == f"file://{os.getcwd()}/lake/orders"


def test_path_helpers():
    location = parse_location("s3://lake/x")
    assert location.child("a=1/f.parquet") == "s3a://lake/x/a=1/f.parquet"
    assert join("file:///a/", "b") == "file:///a/b"
    assert join("file:///a", "") == "file:///a"
    assert parent("a=1/b=2/f.parquet") == "a=1/b=2"
    assert parent("f.parquet") == ""
