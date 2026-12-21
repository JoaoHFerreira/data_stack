//! Command line: `rust-bronze --job <file>` or `rust-bronze --job-json '<json>'`.
//!
//! Logs go to stderr (`RUST_LOG` sets the level, `LOG_FORMAT=json` switches to JSON lines);
//! on success the last stdout line is the result JSON. Exit codes: 0 ok, 1 runtime failure,
//! 2 invalid job (including CLI usage errors).

use std::io::IsTerminal;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{ArgGroup, Parser};
use tracing::{error, info};
use tracing_subscriber::EnvFilter;

use crate::error::{Error, Result};
use crate::{job, pipeline, plan};

#[derive(Debug, Parser)]
#[command(
    name = "rust-bronze",
    version,
    about = "Bronze processor: stream a PostgreSQL/MySQL table or query into Parquet (local disk or S3).",
    after_help = "Exit codes: 0 success, 1 runtime failure, 2 invalid job.\nLogs: stderr (RUST_LOG=debug for more, LOG_FORMAT=json for JSON lines). Result: last stdout line."
)]
#[command(group(ArgGroup::new("input").required(true).args(["job", "job_json"])))]
pub struct Cli {
    /// Job file (YAML; JSON if the name ends in .json).
    #[arg(long, value_name = "PATH")]
    pub job: Option<PathBuf>,

    /// The job as inline JSON.
    #[arg(long = "job-json", value_name = "JSON")]
    pub job_json: Option<String>,
}

/// Read and validate the job named on the command line.
pub fn load_plan(cli: &Cli) -> Result<plan::Plan> {
    let job = match (&cli.job, &cli.job_json) {
        (Some(path), None) => {
            let text = std::fs::read_to_string(path).map_err(|err| {
                Error::invalid(format!("cannot read job file {}: {err}", path.display()))
            })?;
            if path
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
            {
                job::from_json(&text)?
            } else {
                job::from_yaml(&text)?
            }
        }
        (None, Some(json)) => job::from_json(json)?,
        _ => return Err(Error::invalid("pass exactly one of --job and --job-json")),
    };
    plan::build(job)
}

fn init_logging() {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let json = std::env::var("LOG_FORMAT").is_ok_and(|v| v.eq_ignore_ascii_case("json"));
    let builder = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr)
        .with_target(false);
    if json {
        builder.json().with_current_span(false).init();
    } else {
        builder.with_ansi(std::io::stderr().is_terminal()).init();
    }
}

pub fn main() -> ExitCode {
    let cli = match Cli::try_parse() {
        Ok(cli) => cli,
        Err(err) => {
            // --help / --version print to stdout and exit 0; usage errors exit 2.
            let _ = err.print();
            return ExitCode::from(u8::try_from(err.exit_code().clamp(0, 255)).unwrap_or(2));
        }
    };
    init_logging();
    crate::sources::tls::install_crypto_provider();

    let plan = match load_plan(&cli) {
        Ok(plan) => plan,
        Err(err) => {
            error!(exit_code = err.exit_code(), "{err}");
            return err.to_exit_code();
        }
    };

    let runtime = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(err) => {
            error!("cannot start the async runtime: {err}");
            return ExitCode::from(1);
        }
    };
    let outcome = runtime.block_on(pipeline::run(plan));
    // Do not wait for lingering connection tasks.
    runtime.shutdown_background();
    match outcome {
        Ok(summary) => {
            info!("success");
            match serde_json::to_string(&summary) {
                Ok(line) => {
                    println!("{line}");
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    error!("cannot serialize the result: {err}");
                    ExitCode::from(1)
                }
            }
        }
        Err(err) => {
            error!(exit_code = err.exit_code(), "{err}");
            err.to_exit_code()
        }
    }
}
