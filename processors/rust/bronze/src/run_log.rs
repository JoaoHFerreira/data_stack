//! The run record (spec "Run log"): the job and its result, one small file per run.

use serde_json::{Value, json};
use tracing::{info, warn};

use crate::pipeline::Summary;
use crate::plan::{Location, Plan};
use crate::storage::Storage;

/// Best effort: the data is already in place, so a failure here is only a warning.
pub async fn write(plan: &Plan, summary: &Summary) {
    let Some(folder) = &plan.run_log else {
        return;
    };
    let name = format!("{}.json", summary.run_id);
    match try_write(plan, folder, &name, summary).await {
        Ok(()) => info!(file = %name, "run record written"),
        Err(err) => warn!(error = %format!("{err:#}"), "the run record could not be written"),
    }
}

async fn try_write(
    plan: &Plan,
    folder: &Location,
    name: &str,
    summary: &Summary,
) -> anyhow::Result<()> {
    let text = record(plan, summary)?.to_string();
    Storage::at(folder, &plan.target.s3)?
        .put_text(name, text)
        .await
}

/// `files` stays out: a hive partition folder holds a value of a row, and records are kept.
fn record(plan: &Plan, summary: &Summary) -> anyhow::Result<Value> {
    let mut result = serde_json::to_value(summary)?;
    if let Some(line) = result.as_object_mut() {
        line.remove("files");
    }
    Ok(json!({"job": plan.document, "result": result}))
}
