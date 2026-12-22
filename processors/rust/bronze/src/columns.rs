//! Column names and types for the result line (spec "Result line").

use arrow_schema::{DataType, Schema};
use serde::Serialize;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct Column {
    pub name: String,
    #[serde(rename = "type")]
    pub kind: String,
}

pub fn of(schema: &Schema) -> Vec<Column> {
    schema
        .fields()
        .iter()
        .map(|field| Column {
            name: field.name().clone(),
            kind: type_name(field.data_type()),
        })
        .collect()
}

fn type_name(data_type: &DataType) -> String {
    let name = match data_type {
        DataType::Decimal128(precision, scale) | DataType::Decimal256(precision, scale) => {
            return format!("decimal({precision},{scale})");
        }
        DataType::Utf8 | DataType::LargeUtf8 | DataType::Utf8View => "string",
        DataType::Binary | DataType::LargeBinary | DataType::FixedSizeBinary(_) => "binary",
        DataType::Boolean => "boolean",
        DataType::Int8 => "tinyint",
        DataType::Int16 => "smallint",
        DataType::Int32 => "int",
        DataType::Int64 => "bigint",
        DataType::UInt8 => "utinyint",
        DataType::UInt16 => "usmallint",
        DataType::UInt32 => "uint",
        DataType::UInt64 => "ubigint",
        DataType::Float32 => "float",
        DataType::Float64 => "double",
        DataType::Date32 => "date",
        DataType::Timestamp(_, _) => "timestamp",
        _ => "other",
    };
    name.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_schema::TimeUnit;

    #[test]
    fn type_names_follow_the_spec() {
        for (data_type, name) in [
            (DataType::Int8, "tinyint"),
            (DataType::Int32, "int"),
            (DataType::UInt64, "ubigint"),
            (DataType::Float32, "float"),
            (DataType::Decimal256(45, 5), "decimal(45,5)"),
            (DataType::Date32, "date"),
            (
                DataType::Timestamp(TimeUnit::Microsecond, None),
                "timestamp",
            ),
            (DataType::Binary, "binary"),
            (DataType::Time64(TimeUnit::Microsecond), "other"),
        ] {
            assert_eq!(type_name(&data_type), name);
        }
    }
}
