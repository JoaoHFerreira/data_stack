//! Hive-style partitioning (`target.partition_by`): rows go to `col=value/` directories.
//!
//! Values are rendered and escaped like Spark/Hive do, so any engine reading the dataset
//! with hive partitioning sees the same values: NULL and the empty string become
//! `__HIVE_DEFAULT_PARTITION__`; `/ = : % # ? * " ' \ [ ] { } ^`, DEL and control characters
//! become `%XX`. Dates render as `YYYY-MM-DD`, timestamps as `YYYY-MM-DD HH:MM:SS[.ffffff]`.
//!
//! As in Spark and `DuckDB`, partition columns are not stored inside the files (their value is
//! in the path) unless `engine_options.rust.keep_partition_columns: true`.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::sync::Arc;

use anyhow::{Context, bail};
use arrow_array::cast::AsArray;
use arrow_array::types::{
    Decimal128Type, Decimal256Type, Int8Type, Int16Type, Int32Type, Int64Type, UInt8Type,
    UInt16Type, UInt32Type, UInt64Type,
};
use arrow_array::{Array, ArrayRef, RecordBatch, UInt32Array};
use arrow_schema::{DataType, SchemaRef, TimeUnit};
use arrow_select::take::take_record_batch;

pub const DEFAULT_PARTITION: &str = "__HIVE_DEFAULT_PARTITION__";

/// Splits batches by partition value and drops the partition columns from the data.
pub struct Partitioner {
    /// (column index in the full schema, escaped column name)
    columns: Vec<(usize, String)>,
    /// Indices of the full schema kept in the files.
    projection: Vec<usize>,
    file_schema: SchemaRef,
}

