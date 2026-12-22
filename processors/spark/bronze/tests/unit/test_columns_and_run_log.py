"""Type names of the result line, and the ``run_log`` block (spec "Result line", "Run log")."""

from __future__ import annotations

import pytest
from pyspark.sql import types as t

from spark_bronze.columns import Column, columns_of, result_type
from spark_bronze.errors import JobValidationError
from spark_bronze.job import parse_job


@pytest.mark.parametrize(
    ("spark_type", "name"),
    [
        (t.ByteType(), "tinyint"),
        (t.ShortType(), "smallint"),
        (t.IntegerType(), "int"),
        (t.LongType(), "bigint"),
        (t.FloatType(), "float"),
        (t.DoubleType(), "double"),
        (t.BooleanType(), "boolean"),
        (t.StringType(), "string"),
        (t.VarcharType(20), "string"),
        (t.CharType(2), "string"),
        (t.BinaryType(), "binary"),
        (t.DateType(), "date"),
        (t.TimestampType(), "timestamp"),
        (t.TimestampNTZType(), "timestamp"),
        (t.DecimalType(12, 2), "decimal(12,2)"),
        (t.ArrayType(t.IntegerType()), "other"),
    ],
)
def test_type_names(spark_type: t.DataType, name: str):
    assert result_type(spark_type) == name


def test_columns_keep_their_order():
    schema = t.StructType([t.StructField("b", t.LongType()), t.StructField("a", t.StringType())])
    assert columns_of(schema) == [Column("b", "bigint"), Column("a", "string")]


def test_run_log_is_a_folder_like_the_target(job_doc):
    document = job_doc(run_log={"path": "s3://logs/_runs/orders/"})
    job = parse_job(document)
    assert job.run_log is not None
    assert job.run_log.uri == "s3a://logs/_runs/orders"
    assert job.document == document
    assert parse_job(job_doc()).run_log is None


@pytest.mark.parametrize(
    ("run_log", "message"),
    [
        ({}, "run_log.path: is required"),
        ({"path": "s3://lake/_runs", "mode": "append"}, "run_log.mode: unknown key"),
        ({"path": "s3://lake"}, "run_log.path: .* is a whole bucket"),
        ({"path": "/data/_runs"}, "run_log.path: must be on the same storage"),
        ({"path": "s3://lake/bronze/sales/orders"}, "run_log.path: must be outside target.path"),
        ({"path": "s3://lake/bronze/sales/orders/_runs"}, "run_log.path: must be outside target.path"),
    ],
)
def test_run_log_is_strict(job_doc, run_log, message):
    with pytest.raises(JobValidationError, match=message):
        parse_job(job_doc(run_log=run_log))


def test_a_run_log_next_to_the_target_is_accepted(job_doc):
    assert parse_job(job_doc(run_log={"path": "s3://lake/bronze/sales/orders_runs"})).run_log is not None
