//! Parse and validate a silver job (SILVER_JOB_SPEC.md) into plain structs.
//!
//! Validation is strict and happens before any I/O: an unknown key, a wrong type or an
//! inconsistent option is [`Error::Invalid`] (exit 2). Checks that need the bronze schema
//! happen in `plan.rs` and are runtime errors (exit 1). Port of `spec.py` of the DuckDB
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

#[derive(Debug, Clone)]
pub struct Quality {
    pub on_cast_error: String,
    pub rules: Vec<Rule>,
    pub max_rejected_rows: Option<u64>,
    pub max_rejected_ratio: Option<f64>,
    pub quarantine: Option<Quarantine>,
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
    pub options: RustOptions,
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
            return Ok(default.iter().map(|s| s.to_string()).collect());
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
        None | Some(Value::Null) | Some(Value::Bool(false)) => Ok(Scope::None),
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
                Ok(Scalar::Int(i as i128))
            } else if let Some(u) = n.as_u64() {
                Ok(Scalar::Int(u as i128))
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

/// `AWS_ALLOW_HTTP` when the job leaves `allow_http` out (SILVER_JOB_SPEC: S3 settings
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
    cross_checks(&source, &quality, &target)?;
    Ok(Job {
        source,
        transform,
        deduplicate,
        quality,
        audit,
        target,
        options,
    })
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

fn parse_transform(value: Option<&Value>) -> Result<Transform> {
    let data = mapping(value, "transform", &TRANSFORM_KEYS, &[])?;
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
        ("select", select.clone().unwrap_or_default()),
        ("exclude", exclude.clone()),
        ("rename", keys),
    ] {
        for name in list {
            if AUDIT_COLUMNS.contains(&name.as_str()) {
                return Err(Error::invalid(format!(
                    "transform.{place} names {name}; lineage and audit columns are controlled by the audit block"
                )));
            }
        }
    }
    for (_, new) in &rename {
        if AUDIT_COLUMNS.contains(&new.as_str()) || new.starts_with(HIDDEN_PREFIX) {
            return Err(Error::invalid(format!(
                "transform.rename: '{new}' is a reserved column name"
            )));
        }
    }

    let null_values = match data.get("null_values") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) if items.iter().all(Value::is_string) => items
            .iter()
            .map(|v| v.as_str().unwrap().to_string())
            .collect(),
        Some(_) => {
            return Err(Error::invalid(
                "transform.null_values must be a list of strings (quote YAML yes/no/on/off/null)",
            ));
        }
    };

    let lowercase = names(data.get("lowercase"), "transform.lowercase", false, &[])?;
    let uppercase = names(data.get("uppercase"), "transform.uppercase", false, &[])?;
    let mut both: Vec<&String> = lowercase.iter().filter(|c| uppercase.contains(c)).collect();
    both.sort();
    if !both.is_empty() {
        let list: Vec<&str> = both.iter().map(|s| s.as_str()).collect();
        return Err(Error::invalid(format!(
            "transform.lowercase and transform.uppercase both list {}",
            list.join(", ")
        )));
    }

    let casts_raw = object_or_empty(
        data.get("cast"),
        "transform.cast must be a mapping of column -> type",
    )?;
    let mut cast = Vec::new();
    for (column, spec) in &casts_raw {
        cast.push(parse_cast(column, spec)?);
    }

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

    let filters = match data.get("filters") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => items
            .iter()
            .enumerate()
            .map(|(i, v)| string(v, &format!("transform.filters[{i}]")))
            .collect::<Result<_>>()?,
        Some(_) => {
            return Err(Error::invalid(
                "transform.filters must be a list of SQL expressions",
            ));
        }
    };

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
    let wrapped;
    let spec = if let Value::String(_) = spec {
        let mut m = Map::new();
        m.insert("type".into(), spec.clone());
        wrapped = Value::Object(m);
        &wrapped
    } else {
        spec
    };
    let data = mapping(Some(spec), &place, &CAST_KEYS, &["type"])?;
    let type_text = match &data["type"] {
        Value::String(s) => s.clone(),
        _ => {
            return Err(Error::invalid(format!(
                "{place}.type: type must be a string such as 'bigint' or 'decimal(12,2)'"
            )));
        }
    };
    let silver_type = parse_type(&type_text, &format!("{place}.type"))?;
    let kind = silver_type.kind();
    let only_for = |key: &str, kinds: &[&str]| -> Result<()> {
        if !is_null(data.get(key)) && !kinds.contains(&kind) {
            return Err(Error::invalid(format!(
                "{place}.{key} is only valid for {} (type is {silver_type})",
                kinds.join(", ")
            )));
        }
        Ok(())
    };
    only_for("format", &["date", "timestamp"])?;
    only_for("decimal_separator", &crate::types::NUMERIC_KINDS)?;
    only_for("thousands_separator", &crate::types::NUMERIC_KINDS)?;
    only_for("true_values", &["boolean"])?;
    only_for("false_values", &["boolean"])?;

    let format = opt_string(data.get("format"), &format!("{place}.format"))?;
    let pattern = match (kind, &format) {
        ("date", None) => Some(DatePattern::default_date()),
        ("timestamp", None) => Some(DatePattern::default_timestamp()),
        ("date" | "timestamp", Some(f)) => {
            Some(compile_format(f, kind, &format!("{place}.format"))?)
        }
        _ => None,
    };

    let separator = |key: &str| -> Result<Option<char>> {
        match data.get(key) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(s)) => {
                let mut chars = s.chars();
                match (chars.next(), chars.next()) {
                    (Some(c), None) if !c.is_numeric() && c != '+' && c != '-' => Ok(Some(c)),
                    _ => Err(Error::invalid(format!(
                        "{place}.{key} must be one non-digit character"
                    ))),
                }
            }
            Some(_) => Err(Error::invalid(format!(
                "{place}.{key} must be one non-digit character"
            ))),
        }
    };
    let decimal_separator = separator("decimal_separator")?.unwrap_or('.');
    let thousands_separator = separator("thousands_separator")?;
    if thousands_separator == Some(decimal_separator) && matches!(kind, "double" | "decimal") {
        return Err(Error::invalid(format!(
            "{place}: thousands_separator and decimal_separator must differ"
        )));
    }

    let tokens = |key: &str, default: &[&str]| -> Result<Vec<String>> {
        match data.get(key) {
            None | Some(Value::Null) => Ok(default.iter().map(|s| s.to_string()).collect()),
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
    };
    let true_values = tokens("true_values", &DEFAULT_TRUE)?;
    let false_values = tokens("false_values", &DEFAULT_FALSE)?;
    let mut overlap: Vec<&String> = true_values
        .iter()
        .filter(|v| false_values.contains(v))
        .collect();
    overlap.sort();
    overlap.dedup();
    if !overlap.is_empty() {
        let list: Vec<&str> = overlap.iter().map(|s| s.as_str()).collect();
        return Err(Error::invalid(format!(
            "{place}: {} is both a true and a false value",
            list.join(", ")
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
        ],
        &[],
    )?;
    let on_cast_error = choice(
        data.get("on_cast_error"),
        "quality.on_cast_error",
        &CAST_ERROR_ACTIONS,
        "fail",
    )?;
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
    duplicated.sort();
    duplicated.dedup();
    if !duplicated.is_empty() {
        return Err(Error::invalid(format!(
            "quality.rules: duplicate rule name(s) {}",
            duplicated.join(", ")
        )));
    }
    let ratio = match data.get("max_rejected_ratio") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) if n.as_f64().is_some_and(|r| (0.0..=1.0).contains(&r)) => {
            n.as_f64()
        }
        Some(_) => {
            return Err(Error::invalid(
                "quality.max_rejected_ratio must be a number between 0 and 1",
            ));
        }
    };
    let quarantine = if is_null(data.get("quarantine")) {
        None
    } else {
        let q = mapping(
            data.get("quarantine"),
            "quality.quarantine",
            &["path", "mode"],
            &["path"],
        )?;
        Some(Quarantine {
            location: location(&q["path"], "quality.quarantine.path")?,
            overwrite: choice(
                q.get("mode"),
                "quality.quarantine.mode",
                &["append", "overwrite"],
                "append",
            )? == "overwrite",
        })
    };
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
    })
}

