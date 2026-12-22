"""Column names and types for the result line (spec "Result line")."""

from __future__ import annotations

from dataclasses import dataclass

from pyspark.sql.types import DataType, DecimalType, StructType

RESULT_TYPES = {
    "byte": "tinyint",
    "short": "smallint",
    "integer": "int",
    "long": "bigint",
    "float": "float",
    "double": "double",
    "boolean": "boolean",
    "string": "string",
    "char": "string",
    "varchar": "string",
    "binary": "binary",
    "date": "date",
    "timestamp": "timestamp",
    "timestamp_ntz": "timestamp",
}


@dataclass(frozen=True)
class Column:
    name: str
    type: str


def result_type(spark_type: DataType) -> str:
    if isinstance(spark_type, DecimalType):
        return f"decimal({spark_type.precision},{spark_type.scale})"
    return RESULT_TYPES.get(spark_type.typeName(), "other")


def columns_of(schema: StructType) -> list[Column]:
    return [Column(field.name, result_type(field.dataType)) for field in schema.fields]
