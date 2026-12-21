//! Shared test helpers: write bronze-shaped Parquet, run a job in-process, read results.
#![allow(dead_code)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use arrow::array::{ArrayRef, RecordBatch, StringArray, TimestampMicrosecondArray};
use arrow::datatypes::{DataType, Schema};
use arrow::util::display::{ArrayFormatter, FormatOptions};
use parquet::arrow::ArrowWriter;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use serde_json::Value;

/// 2026-12-19T10:00:00Z
pub const T0: i64 = 1_797_674_400_000_000;
pub const HOUR: i64 = 3_600_000_000;
pub const SOURCE: &str = "postgres://db:5432/app/orders";

pub struct Lake {
    _dir: tempfile::TempDir,
    pub src: PathBuf,
    pub dst: PathBuf,
    pub qdir: PathBuf,
}

pub fn lake() -> Lake {
    let dir = tempfile::tempdir().unwrap();
    Lake {
        src: dir.path().join("bronze"),
        dst: dir.path().join("silver"),
        qdir: dir.path().join("quarantine"),
        _dir: dir,
    }
}

pub enum Lineage {
    /// `_ingested_at` = T0 for every row, `_source` = SOURCE
    Default,
    /// one `_ingested_at` per row
    At(Vec<i64>),
    /// no lineage columns
    None,
}

pub fn col<A: arrow::array::Array + 'static>(name: &str, array: A) -> (String, ArrayRef) {
    (name.to_string(), Arc::new(array))
}

pub fn strs(values: &[Option<&str>]) -> StringArray {
    StringArray::from(values.to_vec())
}

/// Write one bronze file; adds `_ingested_at` / `_source` unless `Lineage::None`.
pub fn bronze(
    dir: &Path,
    columns: Vec<(String, ArrayRef)>,
    name: &str,
    lineage: Lineage,
) -> PathBuf {
    let n = columns.first().map_or(0, |(_, a)| a.len());
    let mut columns = columns;
    let stamps = match lineage {
        Lineage::Default => Some(vec![T0; n]),
        Lineage::At(v) => Some(v),
        Lineage::None => None,
    };
    if let Some(stamps) = stamps {
        columns.push(col(
            "_ingested_at",
            TimestampMicrosecondArray::from(stamps).with_timezone("UTC"),
        ));
        columns.push(col("_source", StringArray::from(vec![SOURCE; n])));
    }
    let batch = RecordBatch::try_from_iter(columns).unwrap();
    let target = dir.join(name);
    std::fs::create_dir_all(target.parent().unwrap()).unwrap();
    let file = std::fs::File::create(&target).unwrap();
    let mut writer = ArrowWriter::try_new(file, batch.schema(), None).unwrap();
    writer.write(&batch).unwrap();
    writer.close().unwrap();
    target
}

/// Run a job in-process (like the CLI) and return the exit code and result line.
pub fn run(job: &Value) -> (u8, Value) {
    let cli = rust_silver::cli::Cli {
        job: None,
        job_json: Some(job.to_string()),
    };
    let (code, result) = rust_silver::cli::run(&cli);
    (code, Value::Object(result))
}

pub fn job(src: &Path, dst: &Path, sections: Value) -> Value {
    let mut out = serde_json::json!({
        "version": 1,
        "source": {"path": src.display().to_string()},
        "target": {"path": dst.display().to_string()},
    });
    let Value::Object(sections) = sections else {
        panic!("job sections must be an object");
    };
    for (key, value) in sections {
        match value {
            Value::Object(fields) if key == "target" || key == "source" => {
                out[&key].as_object_mut().unwrap().extend(fields);
            }
            value => out[&key] = value,
        }
    }
    out
}

pub fn parquet_files(dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if !dir.exists() {
        return out;
    }
    for entry in walk(dir) {
        let name = entry.file_name().unwrap().to_string_lossy().to_string();
        if name.ends_with(".parquet") && !name.starts_with(['_', '.']) {
            out.push(entry);
        }
    }
    out.sort();
    out
}

fn walk(dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        let name = path.file_name().unwrap().to_string_lossy().to_string();
        if name.starts_with(['_', '.']) {
            continue;
        }
        if path.is_dir() {
            out.extend(walk(&path));
        } else {
            out.push(path);
        }
    }
    out
}

