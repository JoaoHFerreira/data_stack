//! Parse and validate a silver job (`SILVER_JOB_SPEC.md`) into plain structs.
//!
//! Validation is strict and happens before any I/O: an unknown key, a wrong type or an
//! inconsistent option is [`Error::Invalid`] (exit 2). Checks that need the bronze schema
//! happen in `plan.rs` and are runtime errors (exit 1). Port of `spec.py` of the `DuckDB`
//! and Spark engines, with the same messages where possible.

use std::path::{Component, PathBuf};

use serde_json::{Map, Value};

use crate::error::{Error, Result};
use crate::types::{
    DEFAULT_FALSE, DEFAULT_TRUE, DatePattern, Scalar, SilverType, compile_format, parse_type,
};

pub const ENGINE: &str = "rust";
pub const ENGINES: [&str; 3] = ["duckdb", "spark", "rust"];
pub const ACTIONS: [&str; 4] = ["fail", "quarantine", "drop", "warn"];
pub const CAST_ERROR_ACTIONS: [&str; 4] = ["fail", "quarantine", "drop", "null"];
pub const TARGET_MODES: [&str; 5] = [
    "overwrite",
    "overwrite_partitions",
    "append",
    "merge",
    "error_if_exists",
];
pub const COMPRESSIONS: [&str; 4] = ["snappy", "zstd", "gzip", "none"];
pub const RULE_TYPES: [&str; 6] = [
    "not_null",
    "unique",
    "accepted_values",
    "range",
    "regex",
    "expression",
];
pub const INGESTED_AT: &str = "_ingested_at";
pub const SOURCE_COL: &str = "_source";
pub const LINEAGE: [&str; 2] = [INGESTED_AT, SOURCE_COL];
pub const PROCESSED_AT: &str = "_silver_processed_at";
pub const RECORD_HASH: &str = "_record_hash";
pub const REJECTION_REASON: &str = "_rejection_reason";
pub const AUDIT_COLUMNS: [&str; 4] = [INGESTED_AT, SOURCE_COL, PROCESSED_AT, RECORD_HASH];
pub const HIDDEN_PREFIX: &str = "__s_";

// ------------------------------------------------------------------------ structs

#[derive(Debug, Clone, Default, PartialEq)]
pub struct S3Options {
    pub endpoint_url: Option<String>,
    pub region: Option<String>,
    pub allow_http: bool,
}

/// A dataset location: an absolute local directory or `s3://bucket/prefix`.
#[derive(Debug, Clone, PartialEq)]
pub enum Location {
    Local(PathBuf),
    S3 { bucket: String, prefix: String },
}

impl Location {
    pub fn uri(&self) -> String {
        match self {
            Location::Local(p) => p.display().to_string(),
            Location::S3 { bucket, prefix } if prefix.is_empty() => format!("s3://{bucket}"),
            Location::S3 { bucket, prefix } => format!("s3://{bucket}/{prefix}"),
        }
    }

    fn key(&self) -> (bool, String) {
        match self {
            Location::Local(p) => (false, p.display().to_string()),
            Location::S3 { bucket, prefix } => (true, format!("{bucket}/{prefix}")),
        }
    }

    /// True when `other` is this location or inside it.
    pub fn contains(&self, other: &Location) -> bool {
        let (s3_a, a) = self.key();
        let (s3_b, b) = other.key();
        if s3_a != s3_b {
            return false;
        }
        let a = a.trim_end_matches('/');
        let b = b.trim_end_matches('/');
        b == a || b.starts_with(&format!("{a}/"))
    }
}

#[derive(Debug, Clone)]
pub struct Source {
    pub location: Location,
    pub filter: Option<String>,
    pub s3: S3Options,
}

#[derive(Debug, Clone)]
pub struct CastSpec {
    pub column: String,
    pub silver_type: SilverType,
    pub pattern: Option<DatePattern>,
    pub format: Option<String>,
    pub decimal_separator: char,
    pub thousands_separator: Option<char>,
    pub true_values: Vec<String>,
    pub false_values: Vec<String>,
}

/// `false` | `true` | explicit columns.
#[derive(Debug, Clone, PartialEq, Default)]
pub enum Scope {
    #[default]
    None,
    All,
    Columns(Vec<String>),
}

#[derive(Debug, Clone, Default)]
pub struct Transform {
    pub select: Option<Vec<String>>,
    pub exclude: Vec<String>,
    pub rename: Vec<(String, String)>,
    pub snake_case: bool,
    pub trim: Scope,
    pub empty_to_null: Scope,
    pub null_values: Vec<String>,
    pub lowercase: Vec<String>,
    pub uppercase: Vec<String>,
    pub cast: Vec<CastSpec>,
    pub defaults: Vec<(String, Scalar)>,
    pub filters: Vec<String>,
}

impl Transform {
    pub fn cast_for(&self, column: &str) -> Option<&CastSpec> {
        self.cast.iter().find(|c| c.column == column)
    }
}

