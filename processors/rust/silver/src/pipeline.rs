//! The silver pipeline: read -> curate -> validate -> deduplicate -> write, in the step
//! order of `SILVER_JOB_SPEC.md` ("Pipeline").
//!
//! The curated rows are held in memory as Arrow batches between the steps (steps 1-7 run
//! batch by batch; deduplication, unique rules and merge need the whole set).

use std::collections::HashMap;
use std::fmt::Write as _;
use std::sync::Arc;

use arrow::array::{
    Array, ArrayRef, BooleanArray, Int8Array, RecordBatch, StringArray, TimestampMicrosecondArray,
    UInt32Array,
};
use arrow::compute::SortOptions;
use arrow::compute::{cast as arrow_cast, concat_batches, filter_record_batch, take_record_batch};
use arrow::datatypes::{DataType, Field, Schema, SchemaRef};
use arrow::row::{RowConverter, SortField};
use chrono::{DateTime, SecondsFormat, Utc};
use serde_json::{Map, Value as Json, json};
use sha2::{Digest, Sha256};
use tracing::info;

use crate::cast::{canonical, cast_column, clean, compare, fill_default, passthrough, row_values};
use crate::columns;
use crate::error::{Error, Result};
use crate::job::{Job, Mode, PROCESSED_AT, RECORD_HASH, REJECTION_REASON, Rule, RuleKind};
use crate::plan::{self, Category, Plan, RuleLiterals, timestamp_type};
use crate::reader::{Dataset, list_data_files};
use crate::results::RunResult;
use crate::sql::Predicate;
use crate::storage::Storage;
use crate::writer::{DatasetWriter, WriteResult, check_error_if_exists, commit, existing_files};

pub const ENGINE: &str = "rust";
const DEFAULT_BATCH_ROWS: usize = 64 * 1024;

fn rank(action: &str) -> u8 {
    match action {
        "warn" => 1,
        "drop" => 2,
        "quarantine" => 3,
        "fail" => 4,
        _ => 0, // "null"
    }
}

fn rejected(severity: u8) -> bool {
    severity == 2 || severity == 3
}

#[derive(Debug, Default, Clone)]
pub struct Counts {
    pub rows_in: usize,
    pub rows_filtered: usize,
    pub rows_deduplicated: usize,
    pub rows_rejected: usize,
    pub rows_quarantined: usize,
    pub rows_out: usize,
}

pub struct Entry {
    pub rule: String,
    pub action: String,
    pub violations: usize,
}

/// Rows with a per-row reason text (cast failures and violated rules, `"; "`-joined).
struct Flagged {
    batch: RecordBatch,
    reasons: Vec<String>,
}

/// Every SQL text and pattern of the job, compiled before any row is read: a SQL error
/// is exit 1 up front.
struct CompiledChecks<'a> {
    source_filter: Option<Predicate>,
    filters: Vec<Predicate>,
    expressions: HashMap<String, Predicate>,
    regexes: HashMap<String, regex::Regex>,
    /// `cast_failed:<column>` per cast column, in plan order.
    cast_names: Vec<String>,
    row_rules: Vec<&'a Rule>,
}

impl<'a> CompiledChecks<'a> {
    fn compile(
        job: &'a Job,
        plan: &Plan,
        bronze_schema: &SchemaRef,
        flow_schema: &SchemaRef,
    ) -> Result<Self> {
        let source_filter = job
            .source
            .filter
            .as_deref()
            .map(|w| Predicate::compile(w, bronze_schema, "source.where"))
            .transpose()?;
        let filters: Vec<Predicate> = job
            .transform
            .filters
            .iter()
            .enumerate()
            .map(|(i, f)| Predicate::compile(f, flow_schema, &format!("transform.filters[{i}]")))
            .collect::<Result<_>>()?;
        let expressions = job
            .quality
            .rules
            .iter()
            .filter_map(|rule| match &rule.kind {
                RuleKind::Expression(text) => Some((rule, text)),
                _ => None,
            })
            .map(|(rule, text)| {
                let place = format!("quality rule {}", rule.name);
                Ok((
                    rule.name.clone(),
                    Predicate::compile(text, flow_schema, &place)?,
                ))
            })
            .collect::<Result<_>>()?;
        let regexes = job
            .quality
            .rules
            .iter()
            .filter_map(|r| match &r.kind {
                RuleKind::Regex(p) => Some((r.name.clone(), regex::Regex::new(p).ok()?)),
                _ => None,
            })
            .collect();
        let cast_names = plan
            .columns
            .iter()
            .filter(|c| c.cast.is_some())
            .map(|c| format!("cast_failed:{}", c.name))
            .collect();
        Ok(Self {
            source_filter,
            filters,
            expressions,
            regexes,
            cast_names,
            row_rules: job.quality.row_rules(),
        })
    }
}

/// Per-row worst action and the `"; "`-joined names of the checks a row violated.
struct RowVerdicts {
    severity: Vec<u8>,
    reasons: Vec<String>,
}

impl RowVerdicts {
    fn new(rows: usize) -> Self {
        Self {
            severity: vec![0; rows],
            reasons: vec![String::new(); rows],
        }
    }

