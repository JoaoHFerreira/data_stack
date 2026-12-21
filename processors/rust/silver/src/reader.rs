//! Read a Parquet dataset (bronze, or an existing silver table for merge) as Arrow
//! batches with the spec's rules: every `*.parquet` file below the root (hidden entries
//! skipped), hive partitions as string columns, union schema by column name, timestamps
//! as `timestamp(µs, UTC)`, strings as plain utf8.

use std::collections::HashMap;
use std::sync::Arc;

use arrow::array::{Array, ArrayRef, BooleanArray, RecordBatch, StringArray, new_null_array};
use arrow::compute::{cast, filter_record_batch};
use arrow::datatypes::{DataType, Field, Schema, SchemaRef};
use bytes::Bytes;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use tracing::debug;

use crate::error::{Error, Result};
use crate::naming::parse_partition_segment;
use crate::plan::timestamp_type;
use crate::sql::Predicate;
use crate::storage::Storage;

#[derive(Debug, Clone)]
pub struct DataFile {
    pub relative: String,
    pub partitions: Vec<(String, Option<String>)>,
}

pub struct Dataset {
    pub files: Vec<DataFile>,
    /// Normalised union schema: file columns, then partition columns (utf8).
    pub schema: SchemaRef,
    pub partition_keys: Vec<String>,
    file_schemas: Vec<SchemaRef>,
    contents: Vec<Bytes>,
}

/// The dataset's Parquet files with their hive partition values.
pub async fn list_data_files(storage: &Storage) -> Result<Vec<DataFile>> {
    let mut files = Vec::new();
    let mut keys: Option<Vec<String>> = None;
    for relative in storage.list_files().await? {
        if !relative.ends_with(".parquet") {
            continue;
        }
        let segments: Vec<&str> = relative.split('/').collect();
        let mut parts = Vec::new();
        for segment in &segments[..segments.len() - 1] {
            match parse_partition_segment(segment) {
                Some(p) => parts.push(p),
                None => bail!(
                    "{}: directory '{segment}' in {relative} is not a col=value partition",
                    storage.uri()
                ),
            }
        }
        let these: Vec<String> = parts.iter().map(|(k, _)| k.clone()).collect();
        match &keys {
            None => keys = Some(these),
            Some(k) if *k != these => {
                let show = |v: &Vec<String>| {
                    if v.is_empty() {
                        "none".to_string()
                    } else {
                        v.join("/")
                    }
                };
                bail!(
                    "{}: inconsistent partition directories ({} vs {} in {relative})",
                    storage.uri(),
                    show(k),
                    show(&these)
                );
            }
            _ => {}
        }
        files.push(DataFile {
            relative,
            partitions: parts,
        });
    }
    Ok(files)
}

/// The type a bronze/silver column is read as.
pub fn normalise_type(data_type: &DataType) -> DataType {
    match data_type {
        DataType::Utf8View | DataType::LargeUtf8 => DataType::Utf8,
        DataType::BinaryView | DataType::LargeBinary => DataType::Binary,
        DataType::Timestamp(..) => timestamp_type(),
        DataType::Date64 => DataType::Date32,
        DataType::Float16 => DataType::Float32,
        DataType::Decimal32(p, s) | DataType::Decimal64(p, s) => DataType::Decimal128(*p, *s),
        DataType::Dictionary(_, value) => normalise_type(value),
        other => other.clone(),
    }
}