#[derive(Debug, Clone)]
pub struct Deduplicate {
    pub keys: Vec<String>,
    pub order_by: Vec<String>,
    pub latest: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum RuleKind {
    NotNull,
    Unique,
    AcceptedValues(Vec<Scalar>),
    Range {
        min: Option<Scalar>,
        max: Option<Scalar>,
        inclusive: bool,
    },
    Regex(String),
    Expression(String),
}

#[derive(Debug, Clone)]
pub struct Rule {
    pub kind: RuleKind,
    pub name: String,
    pub action: String,
    pub columns: Vec<String>,
}

impl Rule {
    pub fn column(&self) -> &str {
        &self.columns[0]
    }
    pub fn type_name(&self) -> &'static str {
        match self.kind {
            RuleKind::NotNull => "not_null",
            RuleKind::Unique => "unique",
            RuleKind::AcceptedValues(_) => "accepted_values",
            RuleKind::Range { .. } => "range",
            RuleKind::Regex(_) => "regex",
            RuleKind::Expression(_) => "expression",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Quarantine {
    pub location: Location,
    pub overwrite: bool,
}

/// `quality.results`: the directory that keeps what the rules found in each run.
#[derive(Debug, Clone)]
pub struct Results {
    pub location: Location,
    /// `None`: every process is its own run.
    pub run_id: Option<String>,
}

#[derive(Debug, Clone)]
pub struct Quality {
    pub on_cast_error: String,
    pub rules: Vec<Rule>,
    pub max_rejected_rows: Option<u64>,
    pub max_rejected_ratio: Option<f64>,
    pub quarantine: Option<Quarantine>,
    pub results: Option<Results>,
}

impl Quality {
    pub fn row_rules(&self) -> Vec<&Rule> {
        self.rules
            .iter()
            .filter(|r| r.kind != RuleKind::Unique)
            .collect()
    }
    pub fn unique_rules(&self) -> Vec<&Rule> {
        self.rules
            .iter()
            .filter(|r| r.kind == RuleKind::Unique)
            .collect()
    }
}

#[derive(Debug, Clone)]
pub struct Audit {
    pub processed_at: bool,
    pub keep_lineage: bool,
    pub record_hash: bool,
    pub record_hash_columns: Option<Vec<String>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Overwrite,
    OverwritePartitions,
    Append,
    Merge,
    ErrorIfExists,
}

impl Mode {
    pub fn as_str(&self) -> &'static str {
        match self {
            Mode::Overwrite => "overwrite",
            Mode::OverwritePartitions => "overwrite_partitions",
            Mode::Append => "append",
            Mode::Merge => "merge",
            Mode::ErrorIfExists => "error_if_exists",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Target {
    pub location: Location,
    pub mode: Mode,
    pub merge_keys: Option<Vec<String>>,
    pub partition_by: Vec<String>,
    pub compression: String,
    pub s3: S3Options,
}

/// `engine_options.rust`.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct RustOptions {
    /// Files read concurrently, and rows processed per batch scale with it.
    pub target_partitions: Option<usize>,
    pub max_rows_per_file: Option<usize>,
    pub row_group_size: Option<usize>,
    pub batch_size: Option<usize>,
}

#[derive(Debug, Clone)]
pub struct Job {
    pub source: Source,
    pub transform: Transform,
    pub deduplicate: Option<Deduplicate>,
    pub quality: Quality,
    pub audit: Audit,
    pub target: Target,
    /// Folder of the run records; uses `target.s3`.
    pub run_log: Option<Location>,
    pub options: RustOptions,
    /// The job as it was given.
    pub document: Value,
}

// ------------------------------------------------------------------------ loading

pub fn from_json(text: &str) -> Result<Job> {
    let raw: Value = serde_json::from_str(text)
        .map_err(|e| Error::invalid(format!("--job-json is not valid JSON: {e}")))?;
    parse_job(&raw)
}

pub fn from_yaml(text: &str) -> Result<Job> {
    let raw: Value =
        serde_yaml_ng::from_str(text).map_err(|e| Error::invalid(format!("invalid YAML: {e}")))?;
    parse_job(&raw)
}

// --------------------------------------------------------------------- primitives

fn join(place: &str, key: &str) -> String {
    if place.is_empty() {
        key.to_string()
    } else {
        format!("{place}.{key}")
    }
}

fn is_null(v: Option<&Value>) -> bool {
    v.is_none_or(Value::is_null)
}

fn mapping(
    value: Option<&Value>,
    place: &str,
    allowed: &[&str],
    required: &[&str],
) -> Result<Map<String, Value>> {
    let map = match value {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(m)) => m.clone(),
        Some(_) => {
            return Err(Error::invalid(format!(
                "{} must be a mapping",
                if place.is_empty() { "the job" } else { place }
            )));
        }
    };
    let mut unknown: Vec<&String> = map
        .keys()
        .filter(|k| !allowed.contains(&k.as_str()))
        .collect();
    unknown.sort();
    if !unknown.is_empty() {
        let names: Vec<&str> = unknown.iter().map(|s| s.as_str()).collect();
        return Err(Error::invalid(format!(
            "{}: unknown key(s) {}; allowed: {}",
            place,
            names.join(", "),
            allowed.join(", ")
        )));
    }
    for key in required {
        if is_null(map.get(*key)) {
            return Err(Error::invalid(format!("{} is required", join(place, key))));
        }
    }
    Ok(map)
}

fn string(value: &Value, place: &str) -> Result<String> {
    match value {
        Value::String(s) if !s.trim().is_empty() => Ok(s.clone()),
        Value::String(_) => Err(Error::invalid(format!("{place} must not be empty"))),
        _ => Err(Error::invalid(format!("{place} must be a string"))),
    }
}

fn opt_string(value: Option<&Value>, place: &str) -> Result<Option<String>> {
    match value {
        None | Some(Value::Null) => Ok(None),
        Some(v) => string(v, place).map(Some),
    }
}

fn boolean(value: Option<&Value>, place: &str, default: bool) -> Result<bool> {
    match value {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Bool(b)) => Ok(*b),
        Some(_) => Err(Error::invalid(format!("{place} must be true or false"))),
    }
}

fn choice(value: Option<&Value>, place: &str, choices: &[&str], default: &str) -> Result<String> {
    match value {
        None | Some(Value::Null) => Ok(default.to_string()),
        Some(Value::String(s)) if choices.contains(&s.as_str()) => Ok(s.clone()),
        Some(other) => Err(Error::invalid(format!(
            "{place} must be one of {}; got {}",
            choices.join(", "),
            other
        ))),
    }
}

fn names(
    value: Option<&Value>,
    place: &str,
    non_empty: bool,
    default: &[&str],
) -> Result<Vec<String>> {
    let items = match value {
        None | Some(Value::Null) => {
            if non_empty {
                return Err(Error::invalid(format!(
                    "{place} is required and must be a non-empty list"
                )));
            }
            return Ok(default
                .iter()
                .map(std::string::ToString::to_string)
                .collect());
        }
        Some(Value::Array(items)) => items,
        Some(_) => {
            return Err(Error::invalid(format!(
                "{place} must be a list of column names"
            )));
        }
    };
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        match item {
            Value::String(s) if !s.is_empty() => out.push(s.clone()),
            _ => {
                return Err(Error::invalid(format!(
                    "{place} must be a list of column names"
                )));
            }
        }
    }
    if non_empty && out.is_empty() {
        return Err(Error::invalid(format!("{place} must not be empty")));
    }
    let mut seen = std::collections::HashSet::new();
    if !out.iter().all(|n| seen.insert(n)) {
        return Err(Error::invalid(format!("{place} lists a column twice")));
    }
    Ok(out)
}

fn scope(value: Option<&Value>, place: &str) -> Result<Scope> {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => Ok(Scope::None),
        Some(Value::Bool(true)) => Ok(Scope::All),
        other => {
            let cols = names(other, place, false, &[])?;
            Ok(if cols.is_empty() {
                Scope::None
            } else {
                Scope::Columns(cols)
            })
        }
    }
}

fn scalar(value: &Value, place: &str) -> Result<Scalar> {
    match value {
        Value::String(s) => Ok(Scalar::Str(s.clone())),
        Value::Bool(b) => Ok(Scalar::Bool(*b)),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(Scalar::Int(i128::from(i)))
            } else if let Some(u) = n.as_u64() {
                Ok(Scalar::Int(i128::from(u)))
            } else {
                Ok(Scalar::Float(n.as_f64().unwrap_or(f64::NAN)))
            }
        }
        _ => Err(Error::invalid(format!(
            "{place} must be a string, number or boolean"
        ))),
    }
}