    /// Returns the number of rows `flag` marks.
    fn record(&mut self, flag: &[bool], name: &str, severity: u8) -> usize {
        let mut count = 0;
        let marked = flag
            .iter()
            .zip(&mut self.severity)
            .zip(&mut self.reasons)
            .filter(|((flagged, _), _)| **flagged);
        for ((_, worst), reason) in marked {
            count += 1;
            *worst = (*worst).max(severity);
            if !reason.is_empty() {
                reason.push_str("; ");
            }
            reason.push_str(name);
        }
        count
    }
}

pub struct Pipeline {
    job: Job,
    run_id: String,
    started_at: DateTime<Utc>,
    counts: Counts,
    quality: Vec<Entry>,
}

impl Pipeline {
    pub fn new(job: Job, run_id: String, started_at: DateTime<Utc>) -> Self {
        Pipeline {
            job,
            run_id,
            started_at,
            counts: Counts::default(),
            quality: Vec::new(),
        }
    }

    pub fn report(&self) -> Map<String, Json> {
        let c = &self.counts;
        let mut out = Map::new();
        out.insert("rows_in".into(), json!(c.rows_in));
        out.insert("rows_filtered".into(), json!(c.rows_filtered));
        out.insert("rows_deduplicated".into(), json!(c.rows_deduplicated));
        out.insert("rows_rejected".into(), json!(c.rows_rejected));
        out.insert("rows_quarantined".into(), json!(c.rows_quarantined));
        out.insert("rows_out".into(), json!(c.rows_out));
        out.insert(
            "quality".into(),
            Json::Array(
                self.quality
                    .iter()
                    .map(
                        |e| json!({"rule": e.rule, "action": e.action, "violations": e.violations}),
                    )
                    .collect(),
            ),
        );
        out
    }

    fn batch_rows(&self) -> usize {
        self.job.options.batch_size.unwrap_or(DEFAULT_BATCH_ROWS)
    }

    pub async fn run(&mut self) -> Result<Map<String, Json>> {
        let job = self.job.clone();
        let source = Storage::open(&job.source.location, &job.source.s3)?;
        let files = list_data_files(&source).await?;
        if files.is_empty() {
            bail!(
                "source path has no parquet files: {}",
                job.source.location.uri()
            );
        }
        let dataset = Dataset::open(&source, files).await?;
        info!(
            files = dataset.files.len(),
            columns = dataset.schema.fields().len(),
            "bronze at {}",
            job.source.location.uri()
        );
        let plan = plan::build(&job, &dataset.schema)?;
        let flow_schema = plan.flow_schema();
        let checks = CompiledChecks::compile(&job, &plan, &dataset.schema, &flow_schema)?;

        // ---------------------------------------------------- steps 1-7, per batch
        let bronze = dataset.batches(self.batch_rows(), checks.source_filter.as_ref())?;
        drop(dataset);
        let mut violations = vec![0usize; checks.cast_names.len() + checks.row_rules.len()];
        let mut kept = Vec::new();
        let mut quarantined = Vec::new();
        let mut evaluated = 0;
        for batch in &bronze {
            self.counts.rows_in += batch.num_rows();
            let (stage, cast_flags) = self.stage(&plan, &flow_schema, batch)?;
            let (stage, cast_flags) = self.filter(&stage, cast_flags, &checks.filters)?;
            evaluated += stage.num_rows();
            let (keep, quarantine) =
                self.row_rules(&plan, &stage, &cast_flags, &checks, &mut violations)?;
            kept.push(keep);
            quarantined.push(quarantine);
        }
        drop(bronze);
        self.counts.rows_filtered = self.counts.rows_in - evaluated;
        self.record_row_rule_counts(&checks, &violations);

        // ---------------------------------------------------------- step 8: dedup
        let kept = merge_flagged(&flow_schema, kept)?;
        let kept = self.deduplicate(&plan, kept)?;

        // -------------------------------------------------- step 9: unique rules
        let (output_rows, unique_quarantine) = self.unique(&kept)?;

        // --------------------------------------------------------- step 10: gates
        if let Err(gate) = self.gates() {
            return Err(self.store_failed_result(gate).await);
        }

        // --------------------------------------------------------- step 11: write
        quarantined.push(unique_quarantine);
        let quarantined = merge_flagged(&flow_schema, quarantined)?;
        self.write(&plan, output_rows, quarantined).await
    }

    /// One quality entry per cast column, then one per row rule, in rule order.
    fn record_row_rule_counts(&mut self, checks: &CompiledChecks, violations: &[usize]) {
        let policy = &self.job.quality.on_cast_error;
        let cast_entries = checks.cast_names.iter().map(|name| (name, policy));
        let rule_entries = checks.row_rules.iter().map(|r| (&r.name, &r.action));
        let entries: Vec<Entry> = cast_entries
            .chain(rule_entries)
            .zip(violations)
            .map(|((rule, action), count)| Entry {
                rule: rule.clone(),
                action: action.clone(),
                violations: *count,
            })
            .collect();
        self.quality.extend(entries);
        info!(
            rows_in = self.counts.rows_in,
            filtered = self.counts.rows_filtered,
            rejected = self.counts.rows_rejected,
            quarantined = self.counts.rows_quarantined,
            "row rules evaluated"
        );
    }

    // ------------------------------------------------------------ steps 2-5

