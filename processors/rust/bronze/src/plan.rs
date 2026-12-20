//! Validation: turn a parsed [`Job`] into a [`Plan`] with every default resolved.
//!
//! Everything here runs before any I/O against the source or the target, so every error is
//! an [`Error::InvalidJob`] (exit code 2). The only outside input is the environment: the
//! database password comes from the variable named by `source.password_env`.

use std::path::{Component, PathBuf};

use crate::error::{Error, Result};
use crate::job::{
    CompressionCodec, Job, PostgresProtocol, RustOptions, SourceType, TlsMode, WriteMode,
};

pub const DEFAULT_FETCH_SIZE: usize = 10_000;
pub const DEFAULT_BATCH_MAX_BYTES: usize = 64 * MIB;
pub const DEFAULT_PREFETCH_BATCHES: usize = 2;
pub const DEFAULT_CONNECT_TIMEOUT_SECS: u64 = 30;
pub const DEFAULT_MYSQL_NET_WRITE_TIMEOUT_SECS: u64 = 3600;
pub const DEFAULT_ROW_GROUP_SIZE: usize = 131_072;
pub const DEFAULT_ROW_GROUP_MAX_BYTES: usize = 128 * MIB;
pub const DEFAULT_MAX_BYTES_PER_FILE: u64 = 512 * MIB as u64;
pub const DEFAULT_MAX_OPEN_FILES: usize = 32;
pub const DEFAULT_MAX_BUFFERED_BYTES: usize = 512 * MIB;
pub const DEFAULT_S3_PART_SIZE: usize = 10 * MIB;
pub const DEFAULT_S3_CONCURRENCY: usize = 4;
pub const DEFAULT_S3_REGION: &str = "us-east-1";
/// S3 CopyObject (used to move staged files into place) is limited to 5 GiB per object.
pub const MAX_S3_FILE_BYTES: u64 = 4 * GIB;
pub const MIN_S3_PART_SIZE: usize = 5 * MIB;
const MIB: usize = 1024 * 1024;
const GIB: u64 = 1024 * 1024 * 1024;

/// A secret that never shows up in `Debug` output or logs.
#[derive(Clone)]
pub struct Secret(String);

impl Secret {
    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl std::fmt::Debug for Secret {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Secret(***)")
    }
}

/// What to read: a table or a query.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Relation {
    /// `[schema.]table`, as written in the job (`raw`) and split into its parts.
    Table {
        raw: String,
        schema: Option<String>,
        name: String,
    },
    /// A query, with trailing whitespace and semicolons removed.
    Query(String),
}

#[derive(Debug, Clone)]
pub struct SourcePlan {
    pub kind: SourceType,
    pub host: String,
    pub port: u16,
    pub database: String,
    pub user: String,
    pub password: Option<Secret>,
    pub relation: Relation,
    /// Rows per Arrow record batch (and per round trip for the cursor protocol).
    pub batch_size: usize,
    /// A batch is cut early once its raw values exceed this many bytes.
    pub batch_max_bytes: usize,
    /// Batches decoded ahead of the writer (pipelining depth).
    pub prefetch_batches: usize,
    pub connect_timeout_secs: u64,
    pub tls: TlsMode,
    pub tls_ca_file: Option<PathBuf>,
    pub postgres_protocol: PostgresProtocol,
    /// `None`: unconstrained `numeric` becomes a string. `Some(s)`: `decimal(38, s)`.
    pub unconstrained_numeric_scale: Option<i8>,
    pub tinyint1_as_boolean: bool,
    pub mysql_net_write_timeout_secs: u64,
}

impl SourcePlan {
    /// The `_source` metadata value: `<type>://<host>:<port>/<database>/<table|query>`.
    pub fn uri(&self) -> String {
        let what = match &self.relation {
            Relation::Table { raw, .. } => raw.as_str(),
            Relation::Query(_) => "query",
        };
        format!(
            "{}://{}:{}/{}/{}",
            self.kind.as_str(),
            self.host,
            self.port,
            self.database,
            what
        )
    }
}

/// Where the dataset lives.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Location {
    /// An absolute directory on the local filesystem.
    Local(PathBuf),
    /// `s3://bucket/prefix` (prefix without leading or trailing `/`, never empty).
    S3 { bucket: String, prefix: String },
}

