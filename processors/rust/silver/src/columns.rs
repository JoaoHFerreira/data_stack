//! Names, types and bronze origin of the output columns, for the result line
//! (`SILVER_JOB_SPEC.md`, "Result").

use arrow::datatypes::{DataType, Schema};
use serde_json::{Value, json};

use crate::plan::Plan;

pub fn describe(schema: &Schema, plan: &Plan) -> Value {
    schema
        .fields()
        .iter()
        .map(|field| {
            json!({
                "name": field.name(),
                "type": type_name(field.data_type()),
                "source": plan.source_of(field.name()),
            })
        })
        .collect()
}

fn type_name(data_type: &DataType) -> String {
    let name = match data_type {
        DataType::Decimal128(precision, scale) | DataType::Decimal256(precision, scale) => {
            return format!("decimal({precision},{scale})");
        }
        DataType::Utf8 | DataType::LargeUtf8 | DataType::Utf8View => "string",
        DataType::Binary
        | DataType::LargeBinary
        | DataType::BinaryView
        | DataType::FixedSizeBinary(_) => "binary",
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
    use arrow::datatypes::TimeUnit;

    #[test]
    fn type_names_follow_the_spec() {
        for (data_type, name) in [
            (DataType::Int8, "tinyint"),
            (DataType::Int32, "int"),
            (DataType::UInt64, "ubigint"),
            (DataType::Float32, "float"),
            (DataType::Decimal128(12, 2), "decimal(12,2)"),
            (
                DataType::Timestamp(TimeUnit::Microsecond, None),
                "timestamp",
            ),
            (DataType::BinaryView, "binary"),
            (DataType::Time64(TimeUnit::Microsecond), "other"),
        ] {
            assert_eq!(type_name(&data_type), name);
        }
    }
}
