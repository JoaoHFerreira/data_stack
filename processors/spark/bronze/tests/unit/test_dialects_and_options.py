"""Dialects (URLs, driver properties, type overrides) and the JDBC read options."""

from __future__ import annotations

import pytest

from spark_bronze.dialects import ColumnInfo, get_dialect
from spark_bronze.job import parse_job
from spark_bronze.reader import Partitioning, driver_properties, jdbc_options, merge_custom_schema, range_predicates

POSTGRES = get_dialect("postgres")
MYSQL = get_dialect("mysql")


def column(name: str, type_name: str, precision: int = 0, scale: int = 0, jdbc_type: int = 0) -> ColumnInfo:
    return ColumnInfo(name=name, jdbc_type=jdbc_type, type_name=type_name, precision=precision, scale=scale)


# --------------------------------------------------------------------- dialects


def test_jdbc_urls():
    assert POSTGRES.jdbc_url("db", 5432, "app") == "jdbc:postgresql://db:5432/app"
    assert MYSQL.jdbc_url("10.0.0.5", 3306, "shop") == "jdbc:mysql://10.0.0.5:3306/shop"
    assert POSTGRES.jdbc_url("::1", 5432, "app") == "jdbc:postgresql://[::1]:5432/app"
    assert POSTGRES.jdbc_url("db", 5432, "my db") == "jdbc:postgresql://db:5432/my%20db"


def test_quote_identifier():
    assert POSTGRES.quote_identifier('we"ird') == '"we""ird"'
    assert MYSQL.quote_identifier("we`ird") == "`we``ird`"


def test_relation_wraps_queries_and_strips_semicolons():
    assert POSTGRES.relation("public.t", None) == "public.t"
    assert POSTGRES.relation(None, "  SELECT * FROM t ;; \n") == "(SELECT * FROM t) AS spark_bronze_query"


def test_session_statements_set_utc_and_read_only():
    assert "UTC" in POSTGRES.session_init_statement and "READ ONLY" in POSTGRES.session_init_statement
    assert "+00:00" in MYSQL.session_init_statement and "transaction_read_only" in MYSQL.session_init_statement


def test_mysql_default_properties():
    properties = MYSQL.driver_properties({}, tinyint1_as_boolean=True)
    assert properties["useCursorFetch"] == "true"
    assert properties["zeroDateTimeBehavior"] == "CONVERT_TO_NULL"
    assert properties["connectionTimeZone"] == "UTC"
    assert properties["tinyInt1isBit"] == "true"
    assert properties["yearIsDateType"] == "false"
    assert MYSQL.driver_properties({}, tinyint1_as_boolean=False)["tinyInt1isBit"] == "false"


def test_job_properties_override_dialect_defaults():
    properties = POSTGRES.driver_properties({"ApplicationName": "nightly", "sslmode": "require"})
    assert properties["ApplicationName"] == "nightly"
    assert properties["sslmode"] == "require"


@pytest.mark.parametrize(
    ("dialect", "info", "expected"),
    [
        (POSTGRES, column("t", "time"), "STRING"),
        (POSTGRES, column("t", "timetz"), "STRING"),
        (POSTGRES, column("n", "numeric", 50, 10), "STRING"),
        (POSTGRES, column("n", "numeric", 38, 10), None),
        (POSTGRES, column("n", "numeric", 0, 0), None),  # unconstrained: Spark's decimal(38,18)
        (POSTGRES, column("j", "jsonb"), None),
        (POSTGRES, column("ts", "timestamptz"), None),
        (MYSQL, column("t", "TIME"), "STRING"),
        (MYSQL, column("d", "DECIMAL", 65, 10), "STRING"),
        (MYSQL, column("d", "DECIMAL UNSIGNED", 39, 0), "STRING"),
        (MYSQL, column("d", "DECIMAL", 12, 3), None),
        (MYSQL, column("b", "BIT", 8), "BIGINT"),
        (MYSQL, column("b", "BIT", 1), None),
        (MYSQL, column("y", "YEAR", 4), "SMALLINT"),
        (MYSQL, column("j", "JSON"), None),
    ],
)
def test_type_overrides(dialect, info, expected):
    assert dialect.override_for(info) == expected