fn count(value: Option<&Value>, place: &str, minimum: u64) -> Result<Option<u64>> {
    match value {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(n)) if n.as_u64().is_some_and(|v| v >= minimum) => Ok(n.as_u64()),
        Some(_) => Err(Error::invalid(format!(
            "{place} must be an integer >= {minimum}"
        ))),
    }
}

fn normalise_local(path: &str) -> PathBuf {
    let joined = if path.starts_with('/') {
        PathBuf::from(path)
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("/"))
            .join(path)
    };
    // like os.path.abspath: resolve "." and ".." lexically
    let mut out = PathBuf::from("/");
    for component in joined.components() {
        match component {
            Component::ParentDir => {
                out.pop();
            }
            Component::Normal(part) => out.push(part),
            _ => {}
        }
    }
    out
}

fn location(value: &Value, place: &str) -> Result<Location> {
    let text = string(value, place)?;
    let text = text.trim();
    if let Some(rest) = text.strip_prefix("s3://") {
        let rest = rest.trim_matches('/');
        let (bucket, prefix) = rest.split_once('/').unwrap_or((rest, ""));
        if bucket.is_empty() {
            return Err(Error::invalid(format!("{place}: {text:?} has no bucket")));
        }
        return Ok(Location::S3 {
            bucket: bucket.to_string(),
            prefix: prefix.trim_matches('/').to_string(),
        });
    }
    if text.contains("://") && !text.starts_with("file://") {
        return Err(Error::invalid(format!(
            "{place}: unsupported scheme in {text:?}; use a local path, file:// or s3://"
        )));
    }
    let local = text.strip_prefix("file://").unwrap_or(text);
    Ok(Location::Local(normalise_local(local)))
}

/// `AWS_ALLOW_HTTP` when the job leaves `allow_http` out (`SILVER_JOB_SPEC`: S3 settings
/// from the environment). Unset or empty means false; anything but true/false is invalid.
fn env_allow_http(value: Option<&str>) -> Result<bool> {
    match value.map(str::trim) {
        None | Some("") => Ok(false),
        Some(v) if v.eq_ignore_ascii_case("true") => Ok(true),
        Some(v) if v.eq_ignore_ascii_case("false") => Ok(false),
        Some(v) => Err(Error::invalid(format!(
            "AWS_ALLOW_HTTP must be true or false, got {v:?}"
        ))),
    }
}

fn s3_options(value: Option<&Value>, place: &str) -> Result<S3Options> {
    let data = mapping(value, place, &["endpoint_url", "region", "allow_http"], &[])?;
    let endpoint = opt_string(data.get("endpoint_url"), &join(place, "endpoint_url"))?;
    let allow_http = match data.get("allow_http") {
        Some(_) => boolean(data.get("allow_http"), &join(place, "allow_http"), false)?,
        None => env_allow_http(std::env::var("AWS_ALLOW_HTTP").ok().as_deref())?,
    };
    if let Some(endpoint) = &endpoint {
        if !endpoint.starts_with("http://") && !endpoint.starts_with("https://") {
            return Err(Error::invalid(format!(
                "{} must start with http:// or https://",
                join(place, "endpoint_url")
            )));
        }
        if endpoint.starts_with("http://") && !allow_http {
            return Err(Error::invalid(format!(
                "{} is plain http; set {}: true",
                join(place, "endpoint_url"),
                join(place, "allow_http")
            )));
        }
    }
    Ok(S3Options {
        endpoint_url: endpoint,
        region: opt_string(data.get("region"), &join(place, "region"))?,
        allow_http,
    })
}

// -------------------------------------------------------------------------- parse

pub fn parse_job(raw: &Value) -> Result<Job> {
    if !raw.is_object() {
        return Err(Error::invalid("the job must be a mapping at the top level"));
    }
    let top = mapping(
        Some(raw),
        "",
        &[
            "version",
            "source",
            "transform",
            "deduplicate",
            "quality",
            "audit",
            "target",
            "run_log",
            "engine_options",
        ],
        &["version", "source", "target"],
    )?;
    let version = &top["version"];
    if version.as_i64() != Some(1) || !version.is_number() || version.is_f64() {
        return Err(Error::invalid(format!("version must be 1, got {version}")));
    }
    let source = parse_source(top.get("source"))?;
    let transform = parse_transform(top.get("transform"))?;
    let deduplicate = parse_dedup(top.get("deduplicate"))?;
    let quality = parse_quality(top.get("quality"))?;
    let audit = parse_audit(top.get("audit"))?;
    let target = parse_target(top.get("target"), deduplicate.as_ref())?;
    let options = parse_engine_options(top.get("engine_options"))?;
    let run_log = parse_run_log(top.get("run_log"), &target)?;
    cross_checks(&source, &quality, &target, run_log.as_ref())?;
    Ok(Job {
        source,
        transform,
        deduplicate,
        quality,
        audit,
        target,
        run_log,
        options,
        document: raw.clone(),
    })
}

fn parse_run_log(value: Option<&Value>, target: &Target) -> Result<Option<Location>> {
    if is_null(value) {
        return Ok(None);
    }
    let data = mapping(value, "run_log", &["path"], &["path"])?;
    let folder = location(&data["path"], "run_log.path")?;
    if std::mem::discriminant(&folder) != std::mem::discriminant(&target.location) {
        return Err(Error::invalid(
            "run_log.path must be on the same storage as target.path (both s3:// or both local)",
        ));
    }
    Ok(Some(folder))
}

fn parse_source(value: Option<&Value>) -> Result<Source> {
    let data = mapping(value, "source", &["path", "where", "s3"], &["path"])?;
    Ok(Source {
        location: location(&data["path"], "source.path")?,
        filter: opt_string(data.get("where"), "source.where")?,
        s3: s3_options(data.get("s3"), "source.s3")?,
    })
}

const TRANSFORM_KEYS: [&str; 12] = [
    "select",
    "exclude",
    "rename",
    "snake_case",
    "trim",
    "empty_to_null",
    "null_values",
    "lowercase",
    "uppercase",
    "cast",
    "defaults",
    "filters",
];

fn object_or_empty(value: Option<&Value>, message: &str) -> Result<Map<String, Value>> {
    match value {
        None | Some(Value::Null) => Ok(Map::new()),
        Some(Value::Object(m)) => Ok(m.clone()),
        Some(_) => Err(Error::invalid(message)),
    }
}

type Section = Map<String, Value>;

fn parse_transform(value: Option<&Value>) -> Result<Transform> {
    let data = mapping(value, "transform", &TRANSFORM_KEYS, &[])?;
    let (select, exclude) = parse_select_exclude(&data)?;
    let rename = parse_rename(&data, select.as_deref(), &exclude)?;
    let null_values = parse_null_values(&data)?;
    let (lowercase, uppercase) = parse_case_lists(&data)?;
    let cast = parse_casts(&data)?;
    let defaults = parse_defaults(&data)?;
    let filters = parse_filters(&data)?;
    Ok(Transform {
        select,
        exclude,
        rename,
        snake_case: boolean(data.get("snake_case"), "transform.snake_case", false)?,
        trim: scope(data.get("trim"), "transform.trim")?,
        empty_to_null: scope(data.get("empty_to_null"), "transform.empty_to_null")?,
        null_values,
        lowercase,
        uppercase,
        cast,
        defaults,
        filters,
    })
}

