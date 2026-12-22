//! The job file, exactly as written by the user (bronze job spec v1).
//!
//! Every struct here uses `deny_unknown_fields`, so a typo anywhere is an error (exit 2).
//! The only exception is [`EngineOptions`]: entries of other engines (`spark`, `duckdb`, ...)
//! are ignored, and only `rust` is validated (strictly) by [`RustOptions`].
//!
//! Optional fields are `Option<T>` so that an explicit YAML `null` (or an empty value such as
//! `partition_by:`) means "use the default" instead of failing. Defaults and cross-field
//! rules live in [`crate::plan`].

use serde::Deserialize;

use crate::error::{Error, Result};

/// Root of the job file.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Job {
    pub version: u32,
    pub source: SourceSpec,
    pub target: TargetSpec,
    pub engine_options: Option<EngineOptions>,
    pub run_log: Option<RunLogSpec>,
    /// The job as it was given, for the run record.
    #[serde(skip)]
    pub document: serde_json::Value,
}

/// `run_log:` section: where the record of each run goes.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunLogSpec {
    pub path: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SourceType {
    Postgres,
    Mysql,
}

impl SourceType {
    pub fn as_str(self) -> &'static str {
        match self {
            SourceType::Postgres => "postgres",
            SourceType::Mysql => "mysql",
        }
    }

    pub fn default_port(self) -> u16 {
        match self {
            SourceType::Postgres => 5432,
            SourceType::Mysql => 3306,
        }
    }
}

/// `source:` section.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceSpec {
    #[serde(rename = "type")]
    pub kind: SourceType,
    pub host: String,
    pub port: Option<u16>,
    pub database: String,
    pub user: String,
    pub password_env: Option<String>,
    pub table: Option<String>,
    pub query: Option<String>,
    pub fetch_size: Option<u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WriteMode {
    #[default]
    Overwrite,
    Append,
    ErrorIfExists,
}

