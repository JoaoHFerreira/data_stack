//! One run: preflight the target, stream source batches into staged Parquet files, commit.
//!
//! ```text
//! storage preflight ──► open source (schema) ──► write batches ──► finish files ──► commit
//!  (error_if_exists)        (prepare)            (staging prefix)                 (move, overwrite)
//! ```
//!
//! SIGTERM / SIGINT during the write phase stop the run, delete the staging prefix and exit
//! with code 1; the target is left as it was. The commit itself is not interrupted.

use std::time::Instant;

use anyhow::{Context, anyhow};
use arrow_schema::SchemaRef;
use chrono::{DateTime, SecondsFormat, Utc};
use object_store::path::Path;
use parquet::file::metadata::KeyValue;
use serde::Serialize;
use tracing::{info, warn};

use crate::columns::{self, Column};
use crate::error::Result;
use crate::job::WriteMode;
use crate::metadata::MetadataColumns;
use crate::plan::{Plan, Relation, TargetPlan};
use crate::run_log;
use crate::sources::{self, SourceStream};
use crate::storage::{StagedFile, Storage};
use crate::writer::{DatasetWriter, writer_properties};

/// The final stdout line on success.
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct Summary {
    pub status: &'static str,
    pub engine: &'static str,
    pub layer: &'static str,
    pub rows: u64,
    pub target: String,
    pub files: Vec<String>,
    pub started_at: String,
    pub finished_at: String,
    /// The uuid in the file names.
    pub run_id: String,
    /// The exact `_ingested_at` of the run; `None` without the metadata columns.
    pub ingested_at: Option<String>,
    pub columns: Vec<Column>,
}

pub fn timestamp(at: DateTime<Utc>) -> String {
    at.to_rfc3339_opts(SecondsFormat::Secs, true)
}

/// `_ingested_at` as it is stored: microseconds.
fn exact_timestamp(at: DateTime<Utc>) -> String {
    at.to_rfc3339_opts(SecondsFormat::Micros, true)
}

pub async fn run(plan: Plan) -> Result<Summary> {
    run_from(&plan, sources::open(&plan.source)).await
}

/// [`run`] with the source given as a future, which starts after the target was checked.
async fn run_from(
    plan: &Plan,
    source: impl Future<Output = anyhow::Result<SourceStream>>,
) -> Result<Summary> {
    let started = Utc::now();
    let run_id = uuid::Uuid::new_v4().to_string();
    let target = &plan.target;
    info!(
        run_id = %run_id,
        source = %plan.source.uri(),
        target = %target.raw_path,
        mode = target.mode.as_str(),
        "starting bronze extraction"
    );

    let storage = checked_storage(target).await?;
    let staging = Path::parse(format!("_staging-{run_id}")).map_err(anyhow::Error::from)?;
    let written = tokio::select! {
        result = write_phase(plan, source, &storage, &staging, &run_id, started) => result,
        signal = shutdown_signal() => Err(anyhow!("interrupted by {signal}")),
    };
    let written = match written {
        Ok(done) => done,
        Err(err) => {
            discard_staging(&storage, &staging).await;
            return Err(err.into());
        }
    };
    if let Err(err) = storage.commit(&staging, &written.files, target.mode).await {
        discard_staging(&storage, &staging).await;
        return Err(err.into());
    }

    let summary = summary(target, run_id, started, written);
    run_log::write(plan, &summary).await;
    Ok(summary)
}

/// Opens the target. One LIST checks access to it before the source is read.
async fn checked_storage(target: &TargetPlan) -> anyhow::Result<Storage> {
    let storage = Storage::open(target)?;
    if storage.has_objects().await? && target.mode == WriteMode::ErrorIfExists {
        return Err(anyhow!(
            "{} already holds files (mode: error_if_exists)",
            storage.describe()
        ));
    }
    Ok(storage)
}

fn summary(
    target: &TargetPlan,
    run_id: String,
    started: DateTime<Utc>,
    written: Written,
) -> Summary {
    let finished = Utc::now();
    let bytes = written.files.iter().map(|f| f.bytes).sum::<u64>();
    let seconds = (finished - started).num_milliseconds() as f64 / 1000.0;
    info!(
        rows = written.rows,
        files = written.files.len(),
        bytes,
        seconds,
        "done"
    );
    Summary {
        status: "ok",
        engine: "rust",
        layer: "bronze",
        rows: written.rows,
        target: target.raw_path.clone(),
        files: written.files.into_iter().map(|f| f.relative).collect(),
        started_at: timestamp(started),
        finished_at: timestamp(finished),
        run_id,
        ingested_at: target
            .add_metadata_columns
            .then(|| exact_timestamp(started)),
        columns: columns::of(&written.schema),
    }
}

/// Best effort: a failed run must still report its own error, not the cleanup's.
async fn discard_staging(storage: &Storage, staging: &Path) {
    if let Err(cleanup) = storage.remove_prefix(staging).await {
        warn!(error = %format!("{cleanup:#}"), staging = %staging, "could not remove the staging prefix");
    }
}

