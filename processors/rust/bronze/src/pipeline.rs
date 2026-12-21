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
use chrono::{DateTime, SecondsFormat, Utc};
use object_store::path::Path;
use parquet::file::metadata::KeyValue;
use serde::Serialize;
use tracing::{info, warn};

use crate::error::{Error, Result};
use crate::job::WriteMode;
use crate::metadata::MetadataColumns;
use crate::plan::{Plan, Relation};
use crate::sources;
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
}

pub fn timestamp(at: DateTime<Utc>) -> String {
    at.to_rfc3339_opts(SecondsFormat::Secs, true)
}

pub async fn run(plan: Plan) -> Result<Summary> {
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

    let storage = Storage::open(target).map_err(Error::Runtime)?;
    // One LIST: checks access to the target before the source is read.
    let has_objects = storage.has_objects().await.map_err(Error::Runtime)?;
    if has_objects && target.mode == WriteMode::ErrorIfExists {
        return Err(anyhow!(
            "{} already holds files (mode: error_if_exists)",
            storage.describe()
        )
        .into());
    }

    let staging = Path::parse(format!("_staging-{run_id}")).map_err(anyhow::Error::from)?;
    let written = tokio::select! {
        result = write_phase(&plan, &storage, &staging, &run_id, started) => result,
        signal = shutdown_signal() => Err(anyhow!("interrupted by {signal}")),
    };
    let (rows, files) = match written {
        Ok(done) => done,
        Err(err) => {
            discard_staging(&storage, &staging).await;
            return Err(err.into());
        }
    };
    if let Err(err) = storage.commit(&staging, &files, target.mode).await {
        discard_staging(&storage, &staging).await;
        return Err(err.into());
    }

    let finished = Utc::now();
    let seconds = (finished - started).num_milliseconds() as f64 / 1000.0;
    info!(
        rows,
        files = files.len(),
        bytes = files.iter().map(|f| f.bytes).sum::<u64>(),
        seconds,
        "done"
    );
    Ok(Summary {
        status: "ok",
        engine: "rust",
        layer: "bronze",
        rows,
        target: target.raw_path.clone(),
        files: files.into_iter().map(|f| f.relative).collect(),
        started_at: timestamp(started),
        finished_at: timestamp(finished),
    })
}

/// Best effort: a failed run must still report its own error, not the cleanup's.
async fn discard_staging(storage: &Storage, staging: &Path) {
    if let Err(cleanup) = storage.remove_prefix(staging).await {
        warn!(error = %format!("{cleanup:#}"), staging = %staging, "could not remove the staging prefix");
    }
}

async fn write_phase(
    plan: &Plan,
    storage: &Storage,
    staging: &Path,
    run_id: &str,
    started: DateTime<Utc>,
) -> anyhow::Result<(u64, Vec<StagedFile>)> {
    let mut source = sources::open(&plan.source).await?;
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
        schema,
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
    Ok((rows, files))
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
        };
        assert_eq!(
            serde_json::to_string(&summary).unwrap(),
            r#"{"status":"ok","engine":"rust","layer":"bronze","rows":3,"target":"s3://lake/bronze/x","files":["part-00000-u.parquet"],"started_at":"2025-08-30T22:17:32Z","finished_at":"2025-08-30T22:17:35Z"}"#
        );
    }

    #[test]
    fn timestamps_are_utc_seconds() {
        let at = DateTime::from_timestamp(1_756_592_252, 123_456_789).unwrap();
        assert_eq!(timestamp(at), "2025-08-30T22:17:32Z");
    }
}
