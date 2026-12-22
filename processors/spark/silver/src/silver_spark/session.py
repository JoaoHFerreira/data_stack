"""The local Spark session: one JVM in the container, ``local[N]``, no UI.

:func:`spark_conf` is a pure function from the job to Spark settings, so every setting is
visible (and unit-tested) in one place; :func:`build_session` only applies it.
"""

from __future__ import annotations

import glob
import logging
import os
from collections.abc import Mapping
from importlib import resources

from pyspark.sql import SparkSession

from .errors import JobRuntimeError
from .spec import Job, Location, S3Options

JARS_ENV = "SPARK_SILVER_JARS"
DEFAULT_JARS_DIR = "/opt/spark-silver/jars"
APP_NAME = "spark-silver"
HADOOP_PREFIX = "spark.hadoop."

# S3A credentials: the AWS SDK default chain (env vars, web identity / IRSA, EKS Pod
# Identity / container credentials, profile, instance profile), never the job file.
S3_CREDENTIALS_PROVIDER = "software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider"


def jars_dir(environ: Mapping[str, str] | None = None) -> str:
    environ = os.environ if environ is None else environ
    return environ.get(JARS_ENV, DEFAULT_JARS_DIR)


def log4j_config() -> str:
    return str(resources.files("silver_spark").joinpath("log4j2.properties"))


def locations(job: Job) -> list[tuple[str, Location, S3Options]]:
    """Every dataset a run touches, with the S3 options that apply to it."""
    out = [("source", job.source.location, job.source.s3), ("target", job.target.location, job.target.s3)]
    if job.quality.quarantine is not None:
        out.append(("quality.quarantine", job.quality.quarantine.location, job.target.s3))
    if job.quality.results is not None:
        out.append(("quality.results", job.quality.results.location, job.target.s3))
    if job.run_log is not None:
        out.append(("run_log", job.run_log, job.target.s3))
    return out


class S3ABucketSettings:
    """Per-bucket S3A settings: source and target may live on different endpoints."""

    def __init__(self) -> None:
        self.conf: dict[str, str] = {}
        self._owners: dict[str, tuple[str, S3Options]] = {}

    def add(self, where: str, location: Location, s3: S3Options) -> None:
        bucket = location.path.split("/", 1)[0]
        if bucket in self._owners:
            self._check_same_options(bucket, where, s3)
            return
        self._owners[bucket] = (where, s3)
        prefix = f"spark.hadoop.fs.s3a.bucket.{bucket}."
        self.conf[prefix + "endpoint.region"] = s3.resolved_region()
        if s3.endpoint_url:
            self.conf[prefix + "endpoint"] = s3.endpoint_url
            # MinIO, LocalStack and moto serve buckets as paths, not as virtual hosts.
            self.conf[prefix + "path.style.access"] = "true"
            plain_http = s3.endpoint_url.startswith("http://")
            self.conf[prefix + "connection.ssl.enabled"] = "false" if plain_http else "true"

    def _check_same_options(self, bucket: str, where: str, s3: S3Options) -> None:
        other_where, other = self._owners[bucket]
        if (other.endpoint_url, other.resolved_region()) != (s3.endpoint_url, s3.resolved_region()):
            raise JobRuntimeError(
                f"bucket {bucket} is used by {other_where} and {where} with different s3 options; "
                "Spark configures S3 per bucket"
            )


def s3a_conf(job: Job) -> dict[str, str]:
    """Per-bucket S3A settings of every S3 dataset of the job, plus the credentials provider."""
    settings = S3ABucketSettings()
    for where, location, s3 in locations(job):
        if location.is_s3():
            settings.add(where, location, s3)
    conf = settings.conf
    if conf:
        conf["spark.hadoop.fs.s3a.aws.credentials.provider"] = S3_CREDENTIALS_PROVIDER
    return conf


def uses_s3(job: Job) -> bool:
    return any(location.is_s3() for _, location, _ in locations(job))