    fn stage(
        &self,
        plan: &Plan,
        flow_schema: &SchemaRef,
        batch: &RecordBatch,
    ) -> Result<(RecordBatch, Vec<Vec<bool>>)> {
        let schema = batch.schema();
        let mut columns: Vec<ArrayRef> = Vec::with_capacity(flow_schema.fields().len());
        let mut flags = Vec::new();
        for column in &plan.columns {
            let raw = batch.column(schema.index_of(&column.source)?).clone();
            let (value, failed) = self.stage_column(plan, column, raw)?;
            columns.push(value);
            flags.extend(failed);
        }
        for (name, data_type) in &plan.lineage {
            let raw = batch.column(schema.index_of(name)?).clone();
            columns.push(if raw.data_type() == data_type {
                raw
            } else {
                arrow_cast(&raw, data_type)?
            });
        }
        Ok((RecordBatch::try_new(flow_schema.clone(), columns)?, flags))
    }

    /// Clean, cast and default one column; the flags mark cast failures (cast columns only).
    fn stage_column(
        &self,
        plan: &Plan,
        column: &plan::Column,
        raw: ArrayRef,
    ) -> Result<(ArrayRef, Option<Vec<bool>>)> {
        let rows = raw.len();
        let cleaned = if column.category == Category::String {
            clean(&raw, &column.name, plan, &self.job.transform.null_values)
        } else {
            raw
        };
        let default = plan.defaults.get(&column.name);
        if column.cast.is_none() {
            let value = passthrough(column, &cleaned)?;
            let value = match default {
                Some(d) => fill_default(&value, d, &vec![true; rows])?,
                None => value,
            };
            return Ok((value, None));
        }
        let value = cast_column(column, &cleaned)?;
        let failed: Vec<bool> = (0..rows)
            .map(|i| cleaned.is_valid(i) && value.is_null(i))
            .collect();
        let policy_null = self.job.quality.on_cast_error == "null";
        let value = match default {
            Some(d) => {
                let fill: Vec<bool> = failed.iter().map(|f| policy_null || !f).collect();
                fill_default(&value, d, &fill)?
            }
            None => value,
        };
        Ok((value, Some(failed)))
    }

    // -------------------------------------------------------------- step 6

    fn filter(
        &self,
        stage: &RecordBatch,
        flags: Vec<Vec<bool>>,
        filters: &[Predicate],
    ) -> Result<(RecordBatch, Vec<Vec<bool>>)> {
        if filters.is_empty() {
            return Ok((stage.clone(), flags));
        }
        let rows = stage.num_rows();
        let mut keep = vec![true; rows];
        for f in filters {
            for (k, t) in keep.iter_mut().zip(f.is_true(stage)?) {
                *k &= t;
            }
        }
        if self.job.quality.on_cast_error != "null" {
            // a cast failure is never removed by a filter
            for flag in &flags {
                for (k, failed) in keep.iter_mut().zip(flag) {
                    *k |= *failed;
                }
            }
        }
        let mask = BooleanArray::from(keep.clone());
        let filtered = filter_record_batch(stage, &mask)?;
        let flags = flags
            .into_iter()
            .map(|f| {
                f.into_iter()
                    .zip(&keep)
                    .filter(|(_, k)| **k)
                    .map(|(v, _)| v)
                    .collect()
            })
            .collect();
        Ok((filtered, flags))
    }

    // -------------------------------------------------------------- step 7

    #[allow(clippy::too_many_arguments)]
    fn row_rules(
        &mut self,
        plan: &Plan,
        stage: &RecordBatch,
        cast_flags: &[Vec<bool>],
        checks: &CompiledChecks,
        violations: &mut [usize],
    ) -> Result<(Flagged, Flagged)> {
        let policy = self.job.quality.on_cast_error.clone();
        let mut flags: Vec<(Vec<bool>, &str, &str)> = cast_flags
            .iter()
            .zip(&checks.cast_names)
            .map(|(f, n)| (f.clone(), n.as_str(), policy.as_str()))
            .collect();
        for rule in &checks.row_rules {
            let flag = violation(plan, stage, rule, &checks.expressions, &checks.regexes)?;
            flags.push((flag, rule.name.as_str(), rule.action.as_str()));
        }
        let mut verdicts = RowVerdicts::new(stage.num_rows());
        for (count, (flag, name, action)) in violations.iter_mut().zip(&flags) {
            *count += verdicts.record(flag, name, rank(action));
        }
        let keep: Vec<bool> = verdicts.severity.iter().map(|s| !rejected(*s)).collect();
        let quarantine: Vec<bool> = verdicts.severity.iter().map(|s| *s == 3).collect();
        self.counts.rows_rejected += verdicts.severity.iter().filter(|s| rejected(**s)).count();
        self.counts.rows_quarantined += quarantine.iter().filter(|q| **q).count();
        Ok((
            select_flagged(stage, &verdicts.reasons, &keep)?,
            select_flagged(stage, &verdicts.reasons, &quarantine)?,
        ))
    }

    // -------------------------------------------------------------- step 8

    fn deduplicate(&mut self, plan: &Plan, kept: Flagged) -> Result<Flagged> {
        let Some(dedup) = self.job.deduplicate.clone() else {
            return Ok(kept);
        };
        let before = kept.batch.num_rows();
        let options = direction(dedup.latest);
        let rest: Vec<String> = plan
            .flow_names()
            .into_iter()
            .filter(|c| !dedup.order_by.contains(c))
            .collect();
        let mut order: Vec<(ArrayRef, SortOptions)> = Vec::new();
        for name in dedup.order_by.iter().chain(&rest) {
            order.push((column(&kept.batch, name)?, options));
        }
        let keys: Vec<ArrayRef> = dedup
            .keys
            .iter()
            .map(|k| column(&kept.batch, k))
            .collect::<Result<_>>()?;
        let chosen = pick_first(&keys, &order, before)?;
        let out = take_flagged(&kept, &chosen)?;
        self.counts.rows_deduplicated = before - out.batch.num_rows();
        info!(removed = self.counts.rows_deduplicated, "deduplicated");
        Ok(out)
    }