fn parse_select_exclude(data: &Section) -> Result<(Option<Vec<String>>, Vec<String>)> {
    let select = if is_null(data.get("select")) {
        None
    } else {
        Some(names(data.get("select"), "transform.select", true, &[])?)
    };
    let exclude = names(data.get("exclude"), "transform.exclude", false, &[])?;
    if select.is_some() && !exclude.is_empty() {
        return Err(Error::invalid(
            "transform.select and transform.exclude cannot be used together",
        ));
    }
    Ok((select, exclude))
}

fn parse_rename(
    data: &Section,
    select: Option<&[String]>,
    exclude: &[String],
) -> Result<Vec<(String, String)>> {
    let rename_raw = object_or_empty(
        data.get("rename"),
        "transform.rename must be a mapping of bronze name -> silver name",
    )?;
    let mut rename = Vec::new();
    for (key, new) in &rename_raw {
        if key.trim().is_empty() {
            return Err(Error::invalid("transform.rename key must not be empty"));
        }
        rename.push((
            key.clone(),
            string(new, &format!("transform.rename.{key}"))?,
        ));
    }
    let mut targets: Vec<&String> = rename.iter().map(|(_, n)| n).collect();
    targets.sort();
    targets.dedup();
    if targets.len() != rename.len() {
        return Err(Error::invalid(
            "transform.rename maps two columns to the same name",
        ));
    }
    let keys: Vec<String> = rename.iter().map(|(k, _)| k.clone()).collect();
    for (place, list) in [
        ("select", select.unwrap_or_default()),
        ("exclude", exclude),
        ("rename", &keys),
    ] {
        if let Some(name) = list.iter().find(|n| AUDIT_COLUMNS.contains(&n.as_str())) {
            return Err(Error::invalid(format!(
                "transform.{place} names {name}; lineage and audit columns are controlled by the audit block"
            )));
        }
    }
    if let Some((_, new)) = rename
        .iter()
        .find(|(_, new)| AUDIT_COLUMNS.contains(&new.as_str()) || new.starts_with(HIDDEN_PREFIX))
    {
        return Err(Error::invalid(format!(
            "transform.rename: '{new}' is a reserved column name"
        )));
    }
    Ok(rename)
}

fn parse_null_values(data: &Section) -> Result<Vec<String>> {
    match data.get("null_values") {
        None | Some(Value::Null) => Ok(Vec::new()),
        Some(Value::Array(items)) if items.iter().all(Value::is_string) => Ok(items
            .iter()
            .map(|v| v.as_str().unwrap().to_string())
            .collect()),
        Some(_) => Err(Error::invalid(
            "transform.null_values must be a list of strings (quote YAML yes/no/on/off/null)",
        )),
    }
}

fn parse_case_lists(data: &Section) -> Result<(Vec<String>, Vec<String>)> {
    let lowercase = names(data.get("lowercase"), "transform.lowercase", false, &[])?;
    let uppercase = names(data.get("uppercase"), "transform.uppercase", false, &[])?;
    let mut both: Vec<&str> = lowercase
        .iter()
        .filter(|c| uppercase.contains(c))
        .map(String::as_str)
        .collect();
    both.sort_unstable();
    if !both.is_empty() {
        return Err(Error::invalid(format!(
            "transform.lowercase and transform.uppercase both list {}",
            both.join(", ")
        )));
    }
    Ok((lowercase, uppercase))
}

fn parse_casts(data: &Section) -> Result<Vec<CastSpec>> {
    let casts_raw = object_or_empty(
        data.get("cast"),
        "transform.cast must be a mapping of column -> type",
    )?;
    casts_raw
        .iter()
        .map(|(column, spec)| parse_cast(column, spec))
        .collect()
}

fn parse_defaults(data: &Section) -> Result<Vec<(String, Scalar)>> {
    let defaults_raw = object_or_empty(
        data.get("defaults"),
        "transform.defaults must be a mapping of column -> value",
    )?;
    let mut defaults = Vec::new();
    for (column, default) in &defaults_raw {
        if column.trim().is_empty() {
            return Err(Error::invalid("transform.defaults key must not be empty"));
        }
        if default.is_null() {
            return Err(Error::invalid(format!(
                "transform.defaults.{column} must not be null"
            )));
        }
        defaults.push((
            column.clone(),
            scalar(default, &format!("transform.defaults.{column}"))?,
        ));
    }
    Ok(defaults)
}

fn parse_filters(data: &Section) -> Result<Vec<String>> {
    match data.get("filters") {
        None | Some(Value::Null) => Ok(Vec::new()),
        Some(Value::Array(items)) => items
            .iter()
            .enumerate()
            .map(|(i, v)| string(v, &format!("transform.filters[{i}]")))
            .collect(),
        Some(_) => Err(Error::invalid(
            "transform.filters must be a list of SQL expressions",
        )),
    }
}

const CAST_KEYS: [&str; 6] = [
    "type",
    "format",
    "decimal_separator",
    "thousands_separator",
    "true_values",
    "false_values",
];

pub fn parse_cast(column: &str, spec: &Value) -> Result<CastSpec> {
    let place = format!("transform.cast.{column}");
    if column.trim().is_empty() {
        return Err(Error::invalid("transform.cast key must not be empty"));
    }
    // The short form `column: bigint` is `column: {type: bigint}`.
    let spec = match spec {
        Value::String(_) => Value::Object(Map::from_iter([("type".to_string(), spec.clone())])),
        other => other.clone(),
    };
    let data = mapping(Some(&spec), &place, &CAST_KEYS, &["type"])?;
    let Value::String(type_text) = &data["type"] else {
        return Err(Error::invalid(format!(
            "{place}.type: type must be a string such as 'bigint' or 'decimal(12,2)'"
        )));
    };
    let silver_type = parse_type(type_text, &format!("{place}.type"))?;
    check_cast_keys(&data, &place, silver_type)?;
    let kind = silver_type.kind();

    let format = opt_string(data.get("format"), &format!("{place}.format"))?;
    let pattern = match (kind, &format) {
        ("date", None) => Some(DatePattern::default_date()),
        ("timestamp", None) => Some(DatePattern::default_timestamp()),
        ("date" | "timestamp", Some(f)) => {
            Some(compile_format(f, kind, &format!("{place}.format"))?)
        }
        _ => None,
    };

    let decimal_separator = separator(&data, &place, "decimal_separator")?.unwrap_or('.');
    let thousands_separator = separator(&data, &place, "thousands_separator")?;
    if thousands_separator == Some(decimal_separator) && matches!(kind, "double" | "decimal") {
        return Err(Error::invalid(format!(
            "{place}: thousands_separator and decimal_separator must differ"
        )));
    }

    let true_values = boolean_tokens(&data, &place, "true_values", &DEFAULT_TRUE)?;
    let false_values = boolean_tokens(&data, &place, "false_values", &DEFAULT_FALSE)?;
    let mut overlap: Vec<&str> = true_values
        .iter()
        .filter(|v| false_values.contains(v))
        .map(String::as_str)
        .collect();
    overlap.sort_unstable();
    overlap.dedup();
    if !overlap.is_empty() {
        return Err(Error::invalid(format!(
            "{place}: {} is both a true and a false value",
            overlap.join(", ")
        )));
    }
    Ok(CastSpec {
        column: column.to_string(),
        silver_type,
        pattern,
        format,
        decimal_separator,
        thousands_separator,
        true_values,
        false_values,
    })
}

