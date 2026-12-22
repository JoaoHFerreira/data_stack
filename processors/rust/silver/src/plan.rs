//! Resolve a job against the bronze schema: which columns, with which names and types.
//!
//! Every schema-dependent check of the spec happens here and is a runtime error (exit 1),
//! before any data is processed. Port of `plan.py` of the DuckDB/Spark engines.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use arrow::datatypes::{DataType, Field, Schema, SchemaRef, TimeUnit};

use crate::error::{Error, Result};
use crate::job::{
    AUDIT_COLUMNS, CastSpec, HIDDEN_PREFIX, INGESTED_AT, Job, LINEAGE, PROCESSED_AT, RECORD_HASH,
    Rule, RuleKind, SOURCE_COL, Scope, Transform,
};
use crate::naming::snake_case;
use crate::types::{LiteralError, Scalar, SilverType, Value, convert_literal};

/// Category of a (normalised) bronze type.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Category {
    String,
    Integer,
    Float,
    Decimal,
    Boolean,
    Date,
    Timestamp,
    Binary,
    Other,
}

impl Category {
    pub fn of(data_type: &DataType) -> Category {
        match data_type {
            DataType::Utf8 | DataType::LargeUtf8 | DataType::Utf8View => Category::String,
            DataType::Int8
            | DataType::Int16
            | DataType::Int32
            | DataType::Int64
            | DataType::UInt8
            | DataType::UInt16
            | DataType::UInt32
            | DataType::UInt64 => Category::Integer,
            DataType::Float16 | DataType::Float32 | DataType::Float64 => Category::Float,
            DataType::Decimal128(..) => Category::Decimal,
            DataType::Boolean => Category::Boolean,
            DataType::Date32 => Category::Date,
            DataType::Timestamp(..) => Category::Timestamp,
            DataType::Binary
            | DataType::LargeBinary
            | DataType::BinaryView
            | DataType::FixedSizeBinary(_) => Category::Binary,
            _ => Category::Other,
        }
    }

    pub fn name(&self) -> &'static str {
        match self {
            Category::String => "string",
            Category::Integer => "integer",
            Category::Float => "float",
            Category::Decimal => "decimal",
            Category::Boolean => "boolean",
            Category::Date => "date",
            Category::Timestamp => "timestamp",
            Category::Binary => "binary",
            Category::Other => "other",
        }
    }
}

/// The Arrow type of a silver type.
pub fn arrow_type(t: SilverType) -> DataType {
    match t {
        SilverType::String => DataType::Utf8,
        SilverType::Int => DataType::Int32,
        SilverType::BigInt => DataType::Int64,
        SilverType::Double => DataType::Float64,
        SilverType::Decimal(p, s) => DataType::Decimal128(p, s),
        SilverType::Boolean => DataType::Boolean,
        SilverType::Date => DataType::Date32,
        SilverType::Timestamp => timestamp_type(),
    }
}

pub fn timestamp_type() -> DataType {
    DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()))
}

/// A business column of the output.
#[derive(Debug, Clone)]
pub struct Column {
    /// Silver name.
    pub name: String,
    /// Bronze name.
    pub source: String,
    pub category: Category,
    pub input_type: DataType,
    pub cast: Option<CastSpec>,
    /// The silver view of the column after the cast step; None for binary/other.
    pub silver_type: Option<SilverType>,
    /// Arrow type in the output.
    pub output_type: DataType,
    /// Category of the output values (drives canonical text, comparisons).
    pub output_category: Category,
}

#[derive(Debug, Clone)]
pub enum RuleLiterals {
    Values(Vec<Value>),
    Range(Option<Value>, Option<Value>),
}

#[derive(Debug, Clone)]
pub struct Plan {
    pub columns: Vec<Column>,
    /// Lineage columns present in bronze (always kept in the flow).
    pub lineage: Vec<(String, DataType)>,
    pub keep_lineage: bool,
    pub trim: HashSet<String>,
    pub nullify: HashSet<String>,
    pub empty_to_null: HashSet<String>,
    pub lowercase: HashSet<String>,
    pub uppercase: HashSet<String>,
    pub defaults: HashMap<String, Value>,
    pub rule_literals: HashMap<String, RuleLiterals>,
    pub hash_columns: Vec<String>,
    pub processed_at: bool,
    pub record_hash: bool,
}