    // -------------------------------------------------------------- step 9

    fn unique(&mut self, rows: &Flagged) -> Result<(Flagged, Flagged)> {
        let n = rows.batch.num_rows();
        let rules: Vec<Rule> = self
            .job
            .quality
            .unique_rules()
            .into_iter()
            .cloned()
            .collect();
        let mut verdicts = RowVerdicts {
            severity: vec![0; n],
            reasons: rows.reasons.clone(),
        };
        for rule in &rules {
            let arrays: Vec<ArrayRef> = rule
                .columns
                .iter()
                .map(|c| column(&rows.batch, c))
                .collect::<Result<_>>()?;
            let flag = duplicated(&arrays, n)?;
            let count = verdicts.record(&flag, &rule.name, rank(&rule.action));
            self.quality.push(Entry {
                rule: rule.name.clone(),
                action: rule.action.clone(),
                violations: count,
            });
        }
        let RowVerdicts { severity, reasons } = verdicts;
        let keep: Vec<bool> = severity.iter().map(|s| !rejected(*s)).collect();
        let quarantine: Vec<bool> = severity.iter().map(|s| *s == 3).collect();
        self.counts.rows_rejected += severity.iter().filter(|s| rejected(**s)).count();
        self.counts.rows_quarantined += quarantine.iter().filter(|q| **q).count();
        self.counts.rows_out = keep.iter().filter(|k| **k).count();
        Ok((
            select_flagged(&rows.batch, &reasons, &keep)?,
            select_flagged(&rows.batch, &reasons, &quarantine)?,
        ))
    }

    // ------------------------------------------------------------- step 10

    fn gate(&self, message: String) -> Error {
        Error::Gate {
            message,
            report: self.report(),
        }
    }

    fn gates(&self) -> Result<()> {
        let failing: Vec<String> = self
            .quality
            .iter()
            .filter(|e| e.action == "fail" && e.violations > 0)
            .map(|e| format!("{} (action fail): {} violation(s)", e.rule, e.violations))
            .collect();
        if !failing.is_empty() {
            return Err(self.gate(format!("quality gate failed: {}", failing.join("; "))));
        }
        let quality = &self.job.quality;
        let rejected = self.counts.rows_rejected;
        if let Some(max) = quality.max_rejected_rows
            && rejected as u64 > max
        {
            return Err(self.gate(format!(
                "quality gate failed: {rejected} rejected row(s) > max_rejected_rows {max}"
            )));
        }
        let ratio = if self.counts.rows_in > 0 {
            rejected as f64 / self.counts.rows_in as f64
        } else {
            0.0
        };
        if let Some(max) = quality.max_rejected_ratio
            && ratio > max
        {
            return Err(self.gate(format!(
                "quality gate failed: rejected ratio {ratio:.4} > max_rejected_ratio {max}"
            )));
        }
        Ok(())
    }

    // ------------------------------------------------------------- results

    /// Keep what every rule found (`quality.results`); `error` is the gate's message.
    async fn store_result(&self, error: Option<&str>) -> Result<()> {
        let Some(results) = &self.job.quality.results else {
            return Ok(());
        };
        if self.quality.is_empty() {
            return Ok(());
        }
        let target = &self.job.target;
        let run = RunResult {
            run_id: results.run_id.as_deref().unwrap_or(&self.run_id),
            started_at: self.started_at,
            target: &target.location.uri(),
            error,
            counts: &self.counts,
            quality: &self.quality,
        };
        let name = run.file_name();
        let storage = Storage::open(&results.location, &target.s3)?;
        storage
            .put(&name, run.parquet(&target.compression)?)
            .await?;
        info!(
            rules = self.quality.len(),
            "stored the quality result in {}/{name}",
            storage.uri()
        );
        Ok(())
    }

    /// The job has failed already: a result that cannot be stored only adds to its message.
    async fn store_failed_result(&self, gate: Error) -> Error {
        let message = gate.to_string();
        match self.store_result(Some(&message)).await {
            Ok(()) => gate,
            Err(err) => self.gate(format!("{message}; its result could not be stored: {err}")),
        }
    }

    // ------------------------------------------------------------- step 11

    /// Output columns: business, lineage (if kept), `_silver_processed_at`, `_record_hash`.
    fn output_batch(&self, plan: &Plan, rows: &RecordBatch) -> Result<RecordBatch> {
        let n = rows.num_rows();
        let mut fields: Vec<Field> = Vec::new();
        let mut columns: Vec<ArrayRef> = Vec::new();
        let mut names = plan.business_names();
        if plan.keep_lineage {
            names.extend(plan.lineage.iter().map(|(name, _)| name.clone()));
        }
        for name in &names {
            let array = column(rows, name)?;
            fields.push(Field::new(name, array.data_type().clone(), true));
            columns.push(array);
        }
        if plan.processed_at {
            let micros = self.started_at.timestamp_micros();
            fields.push(Field::new(PROCESSED_AT, timestamp_type(), true));
            columns.push(Arc::new(
                TimestampMicrosecondArray::from(vec![micros; n]).with_timezone("UTC"),
            ));
        }
        if plan.record_hash {
            fields.push(Field::new(RECORD_HASH, DataType::Utf8, true));
            columns.push(Arc::new(record_hash(plan, rows)?));
        }
        Ok(RecordBatch::try_new(
            Arc::new(Schema::new(fields)),
            columns,
        )?)
    }