/// What the write phase leaves in the staging prefix.
struct Written {
    rows: u64,
    files: Vec<StagedFile>,
    /// Every output column, partition columns included.
    schema: SchemaRef,
}

async fn write_phase(
    plan: &Plan,
    source: impl Future<Output = anyhow::Result<SourceStream>>,
    storage: &Storage,
    staging: &Path,
    run_id: &str,
    started: DateTime<Utc>,
) -> anyhow::Result<Written> {
    let mut source = source.await?;
    for column in &source.columns {
        info!(column = %column.name, source_type = %column.source_type, arrow_type = %column.data_type, "column");
    }

    let source_uri = plan.source.uri();
    let mut metadata = if plan.target.add_metadata_columns {
        Some(MetadataColumns::new(
            &source.schema,
            started.timestamp_micros(),
            source_uri.clone(),
        )?)
    } else {
        None
    };
    let schema = metadata
        .as_ref()
        .map_or_else(|| source.schema.clone(), |m| m.schema().clone());

    let key_values = parquet_key_values(plan, run_id, source_uri, started);
    let props = writer_properties(&plan.target, key_values)?;
    let mut writer = DatasetWriter::new(
        storage,
        staging.clone(),
        run_id.to_string(),
        schema.clone(),
        &plan.target,
        props,
    )?;

    if let Err(err) = copy_batches(&mut source, metadata.as_mut(), &mut writer).await {
        writer.abort().await;
        return Err(err);
    }
    let rows = writer.rows();
    let files = writer
        .finish()
        .await
        .context("finishing the Parquet files")?;
    Ok(Written {
        rows,
        files,
        schema,
    })
}

/// Footer metadata that ties every file to its run and source.
fn parquet_key_values(
    plan: &Plan,
    run_id: &str,
    source_uri: String,
    started: DateTime<Utc>,
) -> Vec<KeyValue> {
    let relation = match &plan.source.relation {
        Relation::Table { raw, .. } => format!("table:{raw}"),
        Relation::Query(_) => "query".to_string(),
    };
    vec![
        KeyValue::new("bronze.run_id".into(), run_id.to_string()),
        KeyValue::new("bronze.source".into(), source_uri),
        KeyValue::new("bronze.relation".into(), relation),
        KeyValue::new("bronze.ingested_at".into(), timestamp(started)),
    ]
}

async fn copy_batches(
    source: &mut sources::SourceStream,
    mut metadata: Option<&mut MetadataColumns>,
    writer: &mut DatasetWriter<'_>,
) -> anyhow::Result<()> {
    let mut progress = ProgressLog::new();
    while let Some(batch) = source.next().await? {
        let batch = match metadata.as_deref_mut() {
            Some(m) => m.apply(&batch)?,
            None => batch,
        };
        writer.write(&batch).await?;
        progress.maybe_report(writer);
    }
    Ok(())
}

/// Logs a `progress` line at most every 10 seconds.
struct ProgressLog {
    clock: Instant,
    last_report: Instant,
}

impl ProgressLog {
    fn new() -> Self {
        Self {
            clock: Instant::now(),
            last_report: Instant::now(),
        }
    }

    fn maybe_report(&mut self, writer: &DatasetWriter<'_>) {
        if self.last_report.elapsed().as_secs() < 10 {
            return;
        }
        self.last_report = Instant::now();
        let rate = writer.rows() as f64 / self.clock.elapsed().as_secs_f64().max(0.001);
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a non-negative rate for a log line; `as` saturates"
        )]
        let rows_per_sec = rate as u64;
        info!(
            rows = writer.rows(),
            files = writer.files_started(),
            rows_per_sec,
            "progress"
        );
    }
}