impl Plan {
    pub fn column(&self, name: &str) -> Option<&Column> {
        self.columns.iter().find(|c| c.name == name)
    }

    pub fn business_names(&self) -> Vec<String> {
        self.columns.iter().map(|c| c.name.clone()).collect()
    }

    /// Columns that travel through the pipeline: business + lineage present.
    pub fn flow_names(&self) -> Vec<String> {
        let mut names = self.business_names();
        names.extend(self.lineage.iter().map(|(n, _)| n.clone()));
        names
    }

    /// Schema of the curated rows (business + lineage).
    pub fn flow_schema(&self) -> SchemaRef {
        let mut fields: Vec<Field> = self
            .columns
            .iter()
            .map(|c| Field::new(&c.name, c.output_type.clone(), true))
            .collect();
        fields.extend(
            self.lineage
                .iter()
                .map(|(n, t)| Field::new(n, t.clone(), true)),
        );
        Arc::new(Schema::new(fields))
    }

    pub fn output_names(&self) -> Vec<String> {
        let mut names = self.business_names();
        if self.keep_lineage {
            names.extend(self.lineage.iter().map(|(n, _)| n.clone()));
        }
        if self.processed_at {
            names.push(PROCESSED_AT.into());
        }
        if self.record_hash {
            names.push(RECORD_HASH.into());
        }
        names
    }

    /// The bronze column an output column comes from; `None` for the ones the job adds.
    pub fn source_of(&self, name: &str) -> Option<&str> {
        if let Some(column) = self.column(name) {
            return Some(&column.source);
        }
        let lineage = self.lineage.iter().find(|(n, _)| n == name);
        lineage.map(|(n, _)| n.as_str())
    }

    /// Output category of a flow column.
    pub fn category_of(&self, name: &str) -> Option<Category> {
        if let Some(c) = self.column(name) {
            return Some(c.output_category);
        }
        self.lineage
            .iter()
            .find(|(n, _)| n == name)
            .map(|(_, t)| Category::of(t))
    }

    /// The silver view of a flow column (for literals), None for binary/other.
    pub fn silver_type_of(&self, name: &str) -> Option<SilverType> {
        if let Some(c) = self.column(name) {
            return c.silver_type;
        }
        match self.category_of(name)? {
            Category::Timestamp => Some(SilverType::Timestamp),
            Category::String => Some(SilverType::String),
            other => silver_view(other, &DataType::Null),
        }
    }

    /// Output kind name as the spec's partition rules use it.
    pub fn kind_of(&self, name: &str) -> String {
        if let Some(c) = self.column(name)
            && let Some(cast) = &c.cast
        {
            return cast.silver_type.kind().to_string();
        }
        match self.category_of(name) {
            Some(Category::Float) => "double".into(),
            Some(c) => c.name().into(),
            None => "other".into(),
        }
    }
}

fn silver_view(category: Category, data_type: &DataType) -> Option<SilverType> {
    match category {
        Category::String => Some(SilverType::String),
        Category::Integer => Some(SilverType::BigInt),
        Category::Float => Some(SilverType::Double),
        Category::Decimal => match data_type {
            DataType::Decimal128(p, s) => Some(SilverType::Decimal(*p, *s)),
            _ => None,
        },
        Category::Boolean => Some(SilverType::Boolean),
        Category::Date => Some(SilverType::Date),
        Category::Timestamp => Some(SilverType::Timestamp),
        Category::Binary | Category::Other => None,
    }
}

fn category_of_silver(t: SilverType) -> Category {
    match t {
        SilverType::String => Category::String,
        SilverType::Int | SilverType::BigInt => Category::Integer,
        SilverType::Double => Category::Float,
        SilverType::Decimal(..) => Category::Decimal,
        SilverType::Boolean => Category::Boolean,
        SilverType::Date => Category::Date,
        SilverType::Timestamp => Category::Timestamp,
    }
}