#[derive(Debug, Clone)]
pub struct S3Plan {
    pub endpoint_url: Option<String>,
    /// `None`: take `AWS_REGION` / `AWS_DEFAULT_REGION`, else us-east-1.
    pub region: Option<String>,
    /// `None`: take `AWS_ALLOW_HTTP`, else false.
    pub allow_http: Option<bool>,
    pub virtual_hosted_style: bool,
    pub part_size: usize,
    pub concurrency: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Compression {
    Snappy,
    Zstd(i32),
    Gzip(u32),
    None,
}

#[derive(Debug, Clone)]
pub struct TargetPlan {
    /// `target.path` exactly as written in the job (echoed in the result line).
    pub raw_path: String,
    pub location: Location,
    pub mode: WriteMode,
    pub compression: Compression,
    pub partition_by: Vec<String>,
    pub keep_partition_columns: bool,
    pub add_metadata_columns: bool,
    pub s3: S3Plan,
    pub row_group_size: usize,
    pub row_group_max_bytes: usize,
    pub max_rows_per_file: Option<u64>,
    pub max_bytes_per_file: u64,
    pub max_open_files: usize,
    pub max_buffered_bytes: usize,
}

#[derive(Debug, Clone)]
pub struct Plan {
    pub source: SourcePlan,
    pub target: TargetPlan,
}

/// Validate a job, reading the password from the environment.
pub fn build(job: Job) -> Result<Plan> {
    build_with_env(job, |name| std::env::var(name).ok())
}

/// Validate a job with an injectable environment lookup (used by the unit tests).
pub fn build_with_env(job: Job, env: impl Fn(&str) -> Option<String>) -> Result<Plan> {
    if job.version != 1 {
        return Err(Error::invalid(format!(
            "version: unsupported value {}, this processor implements version 1",
            job.version
        )));
    }
    let opts = job
        .engine_options
        .and_then(|options| options.rust)
        .unwrap_or_default();

    let source = build_source(&job.source, &opts, &env)?;
    let target = build_target(&job.target, &opts)?;
    Ok(Plan { source, target })
}

fn build_source(
    spec: &crate::job::SourceSpec,
    opts: &RustOptions,
    env: &impl Fn(&str) -> Option<String>,
) -> Result<SourcePlan> {
    let host = non_empty(&spec.host, "source.host")?;
    let database = non_empty(&spec.database, "source.database")?;
    let user = non_empty(&spec.user, "source.user")?;
    let port = match spec.port {
        Some(0) => return Err(Error::invalid("source.port: must be between 1 and 65535")),
        Some(port) => port,
        None => spec.kind.default_port(),
    };

    let password = match &spec.password_env {
        None => None,
        Some(name) => {
            let name = non_empty(name, "source.password_env")?;
            if !name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
                return Err(Error::invalid(format!(
                    "source.password_env: {name:?} is not a valid environment variable name (it must be the NAME of the variable, not the password)"
                )));
            }
            match env(&name) {
                Some(value) => Some(Secret(value)),
                None => {
                    return Err(Error::invalid(format!(
                        "source.password_env: environment variable {name} is not set"
                    )));
                }
            }
        }
    };

    let relation = match (&spec.table, &spec.query) {
        (Some(_), Some(_)) => {
            return Err(Error::invalid(
                "source: set exactly one of `table` and `query`, not both",
            ));
        }
        (None, None) => {
            return Err(Error::invalid(
                "source: set exactly one of `table` and `query`",
            ));
        }
        (Some(table), None) => parse_table(table)?,
        (None, Some(query)) => {
            let query = query
                .trim()
                .trim_end_matches(|c: char| c == ';' || c.is_whitespace());
            if query.is_empty() {
                return Err(Error::invalid("source.query: must not be empty"));
            }
            Relation::Query(query.to_string())
        }
    };

    let fetch_size = positive(spec.fetch_size, "source.fetch_size")?;
    let batch_size = positive(opts.batch_size, "engine_options.rust.batch_size")?
        .or(fetch_size)
        .unwrap_or(DEFAULT_FETCH_SIZE as u64);
    if batch_size > i32::MAX as u64 {
        return Err(Error::invalid(
            "engine_options.rust.batch_size / source.fetch_size: at most 2147483647",
        ));
    }

