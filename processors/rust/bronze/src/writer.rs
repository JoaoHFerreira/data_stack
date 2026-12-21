//! Parquet dataset writer: streams record batches into `part-<index>-<run uuid>.parquet`
//! files below the staging prefix.
//!
//! * A file is closed and a new one started once it reaches `max_rows_per_file` rows (exact)
//!   or about `max_bytes_per_file` bytes (written + buffered estimate).
//! * Row groups are cut at `row_group_size` rows or `row_group_max_bytes` (parquet-rs).
//! * With `partition_by`, one file is open per partition directory; at most
//!   `max_open_files` at a time (the least recently used is closed), and when the open files
//!   together buffer more than `max_buffered_bytes`, the largest buffers are flushed as row
//!   groups. Memory therefore stays bounded however many partitions there are.
//! * An empty result produces one file with the schema and 0 rows.

use std::collections::HashMap;

use anyhow::Context;
use arrow_array::RecordBatch;
use arrow_schema::SchemaRef;
use object_store::buffered::BufWriter;
use object_store::path::Path;
use parquet::arrow::AsyncArrowWriter;
use parquet::basic::{Compression as ParquetCompression, GzipLevel, ZstdLevel};
use parquet::file::metadata::KeyValue;
use parquet::file::properties::WriterProperties;
use tracing::debug;

use crate::partition::Partitioner;
use crate::plan::{Compression, TargetPlan};
use crate::storage::{StagedFile, Storage};

/// The Parquet writer properties for a target.
pub fn writer_properties(
    target: &TargetPlan,
    metadata: Vec<KeyValue>,
) -> anyhow::Result<WriterProperties> {
    let compression = match target.compression {
        Compression::Snappy => ParquetCompression::SNAPPY,
        Compression::Zstd(level) => ParquetCompression::ZSTD(ZstdLevel::try_new(level)?),
        Compression::Gzip(level) => ParquetCompression::GZIP(GzipLevel::try_new(level)?),
        Compression::None => ParquetCompression::UNCOMPRESSED,
    };
    Ok(WriterProperties::builder()
        .set_compression(compression)
        .set_max_row_group_row_count(Some(target.row_group_size))
        .set_max_row_group_bytes(Some(target.row_group_max_bytes))
        .set_created_by(format!(
            "rust-bronze {} (parquet-rs {})",
            env!("CARGO_PKG_VERSION"),
            parquet::file::properties::DEFAULT_CREATED_BY.trim_start_matches("parquet-rs version ")
        ))
        .set_key_value_metadata(Some(metadata))
        .build())
}

struct OpenFile {
    index: usize,
    relative: String,
    staged: Path,
    writer: AsyncArrowWriter<BufWriter>,
    rows: u64,
    last_used: u64,
}

pub struct DatasetWriter<'a> {
    storage: &'a Storage,
    staging: Path,
    run_id: String,
    full_schema: SchemaRef,
    file_schema: SchemaRef,
    partitioner: Option<Partitioner>,
    props: WriterProperties,
    max_rows_per_file: Option<u64>,
    max_bytes_per_file: u64,
    max_open_files: usize,
    max_buffered_bytes: usize,
    open: HashMap<String, OpenFile>,
    clock: u64,
    next_index: usize,
    finished: Vec<StagedFile>,
    rows: u64,
}

impl<'a> DatasetWriter<'a> {
    pub fn new(
        storage: &'a Storage,
        staging: Path,
        run_id: String,
        schema: SchemaRef,
        target: &TargetPlan,
        props: WriterProperties,
    ) -> anyhow::Result<Self> {
        let partitioner = if target.partition_by.is_empty() {
            None
        } else {
            Some(Partitioner::new(
                &schema,
                &target.partition_by,
                target.keep_partition_columns,
            )?)
        };
        let file_schema = partitioner
            .as_ref()
            .map_or_else(|| schema.clone(), |p| p.file_schema().clone());
        Ok(DatasetWriter {
            storage,
            staging,
            run_id,
            full_schema: schema,
            file_schema,
            partitioner,
            props,
            max_rows_per_file: target.max_rows_per_file,
            max_bytes_per_file: target.max_bytes_per_file,
            max_open_files: target.max_open_files,
            max_buffered_bytes: target.max_buffered_bytes,
            open: HashMap::new(),
            clock: 0,
            next_index: 0,
            finished: Vec::new(),
            rows: 0,
        })
    }

    pub fn rows(&self) -> u64 {
        self.rows
    }

    pub fn files_started(&self) -> usize {
        self.next_index
    }

    pub async fn write(&mut self, batch: &RecordBatch) -> anyhow::Result<()> {
        if batch.num_rows() == 0 {
            return Ok(());
        }
        match &self.partitioner {
            None => self.write_to(String::new(), batch.clone()).await?,
            Some(partitioner) => {
                for (dir, part) in partitioner.split(batch)? {
                    self.write_to(dir, part).await?;
                }
            }
        }
        self.rows += batch.num_rows() as u64;
        self.enforce_memory_budget().await
    }

