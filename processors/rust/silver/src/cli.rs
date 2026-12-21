//! Command line: `rust-silver --job <file>` or `rust-silver --job-json '<json>'`.
//!
//! Logs go to stderr (`RUST_LOG` sets the level, `LOG_FORMAT=json` switches to JSON lines);
//! the last stdout line is always the result JSON. Exit codes: 0 ok, 1 runtime failure or
//! failed quality gate, 2 invalid job (including CLI usage errors).

use std::io::IsTerminal;
use std::path::PathBuf;
use std::process::ExitCode;

use chrono::{DateTime, SecondsFormat, Utc};
use clap::Parser;
use serde_json::{Map, Value, json};
use tracing::{error, info};
use tracing_subscriber::EnvFilter;

use crate::error::{Error, Result};
use crate::job::{self, Job};
use crate::pipeline::{ENGINE, Pipeline};

#[derive(Debug, Parser)]
#[command(
    name = "rust-silver",
    version,
    about = "Silver processor: curate a bronze Parquet dataset into silver (SILVER_JOB_SPEC.md v1), local disk or S3.",
    after_help = "Exit codes: 0 success, 1 runtime failure or failed quality gate, 2 invalid job.\nLogs: stderr (RUST_LOG=debug for more, LOG_FORMAT=json for JSON lines). Result: last stdout line."
)]
pub struct Cli {
    /// Job file (YAML or JSON).
    #[arg(long, value_name = "PATH")]
    pub job: Option<PathBuf>,

    /// The job as inline JSON.
    #[arg(long = "job-json", value_name = "JSON")]
    pub job_json: Option<String>,
}

/// Read and validate the job named on the command line.
pub fn load_job(cli: &Cli) -> Result<Job> {
    match (&cli.job, &cli.job_json) {
        (Some(path), None) => {
            let text = std::fs::read_to_string(path).map_err(|err| {
                Error::invalid(format!("cannot read job file {}: {err}", path.display()))
            })?;
            // YAML is a superset of JSON
            job::from_yaml(&text).map_err(|e| match e {
                Error::Invalid(msg) => Error::Invalid(format!("{}: {msg}", path.display())),
                other => other,
            })
        }
        (None, Some(json)) => job::from_json(json),
        _ => Err(Error::invalid("give exactly one of --job or --job-json")),
    }
}

fn init_logging() {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let json = std::env::var("LOG_FORMAT").is_ok_and(|v| v.eq_ignore_ascii_case("json"));
    let builder = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr)
        .with_target(false);
    let _ = if json {
        builder.json().with_current_span(false).try_init()
    } else {
        builder
            .with_ansi(std::io::stderr().is_terminal())
            .try_init()
    };
}

fn iso(t: DateTime<Utc>) -> String {
    t.to_rfc3339_opts(SecondsFormat::Secs, true)
}

/// Run a job from parsed arguments; returns the exit code and the result line.
pub fn run(cli: &Cli) -> (u8, Map<String, Value>) {
    let started = Utc::now();
    let mut base = Map::new();
    base.insert("engine".into(), json!(ENGINE));
    base.insert("layer".into(), json!("silver"));
    let job = match load_job(cli) {
        Ok(job) => job,
        Err(err) => return failure(err, base),
    };
    base.insert("mode".into(), json!(job.target.mode.as_str()));
    let run_id = uuid::Uuid::new_v4().to_string();
    info!(
        "run {run_id}: {} -> {} ({})",
        job.source.location.uri(),
        job.target.location.uri(),
        job.target.mode.as_str()
    );
    let threads = job.options.target_partitions;
    let mut builder = tokio::runtime::Builder::new_multi_thread();
    builder.enable_all();
    if let Some(n) = threads {
        builder.worker_threads(n);
    }
    let runtime = match builder.build() {
        Ok(r) => r,
        Err(e) => {
            return failure(
                Error::runtime(format!("cannot start the runtime: {e}")),
                base,
            );
        }
    };
    let mut pipeline = Pipeline::new(job, run_id, started);
    let outcome = runtime.block_on(pipeline.run());
    runtime.shutdown_background();
    match outcome {
        Ok(report) => {
            let mut out = Map::new();
            out.insert("status".into(), json!("ok"));
            out.extend(base);
            out.extend(report);
            out.insert("started_at".into(), json!(iso(started)));
            out.insert("finished_at".into(), json!(iso(Utc::now())));
            (0, out)
        }
        Err(err) => failure(err, base),
    }
}

fn failure(err: Error, base: Map<String, Value>) -> (u8, Map<String, Value>) {
    error!("{err}");
    let mut out = Map::new();
    out.insert("status".into(), json!(err.status()));
    out.extend(base);
    out.insert("error".into(), json!(err.to_string()));
    let code = err.exit_code();
    if let Error::Gate { report, .. } = err {
        out.extend(report);
    }
    (code, out)
}

pub fn main() -> ExitCode {
    let cli = match Cli::try_parse() {
        Ok(cli) => cli,
        Err(err) => {
            if !err.use_stderr() {
                // --help / --version
                let _ = err.print();
                return ExitCode::SUCCESS;
            }
            let _ = err.print();
            let line = json!({"status": "invalid", "engine": ENGINE, "layer": "silver",
                              "error": err.kind().to_string()});
            println!("{line}");
            return ExitCode::from(2);
        }
    };
    init_logging();
    let (code, result) = run(&cli);
    println!("{}", Value::Object(result));
    ExitCode::from(code)
}