impl Dataset {
    /// Open every file (one GET each) and build the union schema.
    pub async fn open(storage: &Storage, files: Vec<DataFile>) -> Result<Dataset> {
        let mut file_schemas = Vec::with_capacity(files.len());
        let mut contents = Vec::with_capacity(files.len());
        for file in &files {
            let data = storage.get(&file.relative).await?;
            let builder = ParquetRecordBatchReaderBuilder::try_new(data.clone())
                .map_err(|e| Error::runtime(format!("cannot read {}: {e}", file.relative)))?;
            file_schemas.push(builder.schema().clone());
            contents.push(data);
        }
        let file_schema = union_schema(&file_schemas, &files)?;
        let partition_keys: Vec<String> = files
            .first()
            .map(|f| f.partitions.iter().map(|(k, _)| k.clone()).collect())
            .unwrap_or_default();
        let clash: Vec<&str> = partition_keys
            .iter()
            .filter(|k| file_schema.field_with_name(k).is_ok())
            .map(std::string::String::as_str)
            .collect();
        if !clash.is_empty() {
            bail!(
                "partition column(s) {} also stored inside the files",
                clash.join(", ")
            );
        }
        let mut fields: Vec<Field> = file_schema
            .fields()
            .iter()
            .map(|f| f.as_ref().clone())
            .collect();
        fields.extend(
            partition_keys
                .iter()
                .map(|k| Field::new(k, DataType::Utf8, true)),
        );
        Ok(Dataset {
            files,
            schema: Arc::new(Schema::new(fields)),
            partition_keys,
            file_schemas,
            contents,
        })
    }

    /// Every row as batches of the union schema, `filter` applied.
    pub fn batches(
        &self,
        batch_size: usize,
        filter: Option<&Predicate>,
    ) -> Result<Vec<RecordBatch>> {
        let mut out = Vec::new();
        for (index, file) in self.files.iter().enumerate() {
            let reader = ParquetRecordBatchReaderBuilder::try_new(self.contents[index].clone())
                .and_then(|b| b.with_batch_size(batch_size).build())
                .map_err(|e| Error::runtime(format!("cannot read {}: {e}", file.relative)))?;
            let layout = FileLayout::new(file, &self.file_schemas[index]);
            for batch in reader {
                let batch = batch
                    .map_err(|e| Error::runtime(format!("cannot read {}: {e}", file.relative)))?;
                let batch = layout.to_union(&batch, &self.schema)?;
                let batch = match filter {
                    Some(predicate) => keep_true_rows(&batch, predicate)?,
                    None => batch,
                };
                if batch.num_rows() > 0 {
                    out.push(batch);
                }
            }
            debug!(file = file.relative, "read");
        }
        Ok(out)
    }

    pub fn total_rows(&self) -> Result<usize> {
        let mut total = 0;
        for data in &self.contents {
            let builder = ParquetRecordBatchReaderBuilder::try_new(data.clone())?;
            let rows = builder.metadata().file_metadata().num_rows();
            total += usize::try_from(rows)
                .map_err(|_| Error::runtime("a parquet footer with a negative row count"))?;
        }
        Ok(total)
    }
}

/// Where each union column comes from in one file: a file column or a partition value.
struct FileLayout<'a> {
    relative: &'a str,
    positions: HashMap<&'a str, usize>,
    partitions: HashMap<&'a str, Option<&'a str>>,
}

impl<'a> FileLayout<'a> {
    fn new(file: &'a DataFile, file_schema: &'a SchemaRef) -> Self {
        Self {
            relative: &file.relative,
            positions: file_schema
                .fields()
                .iter()
                .enumerate()
                .map(|(i, f)| (f.name().as_str(), i))
                .collect(),
            partitions: file
                .partitions
                .iter()
                .map(|(k, v)| (k.as_str(), v.as_deref()))
                .collect(),
        }
    }

    fn to_union(&self, batch: &RecordBatch, schema: &SchemaRef) -> Result<RecordBatch> {
        let columns = schema
            .fields()
            .iter()
            .map(|field| self.column(batch, field))
            .collect::<Result<Vec<_>>>()?;
        Ok(RecordBatch::try_new(schema.clone(), columns)?)
    }