/// Options that only make sense for some target types.
fn check_cast_keys(data: &Section, place: &str, silver_type: SilverType) -> Result<()> {
    let kind = silver_type.kind();
    let restricted: [(&str, &[&str]); 5] = [
        ("format", &["date", "timestamp"]),
        ("decimal_separator", &crate::types::NUMERIC_KINDS),
        ("thousands_separator", &crate::types::NUMERIC_KINDS),
        ("true_values", &["boolean"]),
        ("false_values", &["boolean"]),
    ];
    match restricted
        .iter()
        .find(|(key, kinds)| !is_null(data.get(*key)) && !kinds.contains(&kind))
    {
        Some((key, kinds)) => Err(Error::invalid(format!(
            "{place}.{key} is only valid for {} (type is {silver_type})",
            kinds.join(", ")
        ))),
        None => Ok(()),
    }
}

fn separator(data: &Section, place: &str, key: &str) -> Result<Option<char>> {
    let invalid = || Error::invalid(format!("{place}.{key} must be one non-digit character"));
    match data.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => {
            let mut chars = s.chars();
            match (chars.next(), chars.next()) {
                (Some(c), None) if !c.is_numeric() && c != '+' && c != '-' => Ok(Some(c)),
                _ => Err(invalid()),
            }
        }
        Some(_) => Err(invalid()),
    }
}

fn boolean_tokens(data: &Section, place: &str, key: &str, default: &[&str]) -> Result<Vec<String>> {
    match data.get(key) {
        None | Some(Value::Null) => Ok(default
            .iter()
            .map(std::string::ToString::to_string)
            .collect()),
        Some(Value::Array(items))
            if !items.is_empty()
                && items
                    .iter()
                    .all(|v| v.as_str().is_some_and(|s| !s.trim().is_empty())) =>
        {
            Ok(items
                .iter()
                .map(|v| v.as_str().unwrap().trim().to_lowercase())
                .collect())
        }
        Some(_) => Err(Error::invalid(format!(
            "{place}.{key} must be a non-empty list of strings (quote YAML yes/no/on/off)"
        ))),
    }
}

fn parse_dedup(value: Option<&Value>) -> Result<Option<Deduplicate>> {
    if is_null(value) {
        return Ok(None);
    }
    let data = mapping(
        value,
        "deduplicate",
        &["keys", "order_by", "keep"],
        &["keys"],
    )?;
    let mut order_by = names(
        data.get("order_by"),
        "deduplicate.order_by",
        false,
        &[INGESTED_AT],
    )?;
    if order_by.is_empty() {
        order_by = vec![INGESTED_AT.to_string()];
    }
    Ok(Some(Deduplicate {
        keys: names(data.get("keys"), "deduplicate.keys", true, &[])?,
        order_by,
        latest: choice(
            data.get("keep"),
            "deduplicate.keep",
            &["latest", "earliest"],
            "latest",
        )? == "latest",
    }))
}

fn rule_keys(rule_type: &str) -> &'static [&'static str] {
    match rule_type {
        "not_null" | "unique" => &["columns"],
        "accepted_values" => &["column", "values"],
        "range" => &["column", "min", "max", "inclusive"],
        "regex" => &["column", "pattern"],
        _ => &["expression"],
    }
}

fn parse_quality(value: Option<&Value>) -> Result<Quality> {
    let data = mapping(
        value,
        "quality",
        &[
            "on_cast_error",
            "rules",
            "max_rejected_rows",
            "max_rejected_ratio",
            "quarantine",
            "results",
        ],
        &[],
    )?;
    let on_cast_error = choice(
        data.get("on_cast_error"),
        "quality.on_cast_error",
        &CAST_ERROR_ACTIONS,
        "fail",
    )?;
    let rules = parse_rules(&data)?;
    let ratio = parse_rejected_ratio(&data)?;
    let quarantine = parse_quarantine(&data)?;
    let uses_quarantine =
        on_cast_error == "quarantine" || rules.iter().any(|r| r.action == "quarantine");
    if uses_quarantine && quarantine.is_none() {
        return Err(Error::invalid(
            "quality.quarantine.path is required when an action is quarantine",
        ));
    }
    Ok(Quality {
        on_cast_error,
        rules,
        max_rejected_rows: count(
            data.get("max_rejected_rows"),
            "quality.max_rejected_rows",
            0,
        )?,
        max_rejected_ratio: ratio,
        quarantine,
        results: parse_results(&data)?,
    })
}

fn parse_rules(data: &Section) -> Result<Vec<Rule>> {
    let rules_raw = match data.get("rules") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => items.clone(),
        Some(_) => return Err(Error::invalid("quality.rules must be a list")),
    };
    let mut rules = Vec::new();
    for (index, item) in rules_raw.iter().enumerate() {
        rules.extend(parse_rule(item, &format!("quality.rules[{index}]"))?);
    }
    let mut duplicated: Vec<&str> = rules
        .iter()
        .filter(|r| rules.iter().filter(|o| o.name == r.name).count() > 1)
        .map(|r| r.name.as_str())
        .collect();
    duplicated.sort_unstable();
    duplicated.dedup();
    if !duplicated.is_empty() {
        return Err(Error::invalid(format!(
            "quality.rules: duplicate rule name(s) {}",
            duplicated.join(", ")
        )));
    }
    Ok(rules)
}

fn parse_rejected_ratio(data: &Section) -> Result<Option<f64>> {
    match data.get("max_rejected_ratio") {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(n)) if n.as_f64().is_some_and(|r| (0.0..=1.0).contains(&r)) => {
            Ok(n.as_f64())
        }
        Some(_) => Err(Error::invalid(
            "quality.max_rejected_ratio must be a number between 0 and 1",
        )),
    }
}