/// Which (input category -> target kind) casts exist.
pub fn cast_supported(category: Category, target: SilverType) -> bool {
    let kind = target.kind();
    match category {
        Category::String => true,
        Category::Integer => matches!(
            kind,
            "string" | "int" | "bigint" | "double" | "decimal" | "boolean"
        ),
        Category::Float => matches!(kind, "int" | "bigint" | "double" | "decimal"),
        Category::Decimal => matches!(kind, "string" | "int" | "bigint" | "double" | "decimal"),
        Category::Boolean => matches!(kind, "string" | "int" | "bigint" | "double" | "boolean"),
        Category::Date | Category::Timestamp => matches!(kind, "string" | "date" | "timestamp"),
        Category::Binary | Category::Other => false,
    }
}

const PARTITION_KINDS: [&str; 6] = ["string", "int", "bigint", "integer", "date", "boolean"];

/// Build the plan. `inputs` is the normalised bronze schema (file columns, then
/// partition columns).
pub fn build(job: &Job, inputs: &Schema) -> Result<Plan> {
    let bronze = BronzeColumns::new(inputs)?;
    let t = &job.transform;
    let business = bronze.business_fields(t)?;
    let named = silver_names(t, &business)?;
    let silver = SilverNames(named.iter().map(|(n, _)| n.clone()).collect());

    let cast_names: Vec<String> = t.cast.iter().map(|c| c.column.clone()).collect();
    silver.require(&cast_names, "transform.cast")?;
    let default_names: HashSet<&str> = t.defaults.iter().map(|(n, _)| n.as_str()).collect();
    let columns = named
        .iter()
        .map(|(new, f)| build_column(t, new, f, default_names.contains(new.as_str())))
        .collect::<Result<Vec<_>>>()?;

    let mut plan = Plan {
        columns,
        lineage: bronze.lineage(),
        keep_lineage: job.audit.keep_lineage,
        trim: HashSet::new(),
        nullify: HashSet::new(),
        empty_to_null: HashSet::new(),
        lowercase: HashSet::new(),
        uppercase: HashSet::new(),
        defaults: HashMap::new(),
        rule_literals: HashMap::new(),
        hash_columns: Vec::new(),
        processed_at: job.audit.processed_at,
        record_hash: job.audit.record_hash,
    };
    plan.resolve_cleaning(t, &silver)?;
    plan.resolve_defaults(t, &silver)?;

    let flow = plan.flow_names();
    if let Some(d) = &job.deduplicate {
        require_flow(&d.keys, &flow, "deduplicate.keys")?;
        require_flow(&d.order_by, &flow, "deduplicate.order_by")?;
    }
    for rule in &job.quality.rules {
        check_rule(rule, &mut plan, &flow)?;
    }
    if job.audit.record_hash {
        plan.resolve_hash_columns(job, &silver)?;
    }
    plan.check_target(job)?;
    Ok(plan)
}

/// The bronze schema, indexed by name.
struct BronzeColumns<'a> {
    fields: Vec<&'a Field>,
    by_name: HashMap<&'a str, &'a Field>,
}

impl<'a> BronzeColumns<'a> {
    fn new(inputs: &'a Schema) -> Result<Self> {
        let fields: Vec<&Field> = inputs
            .fields()
            .iter()
            .map(std::convert::AsRef::as_ref)
            .collect();
        if let Some(f) = fields.iter().find(|f| f.name().starts_with(HIDDEN_PREFIX)) {
            return Err(Error::runtime(format!(
                "bronze column '{}' uses the reserved prefix {HIDDEN_PREFIX}",
                f.name()
            )));
        }
        let by_name = fields.iter().map(|f| (f.name().as_str(), *f)).collect();
        Ok(Self { fields, by_name })
    }

    fn require(&self, names: &[String], place: &str) -> Result<()> {
        let missing: Vec<&str> = names
            .iter()
            .filter(|n| !self.by_name.contains_key(n.as_str()))
            .map(String::as_str)
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        let available: Vec<&str> = self.fields.iter().map(|f| f.name().as_str()).collect();
        Err(Error::runtime(format!(
            "{place}: column(s) {} not found in bronze; available: {}",
            missing.join(", "),
            available.join(", ")
        )))
    }

