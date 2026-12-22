//! Database sources. Each source runs in its own task, decodes rows straight into Arrow
//! builders and sends finished [`RecordBatch`]es through a bounded channel, so reading and
//! decoding overlap with Parquet encoding and upload while memory stays bounded by
//! `prefetch_batches` batches.
//!
//! To add a database: write `sources/<db>.rs` with a `run(plan, schema_tx, batch_tx)` task
//! (see [`postgres::run`]) and a type mapping module, then add a [`SourceType`] variant and
//! a branch in [`open`].

pub mod mysql;
pub mod mysql_types;
pub mod pg_types;
pub mod postgres;
pub mod tls;

use std::collections::HashMap;
use std::sync::Arc;

use anyhow::{Context, anyhow};
use arrow_array::RecordBatch;
use arrow_schema::{DataType, Field, Schema, SchemaRef};
use tokio::sync::{mpsc, oneshot};
use tokio::task::JoinHandle;

use crate::job::SourceType;
use crate::plan::SourcePlan;

/// Field metadata key holding the source database type of a column (`numeric(12,2)`,
/// `jsonb`, `tinyint(1)`, ...), so later layers know that a string column holds JSON.
pub const SOURCE_TYPE_METADATA_KEY: &str = "source_type";

/// One output column, as the source describes it.
#[derive(Debug, Clone)]
pub struct ColumnInfo {
    pub name: String,
    pub source_type: String,
    pub data_type: DataType,
}

/// Build the Arrow schema of a source. Every field is nullable: query results do not say
/// whether a column can be NULL.
pub fn schema_of(columns: &[ColumnInfo]) -> SchemaRef {
    let fields: Vec<Field> = columns
        .iter()
        .map(|c| {
            Field::new(&c.name, c.data_type.clone(), true).with_metadata(HashMap::from([(
                SOURCE_TYPE_METADATA_KEY.to_string(),
                c.source_type.clone(),
            )]))
        })
        .collect();
    Arc::new(Schema::new(fields))
}

/// What a source task sends once it knows the result columns.
pub struct Opened {
    pub columns: Vec<ColumnInfo>,
    pub schema: SchemaRef,
}

/// Running source: the schema, then a stream of record batches.
pub struct SourceStream {
    pub columns: Vec<ColumnInfo>,
    pub schema: SchemaRef,
    batches: mpsc::Receiver<RecordBatch>,
    task: Option<JoinHandle<anyhow::Result<()>>>,
}

impl SourceStream {
    /// A source that is already in memory: the whole pipeline without a database.
    #[cfg(test)]
    pub fn in_memory(batch: RecordBatch) -> Self {
        let (sender, batches) = mpsc::channel(1);
        let schema = batch.schema();
        sender.try_send(batch).expect("an empty channel has room");
        SourceStream {
            columns: Vec::new(),
            schema,
            batches,
            task: None,
        }
    }

    /// The next batch, `None` at the end. A failure of the source task is returned here.
    pub async fn next(&mut self) -> anyhow::Result<Option<RecordBatch>> {
        if let Some(batch) = self.batches.recv().await {
            return Ok(Some(batch));
        }
        match self.task.take() {
            Some(task) => {
                task.await.context("source task panicked")??;
                Ok(None)
            }
            None => Ok(None),
        }
    }
}

impl Drop for SourceStream {
    fn drop(&mut self) {
        if let Some(task) = self.task.take() {
            task.abort();
        }
    }
}

/// Connect to the source, run the query and return once the result schema is known.
pub async fn open(plan: &SourcePlan) -> anyhow::Result<SourceStream> {
    let (schema_tx, schema_rx) = oneshot::channel();
    let (batch_tx, batch_rx) = mpsc::channel(plan.prefetch_batches);
    let task = match plan.kind {
        SourceType::Postgres => tokio::spawn(postgres::run(plan.clone(), schema_tx, batch_tx)),
        SourceType::Mysql => tokio::spawn(mysql::run(plan.clone(), schema_tx, batch_tx)),
    };
    match schema_rx.await {
        Ok(opened) => Ok(SourceStream {
            columns: opened.columns,
            schema: opened.schema,
            batches: batch_rx,
            task: Some(task),
        }),
        // The task ended before it knew the schema: return its error.
        Err(_) => match task.await {
            Ok(Err(err)) => Err(err),
            Ok(Ok(())) => Err(anyhow!("source closed before returning a result set")),
            Err(err) => Err(anyhow!("source task panicked: {err}")),
        },
    }
}

/// Batching policy shared by the sources: cut a batch at `batch_size` rows or once the raw
/// values reach `batch_max_bytes`, whichever comes first.
pub struct BatchLimits {
    pub rows: usize,
    pub bytes: usize,
}

impl BatchLimits {
    pub fn of(plan: &SourcePlan) -> Self {
        BatchLimits {
            rows: plan.batch_size,
            bytes: plan.batch_max_bytes,
        }
    }

    pub fn full(&self, rows: usize, bytes: usize) -> bool {
        rows >= self.rows || bytes >= self.bytes
    }
}

/// `"ident"` with embedded quotes doubled (`PostgreSQL`).
pub fn quote_pg(ident: &str) -> String {
    format!("\"{}\"", ident.replace('"', "\"\""))
}

/// `` `ident` `` with embedded backticks doubled (`MySQL`).
pub fn quote_mysql(ident: &str) -> String {
    format!("`{}`", ident.replace('`', "``"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identifiers_are_quoted() {
        assert_eq!(quote_pg("orders"), "\"orders\"");
        assert_eq!(quote_pg("we\"ird"), "\"we\"\"ird\"");
        assert_eq!(quote_mysql("my`table"), "`my``table`");
    }

    #[test]
    fn schema_carries_source_types() {
        let schema = schema_of(&[ColumnInfo {
            name: "payload".into(),
            source_type: "jsonb".into(),
            data_type: DataType::Utf8,
        }]);
        let field = schema.field(0);
        assert!(field.is_nullable());
        assert_eq!(field.metadata()[SOURCE_TYPE_METADATA_KEY], "jsonb");
    }

    #[test]
    fn batch_limits() {
        let limits = BatchLimits {
            rows: 10,
            bytes: 100,
        };
        assert!(!limits.full(9, 99));
        assert!(limits.full(10, 0));
        assert!(limits.full(1, 100));
    }
}
