//! The file `quality.results` keeps of one run (`SILVER_JOB_SPEC.md`, "Stored results"): a row per
//! rule. This module builds its name and its bytes; the pipeline stores them.

use std::fmt::Write as _;
use std::sync::Arc;

use arrow::array::{ArrayRef, Int64Array, RecordBatch, StringArray, TimestampMicrosecondArray};
use arrow::datatypes::{Field, Schema};
use chrono::{DateTime, Utc};
use parquet::arrow::ArrowWriter;
use sha2::{Digest, Sha256};

use crate::error::{Error, Result};
use crate::pipeline::{Counts, ENGINE, Entry};
use crate::writer::properties;

pub struct RunResult<'a> {
    pub run_id: &'a str,
    pub started_at: DateTime<Utc>,
    pub target: &'a str,
    /// The message of the gate that stopped the job, if one did.
    pub error: Option<&'a str>,
    pub counts: &'a Counts,
    pub quality: &'a [Entry],
}

impl RunResult<'_> {
    /// The same for every attempt of a run, so that a retry replaces its file; different for
    /// every target, so that jobs of one DAG run can share a directory.
    pub fn file_name(&self) -> String {
        let digest = Sha256::digest(format!("{}\u{1f}{}", self.target, self.run_id));
        let mut hex = String::new();
        for byte in &digest[..16] {
            let _ = write!(hex, "{byte:02x}");
        }
        format!("result-{hex}.parquet")
    }

    pub fn parquet(&self, compression: &str) -> Result<Vec<u8>> {
        let batch = self.batch()?;
        let options = Some(properties(compression, None));
        let mut writer = ArrowWriter::try_new(Vec::new(), batch.schema(), options)?;
        writer.write(&batch)?;
        Ok(writer.into_inner()?)
    }

    fn batch(&self) -> Result<RecordBatch> {
        let rows = self.quality.len();
        let text = |value: Option<&str>| -> ArrayRef {
            Arc::new(std::iter::repeat_n(value, rows).collect::<StringArray>())
        };
        let status = if self.error.is_none() { "ok" } else { "failed" };
        let started_at = vec![self.started_at.timestamp_micros(); rows];
        let started_at = TimestampMicrosecondArray::from(started_at).with_timezone("UTC");
        let rules = self.quality.iter().map(|e| Some(e.rule.as_str()));
        let actions = self.quality.iter().map(|e| Some(e.action.as_str()));
        let violations = self
            .quality
            .iter()
            .map(|e| bigint(e.violations))
            .collect::<Result<Vec<i64>>>()?;
        let mut columns: Vec<(&str, ArrayRef)> = vec![
            ("run_id", text(Some(self.run_id))),
            ("started_at", Arc::new(started_at)),
            ("engine", text(Some(ENGINE))),
            ("target", text(Some(self.target))),
            ("status", text(Some(status))),
            ("error", text(self.error)),
            ("rule", Arc::new(rules.collect::<StringArray>())),
            ("action", Arc::new(actions.collect::<StringArray>())),
            ("violations", Arc::new(Int64Array::from(violations))),
        ];
        let counts = [
            ("rows_in", self.counts.rows_in),
            ("rows_filtered", self.counts.rows_filtered),
            ("rows_deduplicated", self.counts.rows_deduplicated),
            ("rows_rejected", self.counts.rows_rejected),
            ("rows_quarantined", self.counts.rows_quarantined),
            ("rows_out", self.counts.rows_out),
        ];
        for (name, count) in counts {
            let column = Int64Array::from(vec![bigint(count)?; rows]);
            columns.push((name, Arc::new(column)));
        }
        let fields: Vec<Field> = columns
            .iter()
            .map(|(name, array)| Field::new(*name, array.data_type().clone(), true))
            .collect();
        let arrays = columns.into_iter().map(|(_, array)| array).collect();
        Ok(RecordBatch::try_new(Arc::new(Schema::new(fields)), arrays)?)
    }
}

fn bigint(count: usize) -> Result<i64> {
    i64::try_from(count).map_err(|_| Error::runtime(format!("{count} does not fit in a bigint")))
}
