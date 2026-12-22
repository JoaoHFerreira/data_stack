//! # rust-bronze
//!
//! Bronze-layer processor of the data stack: reads a table or a query from `PostgreSQL` or
//! `MySQL` and writes it as Parquet to a local directory or S3, following
//! `processors/BRONZE_JOB_SPEC.md` (v1). Airflow only starts the container; this binary is
//! the compute.
//!
//! Module map:
//!
//! | module | role |
//! |--------|------|
//! | [`cli`] | command line, logging, exit codes, result line |
//! | [`job`] | the job file as written (serde, strict) |
//! | [`plan`] | validation and defaults (exit code 2 errors) |
//! | [`sources`] | PostgreSQL / MySQL readers, type mapping to Arrow |
//! | [`metadata`] | `_ingested_at` / `_source` columns |
//! | [`partition`] | hive-style `partition_by` |
//! | [`writer`] | Parquet files, rollover, row groups, memory budget |
//! | [`storage`] | local / S3 via object_store, staging and commit |
//! | [`columns`] | column names and types of the result line |
//! | [`run_log`] | the record of a run (`run_log.path`) |
//! | [`pipeline`] | one run end to end |

pub mod cli;
pub mod columns;
pub mod decimal;
pub mod error;
pub mod job;
pub mod metadata;
pub mod partition;
pub mod pipeline;
pub mod plan;
pub mod run_log;
pub mod sources;
pub mod storage;
pub mod writer;

pub use error::{Error, Result};
pub use pipeline::{Summary, run};