    fn writer<'a>(&'a self, storage: &'a Storage) -> DatasetWriter<'a> {
        DatasetWriter {
            storage,
            run_id: &self.run_id,
            compression: &self.job.target.compression,
            max_rows_per_file: self.job.options.max_rows_per_file,
            row_group_size: self.job.options.row_group_size,
        }
    }

    async fn write(
        &mut self,
        plan: &Plan,
        rows: Flagged,
        quarantined: Flagged,
    ) -> Result<Map<String, Json>> {
        let job = self.job.clone();
        let target = &job.target;
        let output = self.output_batch(plan, &rows.batch)?;
        let described = columns::describe(&output.schema(), plan);
        let categories: Vec<Category> = target
            .partition_by
            .iter()
            .map(|c| plan.category_of(c).unwrap_or(Category::Other))
            .collect();
        let storage = Storage::open(&target.location, &target.s3)?;
        if target.mode == Mode::ErrorIfExists {
            check_error_if_exists(&storage).await?;
        }
        let old = if matches!(
            target.mode,
            Mode::Overwrite | Mode::OverwritePartitions | Mode::Merge
        ) {
            existing_files(&storage).await?
        } else {
            Vec::new()
        };

        let (result, rows_total) = self
            .write_output(plan, &storage, output, &categories)
            .await?;

        let quarantine_out = match &job.quality.quarantine {
            None => None,
            Some(q) => match self.write_quarantine(plan, q, &quarantined).await {
                Ok(done) => Some(done),
                Err(err) => {
                    let _ = storage.delete(&result.files).await;
                    return Err(err);
                }
            },
        };

        // Before anything is replaced, so that a run whose result is lost changes nothing.
        if let Err(err) = self.store_result(None).await {
            let _ = storage.delete(&result.files).await;
            if let Some((q_storage, q_result, _)) = &quarantine_out {
                let _ = q_storage.delete(&q_result.files).await;
            }
            return Err(err);
        }

        commit(&storage, target.mode, &old, &result).await?;
        if let (Some(q), Some((q_storage, q_result, q_old))) =
            (&job.quality.quarantine, &quarantine_out)
            && q.overwrite
        {
            commit(q_storage, Mode::Overwrite, q_old, q_result).await?;
        }

        let quarantined = quarantine_out.as_ref().map(|(_, q_result, _)| q_result);
        let mut report = self.final_report(&result, rows_total, quarantined);
        report.insert("processed_at".into(), json!(self.processed_at()));
        report.insert("columns".into(), described);
        Ok(report)
    }

    fn processed_at(&self) -> Option<String> {
        let stamp = self.started_at.to_rfc3339_opts(SecondsFormat::Micros, true);
        self.job.audit.processed_at.then_some(stamp)
    }

    fn final_report(
        &self,
        result: &WriteResult,
        rows_total: Option<usize>,
        quarantined: Option<&WriteResult>,
    ) -> Map<String, Json> {
        let job = &self.job;
        let mut report = self.report();
        report.insert("rows_total".into(), json!(rows_total));
        report.insert("source".into(), json!(job.source.location.uri()));
        report.insert("target".into(), json!(job.target.location.uri()));
        report.insert("files".into(), json!(result.files));
        report.insert(
            "quarantine".into(),
            match (&job.quality.quarantine, quarantined) {
                (Some(q), Some(q_result)) => {
                    json!({"path": q.location.uri(), "files": q_result.files})
                }
                _ => Json::Null,
            },
        );
        report
    }

    /// The data files of this run (staged, not committed) and `rows_total` for the report.
    async fn write_output(
        &self,
        plan: &Plan,
        storage: &Storage,
        output: RecordBatch,
        categories: &[Category],
    ) -> Result<(WriteResult, Option<usize>)> {
        let target = &self.job.target;
        if target.mode == Mode::Merge {
            let (result, total) = self.merge(plan, storage, output, categories).await?;
            return Ok((result, Some(total)));
        }
        let empty_file = matches!(target.mode, Mode::Overwrite | Mode::ErrorIfExists);
        let result = self
            .writer(storage)
            .write(&output, &target.partition_by, categories, empty_file)
            .await?;
        let rows_total = (target.mode == Mode::Overwrite).then_some(result.rows);
        Ok((result, rows_total))
    }

    async fn write_quarantine(
        &self,
        plan: &Plan,
        q: &crate::job::Quarantine,
        rows: &Flagged,
    ) -> Result<(Storage, WriteResult, Vec<String>)> {
        let storage = Storage::open(&q.location, &self.job.target.s3)?;
        let old = if q.overwrite {
            existing_files(&storage).await?
        } else {
            Vec::new()
        };
        if self.counts.rows_quarantined == 0 {
            return Ok((storage, WriteResult::default(), old));
        }
        let output = self.output_batch(plan, &rows.batch)?;
        let mut fields: Vec<Field> = output
            .schema()
            .fields()
            .iter()
            .map(|f| f.as_ref().clone())
            .collect();
        fields.push(Field::new(REJECTION_REASON, DataType::Utf8, true));
        let mut columns = output.columns().to_vec();
        columns.push(Arc::new(StringArray::from(rows.reasons.clone())));
        let batch = RecordBatch::try_new(Arc::new(Schema::new(fields)), columns)?;
        let result = self.writer(&storage).write(&batch, &[], &[], false).await?;
        Ok((storage, result, old))
    }