impl WriteMode {
    pub fn as_str(self) -> &'static str {
        match self {
            WriteMode::Overwrite => "overwrite",
            WriteMode::Append => "append",
            WriteMode::ErrorIfExists => "error_if_exists",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CompressionCodec {
    #[default]
    Snappy,
    Zstd,
    Gzip,
    None,
}

/// `target:` section.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TargetSpec {
    pub path: String,
    pub mode: Option<WriteMode>,
    pub compression: Option<CompressionCodec>,
    pub partition_by: Option<Vec<String>>,
    pub add_metadata_columns: Option<bool>,
    pub s3: Option<S3Spec>,
}

/// `target.s3:` section (only read for `s3://` paths).
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct S3Spec {
    pub endpoint_url: Option<String>,
    pub region: Option<String>,
    pub allow_http: Option<bool>,
}

/// `engine_options:` section. Unknown keys are other engines' entries and are ignored.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct EngineOptions {
    pub rust: Option<RustOptions>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum PostgresProtocol {
    /// `COPY (query) TO STDOUT (FORMAT binary)`: fastest.
    #[default]
    Copy,
    /// A portal (server-side cursor) fetched `batch_size` rows at a time: works where COPY
    /// is not available (some PostgreSQL-compatible databases and proxies).
    Cursor,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum TlsMode {
    /// Plain TCP.
    #[default]
    Disable,
    /// TLS without certificate verification (encryption only), like libpq `sslmode=require`.
    Require,
    /// TLS, the certificate must chain to `tls_ca_file` (or the system roots) and match the host.
    VerifyFull,
}

/// `engine_options.rust:` section: tuning that only this engine understands.
/// See the README ("`engine_options.rust` reference") for every key.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RustOptions {
    // reading
    pub batch_size: Option<u64>,
    pub batch_max_bytes: Option<u64>,
    pub prefetch_batches: Option<u64>,
    pub connect_timeout_secs: Option<u64>,
    pub tls: Option<TlsMode>,
    pub tls_ca_file: Option<String>,
    // postgres only
    pub postgres_protocol: Option<PostgresProtocol>,
    pub unconstrained_numeric_scale: Option<i64>,
    // mysql only
    pub tinyint1_as_boolean: Option<bool>,
    pub mysql_net_write_timeout_secs: Option<u64>,
    // writing
    pub row_group_size: Option<u64>,
    pub row_group_max_bytes: Option<u64>,
    pub max_rows_per_file: Option<u64>,
    pub max_bytes_per_file: Option<u64>,
    pub compression_level: Option<i64>,
    pub max_open_files: Option<u64>,
    pub max_buffered_bytes: Option<u64>,
    pub keep_partition_columns: Option<bool>,
    // s3
    pub s3_part_size: Option<u64>,
    pub s3_concurrency: Option<u64>,
    pub s3_virtual_hosted_style: Option<bool>,
}

/// Parse a job from YAML text (JSON is accepted too: it is a subset of YAML for this schema).
pub fn from_yaml(text: &str) -> Result<Job> {
    let deserializer = serde_yaml_ng::Deserializer::from_str(text);
    let mut job: Job = serde_path_to_error::deserialize(deserializer)
        .map_err(|err| describe(err.path(), err.inner()))?;
    job.document = serde_yaml_ng::from_str(text).map_err(|err| Error::invalid(err.to_string()))?;
    Ok(job)
}

/// Parse a job from JSON text (`--job-json`, or a `--job` file ending in `.json`).
pub fn from_json(text: &str) -> Result<Job> {
    let mut deserializer = serde_json::Deserializer::from_str(text);
    let mut job: Job = serde_path_to_error::deserialize(&mut deserializer)
        .map_err(|err| describe(err.path(), err.inner()))?;
    deserializer
        .end()
        .map_err(|err| Error::invalid(format!("trailing characters after the job JSON: {err}")))?;
    job.document = serde_json::from_str(text).map_err(|err| Error::invalid(err.to_string()))?;
    Ok(job)
}

fn describe(path: &serde_path_to_error::Path, err: &dyn std::fmt::Display) -> Error {
    let path = path.to_string();
    if path.is_empty() || path == "." {
        Error::invalid(err.to_string())
    } else {
        Error::invalid(format!("{path}: {err}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MINIMAL: &str = "
version: 1
source: {type: postgres, host: db, database: app, user: reader, table: public.orders}
target: {path: /tmp/out}
";

    #[test]
    fn parses_a_minimal_yaml_job() {
        let job = from_yaml(MINIMAL).unwrap();
        assert_eq!(job.version, 1);
        assert_eq!(job.source.kind, SourceType::Postgres);
        assert_eq!(job.source.table.as_deref(), Some("public.orders"));
        assert!(job.engine_options.is_none());
    }

    #[test]
    fn unknown_keys_are_rejected_with_their_path() {
        let text = MINIMAL.replace("table:", "tabel:");
        let err = from_yaml(&text).unwrap_err().to_string();
        assert!(err.contains("source"), "{err}");
        assert!(err.contains("unknown field `tabel`"), "{err}");

        let text = format!("{MINIMAL}extra: 1\n");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("unknown field `extra`")
        );

        let text = MINIMAL.replace(
            "target: {path: /tmp/out}",
            "target: {path: /tmp/out, s3: {regoin: x}}",
        );
        let err = from_yaml(&text).unwrap_err().to_string();
        assert!(err.contains("target.s3"), "{err}");
    }

    #[test]
    fn other_engines_options_are_ignored_but_rust_is_strict() {
        let ok = format!(
            "{MINIMAL}engine_options:\n  spark: {{partition_column: id, num_partitions: 8}}\n  duckdb: {{}}\n  future_engine: 3\n  rust: {{batch_size: 5}}\n"
        );
        let job = from_yaml(&ok).unwrap();
        assert_eq!(
            job.engine_options.unwrap().rust.unwrap().batch_size,
            Some(5)
        );

        let bad = format!("{MINIMAL}engine_options:\n  rust: {{batch_sise: 5}}\n");
        let err = from_yaml(&bad).unwrap_err().to_string();
        assert!(err.contains("engine_options.rust"), "{err}");
    }

    #[test]
    fn explicit_nulls_mean_default() {
        let text = format!("{MINIMAL}engine_options:\n");
        assert!(from_yaml(&text).unwrap().engine_options.is_none());
        let text = MINIMAL.replace(
            "{path: /tmp/out}",
            "{path: /tmp/out, partition_by: null, mode: null}",
        );
        let job = from_yaml(&text).unwrap();
        assert!(job.target.partition_by.is_none());
        assert!(job.target.mode.is_none());
    }

    #[test]
    fn the_document_is_the_job_as_given() {
        let yaml = from_yaml(MINIMAL).unwrap();
        assert_eq!(yaml.document["source"]["table"], "public.orders");
        assert_eq!(yaml.document["target"].as_object().unwrap().len(), 1);
        let json = yaml.document.to_string();
        assert_eq!(from_json(&json).unwrap().document, yaml.document);
        let err = from_yaml(&format!("{MINIMAL}document: {{}}\n")).unwrap_err();
        assert!(err.to_string().contains("unknown field `document`"));
    }

    #[test]
    fn enums_reject_unknown_values() {
        let text = MINIMAL.replace("type: postgres", "type: oracle");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("source.type")
        );
        let text = MINIMAL.replace("{path: /tmp/out}", "{path: /tmp/out, mode: upsert}");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("target.mode")
        );
        let text = MINIMAL.replace("{path: /tmp/out}", "{path: /tmp/out, compression: lz4}");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("target.compression")
        );
    }

    #[test]
    fn wrong_types_are_rejected() {
        let text = MINIMAL.replace("host: db", "host: db, port: \"5432\"");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("source.port")
        );
        let text = MINIMAL.replace("host: db", "host: db, port: 70000");
        assert!(from_yaml(&text).is_err());
        let text = MINIMAL.replace("version: 1", "version: one");
        assert!(from_yaml(&text).is_err());
    }

    #[test]
    fn missing_required_fields_are_rejected() {
        let text = MINIMAL.replace("user: reader, ", "");
        assert!(
            from_yaml(&text)
                .unwrap_err()
                .to_string()
                .contains("missing field `user`")
        );
        assert!(
            from_yaml("version: 1\n")
                .unwrap_err()
                .to_string()
                .contains("missing field")
        );
    }

    #[test]
    fn duplicate_keys_are_rejected() {
        let text = format!("{MINIMAL}version: 1\n");
        assert!(from_yaml(&text).is_err());
        let json = r#"{"version": 1, "version": 1}"#;
        assert!(from_json(json).is_err());
    }

    #[test]
    fn json_jobs_parse_and_reject_trailing_garbage() {
        let json = r#"{"version": 1,
            "source": {"type": "mysql", "host": "db", "database": "app", "user": "u", "query": "SELECT 1"},
            "target": {"path": "s3://lake/bronze/x", "mode": "error_if_exists"}}"#;
        let job = from_json(json).unwrap();
        assert_eq!(job.source.kind, SourceType::Mysql);
        assert_eq!(job.target.mode, Some(WriteMode::ErrorIfExists));
        assert!(from_json(&format!("{json} x")).is_err());
        assert!(from_json("[1]").is_err());
    }
}