/// Resolves on SIGTERM (Kubernetes pod deletion) or SIGINT (Ctrl-C).
async fn shutdown_signal() -> &'static str {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        let Ok(mut term) = signal(SignalKind::terminate()) else {
            return std::future::pending().await;
        };
        tokio::select! {
            _ = term.recv() => "SIGTERM",
            _ = tokio::signal::ctrl_c() => "SIGINT",
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
        "Ctrl-C"
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::job::from_yaml;
    use crate::plan::build_with_env;
    use arrow_array::cast::AsArray;
    use arrow_array::types::TimestampMicrosecondType;
    use arrow_array::{ArrayRef, Decimal128Array, Int64Array, RecordBatch, StringArray};
    use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
    use std::sync::Arc;

    #[test]
    fn summary_serializes_like_the_spec() {
        let summary = Summary {
            status: "ok",
            engine: "rust",
            layer: "bronze",
            rows: 3,
            target: "s3://lake/bronze/x".into(),
            files: vec!["part-00000-u.parquet".into()],
            started_at: "2025-08-30T22:17:32Z".into(),
            finished_at: "2025-08-30T22:17:35Z".into(),
            run_id: "u".into(),
            ingested_at: Some("2025-08-30T22:17:32.123456Z".into()),
            columns: vec![Column {
                name: "id".into(),
                kind: "bigint".into(),
            }],
        };
        assert_eq!(
            serde_json::to_string(&summary).unwrap(),
            r#"{"status":"ok","engine":"rust","layer":"bronze","rows":3,"target":"s3://lake/bronze/x","files":["part-00000-u.parquet"],"started_at":"2025-08-30T22:17:32Z","finished_at":"2025-08-30T22:17:35Z","run_id":"u","ingested_at":"2025-08-30T22:17:32.123456Z","columns":[{"name":"id","type":"bigint"}]}"#
        );
    }

    #[test]
    fn timestamps_are_utc_seconds() {
        let at = DateTime::from_timestamp(1_756_592_252, 123_456_789).unwrap();
        assert_eq!(timestamp(at), "2025-08-30T22:17:32Z");
        assert_eq!(exact_timestamp(at), "2025-08-30T22:17:32.123456Z");
    }

    /// A run into `folder` whose source holds one row.
    async fn run_one_row(folder: &std::path::Path, target: &str) -> (Plan, Summary) {
        let lake = folder.display();
        let text = format!(
            "version: 1\nsource: {{type: postgres, host: h, database: d, user: u, query: SELECT 1}}\n\
             target: {{path: '{lake}/t', {target}}}\nrun_log: {{path: '{lake}/_runs/t'}}\n"
        );
        let plan = build_with_env(from_yaml(&text).unwrap(), |_| None).unwrap();
        let id: ArrayRef = Arc::new(Int64Array::from(vec![1]));
        let email: ArrayRef = Arc::new(StringArray::from(vec!["ana@x.com"]));
        let amount = Decimal128Array::from(vec![1234])
            .with_precision_and_scale(12, 2)
            .unwrap();
        let batch = RecordBatch::try_from_iter([
            ("id", id),
            ("email", email),
            ("amount", Arc::new(amount) as ArrayRef),
        ])
        .unwrap();
        let summary = run_from(&plan, async { Ok(SourceStream::in_memory(batch)) })
            .await
            .unwrap();
        (plan, summary)
    }

    fn read(path: &std::path::Path) -> RecordBatch {
        let file = std::fs::File::open(path).unwrap();
        let mut reader = ParquetRecordBatchReaderBuilder::try_new(file)
            .unwrap()
            .build()
            .unwrap();
        reader.next().unwrap().unwrap()
    }

    #[tokio::test]
    async fn the_summary_describes_the_file_that_was_written() {
        let folder = tempfile::tempdir().unwrap();
        let (_, summary) = run_one_row(folder.path(), "mode: overwrite").await;
        assert_eq!(
            summary.files,
            [format!("part-00000-{}.parquet", summary.run_id)]
        );
        let batch = read(&folder.path().join("t").join(&summary.files[0]));
        assert_eq!(summary.columns, columns::of(&batch.schema()));
        let kinds: Vec<&str> = summary.columns.iter().map(|c| c.kind.as_str()).collect();
        assert_eq!(
            kinds,
            ["bigint", "string", "decimal(12,2)", "timestamp", "string"]
        );
        let stamp = batch
            .column_by_name("_ingested_at")
            .unwrap()
            .as_primitive::<TimestampMicrosecondType>()
            .value(0);
        let stored = exact_timestamp(DateTime::from_timestamp_micros(stamp).unwrap());
        assert_eq!(summary.ingested_at, Some(stored));
    }

    #[tokio::test]
    async fn the_record_holds_the_job_and_the_result_but_no_row_value() {
        let folder = tempfile::tempdir().unwrap();
        let target = "partition_by: [email], add_metadata_columns: false";
        let (plan, summary) = run_one_row(folder.path(), target).await;
        assert!(summary.files[0].starts_with("email=ana"));
        assert!(summary.columns.iter().any(|c| c.name == "email"));
        assert_eq!(summary.ingested_at, None);
        let record = folder
            .path()
            .join(format!("_runs/t/{}.json", summary.run_id));
        let text = std::fs::read_to_string(record).unwrap();
        assert!(!text.contains("ana"), "{text}");
        let record: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(record["job"], plan.document);
        let mut line = serde_json::to_value(&summary).unwrap();
        line.as_object_mut().unwrap().remove("files");
        assert_eq!(record["result"], line);
    }

    #[tokio::test]
    async fn a_record_that_cannot_be_written_does_not_fail_the_run() {
        let folder = tempfile::tempdir().unwrap();
        std::fs::write(folder.path().join("_runs"), "a file, not a folder").unwrap();
        let (_, summary) = run_one_row(folder.path(), "mode: overwrite").await;
        assert!(folder.path().join("t").join(&summary.files[0]).exists());
    }
}