    let tls = opts.tls.unwrap_or_default();
    let tls_ca_file = match &opts.tls_ca_file {
        None => None,
        Some(_) if tls != TlsMode::VerifyFull => {
            return Err(Error::invalid(
                "engine_options.rust.tls_ca_file: only used with tls: verify-full",
            ));
        }
        Some(path) => Some(PathBuf::from(non_empty(
            path,
            "engine_options.rust.tls_ca_file",
        )?)),
    };

    let only_for = |set: bool, key: &str, kind: SourceType| -> Result<()> {
        if set && spec.kind != kind {
            Err(Error::invalid(format!(
                "engine_options.rust.{key}: only applies to {} sources",
                kind.as_str()
            )))
        } else {
            Ok(())
        }
    };
    only_for(
        opts.postgres_protocol.is_some(),
        "postgres_protocol",
        SourceType::Postgres,
    )?;
    only_for(
        opts.unconstrained_numeric_scale.is_some(),
        "unconstrained_numeric_scale",
        SourceType::Postgres,
    )?;
    only_for(
        opts.tinyint1_as_boolean.is_some(),
        "tinyint1_as_boolean",
        SourceType::Mysql,
    )?;
    only_for(
        opts.mysql_net_write_timeout_secs.is_some(),
        "mysql_net_write_timeout_secs",
        SourceType::Mysql,
    )?;

    let unconstrained_numeric_scale = match opts.unconstrained_numeric_scale {
        None => None,
        Some(scale @ 0..=38) => Some(scale as i8),
        Some(_) => {
            return Err(Error::invalid(
                "engine_options.rust.unconstrained_numeric_scale: must be between 0 and 38",
            ));
        }
    };

    Ok(SourcePlan {
        kind: spec.kind,
        host,
        port,
        database,
        user,
        password,
        relation,
        batch_size: batch_size as usize,
        batch_max_bytes: positive(opts.batch_max_bytes, "engine_options.rust.batch_max_bytes")?
            .map_or(DEFAULT_BATCH_MAX_BYTES, |v| v as usize),
        prefetch_batches: positive(
            opts.prefetch_batches,
            "engine_options.rust.prefetch_batches",
        )?
        .map_or(DEFAULT_PREFETCH_BATCHES, |v| v.min(64) as usize),
        connect_timeout_secs: positive(
            opts.connect_timeout_secs,
            "engine_options.rust.connect_timeout_secs",
        )?
        .unwrap_or(DEFAULT_CONNECT_TIMEOUT_SECS),
        tls,
        tls_ca_file,
        postgres_protocol: opts.postgres_protocol.unwrap_or_default(),
        unconstrained_numeric_scale,
        tinyint1_as_boolean: opts.tinyint1_as_boolean.unwrap_or(true),
        mysql_net_write_timeout_secs: positive(
            opts.mysql_net_write_timeout_secs,
            "engine_options.rust.mysql_net_write_timeout_secs",
        )?
        .unwrap_or(DEFAULT_MYSQL_NET_WRITE_TIMEOUT_SECS),
    })
}