    async fn write_to(&mut self, dir: String, batch: RecordBatch) -> anyhow::Result<()> {
        let mut offset = 0;
        while offset < batch.num_rows() {
            self.clock += 1;
            let clock = self.clock;
            if !self.open.contains_key(&dir) {
                if self.open.len() >= self.max_open_files {
                    self.close_least_recently_used().await?;
                }
                let file = self.start_file(&dir, self.file_schema.clone())?;
                self.open.insert(dir.clone(), file);
            }
            let file = self.open.get_mut(&dir).expect("file was just opened");
            file.last_used = clock;
            let room = self
                .max_rows_per_file
                .map_or(u64::MAX, |max| max - file.rows);
            let take = (batch.num_rows() - offset).min(usize::try_from(room).unwrap_or(usize::MAX));
            let slice = batch.slice(offset, take);
            file.writer
                .write(&slice)
                .await
                .with_context(|| format!("writing {}", file.staged))?;
            file.rows += take as u64;
            offset += take;

            let full_rows = self.max_rows_per_file.is_some_and(|max| file.rows >= max);
            let size = (file.writer.bytes_written() + file.writer.in_progress_size()) as u64;
            if full_rows || size >= self.max_bytes_per_file {
                self.close(&dir).await?;
            }
        }
        Ok(())
    }

    fn start_file(&mut self, dir: &str, schema: SchemaRef) -> anyhow::Result<OpenFile> {
        let index = self.next_index;
        self.next_index += 1;
        let name = format!("part-{index:05}-{}.parquet", self.run_id);
        let relative = if dir.is_empty() {
            name
        } else {
            format!("{dir}/{name}")
        };
        let staged = Path::parse(format!("{}/{relative}", self.staging))
            .with_context(|| format!("invalid object path for {relative:?}"))?;
        debug!(file = %relative, "starting file");
        let writer = AsyncArrowWriter::try_new(
            self.storage.parquet_sink(&staged),
            schema,
            Some(self.props.clone()),
        )
        .context("creating the Parquet writer")?;
        Ok(OpenFile {
            index,
            relative,
            staged,
            writer,
            rows: 0,
            last_used: self.clock,
        })
    }

    async fn close(&mut self, dir: &str) -> anyhow::Result<()> {
        if let Some(file) = self.open.remove(dir) {
            self.finish_file(file).await?;
        }
        Ok(())
    }

    async fn finish_file(&mut self, mut file: OpenFile) -> anyhow::Result<()> {
        file.writer
            .finish()
            .await
            .with_context(|| format!("finishing {}", file.staged))?;
        let bytes = file.writer.bytes_written() as u64;
        debug!(file = %file.relative, rows = file.rows, bytes, "file complete");
        self.finished.push(StagedFile {
            index: file.index,
            staged: file.staged,
            relative: file.relative,
            rows: file.rows,
            bytes,
        });
        Ok(())
    }

    async fn close_least_recently_used(&mut self) -> anyhow::Result<()> {
        let oldest = self
            .open
            .iter()
            .min_by_key(|(_, file)| file.last_used)
            .map(|(dir, _)| dir.clone());
        if let Some(dir) = oldest {
            self.close(&dir).await?;
        }
        Ok(())
    }

    /// Flush the biggest in-progress row groups while all open files together buffer more
    /// than `max_buffered_bytes`.
    async fn enforce_memory_budget(&mut self) -> anyhow::Result<()> {
        if self.open.len() < 2 {
            return Ok(()); // a single writer is bounded by row_group_max_bytes
        }
        loop {
            let total: usize = self.open.values().map(|f| f.writer.memory_size()).sum();
            if total <= self.max_buffered_bytes {
                return Ok(());
            }
            let Some(file) = self
                .open
                .values_mut()
                .filter(|f| f.writer.in_progress_rows() > 0)
                .max_by_key(|f| f.writer.memory_size())
            else {
                return Ok(());
            };
            debug!(file = %file.relative, buffered = total, "flushing a row group (memory budget)");
            file.writer
                .flush()
                .await
                .with_context(|| format!("flushing {}", file.staged))?;
        }
    }

    /// Close every file. Returns the staged files ordered by index.
    pub async fn finish(mut self) -> anyhow::Result<Vec<StagedFile>> {
        let mut open: Vec<OpenFile> = self.open.drain().map(|(_, file)| file).collect();
        open.sort_by_key(|f| f.index);
        for file in open {
            self.finish_file(file).await?;
        }
        if self.finished.is_empty() {
            // Empty result: one file with the schema and no rows. With partition_by there is
            // no partition directory, so the file sits at the root with the full schema.
            let file = self.start_file("", self.full_schema.clone())?;
            self.finish_file(file).await?;
        }
        self.finished.sort_by_key(|f| f.index);
        Ok(self.finished)
    }

    /// Abort every open upload (best effort) after a failure.
    pub async fn abort(mut self) {
        for (_, file) in self.open.drain() {
            let mut sink = file.writer.into_inner();
            let _ = sink.abort().await;
        }
    }
}