fn parse_quarantine(data: &Section) -> Result<Option<Quarantine>> {
    if is_null(data.get("quarantine")) {
        return Ok(None);
    }
    let q = mapping(
        data.get("quarantine"),
        "quality.quarantine",
        &["path", "mode"],
        &["path"],
    )?;
    Ok(Some(Quarantine {
        location: location(&q["path"], "quality.quarantine.path")?,
        overwrite: choice(
            q.get("mode"),
            "quality.quarantine.mode",
            &["append", "overwrite"],
            "append",
        )? == "overwrite",
    }))
}

fn parse_results(data: &Section) -> Result<Option<Results>> {
    if is_null(data.get("results")) {
        return Ok(None);
    }
    let r = mapping(
        data.get("results"),
        "quality.results",
        &["path", "run_id"],
        &["path"],
    )?;
    Ok(Some(Results {
        location: location(&r["path"], "quality.results.path")?,
        run_id: opt_string(r.get("run_id"), "quality.results.run_id")?,
    }))
}

fn parse_rule(value: &Value, place: &str) -> Result<Vec<Rule>> {
    let rule_type = rule_type_of(value, place)?;
    let mut allowed = vec!["type", "name", "action"];
    allowed.extend_from_slice(rule_keys(&rule_type));
    let data = mapping(Some(value), place, &allowed, &[])?;
    let action = choice(
        data.get("action"),
        &format!("{place}.action"),
        &ACTIONS,
        "fail",
    )?;
    let name = opt_string(data.get("name"), &format!("{place}.name"))?;
    match rule_type.as_str() {
        "not_null" | "unique" => parse_columns_rule(&data, place, &rule_type, name, action),
        "expression" => parse_expression_rule(&data, place, name, action),
        _ => {
            let column = match data.get("column") {
                None | Some(Value::Null) => {
                    return Err(Error::invalid(format!("{place}.column is required")));
                }
                Some(v) => string(v, &format!("{place}.column"))?,
            };
            let name = name.unwrap_or_else(|| format!("{rule_type}:{column}"));
            Ok(vec![Rule {
                kind: column_rule_kind(&data, place, &rule_type)?,
                name,
                action,
                columns: vec![column],
            }])
        }
    }
}

fn rule_type_of(value: &Value, place: &str) -> Result<String> {
    let Some(obj) = value.as_object().filter(|o| o.contains_key("type")) else {
        return Err(Error::invalid(format!(
            "{place} must be a mapping with a 'type'"
        )));
    };
    match obj.get("type") {
        Some(Value::String(t)) if RULE_TYPES.contains(&t.as_str()) => Ok(t.clone()),
        other => Err(Error::invalid(format!(
            "{place}.type must be one of {}; got {}",
            RULE_TYPES.join(", "),
            other.cloned().unwrap_or(Value::Null)
        ))),
    }
}

/// `not_null` without a name expands to one rule per column.
fn parse_columns_rule(
    data: &Section,
    place: &str,
    rule_type: &str,
    name: Option<String>,
    action: String,
) -> Result<Vec<Rule>> {
    let columns = names(data.get("columns"), &format!("{place}.columns"), true, &[])?;
    if rule_type == "not_null" && name.is_none() {
        return Ok(columns
            .into_iter()
            .map(|c| Rule {
                kind: RuleKind::NotNull,
                name: format!("not_null:{c}"),
                action: action.clone(),
                columns: vec![c],
            })
            .collect());
    }
    let kind = if rule_type == "unique" {
        RuleKind::Unique
    } else {
        RuleKind::NotNull
    };
    let name = name.unwrap_or_else(|| format!("{rule_type}:{}", columns.join(",")));
    Ok(vec![Rule {
        kind,
        name,
        action,
        columns,
    }])
}

fn parse_expression_rule(
    data: &Section,
    place: &str,
    name: Option<String>,
    action: String,
) -> Result<Vec<Rule>> {
    let Some(name) = name else {
        return Err(Error::invalid(format!(
            "{place}.name is required for expression rules"
        )));
    };
    let Some(expression) = opt_string(data.get("expression"), &format!("{place}.expression"))?
    else {
        return Err(Error::invalid(format!("{place}.expression is required")));
    };
    Ok(vec![Rule {
        kind: RuleKind::Expression(expression),
        name,
        action,
        columns: vec![],
    }])
}

/// `accepted_values`, `range` or `regex` on one column.
fn column_rule_kind(data: &Section, place: &str, rule_type: &str) -> Result<RuleKind> {
    match rule_type {
        "accepted_values" => match data.get("values") {
            Some(Value::Array(items)) if !items.is_empty() => Ok(RuleKind::AcceptedValues(
                items
                    .iter()
                    .enumerate()
                    .map(|(i, v)| scalar(v, &format!("{place}.values[{i}]")))
                    .collect::<Result<Vec<_>>>()?,
            )),
            _ => Err(Error::invalid(format!(
                "{place}.values must be a non-empty list"
            ))),
        },
        "range" => {
            let bound = |key: &str| -> Result<Option<Scalar>> {
                match data.get(key) {
                    None | Some(Value::Null) => Ok(None),
                    Some(v) => scalar(v, &format!("{place}.{key}")).map(Some),
                }
            };
            let (min, max) = (bound("min")?, bound("max")?);
            if min.is_none() && max.is_none() {
                return Err(Error::invalid(format!("{place} needs min, max or both")));
            }
            Ok(RuleKind::Range {
                min,
                max,
                inclusive: boolean(data.get("inclusive"), &format!("{place}.inclusive"), true)?,
            })
        }
        _ => match data.get("pattern") {
            None | Some(Value::Null) => Err(Error::invalid(format!("{place}.pattern is required"))),
            Some(v) => Ok(RuleKind::Regex(string(v, &format!("{place}.pattern"))?)),
        },
    }
}

fn parse_audit(value: Option<&Value>) -> Result<Audit> {
    let data = mapping(
        value,
        "audit",
        &[
            "processed_at",
            "keep_lineage",
            "record_hash",
            "record_hash_columns",
        ],
        &[],
    )?;
    let record_hash = boolean(data.get("record_hash"), "audit.record_hash", false)?;
    let mut columns = None;
    if !is_null(data.get("record_hash_columns")) {
        if !record_hash {
            return Err(Error::invalid(
                "audit.record_hash_columns needs audit.record_hash: true",
            ));
        }
        let cols = names(
            data.get("record_hash_columns"),
            "audit.record_hash_columns",
            true,
            &[],
        )?;
        let bad: Vec<&str> = cols
            .iter()
            .filter(|c| AUDIT_COLUMNS.contains(&c.as_str()))
            .map(std::string::String::as_str)
            .collect();
        if !bad.is_empty() {
            return Err(Error::invalid(format!(
                "audit.record_hash_columns cannot include {}",
                bad.join(", ")
            )));
        }
        columns = Some(cols);
    }
    Ok(Audit {
        processed_at: boolean(data.get("processed_at"), "audit.processed_at", true)?,
        keep_lineage: boolean(data.get("keep_lineage"), "audit.keep_lineage", true)?,
        record_hash,
        record_hash_columns: columns,
    })
}