pub fn file_schema(path: &Path) -> Arc<Schema> {
    let file = std::fs::File::open(path).unwrap();
    ParquetRecordBatchReaderBuilder::try_new(file)
        .unwrap()
        .schema()
        .clone()
}

pub type Row = BTreeMap<String, Option<String>>;

/// Every row of a dataset as display text (hive partitions as strings), sorted by `sort`.
pub fn read(dir: &Path) -> (Vec<String>, Vec<Row>) {
    let mut names: Vec<String> = Vec::new();
    let mut rows = Vec::new();
    let options = FormatOptions::default().with_null("\u{0}");
    for path in parquet_files(dir) {
        let relative = path.strip_prefix(dir).unwrap();
        let parts: Vec<(String, Option<String>)> = relative
            .parent()
            .map(|p| {
                p.components()
                    .map(|c| {
                        let seg = c.as_os_str().to_string_lossy().to_string();
                        let (k, v) = seg.split_once('=').unwrap();
                        let v = (v != "__HIVE_DEFAULT_PARTITION__")
                            .then(|| rust_silver::naming::unescape_partition_value(v));
                        (k.to_string(), v)
                    })
                    .collect()
            })
            .unwrap_or_default();
        let file = std::fs::File::open(&path).unwrap();
        let reader = ParquetRecordBatchReaderBuilder::try_new(file)
            .unwrap()
            .build()
            .unwrap();
        for batch in reader {
            let batch = batch.unwrap();
            let schema = batch.schema();
            if names.is_empty() {
                names = schema.fields().iter().map(|f| f.name().clone()).collect();
                names.extend(parts.iter().map(|(k, _)| k.clone()));
            }
            let formatters: Vec<ArrayFormatter> = batch
                .columns()
                .iter()
                .map(|c| ArrayFormatter::try_new(c.as_ref(), &options).unwrap())
                .collect();
            for i in 0..batch.num_rows() {
                let mut row = Row::new();
                for (f, field) in formatters.iter().zip(schema.fields()) {
                    let text = f.value(i).to_string();
                    row.insert(field.name().clone(), (text != "\u{0}").then_some(text));
                }
                for (k, v) in &parts {
                    row.insert(k.clone(), v.clone());
                }
                rows.push(row);
            }
        }
    }
    (names, rows)
}

pub fn rows(dir: &Path, sort: &[&str]) -> Vec<Row> {
    let (_, mut rows) = read(dir);
    for r in &mut rows {
        r.remove("_silver_processed_at");
    }
    rows.sort_by(|a, b| {
        for key in sort {
            let x = a.get(*key).cloned().flatten();
            let y = b.get(*key).cloned().flatten();
            let ord = match (
                x.as_deref().and_then(|s| s.parse::<f64>().ok()),
                y.as_deref().and_then(|s| s.parse::<f64>().ok()),
            ) {
                (Some(p), Some(q)) => p.partial_cmp(&q).unwrap(),
                _ => x.cmp(&y),
            };
            if ord != std::cmp::Ordering::Equal {
                return ord;
            }
        }
        std::cmp::Ordering::Equal
    });
    rows
}

pub fn get(row: &Row, key: &str) -> Option<String> {
    row.get(key).cloned().flatten()
}

pub fn column(rows: &[Row], key: &str) -> Vec<Option<String>> {
    rows.iter().map(|r| get(r, key)).collect()
}

#[allow(
    clippy::unnecessary_wraps,
    reason = "expected cells are compared with nullable row values"
)]
pub fn s(v: &str) -> Option<String> {
    Some(v.to_string())
}

pub fn invariant(result: &Value) {
    let n = |k: &str| result[k].as_u64().unwrap();
    assert_eq!(
        n("rows_in"),
        n("rows_filtered") + n("rows_deduplicated") + n("rows_rejected") + n("rows_out"),
        "{result}"
    );
}

pub fn dtype(path: &Path, name: &str) -> DataType {
    file_schema(path)
        .field_with_name(name)
        .unwrap()
        .data_type()
        .clone()
}
