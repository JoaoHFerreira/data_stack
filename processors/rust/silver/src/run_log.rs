//! The record `run_log` keeps of one run (`SILVER_JOB_SPEC.md`, "Run log"): the job and its
//! result line.

use serde_json::{Map, Value, json};
use tracing::{info, warn};

use crate::error::Result;
use crate::job::{Job, Location};
use crate::storage::Storage;

/// The error text of any other outcome comes from a library, and can quote a row.
const RECORDED_STATUSES: [&str; 2] = ["ok", "failed"];

/// Best effort: the run has its outcome, so a failure here is only a warning.
pub async fn write(job: &Job, line: &Map<String, Value>) {
    let Some(folder) = &job.run_log else {
        return;
    };
    let text = |key: &str| line.get(key).and_then(Value::as_str).unwrap_or_default();
    if !RECORDED_STATUSES.contains(&text("status")) {
        return;
    }
    let name = format!("{}.json", text("run_id"));
    match try_write(job, folder, &name, line).await {
        Ok(()) => info!("run record: {}/{name}", folder.uri()),
        Err(err) => warn!("the run record could not be written: {err}"),
    }
}

async fn try_write(
    job: &Job,
    folder: &Location,
    name: &str,
    line: &Map<String, Value>,
) -> Result<()> {
    let text = json!({"job": job.document, "result": without_files(line)}).to_string();
    Storage::open(folder, &job.target.s3)?
        .put(name, text.into_bytes())
        .await
}

/// A hive partition folder holds a value of a row, and records are kept.
fn without_files(line: &Map<String, Value>) -> Map<String, Value> {
    let mut line = line.clone();
    line.remove("files");
    if let Some(quarantine) = line.get_mut("quarantine").and_then(Value::as_object_mut) {
        quarantine.remove("files");
    }
    line
}