fn parse_target(value: Option<&Value>, dedup: Option<&Deduplicate>) -> Result<Target> {
    let data = mapping(
        value,
        "target",
        &[
            "path",
            "mode",
            "merge_keys",
            "partition_by",
            "compression",
            "s3",
        ],
        &["path"],
    )?;
    let mode = match choice(data.get("mode"), "target.mode", &TARGET_MODES, "overwrite")?.as_str() {
        "overwrite" => Mode::Overwrite,
        "overwrite_partitions" => Mode::OverwritePartitions,
        "append" => Mode::Append,
        "merge" => Mode::Merge,
        _ => Mode::ErrorIfExists,
    };
    let partition_by = names(data.get("partition_by"), "target.partition_by", false, &[])?;
    let merge_keys = resolve_merge_keys(&data, mode, dedup)?;
    check_target_partition_by(mode, &partition_by)?;
    Ok(Target {
        location: location(&data["path"], "target.path")?,
        mode,
        merge_keys,
        partition_by,
        compression: choice(
            data.get("compression"),
            "target.compression",
            &COMPRESSIONS,
            "snappy",
        )?,
        s3: s3_options(data.get("s3"), "target.s3")?,
    })
}

/// Explicit `target.merge_keys` (merge mode only), else the deduplication keys.
fn resolve_merge_keys(
    data: &Section,
    mode: Mode,
    dedup: Option<&Deduplicate>,
) -> Result<Option<Vec<String>>> {
    if !is_null(data.get("merge_keys")) {
        if mode != Mode::Merge {
            return Err(Error::invalid(
                "target.merge_keys is only valid with target.mode: merge",
            ));
        }
        return Ok(Some(names(
            data.get("merge_keys"),
            "target.merge_keys",
            true,
            &[],
        )?));
    }
    if mode != Mode::Merge {
        return Ok(None);
    }
    dedup.map(|d| Some(d.keys.clone())).ok_or_else(|| {
        Error::invalid("target.mode merge needs target.merge_keys or deduplicate.keys")
    })
}

fn check_target_partition_by(mode: Mode, partition_by: &[String]) -> Result<()> {
    if mode == Mode::OverwritePartitions && partition_by.is_empty() {
        return Err(Error::invalid(
            "target.mode overwrite_partitions needs target.partition_by",
        ));
    }
    let bad: Vec<&str> = partition_by
        .iter()
        .filter(|c| AUDIT_COLUMNS.contains(&c.as_str()))
        .map(String::as_str)
        .collect();
    if !bad.is_empty() {
        return Err(Error::invalid(format!(
            "target.partition_by cannot use {}",
            bad.join(", ")
        )));
    }
    Ok(())
}

const OPTION_KEYS: [&str; 4] = [
    "target_partitions",
    "max_rows_per_file",
    "row_group_size",
    "batch_size",
];

fn parse_engine_options(value: Option<&Value>) -> Result<RustOptions> {
    let data = mapping(value, "engine_options", &ENGINES, &[])?;
    let own = match data.get(ENGINE) {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(m)) => m.clone(),
        Some(_) => {
            return Err(Error::invalid(format!(
                "engine_options.{ENGINE} must be a mapping"
            )));
        }
    };
    let place = format!("engine_options.{ENGINE}");
    let own = mapping(Some(&Value::Object(own)), &place, &OPTION_KEYS, &[])?;
    let positive = |key: &str| -> Result<Option<usize>> {
        Ok(count(own.get(key), &format!("{place}.{key}"), 1)?
            .map(|v| usize::try_from(v).unwrap_or(usize::MAX)))
    };
    Ok(RustOptions {
        target_partitions: positive("target_partitions")?,
        max_rows_per_file: positive("max_rows_per_file")?,
        row_group_size: positive("row_group_size")?,
        batch_size: positive("batch_size")?,
    })
}

