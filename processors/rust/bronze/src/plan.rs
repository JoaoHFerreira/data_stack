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
/// S3 `CopyObject` (used to move staged files into place) is limited to 5 GiB per object.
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
    /// Folder of the run records (`run_log.path`), on the same storage as the target.
    pub run_log: Option<Location>,
    /// The job as it was given, for the run record.
    pub document: serde_json::Value,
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
    let run_log = job
        .run_log
        .map(|spec| build_run_log(&spec.path, &target.location))
        .transpose()?;
    Ok(Plan {
        source,
        target,
        run_log,
        document: job.document,
    })
}

fn build_run_log(path: &str, target: &Location) -> Result<Location> {
    let location = parse_location(path, "run_log.path")?;
    let inside = match (&location, target) {
        (Location::Local(folder), Location::Local(target)) => folder.starts_with(target),
        (
            Location::S3 { bucket, prefix },
            Location::S3 {
                bucket: target_bucket,
                prefix: target_prefix,
            },
        ) => {
            bucket == target_bucket
                && format!("{prefix}/").starts_with(&format!("{target_prefix}/"))
        }
        _ => {
            return Err(Error::invalid(
                "run_log.path: must be on the same storage as target.path (both s3:// or both local)",
            ));
        }
    };
    if inside {
        return Err(Error::invalid(
            "run_log.path: must be outside target.path, where overwrite would delete it",
        ));
    }
    Ok(location)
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
    let password = spec
        .password_env
        .as_deref()
        .map(|name| password_from_env(name, env))
        .transpose()?;
    let relation = parse_relation(spec)?;
    let batch_size = resolve_batch_size(spec, opts)?;
    let tls = opts.tls.unwrap_or_default();
    let tls_ca_file = resolve_tls_ca_file(opts, tls)?;
    check_source_specific_options(spec.kind, opts)?;
    let unconstrained_numeric_scale = resolve_unconstrained_numeric_scale(opts)?;

    Ok(SourcePlan {
        kind: spec.kind,
        host,
        port,
        database,
        user,
        password,
        relation,
        batch_size,
        batch_max_bytes: positive_usize(
            opts.batch_max_bytes,
            "engine_options.rust.batch_max_bytes",
        )?
        .unwrap_or(DEFAULT_BATCH_MAX_BYTES),
        prefetch_batches: positive_usize(
            opts.prefetch_batches,
            "engine_options.rust.prefetch_batches",
        )?
        .map_or(DEFAULT_PREFETCH_BATCHES, |v| v.min(64)),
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

fn password_from_env(name: &str, env: &impl Fn(&str) -> Option<String>) -> Result<Secret> {
    let name = non_empty(name, "source.password_env")?;
    if !name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
        return Err(Error::invalid(format!(
            "source.password_env: {name:?} is not a valid environment variable name (it must be the NAME of the variable, not the password)"
        )));
    }
    env(&name).map(Secret).ok_or_else(|| {
        Error::invalid(format!(
            "source.password_env: environment variable {name} is not set"
        ))
    })
}

fn parse_relation(spec: &crate::job::SourceSpec) -> Result<Relation> {
    match (&spec.table, &spec.query) {
        (Some(_), Some(_)) => Err(Error::invalid(
            "source: set exactly one of `table` and `query`, not both",
        )),
        (None, None) => Err(Error::invalid(
            "source: set exactly one of `table` and `query`",
        )),
        (Some(table), None) => parse_table(table),
        (None, Some(query)) => parse_query(query),
    }
}

fn parse_query(query: &str) -> Result<Relation> {
    let query = query
        .trim()
        .trim_end_matches(|c: char| c == ';' || c.is_whitespace());
    if query.is_empty() {
        return Err(Error::invalid("source.query: must not be empty"));
    }
    Ok(Relation::Query(query.to_string()))
}

/// `engine_options.rust.batch_size` wins over `source.fetch_size`; both are capped at
/// `i32::MAX` because the cursor protocol sends the row count as an `int4`.
fn resolve_batch_size(spec: &crate::job::SourceSpec, opts: &RustOptions) -> Result<usize> {
    let fetch_size = positive(spec.fetch_size, "source.fetch_size")?;
    let batch_size = positive(opts.batch_size, "engine_options.rust.batch_size")?
        .or(fetch_size)
        .unwrap_or(DEFAULT_FETCH_SIZE as u64);
    i32::try_from(batch_size)
        .ok()
        .and_then(|size| usize::try_from(size).ok())
        .ok_or_else(|| {
            Error::invalid("engine_options.rust.batch_size / source.fetch_size: at most 2147483647")
        })
}

fn resolve_tls_ca_file(opts: &RustOptions, tls: TlsMode) -> Result<Option<PathBuf>> {
    let Some(path) = &opts.tls_ca_file else {
        return Ok(None);
    };
    if tls != TlsMode::VerifyFull {
        return Err(Error::invalid(
            "engine_options.rust.tls_ca_file: only used with tls: verify-full",
        ));
    }
    non_empty(path, "engine_options.rust.tls_ca_file").map(|path| Some(PathBuf::from(path)))
}

fn check_source_specific_options(kind: SourceType, opts: &RustOptions) -> Result<()> {
    let options = [
        (
            opts.postgres_protocol.is_some(),
            "postgres_protocol",
            SourceType::Postgres,
        ),
        (
            opts.unconstrained_numeric_scale.is_some(),
            "unconstrained_numeric_scale",
            SourceType::Postgres,
        ),
        (
            opts.tinyint1_as_boolean.is_some(),
            "tinyint1_as_boolean",
            SourceType::Mysql,
        ),
        (
            opts.mysql_net_write_timeout_secs.is_some(),
            "mysql_net_write_timeout_secs",
            SourceType::Mysql,
        ),
    ];
    match options
        .into_iter()
        .find(|&(set, _, applies_to)| set && kind != applies_to)
    {
        Some((_, key, applies_to)) => Err(Error::invalid(format!(
            "engine_options.rust.{key}: only applies to {} sources",
            applies_to.as_str()
        ))),
        None => Ok(()),
    }
}

fn resolve_unconstrained_numeric_scale(opts: &RustOptions) -> Result<Option<i8>> {
    let Some(scale) = opts.unconstrained_numeric_scale else {
        return Ok(None);
    };
    i8::try_from(scale)
        .ok()
        .filter(|scale| (0..=38).contains(scale))
        .map(Some)
        .ok_or_else(|| {
            Error::invalid(
                "engine_options.rust.unconstrained_numeric_scale: must be between 0 and 38",
            )
        })
}

fn build_target(spec: &crate::job::TargetSpec, opts: &RustOptions) -> Result<TargetPlan> {
    let location = parse_location(&spec.path, "target.path")?;
    let is_s3 = matches!(location, Location::S3 { .. });
    let compression = resolve_compression(spec.compression.unwrap_or_default(), opts)?;
    let partition_by = spec.partition_by.clone().unwrap_or_default();
    check_partition_by(&partition_by, opts)?;
    let s3 = build_s3(spec.s3.clone().unwrap_or_default(), opts)?;
    let max_bytes_per_file = resolve_max_bytes_per_file(opts, is_s3)?;

    Ok(TargetPlan {
        raw_path: spec.path.clone(),
        location,
        mode: spec.mode.unwrap_or_default(),
        compression,
        partition_by,
        keep_partition_columns: opts.keep_partition_columns.unwrap_or(false),
        add_metadata_columns: spec.add_metadata_columns.unwrap_or(true),
        s3,
        row_group_size: positive_usize(opts.row_group_size, "engine_options.rust.row_group_size")?
            .unwrap_or(DEFAULT_ROW_GROUP_SIZE),
        row_group_max_bytes: positive_usize(
            opts.row_group_max_bytes,
            "engine_options.rust.row_group_max_bytes",
        )?
        .unwrap_or(DEFAULT_ROW_GROUP_MAX_BYTES),
        max_rows_per_file: positive(
            opts.max_rows_per_file,
            "engine_options.rust.max_rows_per_file",
        )?,
        max_bytes_per_file,
        max_open_files: positive_usize(opts.max_open_files, "engine_options.rust.max_open_files")?
            .unwrap_or(DEFAULT_MAX_OPEN_FILES),
        max_buffered_bytes: positive_usize(
            opts.max_buffered_bytes,
            "engine_options.rust.max_buffered_bytes",
        )?
        .unwrap_or(DEFAULT_MAX_BUFFERED_BYTES),
    })
}

fn resolve_compression(codec: CompressionCodec, opts: &RustOptions) -> Result<Compression> {
    let level = opts.compression_level;
    let zstd_level = level.and_then(|level| i32::try_from(level).ok());
    let gzip_level = level.and_then(|level| u32::try_from(level).ok());
    match (codec, level) {
        (CompressionCodec::Snappy, None) => Ok(Compression::Snappy),
        (CompressionCodec::None, None) => Ok(Compression::None),
        (CompressionCodec::Zstd, None) => Ok(Compression::Zstd(1)),
        (CompressionCodec::Gzip, None) => Ok(Compression::Gzip(6)),
        (CompressionCodec::Zstd, Some(_)) => zstd_level
            .filter(|level| (1..=22).contains(level))
            .map(Compression::Zstd)
            .ok_or_else(|| {
                Error::invalid("engine_options.rust.compression_level: zstd levels are 1..=22")
            }),
        (CompressionCodec::Gzip, Some(_)) => gzip_level
            .filter(|level| *level <= 9)
            .map(Compression::Gzip)
            .ok_or_else(|| {
                Error::invalid("engine_options.rust.compression_level: gzip levels are 0..=9")
            }),
        (_, Some(_)) => Err(Error::invalid(
            "engine_options.rust.compression_level: only applies to zstd and gzip",
        )),
    }
}

fn check_partition_by(partition_by: &[String], opts: &RustOptions) -> Result<()> {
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
    Ok(())
}

fn build_s3(s3_spec: crate::job::S3Spec, opts: &RustOptions) -> Result<S3Plan> {
    if let Some(endpoint) = &s3_spec.endpoint_url {
        check_endpoint_url(endpoint)?;
    }
    if let Some(region) = &s3_spec.region {
        non_empty(region, "target.s3.region")?;
    }
    let part_size = positive_usize(opts.s3_part_size, "engine_options.rust.s3_part_size")?
        .unwrap_or(DEFAULT_S3_PART_SIZE);
    if part_size < MIN_S3_PART_SIZE {
        return Err(Error::invalid(
            "engine_options.rust.s3_part_size: S3 requires at least 5 MiB (5242880)",
        ));
    }
    let concurrency = positive_usize(opts.s3_concurrency, "engine_options.rust.s3_concurrency")?
        .unwrap_or(DEFAULT_S3_CONCURRENCY);
    if concurrency > 64 {
        return Err(Error::invalid(
            "engine_options.rust.s3_concurrency: at most 64",
        ));
    }
    Ok(S3Plan {
        endpoint_url: s3_spec.endpoint_url,
        region: s3_spec.region,
        allow_http: s3_spec.allow_http,
        virtual_hosted_style: opts.s3_virtual_hosted_style.unwrap_or(false),
        part_size,
        concurrency,
    })
}

fn check_endpoint_url(endpoint: &str) -> Result<()> {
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
    Ok(())
}

fn resolve_max_bytes_per_file(opts: &RustOptions, is_s3: bool) -> Result<u64> {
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
    Ok(max_bytes_per_file)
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

/// A local path, a `file://` URI or `s3://bucket/prefix`; `key` names it in errors.
pub fn parse_location(path: &str, key: &str) -> Result<Location> {
    let path = path.trim();
    if path.is_empty() {
        return Err(Error::invalid(format!("{key}: must not be empty")));
    }
    if let Some(rest) = path.strip_prefix("s3://") {
        return parse_s3_location(path, rest, key);
    }
    let local = resolve_local_path(path, key)?;
    let normalized = normalize(&local);
    if normalized.parent().is_none() {
        return Err(Error::invalid(format!(
            "{key}: {path:?} is a filesystem root; refusing to manage a dataset there"
        )));
    }
    Ok(Location::Local(normalized))
}

/// `rest` is `path` without its `s3://` scheme.
fn parse_s3_location(path: &str, rest: &str, key: &str) -> Result<Location> {
    let (bucket, prefix) = rest.split_once('/').unwrap_or((rest, ""));
    if bucket.is_empty() || bucket.contains(char::is_whitespace) {
        return Err(Error::invalid(format!(
            "{key}: {path:?} has no valid bucket (expected s3://bucket/prefix)"
        )));
    }
    let prefix = prefix.trim_matches('/');
    if prefix.is_empty() {
        return Err(Error::invalid(format!(
            "{key}: {path:?} must include a prefix below the bucket (s3://bucket/prefix); writing to a bucket root is refused"
        )));
    }
    object_store::path::Path::parse(prefix).map_err(|err| {
        Error::invalid(format!(
            "{key}: {path:?} is not a valid object prefix ({err})"
        ))
    })?;
    Ok(Location::S3 {
        bucket: bucket.to_string(),
        prefix: prefix.to_string(),
    })
}

/// A `file:` URI or a plain path, made absolute against the current directory.
fn resolve_local_path(path: &str, key: &str) -> Result<PathBuf> {
    if path.starts_with("file:") {
        let url = url::Url::parse(path).map_err(|err| {
            Error::invalid(format!("{key}: {path:?} is not a valid file URI ({err})"))
        })?;
        return url.to_file_path().map_err(|()| {
            Error::invalid(format!(
                "{key}: {path:?} must be an absolute file URI such as file:///data/lake/x"
            ))
        });
    }
    if let Some((scheme, _)) = path.split_once("://") {
        return Err(Error::invalid(format!(
            "{key}: scheme {scheme}:// is not supported (use a local path, file:// or s3://)"
        )));
    }
    let relative_or_absolute = PathBuf::from(path);
    if relative_or_absolute.is_absolute() {
        return Ok(relative_or_absolute);
    }
    std::env::current_dir()
        .map(|cwd| cwd.join(relative_or_absolute))
        .map_err(|err| Error::invalid(format!("{key}: cannot resolve {path:?} ({err})")))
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

/// [`positive`] as a size; values past `usize::MAX` (32-bit targets only) saturate.
fn positive_usize(value: Option<u64>, key: &str) -> Result<Option<usize>> {
    Ok(positive(value, key)?.map(|value| usize::try_from(value).unwrap_or(usize::MAX)))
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
        assert_eq!(p.target.partition_by, Vec::<String>::new());
        assert_eq!(p.target.location, Location::Local("/data/out".into()));
        assert_eq!(p.source.uri(), "postgres://db:5432/app/public.orders");
        assert_eq!(p.source.postgres_protocol, PostgresProtocol::Copy);
    }

    #[test]
    fn run_log_is_a_folder_like_the_target() {
        let target = "{path: 's3://lake/bronze/orders'}";
        let run_log = |path: &str| {
            plan(
                ", table: t",
                target,
                &format!("run_log: {{path: '{path}'}}\n"),
            )
        };
        assert!(plan(", table: t", target, "").unwrap().run_log.is_none());
        assert_eq!(
            run_log("s3://logs/_runs/orders/").unwrap().run_log,
            Some(Location::S3 {
                bucket: "logs".into(),
                prefix: "_runs/orders".into()
            })
        );
        assert!(run_log("s3://lake/bronze/orders_runs").is_ok());
        for (path, message) in [
            ("", "run_log.path: must not be empty"),
            ("s3://lake", "run_log.path"),
            ("/data/_runs", "must be on the same storage"),
            ("s3://lake/bronze/orders", "must be outside target.path"),
            (
                "s3://lake/bronze/orders/_runs",
                "must be outside target.path",
            ),
        ] {
            let e = run_log(path).unwrap_err();
            assert_eq!(e.exit_code(), 2);
            assert!(e.to_string().contains(message), "{path}: {e}");
        }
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
            parse_location("s3://lake/bronze/sales/orders/", "target.path").unwrap(),
            Location::S3 {
                bucket: "lake".into(),
                prefix: "bronze/sales/orders".into()
            }
        );
        assert_eq!(
            parse_location("file:///data/lake/x", "target.path").unwrap(),
            Location::Local("/data/lake/x".into())
        );
        assert_eq!(
            parse_location("/data/./lake/../x", "target.path").unwrap(),
            Location::Local("/data/x".into())
        );
        assert!(
            matches!(parse_location("relative/dir", "target.path").unwrap(), Location::Local(p) if p.is_absolute())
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
            let e = parse_location(bad, "target.path");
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