fn parse_rule(value: &Value, place: &str) -> Result<Vec<Rule>> {
    let Some(obj) = value.as_object().filter(|o| o.contains_key("type")) else {
        return Err(Error::invalid(format!(
            "{place} must be a mapping with a 'type'"
        )));
    };
    let rule_type = match obj.get("type") {
        Some(Value::String(t)) if RULE_TYPES.contains(&t.as_str()) => t.clone(),
        other => {
            return Err(Error::invalid(format!(
                "{place}.type must be one of {}; got {}",
                RULE_TYPES.join(", "),
                other.cloned().unwrap_or(Value::Null)
            )));
        }
    };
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

    if rule_type == "not_null" || rule_type == "unique" {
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
        return Ok(vec![Rule {
            kind,
            name,
            action,
            columns,
        }]);
    }
    if rule_type == "expression" {
        let Some(name) = name else {
            return Err(Error::invalid(format!(
                "{place}.name is required for expression rules"
            )));
        };
        let Some(expression) = opt_string(data.get("expression"), &format!("{place}.expression"))?
        else {
            return Err(Error::invalid(format!("{place}.expression is required")));
        };
        return Ok(vec![Rule {
            kind: RuleKind::Expression(expression),
            name,
            action,
            columns: vec![],
        }]);
    }
    let column = match data.get("column") {
        None | Some(Value::Null) => {
            return Err(Error::invalid(format!("{place}.column is required")));
        }
        Some(v) => string(v, &format!("{place}.column"))?,
    };
    let name = name.unwrap_or_else(|| format!("{rule_type}:{column}"));
    let kind = match rule_type.as_str() {
        "accepted_values" => {
            let values = match data.get("values") {
                Some(Value::Array(items)) if !items.is_empty() => items
                    .iter()
                    .enumerate()
                    .map(|(i, v)| scalar(v, &format!("{place}.values[{i}]")))
                    .collect::<Result<Vec<_>>>()?,
                _ => {
                    return Err(Error::invalid(format!(
                        "{place}.values must be a non-empty list"
                    )));
                }
            };
            RuleKind::AcceptedValues(values)
        }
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
            RuleKind::Range {
                min,
                max,
                inclusive: boolean(data.get("inclusive"), &format!("{place}.inclusive"), true)?,
            }
        }
        _ => {
            let pattern = match data.get("pattern") {
                None | Some(Value::Null) => {
                    return Err(Error::invalid(format!("{place}.pattern is required")));
                }
                Some(v) => string(v, &format!("{place}.pattern"))?,
            };
            RuleKind::Regex(pattern)
        }
    };
    Ok(vec![Rule {
        kind,
        name,
        action,
        columns: vec![column],
    }])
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
            .map(|s| s.as_str())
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
    let mut merge_keys = None;
    if !is_null(data.get("merge_keys")) {
        if mode != Mode::Merge {
            return Err(Error::invalid(
                "target.merge_keys is only valid with target.mode: merge",
            ));
        }
        merge_keys = Some(names(
            data.get("merge_keys"),
            "target.merge_keys",
            true,
            &[],
        )?);
    }
    if mode == Mode::Merge && merge_keys.is_none() {
        match dedup {
            None => {
                return Err(Error::invalid(
                    "target.mode merge needs target.merge_keys or deduplicate.keys",
                ));
            }
            Some(d) => merge_keys = Some(d.keys.clone()),
        }
    }
    if mode == Mode::OverwritePartitions && partition_by.is_empty() {
        return Err(Error::invalid(
            "target.mode overwrite_partitions needs target.partition_by",
        ));
    }
    let bad: Vec<&str> = partition_by
        .iter()
        .filter(|c| AUDIT_COLUMNS.contains(&c.as_str()))
        .map(|s| s.as_str())
        .collect();
    if !bad.is_empty() {
        return Err(Error::invalid(format!(
            "target.partition_by cannot use {}",
            bad.join(", ")
        )));
    }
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
        Ok(count(own.get(key), &format!("{place}.{key}"), 1)?.map(|v| v as usize))
    };
    Ok(RustOptions {
        target_partitions: positive("target_partitions")?,
        max_rows_per_file: positive("max_rows_per_file")?,
        row_group_size: positive("row_group_size")?,
        batch_size: positive("batch_size")?,
    })
}