fn cross_checks(
    source: &Source,
    quality: &Quality,
    target: &Target,
    run_log: Option<&Location>,
) -> Result<()> {
    let mut locations = vec![
        ("source.path", &source.location),
        ("target.path", &target.location),
    ];
    if let Some(q) = &quality.quarantine {
        locations.push(("quality.quarantine.path", &q.location));
    }
    if let Some(r) = &quality.results {
        locations.push(("quality.results.path", &r.location));
    }
    if let Some(folder) = run_log {
        locations.push(("run_log.path", folder));
    }
    for (i, (name_a, a)) in locations.iter().enumerate() {
        for (name_b, b) in &locations[i + 1..] {
            if a.contains(b) || b.contains(a) {
                return Err(Error::invalid(format!(
                    "{name_a} and {name_b} must be different locations, neither inside the other"
                )));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn env_allow_http_parses_true_false_and_unset() {
        assert!(!super::env_allow_http(None).unwrap());
        assert!(!super::env_allow_http(Some("")).unwrap());
        assert!(super::env_allow_http(Some("TRUE")).unwrap());
        assert!(!super::env_allow_http(Some("false")).unwrap());
        assert!(super::env_allow_http(Some("yes")).is_err());
    }

    use super::*;
    use serde_json::json;

    fn base() -> Value {
        json!({"version": 1, "source": {"path": "/lake/b"}, "target": {"path": "/lake/s"}})
    }

    fn with(section: &str, value: Value) -> Value {
        let mut job = base();
        if section == "target" || section == "source" {
            job[section]
                .as_object_mut()
                .unwrap()
                .extend(value.as_object().unwrap().clone());
        } else {
            job[section] = value;
        }
        job
    }

    fn invalid(job: &Value) -> String {
        match parse_job(job) {
            Err(Error::Invalid(msg)) => msg,
            other => panic!("expected invalid, got {other:?}"),
        }
    }

    #[test]
    fn minimal_job_and_defaults() {
        let job = parse_job(&base()).unwrap();
        assert_eq!(job.target.mode, Mode::Overwrite);
        assert_eq!(job.target.compression, "snappy");
        assert_eq!(job.quality.on_cast_error, "fail");
        assert!(job.audit.processed_at && job.audit.keep_lineage && !job.audit.record_hash);
        assert_eq!(job.source.location, Location::Local("/lake/b".into()));
    }

    #[test]
    fn unknown_keys_and_types() {
        assert!(invalid(&with("transform", json!({"selct": ["a"]}))).contains("unknown key"));
        assert!(
            invalid(&json!({"version": 2, "source": {"path": "a"}, "target": {"path": "b"}}))
                .contains("version")
        );
        assert!(invalid(&json!({"version": 1})).contains("source is required"));
        assert!(
            invalid(&with(
                "transform",
                json!({"select": ["a"], "exclude": ["b"]})
            ))
            .contains("together")
        );
        assert!(
            invalid(&with("transform", json!({"rename": {"_source": "x"}})))
                .contains("audit block")
        );
        assert!(
            invalid(&with(
                "transform",
                json!({"lowercase": ["a"], "uppercase": ["a"]})
            ))
            .contains("both")
        );
        assert!(
            invalid(&with("transform", json!({"cast": {"a": "integer"}}))).contains("unknown type")
        );
        assert!(
            invalid(&with(
                "transform",
                json!({"cast": {"a": {"type": "int", "format": "%Y"}}})
            ))
            .contains("only valid")
        );
        assert!(
            invalid(&with(
                "transform",
                json!({"cast": {"a": {"type": "double", "thousands_separator": "."}}})
            ))
            .contains("differ")
        );
        assert!(invalid(&with("transform", json!({"cast": {"a": {"type": "boolean", "true_values": ["x"], "false_values": ["X"]}}}))).contains("both a true"));
        assert!(
            invalid(&with("transform", json!({"null_values": [true]}))).contains("null_values")
        );
        assert!(
            invalid(&with("engine_options", json!({"rust": {"threads": 2}})))
                .contains("unknown key")
        );
        // other engines' entries are ignored
        assert!(
            parse_job(&with(
                "engine_options",
                json!({"duckdb": {"anything": 1}, "rust": {"target_partitions": 4}})
            ))
            .is_ok()
        );
    }

    #[test]
    fn rules() {
        let job = parse_job(&with(
            "quality",
            json!({"rules": [
                {"type": "not_null", "columns": ["a", "b"]},
                {"type": "unique", "columns": ["a", "b"], "action": "warn"},
                {"type": "range", "column": "x", "min": 0},
                {"type": "expression", "name": "e", "expression": "x > 1"}
            ]}),
        ))
        .unwrap();
        let names: Vec<&str> = job.quality.rules.iter().map(|r| r.name.as_str()).collect();
        assert_eq!(
            names,
            ["not_null:a", "not_null:b", "unique:a,b", "range:x", "e"]
        );
        assert!(
            invalid(&with(
                "quality",
                json!({"rules": [{"type": "expression", "expression": "1"}]})
            ))
            .contains("name is required")
        );
        assert!(
            invalid(&with(
                "quality",
                json!({"rules": [{"type": "range", "column": "x"}]})
            ))
            .contains("min, max")
        );
        assert!(
            invalid(&with(
                "quality",
                json!({"rules": [{"type": "not_null", "columns": ["a"], "action": "quarantine"}]})
            ))
            .contains("quarantine.path")
        );
        assert!(invalid(&with("quality", json!({"rules": [{"type": "not_null", "columns": ["a"]}, {"type": "not_null", "columns": ["a"]}]}))).contains("duplicate"));
        assert!(invalid(&with("quality", json!({"max_rejected_ratio": 1.5}))).contains("between"));
    }

    #[test]
    fn run_log_block() {
        let run_log = |value: Value| with("run_log", value);
        let parsed = parse_job(&run_log(json!({"path": "/lake/_runs/"}))).unwrap();
        assert_eq!(parsed.run_log.unwrap().uri(), "/lake/_runs");
        assert_eq!(parsed.document["run_log"], json!({"path": "/lake/_runs/"}));
        assert!(parse_job(&run_log(Value::Null)).unwrap().run_log.is_none());
        assert!(invalid(&run_log(json!({}))).contains("run_log.path is required"));
        assert!(invalid(&run_log(json!({"path": "/r", "mode": "x"}))).contains("unknown key"));
        assert!(invalid(&run_log(json!({"path": "/lake/s/runs"}))).contains("different locations"));
        assert!(invalid(&run_log(json!({"path": "s3://b/runs"}))).contains("same storage"));
    }

    #[test]
    fn results_block() {
        let results = |value: Value| with("quality", json!({"results": value}));
        let parsed = parse_job(&results(json!({"path": "/lake/r/", "run_id": "r1"})))
            .unwrap()
            .quality
            .results
            .unwrap();
        assert_eq!(parsed.location, Location::Local("/lake/r".into()));
        assert_eq!(parsed.run_id.as_deref(), Some("r1"));
        let no_id = parse_job(&results(json!({"path": "/lake/r"}))).unwrap();
        assert_eq!(no_id.quality.results.unwrap().run_id, None);
        assert!(
            parse_job(&results(Value::Null))
                .unwrap()
                .quality
                .results
                .is_none()
        );

        let missing = invalid(&results(json!({"run_id": "x"})));
        assert!(missing.contains("quality.results.path is required"));
        assert!(invalid(&results(json!({"path": "/r", "mode": "append"}))).contains("unknown key"));
        assert!(
            invalid(&results(json!({"path": "/r", "run_id": 7})))
                .contains("run_id must be a string")
        );
        assert!(
            invalid(&results(json!({"path": "/r", "run_id": " "}))).contains("must not be empty")
        );
        assert!(invalid(&results(json!({"path": "/lake/s/r"}))).contains("different locations"));
        let nested = json!({"results": {"path": "/q/r"}, "quarantine": {"path": "/q"}});
        assert!(invalid(&with("quality", nested)).contains("different locations"));
    }

    #[test]
    fn target_checks() {
        assert!(invalid(&with("target", json!({"mode": "merge"}))).contains("merge_keys"));
        assert!(
            invalid(&with("target", json!({"mode": "overwrite_partitions"})))
                .contains("partition_by")
        );
        assert!(invalid(&with("target", json!({"merge_keys": ["a"]}))).contains("only valid"));
        assert!(
            invalid(&with("target", json!({"path": "/lake/b/x"}))).contains("different locations")
        );
        assert!(
            invalid(&with("source", json!({"s3": {"endpoint_url": "http://x"}})))
                .contains("allow_http")
        );
        assert!(invalid(&with("target", json!({"path": "gs://x"}))).contains("unsupported scheme"));
        let job = parse_job(&with("deduplicate", json!({"keys": ["k"]}))).unwrap();
        assert_eq!(job.deduplicate.unwrap().order_by, ["_ingested_at"]);
    }

    #[test]
    fn locations() {
        let s3 = location(&json!("s3://b/p/q/"), "x").unwrap();
        assert_eq!(s3.uri(), "s3://b/p/q");
        assert!(s3.contains(&location(&json!("s3://b/p/q/r"), "x").unwrap()));
        assert!(!s3.contains(&location(&json!("s3://b/p/qr"), "x").unwrap()));
        assert_eq!(
            location(&json!("file:///a/./b/../c/"), "x").unwrap(),
            Location::Local("/a/c".into())
        );
    }

    #[test]
    fn yaml() {
        let job = from_yaml("version: 1\nsource: {path: /a}\ntarget: {path: /b}\ntransform:\n  cast: {d: {type: date, format: '%d/%m/%Y'}}\n").unwrap();
        assert_eq!(job.transform.cast[0].silver_type, SilverType::Date);
        assert!(matches!(from_yaml("[1]"), Err(Error::Invalid(_))));
    }
}