fn build_target(spec: &crate::job::TargetSpec, opts: &RustOptions) -> Result<TargetPlan> {
    let location = parse_location(&spec.path)?;
    let is_s3 = matches!(location, Location::S3 { .. });

    let codec = spec.compression.unwrap_or_default();
    let compression = match (codec, opts.compression_level) {
        (CompressionCodec::Snappy, None) => Compression::Snappy,
        (CompressionCodec::None, None) => Compression::None,
        (CompressionCodec::Zstd, None) => Compression::Zstd(1),
        (CompressionCodec::Zstd, Some(level @ 1..=22)) => Compression::Zstd(level as i32),
        (CompressionCodec::Gzip, None) => Compression::Gzip(6),
        (CompressionCodec::Gzip, Some(level @ 0..=9)) => Compression::Gzip(level as u32),
        (CompressionCodec::Zstd, Some(_)) => {
            return Err(Error::invalid(
                "engine_options.rust.compression_level: zstd levels are 1..=22",
            ));
        }
        (CompressionCodec::Gzip, Some(_)) => {
            return Err(Error::invalid(
                "engine_options.rust.compression_level: gzip levels are 0..=9",
            ));
        }
        (_, Some(_)) => {
            return Err(Error::invalid(
                "engine_options.rust.compression_level: only applies to zstd and gzip",
            ));
        }
    };

    let partition_by = spec.partition_by.clone().unwrap_or_default();
    for (index, column) in partition_by.iter().enumerate() {
        if column.is_empty() {
            return Err(Error::invalid(format!(
                "target.partition_by[{index}]: column name must not be empty"
            )));
        }
        if partition_by[..index].contains(column) {
            return Err(Error::invalid(format!(
                "target.partition_by: column {column:?} is listed twice"
            )));
        }
    }
    if opts.keep_partition_columns.is_some() && partition_by.is_empty() {
        return Err(Error::invalid(
            "engine_options.rust.keep_partition_columns: only applies with target.partition_by",
        ));
    }

    let s3_spec = spec.s3.clone().unwrap_or_default();
    if let Some(endpoint) = &s3_spec.endpoint_url {
        let parsed = url::Url::parse(endpoint).map_err(|err| {
            Error::invalid(format!(
                "target.s3.endpoint_url: {endpoint:?} is not a URL ({err})"
            ))
        })?;
        if !matches!(parsed.scheme(), "http" | "https") {
            return Err(Error::invalid(
                "target.s3.endpoint_url: must start with http:// or https://",
            ));
        }
    }
    if let Some(region) = &s3_spec.region {
        non_empty(region, "target.s3.region")?;
    }

    let part_size = positive(opts.s3_part_size, "engine_options.rust.s3_part_size")?
        .map_or(DEFAULT_S3_PART_SIZE, |v| v as usize);
    if part_size < MIN_S3_PART_SIZE {
        return Err(Error::invalid(
            "engine_options.rust.s3_part_size: S3 requires at least 5 MiB (5242880)",
        ));
    }
    let concurrency = positive(opts.s3_concurrency, "engine_options.rust.s3_concurrency")?
        .map_or(DEFAULT_S3_CONCURRENCY, |v| v as usize);
    if concurrency > 64 {
        return Err(Error::invalid(
            "engine_options.rust.s3_concurrency: at most 64",
        ));
    }

    let max_bytes_per_file = positive(
        opts.max_bytes_per_file,
        "engine_options.rust.max_bytes_per_file",
    )?
    .unwrap_or(DEFAULT_MAX_BYTES_PER_FILE);
    if is_s3 && max_bytes_per_file > MAX_S3_FILE_BYTES {
        return Err(Error::invalid(
            "engine_options.rust.max_bytes_per_file: at most 4 GiB on S3 (staged files are moved with CopyObject, limited to 5 GiB)",
        ));
    }

    Ok(TargetPlan {
        raw_path: spec.path.clone(),
        location,
        mode: spec.mode.unwrap_or_default(),
        compression,
        partition_by,
        keep_partition_columns: opts.keep_partition_columns.unwrap_or(false),
        add_metadata_columns: spec.add_metadata_columns.unwrap_or(true),
        s3: S3Plan {
            endpoint_url: s3_spec.endpoint_url,
            region: s3_spec.region,
            allow_http: s3_spec.allow_http,
            virtual_hosted_style: opts.s3_virtual_hosted_style.unwrap_or(false),
            part_size,
            concurrency,
        },
        row_group_size: positive(opts.row_group_size, "engine_options.rust.row_group_size")?
            .map_or(DEFAULT_ROW_GROUP_SIZE, |v| v as usize),
        row_group_max_bytes: positive(
            opts.row_group_max_bytes,
            "engine_options.rust.row_group_max_bytes",
        )?
        .map_or(DEFAULT_ROW_GROUP_MAX_BYTES, |v| v as usize),
        max_rows_per_file: positive(
            opts.max_rows_per_file,
            "engine_options.rust.max_rows_per_file",
        )?,
        max_bytes_per_file,
        max_open_files: positive(opts.max_open_files, "engine_options.rust.max_open_files")?
            .map_or(DEFAULT_MAX_OPEN_FILES, |v| v as usize),
        max_buffered_bytes: positive(
            opts.max_buffered_bytes,
            "engine_options.rust.max_buffered_bytes",
        )?
        .map_or(DEFAULT_MAX_BUFFERED_BYTES, |v| v as usize),
    })
}