    async fn merge(
        &self,
        plan: &Plan,
        storage: &Storage,
        output: RecordBatch,
        categories: &[Category],
    ) -> Result<(WriteResult, usize)> {
        let target = &self.job.target;
        let files = list_data_files(storage).await?;
        if files.is_empty() {
            info!(rows = output.num_rows(), "merge: target is empty");
            let result = self
                .writer(storage)
                .write(&output, &target.partition_by, categories, true)
                .await?;
            let rows = result.rows;
            return Ok((result, rows));
        }
        let existing = Dataset::open(storage, files).await?;
        if output.num_rows() == 0 {
            info!("merge: no incoming rows, target unchanged");
            return Ok((WriteResult::default(), existing.total_rows()?));
        }
        let out_schema = output.schema();
        let out_names: Vec<String> = out_schema
            .fields()
            .iter()
            .map(|f| f.name().clone())
            .collect();
        check_same_columns(&existing.schema, &out_names)?;
        let batches = existing.batches(self.batch_rows(), None)?;
        let existing_schema = existing.schema.clone();
        let partition_keys = existing.partition_keys.clone();
        drop(existing);
        let aligned = align_existing(&batches, &out_schema, &existing_schema, &partition_keys)?;
        check_same_types(&out_schema, &existing_schema, &partition_keys)?;
        let union = union_incoming_first(&output, aligned)?;

        let order = self.merge_order(plan, &union, &out_names)?;
        let keys: Vec<ArrayRef> = target
            .merge_keys
            .as_deref()
            .unwrap_or_default()
            .iter()
            .map(|k| column(&union, k))
            .collect::<Result<_>>()?;
        let chosen = pick_first(&keys, &order, union.num_rows())?;
        let merged = take_record_batch(&union, &UInt32Array::from(chosen))?;
        let merged = merged.project(&(0..out_names.len()).collect::<Vec<_>>())?;
        let merged = RecordBatch::try_new(out_schema.clone(), merged.columns().to_vec())?;
        let result = self
            .writer(storage)
            .write(&merged, &target.partition_by, categories, true)
            .await?;
        let rows = result.rows;
        Ok((result, rows))
    }

    /// Merge ordering: the dedup order, then incoming before existing, then the other
    /// output columns as tie-breakers.
    fn merge_order(
        &self,
        plan: &Plan,
        union: &RecordBatch,
        out_names: &[String],
    ) -> Result<Vec<(ArrayRef, SortOptions)>> {
        let (order_by, latest) = match &self.job.deduplicate {
            Some(d) => (d.order_by.clone(), d.latest),
            None => (vec![crate::job::INGESTED_AT.to_string()], true),
        };
        let options = direction(latest);
        let mut order: Vec<(ArrayRef, SortOptions)> = Vec::new();
        for name in &order_by {
            order.push((column(union, name)?, options));
        }
        order.push((
            column(union, INCOMING)?,
            SortOptions {
                descending: true,
                nulls_first: false,
            },
        ));
        let flow = plan.flow_names();
        for name in flow
            .iter()
            .filter(|n| !order_by.contains(n) && out_names.contains(n))
        {
            order.push((column(union, name)?, options));
        }
        Ok(order)
    }
}

// --------------------------------------------------------------------- merge helpers

/// Marks the union rows of this run (1) and of the existing target (0).
const INCOMING: &str = "__s_incoming";

fn check_same_columns(existing_schema: &SchemaRef, out_names: &[String]) -> Result<()> {
    let mut existing_names: Vec<&str> = existing_schema
        .fields()
        .iter()
        .map(|f| f.name().as_str())
        .collect();
    let mut sorted_out: Vec<&str> = out_names.iter().map(String::as_str).collect();
    sorted_out.sort_unstable();
    existing_names.sort_unstable();
    if sorted_out != existing_names {
        bail!(
            "merge: existing silver columns ({}) differ from this run's output ({})",
            existing_schema
                .fields()
                .iter()
                .map(|f| f.name().as_str())
                .collect::<Vec<_>>()
                .join(", "),
            out_names.join(", ")
        );
    }
    Ok(())
}

/// Existing rows in output column order; partition values (strings) cast back.
fn align_existing(
    batches: &[RecordBatch],
    out_schema: &SchemaRef,
    existing_schema: &SchemaRef,
    partition_keys: &[String],
) -> Result<Vec<Vec<ArrayRef>>> {
    batches
        .iter()
        .map(|batch| {
            out_schema
                .fields()
                .iter()
                .map(|field| {
                    let array = batch
                        .column(existing_schema.index_of(field.name())?)
                        .clone();
                    if partition_keys.contains(field.name())
                        && array.data_type() != field.data_type()
                    {
                        return Ok(arrow_cast(&array, field.data_type())?);
                    }
                    Ok(array)
                })
                .collect()
        })
        .collect()
}