def test_type_overrides_by_column():
    columns = [column("id", "int4", 10), column("at", "time"), column("big", "numeric", 60, 2)]
    assert POSTGRES.type_overrides(columns) == {"at": "STRING", "big": "STRING"}


# -------------------------------------------------------------- read options


def test_merge_custom_schema():
    overrides = {"at": "STRING", "Big Num": "STRING"}
    assert merge_custom_schema(None, [], overrides) == "`at` STRING, `Big Num` STRING"
    assert merge_custom_schema("AT TIMESTAMP", ["AT"], overrides) == "AT TIMESTAMP, `Big Num` STRING"
    assert merge_custom_schema(None, [], {}) is None
    assert merge_custom_schema("id DECIMAL(20,0)", ["id"], {}) == "id DECIMAL(20,0)"


def test_driver_properties_carry_credentials(job_doc):
    job = parse_job(job_doc(source={"type": "mysql"}, engine_options={"spark": {"tinyint1_as_boolean": False}}))
    properties = driver_properties(job, "pw")
    assert properties["user"] == "reader"
    assert properties["password"] == "pw"
    assert properties["tinyInt1isBit"] == "false"
    assert "password" not in driver_properties(job, None)


def test_jdbc_options_for_a_plain_read(job_doc):
    job = parse_job(job_doc(source={"fetch_size": 2000}))
    options = jdbc_options(job, {"user": "reader"}, None, Partitioning())
    assert options["url"] == "jdbc:postgresql://db.internal:5432/app"
    assert options["dbtable"] == "public.orders"
    assert options["driver"] == "org.postgresql.Driver"
    assert options["fetchsize"] == "2000"
    assert options["preferTimestampNTZ"] == "true"
    assert options["sessionInitStatement"] == POSTGRES.session_init_statement
    assert options["user"] == "reader"
    assert not {"partitionColumn", "customSchema", "queryTimeout"} & set(options)


def test_jdbc_options_for_a_parallel_read(job_doc):
    job = parse_job(
        job_doc(engine_options={"spark": {"query_timeout": 600, "session_init_statement": "SET search_path TO x"}})
    )
    options = jdbc_options(job, {}, "`at` STRING", Partitioning("id", 1, 1000, 8))
    assert options["partitionColumn"] == "id"
    assert (options["lowerBound"], options["upperBound"], options["numPartitions"]) == ("1", "1000", "8")
    assert options["customSchema"] == "`at` STRING"
    assert options["queryTimeout"] == "600"
    assert options["sessionInitStatement"] == "SET search_path TO x"


def test_partitioning_descriptions():
    assert Partitioning().describe() == "a single partition"
    assert Partitioning(predicates=("a", "b")).describe() == "2 predicate partition(s)"
    assert Partitioning("id", 1, 9, 4).describe() == "4 partition(s) on id in [1, 9]"


def test_range_predicates_for_timestamps():
    predicates = range_predicates('"t"', "2024-01-01 00:00:00.0", "2024-01-04 00:00:00.0", 3)
    assert predicates == (
        '"t" < \'2024-01-02 00:00:00.000000\' OR "t" IS NULL',
        "\"t\" >= '2024-01-02 00:00:00.000000' AND \"t\" < '2024-01-03 00:00:00.000000'",
        "\"t\" >= '2024-01-03 00:00:00.000000'",
    )


def test_range_predicates_for_dates_and_degenerate_ranges():
    assert range_predicates("`d`", "2024-01-01", "2024-01-03", 4) == (
        "`d` < '2024-01-02' OR `d` IS NULL",
        "`d` >= '2024-01-02'",
    )
    assert range_predicates("`d`", "2024-01-01", "2024-01-01", 4) == ("1 = 1",)
    assert range_predicates("`d`", "2024-01-01", "2024-01-09", 1) == ("1 = 1",)


def test_timestamp_partitioning_uses_predicates_not_spark_bounds(job_doc):
    job = parse_job(job_doc())
    partitioning = Partitioning("t", "2024-01-01", "2024-01-09", 2, ("a", "b"))
    assert "partitionColumn" not in jdbc_options(job, {}, None, partitioning)
    assert partitioning.describe() == "2 predicate partition(s) on t in [2024-01-01, 2024-01-09]"