    /// select / exclude, then the rename keys must all be among the kept columns.
    fn business_fields(&self, t: &Transform) -> Result<Vec<&'a Field>> {
        let mut business: Vec<&Field> = self
            .fields
            .iter()
            .copied()
            .filter(|f| !LINEAGE.contains(&f.name().as_str()))
            .collect();
        if let Some(select) = &t.select {
            self.require(select, "transform.select")?;
            business = select.iter().map(|n| self.by_name[n.as_str()]).collect();
        }
        if !t.exclude.is_empty() {
            self.require(&t.exclude, "transform.exclude")?;
            business.retain(|f| !t.exclude.contains(f.name()));
        }
        let rename_keys: Vec<String> = t.rename.iter().map(|(k, _)| k.clone()).collect();
        self.require(&rename_keys, "transform.rename")?;
        let kept: HashSet<&str> = business.iter().map(|f| f.name().as_str()).collect();
        let dropped: Vec<&str> = rename_keys
            .iter()
            .filter(|k| !kept.contains(k.as_str()))
            .map(String::as_str)
            .collect();
        if !dropped.is_empty() {
            return Err(Error::runtime(format!(
                "transform.rename: column(s) {} are not selected",
                dropped.join(", ")
            )));
        }
        Ok(business)
    }

    /// Lineage columns present in bronze.
    fn lineage(&self) -> Vec<(String, DataType)> {
        LINEAGE
            .iter()
            .filter_map(|n| {
                self.by_name
                    .get(n)
                    .map(|f| (n.to_string(), f.data_type().clone()))
            })
            .collect()
    }
}

/// Rename / `snake_case` every business column, refusing clashes and reserved names.
fn silver_names<'a>(t: &Transform, business: &[&'a Field]) -> Result<Vec<(String, &'a Field)>> {
    let rename: HashMap<&str, &str> = t
        .rename
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_str()))
        .collect();
    let named = business
        .iter()
        .map(|f| Ok((silver_name(t, &rename, f)?, *f)))
        .collect::<Result<Vec<_>>>()?;
    let mut seen: HashMap<&str, &str> = HashMap::new();
    for (new, f) in &named {
        if let Some(previous) = seen.get(new.as_str()) {
            return Err(Error::runtime(format!(
                "columns '{previous}' and '{}' both become '{new}'",
                f.name()
            )));
        }
        if AUDIT_COLUMNS.contains(&new.as_str()) || new.starts_with(HIDDEN_PREFIX) {
            return Err(Error::runtime(format!(
                "column '{}' becomes the reserved name '{new}'",
                f.name()
            )));
        }
        seen.insert(new, f.name());
    }
    Ok(named)
}

fn silver_name(t: &Transform, rename: &HashMap<&str, &str>, f: &Field) -> Result<String> {
    if let Some(new) = rename.get(f.name().as_str()) {
        return Ok((*new).to_string());
    }
    if !t.snake_case || f.name().starts_with('_') {
        return Ok(f.name().clone());
    }
    let new = snake_case(f.name());
    if new.is_empty() {
        return Err(Error::runtime(format!(
            "transform.snake_case: column '{}' has no usable characters",
            f.name()
        )));
    }
    Ok(new)
}

/// The business column names after rename / `snake_case`.
struct SilverNames(Vec<String>);

impl SilverNames {
    fn require(&self, cols: &[String], place: &str) -> Result<()> {
        let missing: Vec<&str> = cols
            .iter()
            .filter(|n| !self.0.contains(n))
            .map(String::as_str)
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        Err(Error::runtime(format!(
            "{place}: column(s) {} not found; silver columns are: {}",
            missing.join(", "),
            self.0.join(", ")
        )))
    }
}

fn build_column(t: &Transform, new: &str, f: &Field, has_default: bool) -> Result<Column> {
    let category = Category::of(f.data_type());
    let spec = t.cast_for(new).cloned();
    let (silver_type, output_type, output_category) = if let Some(spec) = &spec {
        check_cast(new, f, category, spec)?;
        (
            Some(spec.silver_type),
            arrow_type(spec.silver_type),
            category_of_silver(spec.silver_type),
        )
    } else {
        let view = silver_view(category, f.data_type());
        // A default widens the column like SQL coalesce(col, <bigint|double>).
        let output = match category {
            Category::Integer if has_default => DataType::Int64,
            Category::Float if has_default => DataType::Float64,
            Category::String => DataType::Utf8,
            Category::Timestamp => timestamp_type(),
            _ => f.data_type().clone(),
        };
        (view, output, category)
    };
    Ok(Column {
        name: new.to_string(),
        source: f.name().clone(),
        category,
        input_type: f.data_type().clone(),
        cast: spec,
        silver_type,
        output_type,
        output_category,
    })
}