fn check_same_types(
    out_schema: &SchemaRef,
    existing_schema: &SchemaRef,
    partition_keys: &[String],
) -> Result<()> {
    let mismatched: Vec<String> = out_schema
        .fields()
        .iter()
        .filter_map(|f| {
            let existing_type = if partition_keys.contains(f.name()) {
                f.data_type().clone()
            } else {
                existing_schema
                    .field_with_name(f.name())
                    .ok()?
                    .data_type()
                    .clone()
            };
            (existing_type != *f.data_type())
                .then(|| format!("{} ({existing_type} vs {})", f.name(), f.data_type()))
        })
        .collect();
    if !mismatched.is_empty() {
        bail!(
            "merge: existing silver column types differ: {}",
            mismatched.join(", ")
        );
    }
    Ok(())
}

/// Incoming rows (flag 1) first, then the existing ones (flag 0).
fn union_incoming_first(output: &RecordBatch, aligned: Vec<Vec<ArrayRef>>) -> Result<RecordBatch> {
    let mut fields: Vec<Field> = output
        .schema()
        .fields()
        .iter()
        .map(|f| f.as_ref().clone())
        .collect();
    fields.push(Field::new(INCOMING, DataType::Int8, false));
    let union_schema = Arc::new(Schema::new(fields));
    let mut parts = Vec::with_capacity(aligned.len() + 1);
    let mut incoming_cols = output.columns().to_vec();
    incoming_cols.push(Arc::new(Int8Array::from(vec![1i8; output.num_rows()])));
    parts.push(RecordBatch::try_new(union_schema.clone(), incoming_cols)?);
    for mut columns in aligned {
        let n = columns.first().map_or(0, arrow::array::Array::len);
        columns.push(Arc::new(Int8Array::from(vec![0i8; n])));
        parts.push(RecordBatch::try_new(union_schema.clone(), columns)?);
    }
    Ok(concat_batches(&union_schema, &parts)?)
}

// --------------------------------------------------------------------- helpers

fn direction(latest: bool) -> SortOptions {
    if latest {
        // DESC NULLS LAST: NULL is the smallest value
        SortOptions {
            descending: true,
            nulls_first: false,
        }
    } else {
        // ASC NULLS FIRST
        SortOptions {
            descending: false,
            nulls_first: true,
        }
    }
}

fn column(batch: &RecordBatch, name: &str) -> Result<ArrayRef> {
    Ok(batch.column(batch.schema().index_of(name)?).clone())
}

fn select_flagged(batch: &RecordBatch, reasons: &[String], mask: &[bool]) -> Result<Flagged> {
    let filtered = filter_record_batch(batch, &BooleanArray::from(mask.to_vec()))?;
    let reasons = reasons
        .iter()
        .zip(mask)
        .filter(|(_, m)| **m)
        .map(|(r, _)| r.clone())
        .collect();
    Ok(Flagged {
        batch: filtered,
        reasons,
    })
}

fn merge_flagged(schema: &SchemaRef, parts: Vec<Flagged>) -> Result<Flagged> {
    let batches: Vec<RecordBatch> = parts.iter().map(|p| p.batch.clone()).collect();
    let reasons = parts.into_iter().flat_map(|p| p.reasons).collect();
    Ok(Flagged {
        batch: concat_batches(schema, &batches)?,
        reasons,
    })
}

fn take_flagged(rows: &Flagged, indices: &[u32]) -> Result<Flagged> {
    Ok(Flagged {
        batch: take_record_batch(&rows.batch, &UInt32Array::from(indices.to_vec()))?,
        reasons: indices
            .iter()
            .map(|i| rows.reasons[*i as usize].clone())
            .collect(),
    })
}

/// Group key rows (NULLs are values like any other; floats normalised so that -0.0 = 0.0).
fn key_rows(keys: &[ArrayRef]) -> Result<arrow::row::Rows> {
    let normalised: Vec<ArrayRef> = keys.iter().map(normalise_float).collect();
    let fields = normalised
        .iter()
        .map(|a| SortField::new(a.data_type().clone()))
        .collect();
    let converter = RowConverter::new(fields)?;
    Ok(converter.convert_columns(&normalised)?)
}

fn normalise_float(array: &ArrayRef) -> ArrayRef {
    match array.data_type() {
        DataType::Float64 => {
            let a = array
                .as_any()
                .downcast_ref::<arrow::array::Float64Array>()
                .unwrap();
            Arc::new(
                a.iter()
                    .map(|v| {
                        v.map(|x| {
                            if x == 0.0 {
                                0.0
                            } else if x.is_nan() {
                                f64::NAN
                            } else {
                                x
                            }
                        })
                    })
                    .collect::<arrow::array::Float64Array>(),
            )
        }
        DataType::Float32 => {
            let a = array
                .as_any()
                .downcast_ref::<arrow::array::Float32Array>()
                .unwrap();
            Arc::new(
                a.iter()
                    .map(|v| {
                        v.map(|x| {
                            if x == 0.0 {
                                0.0
                            } else if x.is_nan() {
                                f32::NAN
                            } else {
                                x
                            }
                        })
                    })
                    .collect::<arrow::array::Float32Array>(),
            )
        }
        _ => array.clone(),
    }
}