def spark_conf(job: Job, jars: str, log4j: str) -> dict[str, str]:
    """Every Spark setting of a run (the job's ``engine_options.spark.conf`` last, so it wins)."""
    options = job.engine_options
    cores = options.get("cores")
    conf = {
        "spark.master": f"local[{cores}]" if cores else "local[*]",
        "spark.app.name": APP_NAME,
        "spark.driver.memory": options.get("driver_memory") or "1g",
        "spark.driver.extraClassPath": f"{jars.rstrip('/')}/*",
        "spark.executor.extraClassPath": f"{jars.rstrip('/')}/*",
        # The JVM time zone is UTC so java.sql.Timestamp/Date conversions never shift values.
        "spark.driver.extraJavaOptions": f"-Duser.timezone=UTC -Dlog4j2.configurationFile=file:{log4j}",
        "spark.driver.host": "127.0.0.1",
        "spark.driver.bindAddress": "127.0.0.1",
        "spark.ui.enabled": "false",
        "spark.ui.showConsoleProgress": "false",
        "spark.sql.session.timeZone": "UTC",
        # The curation SQL relies on NULL for failed conversions (TRY_CAST semantics
        # everywhere) and on exact, case-sensitive column names (SILVER_JOB_SPEC.md).
        "spark.sql.ansi.enabled": "false",
        "spark.sql.caseSensitive": "true",
        # Hive partition values are strings until transform.cast says otherwise.
        "spark.sql.sources.partitionColumnTypeInference.enabled": "false",
        # Parquet: microsecond timestamps (not INT96), proleptic Gregorian dates as-is.
        "spark.sql.parquet.outputTimestampType": "TIMESTAMP_MICROS",
        "spark.sql.parquet.datetimeRebaseModeInWrite": "CORRECTED",
        "spark.sql.parquet.int96RebaseModeInWrite": "CORRECTED",
        "spark.sql.parquet.datetimeRebaseModeInRead": "CORRECTED",
        "spark.sql.parquet.int96RebaseModeInRead": "CORRECTED",
        # No _SUCCESS marker inside the staging prefix (it is deleted anyway).
        "spark.hadoop.mapreduce.fileoutputcommitter.marksuccessfuljobs": "false",
        "spark.hadoop.mapreduce.fileoutputcommitter.algorithm.version": "2",
    }
    if options.get("shuffle_partitions"):
        conf["spark.sql.shuffle.partitions"] = str(options["shuffle_partitions"])
    if uses_s3(job):
        conf.update(s3a_conf(job))
    else:
        # No .crc side files next to the data. Only without S3: S3A buffers uploads on
        # local disk through the checksummed LocalFileSystem and fails with the raw one.
        conf["spark.hadoop.fs.file.impl"] = "org.apache.hadoop.fs.RawLocalFileSystem"
    conf.update(options.get("conf") or {})
    return conf


def build_session(job: Job) -> SparkSession:
    jars = jars_dir()
    if uses_s3(job) and not glob.glob(os.path.join(jars, "*.jar")):
        raise JobRuntimeError(
            f"no jars in {jars}: set {JARS_ENV} to the directory with hadoop-aws (see `make jars`)"
        )
    # The driver only talks to itself: never resolve the pod/container hostname (it may
    # not resolve at all, e.g. `docker run --network none`).
    os.environ.setdefault("SPARK_LOCAL_IP", "127.0.0.1")
    os.environ.setdefault("SPARK_LOCAL_HOSTNAME", "localhost")
    # PySpark logs every SQL error a second time (with a Python stack) on its own logger.
    logging.getLogger("SQLQueryContextLogger").setLevel(logging.CRITICAL)
    conf = spark_conf(job, jars, log4j_config())
    builder = SparkSession.builder
    for key, value in conf.items():
        builder = builder.config(key, value)
    spark = builder.getOrCreate()
    # A session that already existed (tests, notebooks) keeps its Hadoop configuration:
    # apply this run's S3A settings to it as well.
    hadoop = spark._jsc.hadoopConfiguration()
    for key, value in conf.items():
        if key.startswith(HADOOP_PREFIX):
            hadoop.set(key.removeprefix(HADOOP_PREFIX), value)
    return spark