/// `[schema.]table`. Each part is matched exactly (it is quoted when the query is built).
pub fn parse_table(table: &str) -> Result<Relation> {
    let raw = table.trim();
    let parts: Vec<&str> = raw.split('.').collect();
    let valid = |part: &&str| !part.trim().is_empty() && !part.contains('\0');
    let (schema, name) = match parts.as_slice() {
        [name] if valid(name) => (None, name.to_string()),
        [schema, name] if valid(schema) && valid(name) => {
            (Some(schema.to_string()), name.to_string())
        }
        _ => {
            return Err(Error::invalid(format!(
                "source.table: {table:?} must be `table` or `schema.table`"
            )));
        }
    };
    Ok(Relation::Table {
        raw: raw.to_string(),
        schema,
        name,
    })
}

/// A local path, a `file://` URI or `s3://bucket/prefix`.
pub fn parse_location(path: &str) -> Result<Location> {
    let path = path.trim();
    if path.is_empty() {
        return Err(Error::invalid("target.path: must not be empty"));
    }

    if let Some(rest) = path.strip_prefix("s3://") {
        let (bucket, prefix) = rest.split_once('/').unwrap_or((rest, ""));
        if bucket.is_empty() || bucket.contains(char::is_whitespace) {
            return Err(Error::invalid(format!(
                "target.path: {path:?} has no valid bucket (expected s3://bucket/prefix)"
            )));
        }
        let prefix = prefix.trim_matches('/');
        if prefix.is_empty() {
            return Err(Error::invalid(format!(
                "target.path: {path:?} must include a prefix below the bucket (s3://bucket/prefix); writing to a bucket root is refused"
            )));
        }
        object_store::path::Path::parse(prefix).map_err(|err| {
            Error::invalid(format!(
                "target.path: {path:?} is not a valid object prefix ({err})"
            ))
        })?;
        return Ok(Location::S3 {
            bucket: bucket.to_string(),
            prefix: prefix.to_string(),
        });
    }

    let local = if path.starts_with("file:") {
        let url = url::Url::parse(path).map_err(|err| {
            Error::invalid(format!(
                "target.path: {path:?} is not a valid file URI ({err})"
            ))
        })?;
        url.to_file_path().map_err(|_| {
            Error::invalid(format!(
                "target.path: {path:?} must be an absolute file URI such as file:///data/lake/x"
            ))
        })?
    } else if let Some((scheme, _)) = path.split_once("://") {
        return Err(Error::invalid(format!(
            "target.path: scheme {scheme}:// is not supported (use a local path, file:// or s3://)"
        )));
    } else {
        let p = PathBuf::from(path);
        if p.is_absolute() {
            p
        } else {
            std::env::current_dir()
                .map_err(|err| {
                    Error::invalid(format!("target.path: cannot resolve {path:?} ({err})"))
                })?
                .join(p)
        }
    };

    let normalized = normalize(&local);
    if normalized.parent().is_none() {
        return Err(Error::invalid(format!(
            "target.path: {path:?} is a filesystem root; refusing to manage a dataset there"
        )));
    }
    Ok(Location::Local(normalized))
}

/// Lexically normalize `.` and `..` (the path may not exist yet).
fn normalize(path: &std::path::Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

fn non_empty(value: &str, key: &str) -> Result<String> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        Err(Error::invalid(format!("{key}: must not be empty")))
    } else {
        Ok(trimmed.to_string())
    }
}

