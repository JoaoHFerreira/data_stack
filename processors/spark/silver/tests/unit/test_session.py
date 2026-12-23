"""Spark settings derived from a job (no JVM)."""

import pytest

from silver_spark.engine_options import ENGINE, OPTIONS
from silver_spark.errors import JobRuntimeError
from silver_spark.session import S3_CREDENTIALS_PROVIDER, jars_dir, s3a_conf, spark_conf
from silver_spark.spec import parse_job


def make(source="/lake/bronze/a", target="/lake/silver/a", **extra):
    raw = {"version": 1, "source": {"path": source}, "target": {"path": target}, **extra}
    return parse_job(raw, ENGINE, OPTIONS)


def test_local_defaults():
    conf = spark_conf(make(), "/jars", "/l.properties")
    assert conf["spark.master"] == "local[*]"
    assert conf["spark.driver.memory"] == "1g"
    assert conf["spark.sql.session.timeZone"] == "UTC"
    assert conf["spark.sql.ansi.enabled"] == "false"
    assert conf["spark.sql.caseSensitive"] == "true"
    assert conf["spark.sql.sources.partitionColumnTypeInference.enabled"] == "false"
    assert conf["spark.sql.parquet.outputTimestampType"] == "TIMESTAMP_MICROS"
    assert conf["spark.hadoop.fs.file.impl"] == "org.apache.hadoop.fs.RawLocalFileSystem"
    assert conf["spark.driver.extraClassPath"] == "/jars/*"
    assert "-Duser.timezone=UTC" in conf["spark.driver.extraJavaOptions"]
    assert not any(k.startswith("spark.hadoop.fs.s3a") for k in conf)


def test_engine_options():
    job = make(
        engine_options={
            "spark": {
                "cores": 2,
                "driver_memory": "3g",
                "shuffle_partitions": 8,
                "conf": {"spark.sql.ansi.enabled": "x"},
            }
        }
    )
    conf = spark_conf(job, "/jars", "/l")
    assert conf["spark.master"] == "local[2]"
    assert conf["spark.driver.memory"] == "3g"
    assert conf["spark.sql.shuffle.partitions"] == "8"
    assert conf["spark.sql.ansi.enabled"] == "x"  # conf wins


def test_s3_per_bucket():
    job = make(
        source="s3://raw/bronze/a",
        target="s3://lake/silver/a",
        quality={"quarantine": {"path": "s3://lake/quarantine/a"}, "results": {"path": "s3://quality/a"}},
        run_log={"path": "s3://runs/a"},
    )
    raw = job.raw
    job = parse_job(
        {
            **raw,
            "source": {
                "path": "s3://raw/bronze/a",
                "s3": {"endpoint_url": "http://minio:9000", "allow_http": True},
            },
            "target": {"path": "s3://lake/silver/a", "s3": {"region": "eu-west-1"}},
        },
        ENGINE,
        OPTIONS,
    )
    conf = spark_conf(job, "/jars", "/l")
    assert conf["spark.hadoop.fs.s3a.aws.credentials.provider"] == S3_CREDENTIALS_PROVIDER
    assert conf["spark.hadoop.fs.s3a.bucket.raw.endpoint"] == "http://minio:9000"
    assert conf["spark.hadoop.fs.s3a.bucket.raw.path.style.access"] == "true"
    assert conf["spark.hadoop.fs.s3a.bucket.raw.connection.ssl.enabled"] == "false"
    assert conf["spark.hadoop.fs.s3a.bucket.lake.endpoint.region"] == "eu-west-1"
    assert conf["spark.hadoop.fs.s3a.bucket.quality.endpoint.region"] == "eu-west-1"  # as the target
    assert conf["spark.hadoop.fs.s3a.bucket.runs.endpoint.region"] == "eu-west-1"
    assert "spark.hadoop.fs.s3a.bucket.lake.endpoint" not in conf
    assert "spark.hadoop.fs.file.impl" not in conf  # S3A buffers through the checksummed local FS
    assert not any("secret" in k.lower() or "access.key" in k.lower() for k in conf)


def test_same_bucket_conflicting_options():
    job = parse_job(
        {
            "version": 1,
            "source": {"path": "s3://lake/bronze/a", "s3": {"region": "eu-west-1"}},
            "target": {"path": "s3://lake/silver/a", "s3": {"region": "us-east-1"}},
        },
        ENGINE,
        OPTIONS,
    )
    with pytest.raises(JobRuntimeError, match="per bucket"):
        s3a_conf(job)


def test_jars_dir():
    assert jars_dir({}) == "/opt/spark-silver/jars"
    assert jars_dir({"SPARK_SILVER_JARS": "/x"}) == "/x"
