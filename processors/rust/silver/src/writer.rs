//! Write Arrow rows as a silver dataset with the spec's file layout and modes.
//!
//! - `part-<5 digits>-<run uuid>.parquet`, under `col=value/` when partitioned;
//! - new files are always written first; old files are deleted only afterwards (safe
//!   overwrite); append never touches existing files.

use std::collections::{BTreeMap, HashSet};
use std::sync::Arc;

use arrow::array::{RecordBatch, UInt32Array};
use arrow::compute::take_record_batch;
use arrow::datatypes::{Schema, SchemaRef};
use parquet::arrow::ArrowWriter;
use parquet::basic::{Compression, GzipLevel, ZstdLevel};
use parquet::file::properties::WriterProperties;
use tracing::info;

use crate::cast::canonical;
use crate::error::{Error, Result};
use crate::job::Mode;
use crate::naming::partition_segment;
use crate::plan::Category;
use crate::reader::list_data_files;
use crate::storage::Storage;

#[derive(Debug, Default, Clone)]
pub struct WriteResult {
    pub files: Vec<String>,
    pub rows: usize,
    pub directories: HashSet<String>,
}

pub struct DatasetWriter<'a> {
    pub storage: &'a Storage,
    pub run_id: &'a str,
    pub compression: &'a str,
    pub max_rows_per_file: Option<usize>,
    pub row_group_size: Option<usize>,
}

pub(crate) fn properties(compression: &str, row_group_size: Option<usize>) -> WriterProperties {
    let codec = match compression {
        "zstd" => Compression::ZSTD(ZstdLevel::default()),
        "gzip" => Compression::GZIP(GzipLevel::default()),
        "none" => Compression::UNCOMPRESSED,
        _ => Compression::SNAPPY,
    };
    let mut builder = WriterProperties::builder().set_compression(codec);
    if let Some(rows) = row_group_size {
        builder = builder.set_max_row_group_row_count(Some(rows));
    }
    builder.build()
}

impl DatasetWriter<'_> {
    /// Write `batch` (columns in output order). `categories` gives the output category of
    /// each partition column. With `empty_file`, 0 rows unpartitioned still write one
    /// file holding the schema.
    pub async fn write(
        &self,
        batch: &RecordBatch,
        partition_by: &[String],
        categories: &[Category],
        empty_file: bool,
    ) -> Result<WriteResult> {
        let mut result = WriteResult::default();
        let written = self
            .write_inner(batch, partition_by, categories, empty_file, &mut result)
            .await;
        if let Err(err) = written {
            // never leave a half-written run behind
            let _ = self.storage.delete(&result.files).await;
            return Err(err);
        }
        info!(
            rows = result.rows,
            files = result.files.len(),
            "wrote {}",
            self.storage.uri()
        );
        Ok(result)
    }

    async fn write_inner(
        &self,
        batch: &RecordBatch,
        partition_by: &[String],
        categories: &[Category],
        empty_file: bool,
        result: &mut WriteResult,
    ) -> Result<()> {
        if partition_by.is_empty() {
            if batch.num_rows() == 0 {
                if empty_file {
                    self.write_file(result, "", batch).await?;
                }
                return Ok(());
            }
            return self.write_chunks(result, "", batch).await;
        }
        // group rows by the canonical text of the partition values (NULL and "" together)
        let mut texts = Vec::new();
        for (name, category) in partition_by.iter().zip(categories) {
            let column = batch.column(batch.schema().index_of(name)?).clone();
            texts.push(canonical(&column, *category)?);
        }
        let mut groups: BTreeMap<Vec<Option<String>>, Vec<u32>> = BTreeMap::new();
        for row in 0..batch.num_rows() {
            let key: Vec<Option<String>> = texts
                .iter()
                .map(|t| t[row].clone().filter(|s| !s.is_empty()))
                .collect();
            let row = u32::try_from(row)
                .map_err(|_| Error::runtime("more than 2^32 rows to partition"))?;
            groups.entry(key).or_default().push(row);
        }
        let keep: Vec<usize> = batch
            .schema()
            .fields()
            .iter()
            .enumerate()
            .filter(|(_, f)| !partition_by.contains(f.name()))
            .map(|(i, _)| i)
            .collect();
        for (key, rows) in groups {
            let directory = partition_by
                .iter()
                .zip(&key)
                .map(|(c, v)| partition_segment(c, v.as_deref()))
                .collect::<Vec<_>>()
                .join("/");
            let piece = take_record_batch(batch, &UInt32Array::from(rows))?.project(&keep)?;
            self.write_chunks(result, &directory, &piece).await?;
        }
        Ok(())
    }

    async fn write_chunks(
        &self,
        result: &mut WriteResult,
        directory: &str,
        batch: &RecordBatch,
    ) -> Result<()> {
        let step = self.max_rows_per_file.unwrap_or(usize::MAX).max(1);
        let mut offset = 0;
        while offset < batch.num_rows() {
            let len = step.min(batch.num_rows() - offset);
            self.write_file(result, directory, &batch.slice(offset, len))
                .await?;
            offset += len;
        }
        Ok(())
    }

    async fn write_file(
        &self,
        result: &mut WriteResult,
        directory: &str,
        batch: &RecordBatch,
    ) -> Result<()> {
        let name = format!("part-{:05}-{}.parquet", result.files.len(), self.run_id);
        let relative = if directory.is_empty() {
            name
        } else {
            format!("{directory}/{name}")
        };
        let schema: SchemaRef = Arc::new(Schema::new(batch.schema().fields().clone()));
        let mut writer = ArrowWriter::try_new(
            Vec::new(),
            schema,
            Some(properties(self.compression, self.row_group_size)),
        )?;
        writer.write(batch)?;
        let data = writer.into_inner()?;
        result.files.push(relative.clone());
        self.storage.put(&relative, data).await?;
        result.rows += batch.num_rows();
        result.directories.insert(directory.to_string());
        Ok(())
    }
}

// ------------------------------------------------------------------------ commit

pub async fn existing_files(storage: &Storage) -> Result<Vec<String>> {
    Ok(list_data_files(storage)
        .await?
        .into_iter()
        .map(|f| f.relative)
        .collect())
}

/// Delete what the mode replaces, after the new files are complete.
pub async fn commit(
    storage: &Storage,
    mode: Mode,
    old_files: &[String],
    written: &WriteResult,
) -> Result<usize> {
    let new: HashSet<&String> = written.files.iter().collect();
    let doomed: Vec<String> = match mode {
        Mode::Overwrite | Mode::Merge => old_files
            .iter()
            .filter(|f| !new.contains(f))
            .cloned()
            .collect(),
        Mode::OverwritePartitions => old_files
            .iter()
            .filter(|f| {
                let dir = f.rsplit_once('/').map_or("", |(d, _)| d);
                written.directories.contains(dir) && !new.contains(f)
            })
            .cloned()
            .collect(),
        Mode::Append | Mode::ErrorIfExists => Vec::new(),
    };
    let deleted = storage.delete(&doomed).await?;
    if deleted > 0 {
        info!("deleted {deleted} previous file(s) from {}", storage.uri());
    }
    Ok(deleted)
}

pub async fn check_error_if_exists(storage: &Storage) -> Result<()> {
    if !storage.list_files().await?.is_empty() {
        bail!(
            "target {} already holds files (mode error_if_exists)",
            storage.uri()
        );
    }
    Ok(())
}