    /// Missing columns (schema evolution) are NULL.
    fn column(&self, batch: &RecordBatch, field: &Field) -> Result<ArrayRef> {
        let name = field.name().as_str();
        let rows = batch.num_rows();
        if let Some(i) = self.positions.get(name) {
            let raw = batch.column(*i);
            if raw.data_type() == field.data_type() {
                return Ok(raw.clone());
            }
            return convert(raw, field.data_type()).map_err(|e| {
                Error::runtime(format!(
                    "{}: cannot read column {name} as {}: {e}",
                    self.relative,
                    field.data_type()
                ))
            });
        }
        Ok(match self.partitions.get(name) {
            Some(Some(v)) => Arc::new(StringArray::from(vec![*v; rows])) as ArrayRef,
            Some(None) => new_null_array(&DataType::Utf8, rows),
            None => new_null_array(field.data_type(), rows),
        })
    }
}

/// SQL `WHERE`: NULL counts as false.
fn keep_true_rows(batch: &RecordBatch, predicate: &Predicate) -> Result<RecordBatch> {
    let keep = predicate.evaluate(batch)?;
    let keep: BooleanArray = (0..keep.len())
        .map(|i| Some(keep.is_valid(i) && keep.value(i)))
        .collect();
    Ok(filter_record_batch(batch, &keep)?)
}

fn same_type(a: &DataType, b: &DataType) -> bool {
    normalise_type(a) == normalise_type(b)
}

/// First file's columns, then later-only columns alphabetically; types must agree.
fn union_schema(schemas: &[SchemaRef], files: &[DataFile]) -> Result<Schema> {
    let Some(first) = schemas.first() else {
        return Ok(Schema::empty());
    };
    let mut fields: HashMap<String, DataType> = HashMap::new();
    let mut raw: HashMap<String, DataType> = HashMap::new();
    for (schema, file) in schemas.iter().zip(files) {
        for f in schema.fields() {
            match raw.get(f.name()) {
                None => {
                    raw.insert(f.name().clone(), f.data_type().clone());
                    fields.insert(f.name().clone(), normalise_type(f.data_type()));
                }
                Some(seen) if !same_type(seen, f.data_type()) => bail!(
                    "column {} has type {seen} in one file and {} in {}",
                    f.name(),
                    f.data_type(),
                    file.relative
                ),
                _ => {}
            }
        }
    }
    let first_names: Vec<String> = first.fields().iter().map(|f| f.name().clone()).collect();
    let mut extra: Vec<String> = fields
        .keys()
        .filter(|n| !first_names.contains(n))
        .cloned()
        .collect();
    extra.sort();
    let ordered = first_names.into_iter().chain(extra);
    Ok(Schema::new(
        ordered
            .map(|n| {
                let t = fields[&n].clone();
                Field::new(n, t, true)
            })
            .collect::<Vec<_>>(),
    ))
}

/// Arrow cast to the normalised type, except nanosecond timestamps, which are rounded
/// half away from zero to microseconds (as `DuckDB` reads them) instead of truncated.
fn convert(
    raw: &ArrayRef,
    to: &DataType,
) -> std::result::Result<ArrayRef, arrow::error::ArrowError> {
    if let DataType::Timestamp(arrow::datatypes::TimeUnit::Nanosecond, _) = raw.data_type() {
        let nanos = raw
            .as_any()
            .downcast_ref::<arrow::array::TimestampNanosecondArray>()
            .expect("nanosecond timestamps");
        let micros: arrow::array::TimestampMicrosecondArray = nanos
            .iter()
            .map(|v| {
                v.map(|n| {
                    let (q, r) = (n / 1000, n % 1000);
                    if r >= 500 {
                        q + 1
                    } else if r <= -500 {
                        q - 1
                    } else {
                        q
                    }
                })
            })
            .collect();
        let micros: ArrayRef = Arc::new(micros.with_timezone("UTC"));
        return if micros.data_type() == to {
            Ok(micros)
        } else {
            cast(&micros, to)
        };
    }
    cast(raw, to)
}
