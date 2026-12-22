//! Silver-layer processor (`SILVER_JOB_SPEC.md` v1): curate one bronze Parquet dataset into
//! a silver Parquet dataset on local disk or S3. See README.md and AGENTS.md.

#[macro_use]
pub mod error;
pub mod cast;
pub mod cli;
pub mod columns;
pub mod job;
pub mod naming;
pub mod pipeline;
pub mod plan;
pub mod reader;
pub mod results;
pub mod run_log;
pub mod sql;
pub mod storage;
pub mod types;
pub mod writer;