fn check_cast(new: &str, f: &Field, category: Category, spec: &CastSpec) -> Result<()> {
    if !cast_supported(category, spec.silver_type) {
        let hint = if category == Category::Float && spec.silver_type == SilverType::String {
            " (cast it to decimal(p,s) instead)"
        } else {
            ""
        };
        return Err(Error::runtime(format!(
            "transform.cast.{new}: cannot cast {} to {}{hint}",
            f.data_type(),
            spec.silver_type
        )));
    }
    if (spec.decimal_separator != '.' || spec.thousands_separator.is_some())
        && category != Category::String
    {
        return Err(Error::runtime(format!(
            "transform.cast.{new}: separators need a string column, {new} is {}",
            category.name()
        )));
    }
    if spec.format.is_some() && category != Category::String {
        return Err(Error::runtime(format!(
            "transform.cast.{new}: format needs a string column, {new} is {}",
            category.name()
        )));
    }
    Ok(())
}

fn list_scope(cols: &[String]) -> Scope {
    if cols.is_empty() {
        Scope::None
    } else {
        Scope::Columns(cols.to_vec())
    }
}

impl Plan {
    fn string_inputs(&self) -> Vec<String> {
        self.columns
            .iter()
            .filter(|c| c.category == Category::String)
            .map(|c| c.name.clone())
            .collect()
    }

    fn resolve_cleaning(&mut self, t: &Transform, silver: &SilverNames) -> Result<()> {
        let string_inputs = self.string_inputs();
        let scoped =
            |value: &Scope, place: &str| scoped_columns(value, place, &string_inputs, silver);
        self.trim = scoped(&t.trim, "transform.trim")?;
        self.empty_to_null = scoped(&t.empty_to_null, "transform.empty_to_null")?;
        if !t.null_values.is_empty() {
            self.nullify = string_inputs.iter().cloned().collect();
        }
        self.lowercase = scoped(&list_scope(&t.lowercase), "transform.lowercase")?;
        self.uppercase = scoped(&list_scope(&t.uppercase), "transform.uppercase")?;
        Ok(())
    }

    fn resolve_defaults(&mut self, t: &Transform, silver: &SilverNames) -> Result<()> {
        for (name, value) in &t.defaults {
            silver.require(std::slice::from_ref(name), "transform.defaults")?;
            let column = self.column(name).unwrap();
            let place = format!("transform.defaults.{name}");
            let Some(silver_type) = column.silver_type else {
                return Err(Error::runtime(format!(
                    "{place}: column {name} has type {}; no literal possible",
                    column.input_type
                )));
            };
            let converted = literal(value, silver_type, &place, name)?;
            self.defaults.insert(name.clone(), converted);
        }
        Ok(())
    }

    fn resolve_hash_columns(&mut self, job: &Job, silver: &SilverNames) -> Result<()> {
        let hashed = job
            .audit
            .record_hash_columns
            .clone()
            .unwrap_or_else(|| self.business_names());
        silver.require(&hashed, "audit.record_hash_columns")?;
        for name in &hashed {
            let column = self.column(name).unwrap();
            if column.output_category == Category::Other {
                return Err(Error::runtime(format!(
                    "audit.record_hash: column {name} has type {}, which cannot be hashed",
                    column.input_type
                )));
            }
        }
        self.hash_columns = hashed;
        Ok(())
    }

    /// Partition columns and merge keys must be output columns.
    fn check_target(&self, job: &Job) -> Result<()> {
        let output = self.output_names();
        for name in &job.target.partition_by {
            self.check_partition_column(name, &output)?;
        }
        if job.target.partition_by.len() == output.len() {
            return Err(Error::runtime(
                "target.partition_by uses every column; nothing would be left in the files",
            ));
        }
        if job.target.mode != crate::job::Mode::Merge {
            return Ok(());
        }
        require_flow(
            job.target.merge_keys.as_deref().unwrap_or_default(),
            &output,
            "target.merge_keys",
        )?;
        let order = job
            .deduplicate
            .as_ref()
            .map_or_else(|| vec![INGESTED_AT.to_string()], |d| d.order_by.clone());
        require_flow(&order, &output, "merge ordering (deduplicate.order_by)")
    }

