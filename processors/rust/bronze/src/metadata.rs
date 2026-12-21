//! The bronze metadata columns (`add_metadata_columns: true`):
//!
//! * `_ingested_at`: `timestamp[us, tz=UTC]`, the run's start time, the same for every row;
//! * `_source`: string, `<type>://<host>:<port>/<database>/<table>` or `.../query`.

use std::sync::Arc;

use anyhow::bail;
use arrow_array::{ArrayRef, RecordBatch, StringArray, TimestampMicrosecondArray};
use arrow_schema::{DataType, Field, Schema, SchemaRef, TimeUnit};

pub const INGESTED_AT: &str = "_ingested_at";
pub const SOURCE: &str = "_source";

pub struct MetadataColumns {
    ingested_at_micros: i64,
    source: String,
    schema: SchemaRef,
    /// Cached constant arrays, sliced for each batch.
    cache: Option<(usize, ArrayRef, ArrayRef)>,
}

impl MetadataColumns {
    /// Extend `schema` with the metadata columns. Fails if the source already has a column
    /// with one of their names.
    pub fn new(
        schema: &SchemaRef,
        ingested_at_micros: i64,
        source: String,
    ) -> anyhow::Result<Self> {
        for name in [INGESTED_AT, SOURCE] {
            if schema.column_with_name(name).is_some() {
                bail!(
                    "the source already has a column named {name}; rename it in the query or set target.add_metadata_columns: false"
                );
            }
        }
        let mut fields: Vec<Field> = schema.fields().iter().map(|f| f.as_ref().clone()).collect();
        fields.push(Field::new(
            INGESTED_AT,
            DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
            false,
        ));
        fields.push(Field::new(SOURCE, DataType::Utf8, false));
        Ok(MetadataColumns {
            ingested_at_micros,
            source,
            schema: Arc::new(Schema::new_with_metadata(fields, schema.metadata().clone())),
            cache: None,
        })
    }

    pub fn schema(&self) -> &SchemaRef {
        &self.schema
    }

    /// Append the metadata columns to a batch of the source schema.
    pub fn apply(&mut self, batch: &RecordBatch) -> anyhow::Result<RecordBatch> {
        let rows = batch.num_rows();
        let (ingested, source) = match &self.cache {
            Some((len, ingested, source)) if *len >= rows => {
                (ingested.slice(0, rows), source.slice(0, rows))
            }
            _ => {
                let ingested: ArrayRef = Arc::new(
                    TimestampMicrosecondArray::from_value(self.ingested_at_micros, rows)
                        .with_timezone("UTC"),
                );
                let source: ArrayRef = Arc::new(StringArray::from_iter_values(
                    std::iter::repeat_n(self.source.as_str(), rows),
                ));
                self.cache = Some((rows, ingested.clone(), source.clone()));
                (ingested, source)
            }
        };
        let mut columns = batch.columns().to_vec();
        columns.push(ingested);
        columns.push(source);
        Ok(RecordBatch::try_new(self.schema.clone(), columns)?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_array::{Array, Int32Array};

    #[test]
    fn appends_constant_columns() {
        let schema = Arc::new(Schema::new(vec![Field::new("id", DataType::Int32, true)]));
        let mut meta = MetadataColumns::new(
            &schema,
            1_700_000_000_000_000,
            "postgres://h:5432/db/t".into(),
        )
        .unwrap();
        for rows in [3_usize, 2, 5] {
            let batch = RecordBatch::try_new(
                schema.clone(),
                vec![Arc::new(Int32Array::from_iter_values(
                    0..i32::try_from(rows).unwrap(),
                ))],
            )
            .unwrap();
            let out = meta.apply(&batch).unwrap();
            assert_eq!(out.num_columns(), 3);
            assert_eq!(out.num_rows(), rows);
            let ts = out
                .column(1)
                .as_any()
                .downcast_ref::<TimestampMicrosecondArray>()
                .unwrap();
            assert_eq!(ts.timezone(), Some("UTC"));
            assert!((0..ts.len()).all(|i| ts.value(i) == 1_700_000_000_000_000));
            let src = out
                .column(2)
                .as_any()
                .downcast_ref::<StringArray>()
                .unwrap();
            assert_eq!(src.value(rows - 1), "postgres://h:5432/db/t");
        }
    }

    #[test]
    fn name_collisions_are_errors() {
        let schema = Arc::new(Schema::new(vec![Field::new(
            "_source",
            DataType::Utf8,
            true,
        )]));
        assert!(MetadataColumns::new(&schema, 0, "x".into()).is_err());
    }
}
