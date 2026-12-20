"""The local Spark session: one JVM in the container, ``local[*]``, no UI.

:func:`spark_conf` is a pure function from the job to Spark settings, so every setting is
visible (and unit-tested) in one place; :func:`build_session` only applies it.
"""

from __future__ import annotations

import glob
import os
from collections.abc import Mapping
from importlib import resources
from pathlib import Path

from pyspark.sql import SparkSession

from spark_bronze.errors import JobRuntimeError
from spark_bronze.job import Job, S3Spec

JARS_ENV = "SPARK_BRONZE_JARS"
DEFAULT_JARS_DIR = "/opt/spark-bronze/jars"
APP_NAME = "spark-bronze"

# S3A credentials: the AWS SDK default chain (env vars, web identity / IRSA, EKS Pod
# Identity / container credentials, profile, instance profile), never the job file.
S3_CREDENTIALS_PROVIDER = "software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider"


def jars_dir(environ: Mapping[str, str] | None = None) -> str:
    environ = os.environ if environ is None else environ
    return environ.get(JARS_ENV, DEFAULT_JARS_DIR)


def log4j_config() -> str:
    return str(resources.files("spark_bronze").joinpath("log4j2.properties"))


def s3a_conf(s3: S3Spec) -> dict[str, str]:
    """``target.s3`` as Hadoop S3A settings."""
    conf = {
        "spark.hadoop.fs.s3a.aws.credentials.provider": S3_CREDENTIALS_PROVIDER,
        "spark.hadoop.fs.s3a.endpoint.region": s3.region,
    }
    if s3.endpoint_url:
        conf.update(
            {
                "spark.hadoop.fs.s3a.endpoint": s3.endpoint_url,
                # MinIO, LocalStack and moto serve buckets as paths, not as virtual hosts.
                "spark.hadoop.fs.s3a.path.style.access": "true",
                "spark.hadoop.fs.s3a.connection.ssl.enabled": "false"
                if s3.endpoint_url.startswith("http://")
                else "true",
            }
        )
    return conf


def spark_conf(job: Job, jars: str, log4j: str) -> dict[str, str]:
    """Every Spark setting of a run (the job's ``spark_conf`` last, so it wins)."""
    options = job.spark
    conf = {
        "spark.master": f"local[{options.cores}]" if options.cores else "local[*]",
        "spark.app.name": APP_NAME,
        "spark.driver.memory": options.driver_memory,
        # Drivers and hadoop-aws on the JVM classpath: visible to DriverManager and Hadoop.
        "spark.driver.extraClassPath": f"{jars.rstrip('/')}/*",
        "spark.executor.extraClassPath": f"{jars.rstrip('/')}/*",
        # The JVM time zone is UTC so java.sql.Timestamp/Date conversions never shift values
        # (no DST gaps for timestamp-without-time-zone).
        "spark.driver.extraJavaOptions": f"-Duser.timezone=UTC -Dlog4j2.configurationFile=file:{log4j}",
        "spark.driver.host": "127.0.0.1",
        "spark.driver.bindAddress": "127.0.0.1",
        "spark.ui.enabled": "false",
        "spark.ui.showConsoleProgress": "false",
        "spark.sql.session.timeZone": "UTC",
        # Parquet types: microsecond timestamps (not INT96), proleptic Gregorian dates as-is.
        "spark.sql.parquet.outputTimestampType": "TIMESTAMP_MICROS",
        "spark.sql.parquet.datetimeRebaseModeInWrite": "CORRECTED",
        "spark.sql.parquet.int96RebaseModeInWrite": "CORRECTED",
        # Keep CHAR(n) values as the database sends them (no padding added by Spark).
        "spark.sql.readSideCharPadding": "false",
        # Tasks commit straight into the staging prefix (one rename less on S3); the
        # staging prefix already isolates a run, see writer.py.
        "spark.hadoop.mapreduce.fileoutputcommitter.algorithm.version": "2",
    }
    if job.target.location.is_s3:
        conf.update(s3a_conf(job.target.s3))
    else:
        # No .crc side files next to the data. Only for local targets: S3A buffers uploads
        # on local disk through the checksummed LocalFileSystem and fails with the raw one.
        conf["spark.hadoop.fs.file.impl"] = "org.apache.hadoop.fs.RawLocalFileSystem"
    conf.update(options.spark_conf)
    return conf


def build_session(job: Job) -> SparkSession:
    jars = jars_dir()
    if not glob.glob(os.path.join(jars, "*.jar")):
        raise JobRuntimeError(
            f"no jars in {jars}: set {JARS_ENV} to the directory with the JDBC drivers (see `make jars`)"
        )
    log4j = log4j_config()
    if not Path(log4j).is_file():  # pragma: no cover - packaging error
        raise JobRuntimeError(f"missing {log4j}")

    builder = SparkSession.builder
    for key, value in spark_conf(job, jars, log4j).items():
        builder = builder.config(key, value)
    return builder.getOrCreate()