fn cross_checks(source: &Source, quality: &Quality, target: &Target) -> Result<()> {
    let mut locations = vec![
        ("source.path", &source.location),
        ("target.path", &target.location),
    ];
    if let Some(q) = &quality.quarantine {
        locations.push(("quality.quarantine.path", &q.location));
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

    fn invalid(job: Value) -> String {
        match parse_job(&job) {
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
        assert!(invalid(with("transform", json!({"selct": ["a"]}))).contains("unknown key"));
        assert!(
            invalid(json!({"version": 2, "source": {"path": "a"}, "target": {"path": "b"}}))
                .contains("version")
        );
        assert!(invalid(json!({"version": 1})).contains("source is required"));
        assert!(
            invalid(with(
                "transform",
                json!({"select": ["a"], "exclude": ["b"]})
            ))
            .contains("together")
        );
        assert!(
            invalid(with("transform", json!({"rename": {"_source": "x"}}))).contains("audit block")
        );
        assert!(
            invalid(with(
                "transform",
                json!({"lowercase": ["a"], "uppercase": ["a"]})
            ))
            .contains("both")
        );
        assert!(
            invalid(with("transform", json!({"cast": {"a": "integer"}}))).contains("unknown type")
        );
        assert!(
            invalid(with(
                "transform",
                json!({"cast": {"a": {"type": "int", "format": "%Y"}}})
            ))
            .contains("only valid")
        );
        assert!(
            invalid(with(
                "transform",
                json!({"cast": {"a": {"type": "double", "thousands_separator": "."}}})
            ))
            .contains("differ")
        );
        assert!(invalid(with("transform", json!({"cast": {"a": {"type": "boolean", "true_values": ["x"], "false_values": ["X"]}}}))).contains("both a true"));
        assert!(invalid(with("transform", json!({"null_values": [true]}))).contains("null_values"));
        assert!(
            invalid(with("engine_options", json!({"rust": {"threads": 2}})))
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
            invalid(with(
                "quality",
                json!({"rules": [{"type": "expression", "expression": "1"}]})
            ))
            .contains("name is required")
        );
        assert!(
            invalid(with(
                "quality",
                json!({"rules": [{"type": "range", "column": "x"}]})
            ))
            .contains("min, max")
        );
        assert!(
            invalid(with(
                "quality",
                json!({"rules": [{"type": "not_null", "columns": ["a"], "action": "quarantine"}]})
            ))
            .contains("quarantine.path")
        );
        assert!(invalid(with("quality", json!({"rules": [{"type": "not_null", "columns": ["a"]}, {"type": "not_null", "columns": ["a"]}]}))).contains("duplicate"));
        assert!(invalid(with("quality", json!({"max_rejected_ratio": 1.5}))).contains("between"));
    }

    #[test]
    fn target_checks() {
        assert!(invalid(with("target", json!({"mode": "merge"}))).contains("merge_keys"));
        assert!(
            invalid(with("target", json!({"mode": "overwrite_partitions"})))
                .contains("partition_by")
        );
        assert!(invalid(with("target", json!({"merge_keys": ["a"]}))).contains("only valid"));
        assert!(
            invalid(with("target", json!({"path": "/lake/b/x"}))).contains("different locations")
        );
        assert!(
            invalid(with("source", json!({"s3": {"endpoint_url": "http://x"}})))
                .contains("allow_http")
        );
        assert!(invalid(with("target", json!({"path": "gs://x"}))).contains("unsupported scheme"));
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