    fn check_partition_column(&self, name: &str, output: &[String]) -> Result<()> {
        if !output.iter().any(|o| o == name) {
            return Err(Error::runtime(format!(
                "target.partition_by: column {name} is not in the output ({})",
                output.join(", ")
            )));
        }
        let kind = self.kind_of(name);
        if !PARTITION_KINDS.contains(&kind.as_str()) {
            return Err(Error::runtime(format!(
                "target.partition_by: column {name} is {kind}; partition by string, int, bigint, date or boolean"
            )));
        }
        Ok(())
    }
}

/// A cleaning scope resolved to column names; listed columns must be bronze strings.
fn scoped_columns(
    value: &Scope,
    place: &str,
    string_inputs: &[String],
    silver: &SilverNames,
) -> Result<HashSet<String>> {
    let cols = match value {
        Scope::None => return Ok(HashSet::new()),
        Scope::All => return Ok(string_inputs.iter().cloned().collect()),
        Scope::Columns(cols) => cols,
    };
    silver.require(cols, place)?;
    let bad: Vec<&str> = cols
        .iter()
        .filter(|c| !string_inputs.contains(c))
        .map(String::as_str)
        .collect();
    if !bad.is_empty() {
        return Err(Error::runtime(format!(
            "{place}: column(s) {} are not strings in bronze",
            bad.join(", ")
        )));
    }
    Ok(cols.iter().cloned().collect())
}

fn require_flow(names: &[String], flow: &[String], place: &str) -> Result<()> {
    let missing: Vec<&str> = names
        .iter()
        .filter(|n| !flow.contains(n))
        .map(std::string::String::as_str)
        .collect();
    if !missing.is_empty() {
        return Err(Error::runtime(format!(
            "{place}: column(s) {} not found; columns are: {}",
            missing.join(", "),
            flow.join(", ")
        )));
    }
    Ok(())
}

fn literal(value: &Scalar, t: SilverType, place: &str, column: &str) -> Result<Value> {
    convert_literal(value, t).map_err(|LiteralError(msg)| {
        Error::runtime(format!("{place}: {msg} (column {column} is {t})"))
    })
}

fn check_rule(rule: &Rule, plan: &mut Plan, flow: &[String]) -> Result<()> {
    let place = format!("quality rule {}", rule.name);
    if matches!(rule.kind, RuleKind::Expression(_)) {
        return Ok(());
    }
    require_flow(&rule.columns, flow, &place)?;
    let name = rule.column();
    match &rule.kind {
        RuleKind::NotNull | RuleKind::Unique | RuleKind::Expression(_) => Ok(()),
        RuleKind::Regex(pattern) => {
            if plan.category_of(name) != Some(Category::String) {
                return Err(Error::runtime(format!(
                    "{place}: regex rules need a string column, {name} is {}",
                    plan.kind_of(name)
                )));
            }
            regex::Regex::new(pattern)
                .map_err(|e| Error::runtime(format!("{place}: invalid pattern: {e}")))?;
            Ok(())
        }
        RuleKind::AcceptedValues(values) => {
            let t = rule_type(plan, name, &place)?;
            let converted = values
                .iter()
                .map(|v| literal(v, t, &place, name))
                .collect::<Result<Vec<_>>>()?;
            plan.rule_literals
                .insert(rule.name.clone(), RuleLiterals::Values(converted));
            Ok(())
        }
        RuleKind::Range { min, max, .. } => {
            let t = rule_type(plan, name, &place)?;
            let low = min
                .as_ref()
                .map(|v| literal(v, t, &place, name))
                .transpose()?;
            let high = max
                .as_ref()
                .map(|v| literal(v, t, &place, name))
                .transpose()?;
            plan.rule_literals
                .insert(rule.name.clone(), RuleLiterals::Range(low, high));
            Ok(())
        }
    }
}

fn rule_type(plan: &Plan, name: &str, place: &str) -> Result<SilverType> {
    if name == INGESTED_AT {
        return Ok(SilverType::Timestamp);
    }
    if name == SOURCE_COL {
        return Ok(SilverType::String);
    }
    plan.silver_type_of(name).ok_or_else(|| {
        Error::runtime(format!(
            "{place}: column {name} has an unsupported type for this rule"
        ))
    })
}