/// For each distinct key, the index of the first row in `order`; sorted ascending.
fn pick_first(
    keys: &[ArrayRef],
    order: &[(ArrayRef, SortOptions)],
    rows: usize,
) -> Result<Vec<u32>> {
    if rows == 0 {
        return Ok(Vec::new());
    }
    let key = key_rows(keys)?;
    let usable: Vec<&(ArrayRef, SortOptions)> = order
        .iter()
        .filter(|(a, _)| RowConverter::new(vec![SortField::new(a.data_type().clone())]).is_ok())
        .collect();
    let converter = RowConverter::new(
        usable
            .iter()
            .map(|(a, o)| SortField::new_with_options(a.data_type().clone(), *o))
            .collect(),
    )?;
    let ranks = converter.convert_columns(
        &usable
            .iter()
            .map(|(a, _)| normalise_float(a))
            .collect::<Vec<_>>(),
    )?;
    let mut best: HashMap<arrow::row::Row<'_>, usize> = HashMap::new();
    for i in 0..rows {
        best.entry(key.row(i))
            .and_modify(|b| {
                if ranks.row(i) < ranks.row(*b) {
                    *b = i;
                }
            })
            .or_insert(i);
    }
    let mut chosen: Vec<u32> = best
        .into_values()
        .map(|i| u32::try_from(i).map_err(|_| Error::runtime("more than 2^32 rows to deduplicate")))
        .collect::<Result<_>>()?;
    chosen.sort_unstable();
    Ok(chosen)
}

/// Rows whose key (no NULL in any column) appears more than once.
fn duplicated(arrays: &[ArrayRef], rows: usize) -> Result<Vec<bool>> {
    if rows == 0 {
        return Ok(Vec::new());
    }
    let key = key_rows(arrays)?;
    let complete: Vec<bool> = (0..rows)
        .map(|i| arrays.iter().all(|a| a.is_valid(i)))
        .collect();
    let mut counts: HashMap<arrow::row::Row<'_>, usize> = HashMap::new();
    for (i, ok) in complete.iter().enumerate() {
        if *ok {
            *counts.entry(key.row(i)).or_default() += 1;
        }
    }
    Ok((0..rows)
        .map(|i| complete[i] && counts[&key.row(i)] > 1)
        .collect())
}

/// TRUE where the row violates a row rule (never NULL).
fn violation(
    plan: &Plan,
    stage: &RecordBatch,
    rule: &Rule,
    expressions: &HashMap<String, Predicate>,
    regexes: &HashMap<String, regex::Regex>,
) -> Result<Vec<bool>> {
    let rows = stage.num_rows();
    match &rule.kind {
        RuleKind::NotNull => {
            let a = column(stage, rule.column())?;
            Ok((0..rows).map(|i| a.is_null(i)).collect())
        }
        RuleKind::Expression(_) => expressions[&rule.name].is_false(stage),
        RuleKind::Regex(_) => {
            let a = column(stage, rule.column())?;
            let strings = a.as_any().downcast_ref::<StringArray>().ok_or_else(|| {
                Error::runtime(format!("rule {}: not a string column", rule.name))
            })?;
            let re = &regexes[&rule.name];
            Ok(strings
                .iter()
                .map(|v| v.is_some_and(|s| !re.is_match(s)))
                .collect())
        }
        RuleKind::AcceptedValues(_) | RuleKind::Range { .. } => {
            let a = column(stage, rule.column())?;
            let category = plan.category_of(rule.column()).unwrap_or(Category::Other);
            let values = row_values(&a, category)?;
            let literals = &plan.rule_literals[&rule.name];
            Ok(values
                .iter()
                .map(|v| {
                    let Some(v) = v else { return false };
                    match (literals, &rule.kind) {
                        (RuleLiterals::Values(list), _) => !list
                            .iter()
                            .any(|l| compare(v, l) == Some(std::cmp::Ordering::Equal)),
                        (RuleLiterals::Range(low, high), RuleKind::Range { inclusive, .. }) => {
                            use std::cmp::Ordering::{Equal, Greater, Less};
                            let below = low.as_ref().is_some_and(|l| match compare(v, l) {
                                Some(Less) => true,
                                Some(Equal) => !inclusive,
                                _ => false,
                            });
                            let above = high.as_ref().is_some_and(|h| match compare(v, h) {
                                Some(Greater) => true,
                                Some(Equal) => !inclusive,
                                _ => false,
                            });
                            below || above
                        }
                        _ => false,
                    }
                })
                .collect())
        }
        RuleKind::Unique => Ok(vec![false; rows]),
    }
}

/// The canonical texts of row `i` joined by U+001F, NULL = U+001E, into `line`.
fn hash_input(texts: &[Vec<Option<String>>], i: usize, line: &mut String) {
    line.clear();
    for (k, column) in texts.iter().enumerate() {
        if k > 0 {
            line.push('\u{1f}');
        }
        match &column[i] {
            Some(t) => line.push_str(t),
            None => line.push('\u{1e}'),
        }
    }
}

/// `_record_hash`: SHA-256 hex of the canonical texts joined by U+001F, NULL = U+001E.
fn record_hash(plan: &Plan, rows: &RecordBatch) -> Result<StringArray> {
    let n = rows.num_rows();
    let mut texts = Vec::with_capacity(plan.hash_columns.len());
    for name in &plan.hash_columns {
        let category = plan.category_of(name).unwrap_or(Category::Other);
        texts.push(canonical(&column(rows, name)?, category)?);
    }
    let mut out = Vec::with_capacity(n);
    let mut line = String::new();
    for i in 0..n {
        hash_input(&texts, i, &mut line);
        let digest = Sha256::digest(line.as_bytes());
        out.push(digest.iter().fold(String::new(), |mut hex, b| {
            let _ = write!(hex, "{b:02x}");
            hex
        }));
    }
    Ok(StringArray::from(out))
}