impl Partitioner {
    pub fn new(
        schema: &SchemaRef,
        partition_by: &[String],
        keep_columns: bool,
    ) -> anyhow::Result<Self> {
        let mut columns = Vec::new();
        for name in partition_by {
            let (index, field) = schema.column_with_name(name).with_context(|| {
                format!(
                    "target.partition_by: column {name:?} is not in the result (columns: {})",
                    schema
                        .fields()
                        .iter()
                        .map(|f| f.name().as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                )
            })?;
            if !supported(field.data_type()) {
                bail!(
                    "target.partition_by: cannot partition by {name:?} of type {}; use a string, integer, boolean, decimal, date or timestamp column (cast it in the query)",
                    field.data_type()
                );
            }
            columns.push((index, escape_path_name(name)));
        }
        let projection: Vec<usize> = (0..schema.fields().len())
            .filter(|i| keep_columns || !columns.iter().any(|(c, _)| c == i))
            .collect();
        if projection.is_empty() {
            bail!(
                "target.partition_by: every column is a partition column; the files would have no column"
            );
        }
        let file_schema = Arc::new(schema.project(&projection)?);
        Ok(Partitioner {
            columns,
            projection,
            file_schema,
        })
    }

    pub fn file_schema(&self) -> &SchemaRef {
        &self.file_schema
    }

    /// The Hive directory of one row (`a=1/b=x`) into `key`, which is cleared first.
    fn write_directory(&self, arrays: &[&ArrayRef], row: usize, key: &mut String) {
        key.clear();
        for (n, ((_, name), array)) in self.columns.iter().zip(arrays).enumerate() {
            if n > 0 {
                key.push('/');
            }
            key.push_str(name);
            key.push('=');
            match render(array, row) {
                Some(value) if !value.is_empty() => key.push_str(&escape_path_name(&value)),
                _ => key.push_str(DEFAULT_PARTITION),
            }
        }
    }

    /// Split a batch (of the full schema) into `(directory, rows of the file schema)`, in the
    /// order in which each directory first appears.
    pub fn split(&self, batch: &RecordBatch) -> anyhow::Result<Vec<(String, RecordBatch)>> {
        let rows = batch.num_rows();
        let arrays: Vec<&ArrayRef> = self.columns.iter().map(|(i, _)| batch.column(*i)).collect();
        let mut order: Vec<(String, Vec<u32>)> = Vec::new();
        let mut seen: HashMap<String, usize> = HashMap::new();
        let mut key = String::new();
        for row in 0..rows {
            self.write_directory(&arrays, row, &mut key);
            let row_index =
                u32::try_from(row).context("a record batch with more than 2^32 rows")?;
            if let Some(&slot) = seen.get(&key) {
                order[slot].1.push(row_index);
            } else {
                seen.insert(key.clone(), order.len());
                order.push((key.clone(), vec![row_index]));
            }
        }
        let projected = batch.project(&self.projection)?;
        if order.len() == 1 {
            let (dir, _) = order.pop().unwrap();
            return Ok(vec![(dir, projected)]);
        }
        order
            .into_iter()
            .map(|(dir, indices)| {
                let indices = UInt32Array::from(indices);
                Ok((dir, take_record_batch(&projected, &indices)?))
            })
            .collect()
    }
}

fn supported(data_type: &DataType) -> bool {
    matches!(
        data_type,
        DataType::Boolean
            | DataType::Int8
            | DataType::Int16
            | DataType::Int32
            | DataType::Int64
            | DataType::UInt8
            | DataType::UInt16
            | DataType::UInt32
            | DataType::UInt64
            | DataType::Utf8
            | DataType::Date32
            | DataType::Timestamp(TimeUnit::Microsecond, _)
            | DataType::Decimal128(_, _)
            | DataType::Decimal256(_, _)
    )
}

/// The value of `array[row]` as partition text, `None` for NULL.
fn render(array: &ArrayRef, row: usize) -> Option<String> {
    if array.is_null(row) {
        return None;
    }
    Some(match array.data_type() {
        DataType::Boolean => array.as_boolean().value(row).to_string(),
        DataType::Int8 => array.as_primitive::<Int8Type>().value(row).to_string(),
        DataType::Int16 => array.as_primitive::<Int16Type>().value(row).to_string(),
        DataType::Int32 => array.as_primitive::<Int32Type>().value(row).to_string(),
        DataType::Int64 => array.as_primitive::<Int64Type>().value(row).to_string(),
        DataType::UInt8 => array.as_primitive::<UInt8Type>().value(row).to_string(),
        DataType::UInt16 => array.as_primitive::<UInt16Type>().value(row).to_string(),
        DataType::UInt32 => array.as_primitive::<UInt32Type>().value(row).to_string(),
        DataType::UInt64 => array.as_primitive::<UInt64Type>().value(row).to_string(),
        DataType::Utf8 => array.as_string::<i32>().value(row).to_string(),
        DataType::Date32 => {
            let days = array
                .as_primitive::<arrow_array::types::Date32Type>()
                .value(row);
            chrono::NaiveDate::from_num_days_from_ce_opt(days + 719_163)
                .map_or_else(|| days.to_string(), |d| d.format("%Y-%m-%d").to_string())
        }
        DataType::Timestamp(TimeUnit::Microsecond, _) => {
            let micros = array
                .as_primitive::<arrow_array::types::TimestampMicrosecondType>()
                .value(row);
            match chrono::DateTime::from_timestamp_micros(micros) {
                Some(ts) if micros % 1_000_000 == 0 => ts.format("%Y-%m-%d %H:%M:%S").to_string(),
                Some(ts) => ts.format("%Y-%m-%d %H:%M:%S%.6f").to_string(),
                None => micros.to_string(),
            }
        }
        DataType::Decimal128(_, _) => array.as_primitive::<Decimal128Type>().value_as_string(row),
        DataType::Decimal256(_, _) => array.as_primitive::<Decimal256Type>().value_as_string(row),
        _ => return None,
    })
}

/// Hive/Spark `escapePathName`.
pub fn escape_path_name(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        let escape = matches!(
            c,
            '\u{01}'
                ..='\u{1F}'
                    | '"'
                    | '#'
                    | '%'
                    | '\''
                    | '*'
                    | '/'
                    | ':'
                    | '='
                    | '?'
                    | '\\'
                    | '\u{7F}'
                    | '{'
                    | '['
                    | ']'
                    | '^'
        );
        if escape {
            let _ = write!(out, "%{:02X}", u32::from(c));
        } else {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_array::{Int32Array, StringArray, TimestampMicrosecondArray};
    use arrow_schema::{Field, Schema};

    fn batch() -> RecordBatch {
        let schema = Arc::new(Schema::new(vec![
            Field::new("id", DataType::Int32, true),
            Field::new("country", DataType::Utf8, true),
            Field::new(
                "ts",
                DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
                true,
            ),
        ]));
        RecordBatch::try_new(
            schema,
            vec![
                Arc::new(Int32Array::from(vec![1, 2, 3, 4])),
                Arc::new(StringArray::from(vec![
                    Some("BR"),
                    Some("US"),
                    None,
                    Some("BR"),
                ])),
                Arc::new(
                    TimestampMicrosecondArray::from(vec![0, 0, 1_500_000, 0]).with_timezone("UTC"),
                ),
            ],
        )
        .unwrap()
    }

    #[test]
    fn escapes_like_hive() {
        assert_eq!(
            escape_path_name("2024-01-01 10:00:00"),
            "2024-01-01 10%3A00%3A00"
        );
        assert_eq!(escape_path_name("a/b=c%d"), "a%2Fb%3Dc%25d");
        assert_eq!(escape_path_name("São Paulo"), "São Paulo");
    }

    #[test]
    fn splits_rows_and_drops_partition_columns() {
        let b = batch();
        let p = Partitioner::new(b.schema_ref(), &["country".into()], false).unwrap();
        assert_eq!(p.file_schema().fields().len(), 2);
        let parts = p.split(&b).unwrap();
        let dirs: Vec<&str> = parts.iter().map(|(d, _)| d.as_str()).collect();
        assert_eq!(
            dirs,
            [
                "country=BR",
                "country=US",
                "country=__HIVE_DEFAULT_PARTITION__"
            ]
        );
        assert_eq!(parts[0].1.num_rows(), 2);
        assert_eq!(parts[0].1.num_columns(), 2);
    }

    #[test]
    fn multiple_columns_and_timestamps() {
        let b = batch();
        let p = Partitioner::new(b.schema_ref(), &["ts".into(), "id".into()], true).unwrap();
        assert_eq!(p.file_schema().fields().len(), 3, "keep_partition_columns");
        let parts = p.split(&b).unwrap();
        assert_eq!(parts[0].0, "ts=1970-01-01 00%3A00%3A00/id=1");
        assert_eq!(parts[2].0, "ts=1970-01-01 00%3A00%3A01.500000/id=3");
    }

    #[test]
    fn unknown_or_unsupported_columns_are_errors() {
        let b = batch();
        assert!(Partitioner::new(b.schema_ref(), &["nope".into()], false).is_err());
        let schema = Arc::new(Schema::new(vec![
            Field::new("x", DataType::Float64, true),
            Field::new("y", DataType::Int32, true),
        ]));
        assert!(Partitioner::new(&schema, &["x".into()], false).is_err());
        let schema = Arc::new(Schema::new(vec![Field::new("y", DataType::Int32, true)]));
        assert!(
            Partitioner::new(&schema, &["y".into()], false).is_err(),
            "no data column left"
        );
    }
}