fn positive(value: Option<u64>, key: &str) -> Result<Option<u64>> {
    match value {
        Some(0) => Err(Error::invalid(format!("{key}: must be greater than 0"))),
        other => Ok(other),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::job::from_yaml;

    fn job(extra_source: &str, target: &str, engine: &str) -> Job {
        let text = format!(
            "version: 1\nsource: {{type: postgres, host: db, database: app, user: reader{extra_source}}}\ntarget: {target}\n{engine}"
        );
        from_yaml(&text).unwrap()
    }

    fn plan(extra_source: &str, target: &str, engine: &str) -> Result<Plan> {
        build_with_env(job(extra_source, target, engine), |name| {
            (name == "PW").then(|| "s3cret".to_string())
        })
    }

    fn err(extra_source: &str, target: &str, engine: &str) -> String {
        let e = plan(extra_source, target, engine).unwrap_err();
        assert_eq!(e.exit_code(), 2);
        e.to_string()
    }

    const T: &str = "{path: /data/out}";

    #[test]
    fn defaults_are_applied() {
        let p = plan(", table: public.orders", T, "").unwrap();
        assert_eq!(p.source.port, 5432);
        assert_eq!(p.source.batch_size, DEFAULT_FETCH_SIZE);
        assert!(p.source.password.is_none());
        assert_eq!(p.target.mode, WriteMode::Overwrite);
        assert_eq!(p.target.compression, Compression::Snappy);
        assert!(p.target.add_metadata_columns);
        assert!(p.target.partition_by.is_empty());
        assert_eq!(p.target.location, Location::Local("/data/out".into()));
        assert_eq!(p.source.uri(), "postgres://db:5432/app/public.orders");
        assert_eq!(p.source.postgres_protocol, PostgresProtocol::Copy);
    }

    #[test]
    fn version_must_be_1() {
        let mut j = job(", table: t", T, "");
        j.version = 2;
        assert_eq!(build_with_env(j, |_| None).unwrap_err().exit_code(), 2);
    }

    #[test]
    fn exactly_one_of_table_and_query() {
        assert!(err("", T, "").contains("exactly one"));
        assert!(err(", table: t, query: SELECT 1", T, "").contains("not both"));
        assert!(err(", query: ' ; '", T, "").contains("source.query"));
    }

    #[test]
    fn query_trailing_semicolons_are_removed_and_uri_says_query() {
        let p = plan(", query: 'SELECT 1 ;; '", T, "").unwrap();
        assert_eq!(p.source.relation, Relation::Query("SELECT 1".into()));
        assert_eq!(p.source.uri(), "postgres://db:5432/app/query");
    }

    #[test]
    fn table_names_are_split() {
        assert_eq!(
            parse_table("public.orders").unwrap(),
            Relation::Table {
                raw: "public.orders".into(),
                schema: Some("public".into()),
                name: "orders".into()
            }
        );
        assert!(matches!(
            parse_table("orders").unwrap(),
            Relation::Table { schema: None, .. }
        ));
        for bad in ["", "a.b.c", ".t", "s."] {
            assert!(parse_table(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn password_comes_from_the_named_env_var() {
        let p = plan(", table: t, password_env: PW", T, "").unwrap();
        assert_eq!(p.source.password.unwrap().expose(), "s3cret");
        assert!(err(", table: t, password_env: MISSING", T, "").contains("MISSING is not set"));
        assert!(err(", table: t, password_env: 'my password'", T, "").contains("NAME"));
    }

    #[test]
    fn secrets_are_redacted_in_debug() {
        let p = plan(", table: t, password_env: PW", T, "").unwrap();
        assert!(!format!("{p:?}").contains("s3cret"));
    }

    #[test]
    fn numeric_limits() {
        assert!(err(", table: t, port: 0", T, "").contains("source.port"));
        assert!(err(", table: t, fetch_size: 0", T, "").contains("fetch_size"));
        let p = plan(", table: t, fetch_size: 500", T, "").unwrap();
        assert_eq!(p.source.batch_size, 500);
        let p = plan(
            ", table: t, fetch_size: 500",
            T,
            "engine_options: {rust: {batch_size: 7}}",
        )
        .unwrap();
        assert_eq!(p.source.batch_size, 7);
        assert!(
            err(
                ", table: t",
                T,
                "engine_options: {rust: {row_group_size: 0}}"
            )
            .contains("row_group_size")
        );
    }

    #[test]
    fn locations() {
        assert_eq!(
            parse_location("s3://lake/bronze/sales/orders/").unwrap(),
            Location::S3 {
                bucket: "lake".into(),
                prefix: "bronze/sales/orders".into()
            }
        );
        assert_eq!(
            parse_location("file:///data/lake/x").unwrap(),
            Location::Local("/data/lake/x".into())
        );
        assert_eq!(
            parse_location("/data/./lake/../x").unwrap(),
            Location::Local("/data/x".into())
        );
        assert!(
            matches!(parse_location("relative/dir").unwrap(), Location::Local(p) if p.is_absolute())
        );
        for bad in [
            "",
            "s3://",
            "s3://bucket",
            "s3://bucket/",
            "s3:///prefix",
            "gs://b/p",
            "/",
            "file://host/x",
            "s3://b/a//c",
        ] {
            let e = parse_location(bad);
            assert!(e.is_err(), "{bad} should be rejected");
        }
    }

    #[test]
    fn compression_levels() {
        let p = plan(
            ", table: t",
            "{path: /x/y, compression: zstd}",
            "engine_options: {rust: {compression_level: 9}}",
        )
        .unwrap();
        assert_eq!(p.target.compression, Compression::Zstd(9));
        assert!(
            err(
                ", table: t",
                "{path: /x/y, compression: zstd}",
                "engine_options: {rust: {compression_level: 23}}"
            )
            .contains("1..=22")
        );
        assert!(
            err(
                ", table: t",
                "{path: /x/y}",
                "engine_options: {rust: {compression_level: 3}}"
            )
            .contains("only applies")
        );
        let p = plan(", table: t", "{path: /x/y, compression: none}", "").unwrap();
        assert_eq!(p.target.compression, Compression::None);
    }

    #[test]
    fn partition_by_rules() {
        assert!(err(", table: t", "{path: /x/y, partition_by: [a, a]}", "").contains("twice"));
        assert!(err(", table: t", "{path: /x/y, partition_by: ['']}", "").contains("empty"));
        assert!(
            err(
                ", table: t",
                T,
                "engine_options: {rust: {keep_partition_columns: true}}"
            )
            .contains("partition_by")
        );
    }

    #[test]
    fn source_specific_options_are_checked() {
        assert!(
            err(
                ", table: t",
                T,
                "engine_options: {rust: {tinyint1_as_boolean: false}}"
            )
            .contains("mysql")
        );
        assert!(
            err(
                ", table: t",
                T,
                "engine_options: {rust: {unconstrained_numeric_scale: 39}}"
            )
            .contains("38")
        );
        let p = plan(
            ", table: t",
            T,
            "engine_options: {rust: {unconstrained_numeric_scale: 6, postgres_protocol: cursor}}",
        )
        .unwrap();
        assert_eq!(p.source.unconstrained_numeric_scale, Some(6));
        assert_eq!(p.source.postgres_protocol, PostgresProtocol::Cursor);
    }

    #[test]
    fn tls_options() {
        assert!(
            err(
                ", table: t",
                T,
                "engine_options: {rust: {tls_ca_file: /ca.pem}}"
            )
            .contains("verify-full")
        );
        let p = plan(
            ", table: t",
            T,
            "engine_options: {rust: {tls: verify-full, tls_ca_file: /ca.pem}}",
        )
        .unwrap();
        assert_eq!(p.source.tls, TlsMode::VerifyFull);
    }

    #[test]
    fn s3_options() {
        assert!(
            err(
                ", table: t",
                "{path: 's3://b/p', s3: {endpoint_url: 'minio:9000'}}",
                ""
            )
            .contains("endpoint_url")
        );
        assert!(
            err(
                ", table: t",
                "{path: 's3://b/p'}",
                "engine_options: {rust: {s3_part_size: 1024}}"
            )
            .contains("5 MiB")
        );
        assert!(
            err(
                ", table: t",
                "{path: 's3://b/p'}",
                "engine_options: {rust: {max_bytes_per_file: 10000000000}}"
            )
            .contains("4 GiB")
        );
        let p = plan(
            ", table: t",
            "{path: 's3://b/p', s3: {endpoint_url: 'http://localhost:9000', allow_http: true}}",
            "",
        )
        .unwrap();
        assert_eq!(p.target.s3.allow_http, Some(true));
    }
}
