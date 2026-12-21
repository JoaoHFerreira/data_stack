//! `PostgreSQL` source (tokio-postgres, binary protocol).
//!
//! 1. Connect (optionally TLS) and open a `READ ONLY` transaction: bronze never writes to
//!    the source, even if the job's query would.
//! 2. `PREPARE` the query to learn the result columns (names, types, typmods) before reading
//!    any row, so an empty result still has a schema.
//! 3. Columns without a binary decoder are cast to `text` by wrapping the query:
//!    `SELECT q."c1" AS "id", q."c2"::text AS "tags" FROM (<query>) AS q("c1", "c2")`.
//! 4. Stream the rows, either with `COPY (<query>) TO STDOUT (FORMAT binary)` (default) or a
//!    portal fetched `batch_size` rows at a time (`postgres_protocol: cursor`). Both apply
//!    TCP back-pressure: memory stays bounded whatever the table size.

use std::time::Duration;

use anyhow::{Context, anyhow};
use arrow_array::RecordBatch;
use futures::{TryStreamExt, pin_mut};
use tokio::sync::{mpsc, oneshot};
use tokio_postgres::binary_copy::BinaryCopyOutStream;
use tokio_postgres::config::SslMode;
use tokio_postgres::{Client, NoTls, Transaction};
use tracing::{debug, info, warn};

use super::pg_types::{PgColumn, PgKind, RawValue, classify, type_label};
use super::{BatchLimits, ColumnInfo, Opened, quote_pg, schema_of, tls};
use crate::job::{PostgresProtocol, TlsMode};
use crate::plan::{Relation, SourcePlan};

/// The base query for the relation.
pub fn base_query(relation: &Relation) -> String {
    match relation {
        Relation::Table { schema, name, .. } => match schema {
            Some(schema) => format!("SELECT * FROM {}.{}", quote_pg(schema), quote_pg(name)),
            None => format!("SELECT * FROM {}", quote_pg(name)),
        },
        Relation::Query(query) => query.clone(),
    }
}

/// Wrap `query` so that the columns flagged `cast` are converted to text by the server.
/// Works with duplicate column names (positional aliases) and keeps the original names.
pub fn wrap_with_text_casts(query: &str, names: &[String], cast: &[bool]) -> String {
    let aliases: Vec<String> = (1..=names.len())
        .map(|i| quote_pg(&format!("c{i}")))
        .collect();
    let select: Vec<String> = names
        .iter()
        .zip(cast)
        .zip(&aliases)
        .map(|((name, cast), alias)| {
            let cast = if *cast { "::text" } else { "" };
            format!("q.{alias}{cast} AS {}", quote_pg(name))
        })
        .collect();
    format!(
        "SELECT {} FROM ({query}) AS q({})",
        select.join(", "),
        aliases.join(", ")
    )
}

pub async fn run(
    plan: SourcePlan,
    schema_tx: oneshot::Sender<Opened>,
    batch_tx: mpsc::Sender<RecordBatch>,
) -> anyhow::Result<()> {
    let mut client = connect(&plan).await?;
    let txn = begin_read_only(&mut client).await?;

    let base = base_query(&plan.relation);
    debug!(query = %base, "preparing query");
    let statement = txn
        .prepare(&base)
        .await
        .context("preparing the source query")?;
    if statement.columns().is_empty() {
        return Err(anyhow!("the source query returns no columns"));
    }

    let (kinds, columns) = classify_columns(&statement, &plan);
    let names: Vec<String> = columns.iter().map(|c| c.name.clone()).collect();
    let (sql, statement) = prepare_with_text_casts(&txn, base, statement, &kinds, &names).await?;

    let schema = schema_of(&columns);
    let mut builders = kinds
        .iter()
        .zip(&names)
        .map(|(kind, name)| PgColumn::new(name, *kind, plan.batch_size.min(65_536)))
        .collect::<anyhow::Result<Vec<_>>>()?;
    let _ = schema_tx.send(Opened {
        columns,
        schema: schema.clone(),
    });

    let mut batches = Batcher {
        schema,
        limits: BatchLimits::of(&plan),
        tx: batch_tx,
        rows: 0,
        bytes: 0,
    };
    let completed = match plan.postgres_protocol {
        PostgresProtocol::Copy => {
            stream_copy(&txn, &sql, &statement, &mut builders, &mut batches).await?
        }
        PostgresProtocol::Cursor => {
            stream_cursor(&txn, &statement, &plan, &mut builders, &mut batches).await?
        }
    };
    warn_about_nulled_specials(&builders);
    if completed {
        txn.commit()
            .await
            .context("closing the read-only transaction")?;
    }
    Ok(())
}

/// Session settings make the text casts and timestamps deterministic (UTC, ISO formats,
/// round-trip float digits).
async fn begin_read_only(client: &mut Client) -> anyhow::Result<Transaction<'_>> {
    client
        .batch_execute(
            "SET TIME ZONE 'UTC'; SET DateStyle = 'ISO, YMD'; SET IntervalStyle = 'iso_8601'; SET extra_float_digits = 3",
        )
        .await
        .context("configuring the postgres session")?;
    client
        .build_transaction()
        .read_only(true)
        .start()
        .await
        .context("starting a read-only transaction")
}

fn classify_columns(
    statement: &tokio_postgres::Statement,
    plan: &SourcePlan,
) -> (Vec<PgKind>, Vec<ColumnInfo>) {
    statement
        .columns()
        .iter()
        .map(|column| {
            let kind = classify(
                column.type_(),
                column.type_modifier(),
                plan.unconstrained_numeric_scale,
            );
            let info = ColumnInfo {
                name: column.name().to_string(),
                source_type: type_label(column.type_(), column.type_modifier()),
                data_type: kind.data_type(),
            };
            (kind, info)
        })
        .unzip()
}

/// Re-prepares the query wrapped in `::text` casts when some column has no binary decoder.
async fn prepare_with_text_casts(
    txn: &Transaction<'_>,
    base: String,
    statement: tokio_postgres::Statement,
    kinds: &[PgKind],
    names: &[String],
) -> anyhow::Result<(String, tokio_postgres::Statement)> {
    let casts: Vec<bool> = kinds.iter().map(|k| *k == PgKind::CastText).collect();
    if !casts.iter().any(|c| *c) {
        return Ok((base, statement));
    }
    let wrapped = wrap_with_text_casts(&base, names, &casts);
    debug!(query = %wrapped, "casting columns without a binary decoder to text");
    let statement = txn
        .prepare(&wrapped)
        .await
        .context("preparing the source query with text casts")?;
    Ok((wrapped, statement))
}

fn warn_about_nulled_specials(builders: &[PgColumn]) {
    for column in builders.iter().filter(|column| column.nulled_specials > 0) {
        warn!(
            column = %column.name,
            values = column.nulled_specials,
            "values that Arrow cannot represent (infinity / NaN) were written as NULL"
        );
    }
}

async fn connect(plan: &SourcePlan) -> anyhow::Result<Client> {
    let mut config = tokio_postgres::Config::new();
    config
        .host(&plan.host)
        .port(plan.port)
        .dbname(&plan.database)
        .user(&plan.user)
        .application_name("rust-bronze")
        .connect_timeout(Duration::from_secs(plan.connect_timeout_secs))
        .keepalives(true)
        .keepalives_idle(Duration::from_secs(60));
    if let Some(password) = &plan.password {
        config.password(password.expose());
    }
    info!(
        source = %format!("postgres://{}:{}/{}", plan.host, plan.port, plan.database),
        user = %plan.user,
        tls = ?plan.tls,
        protocol = ?plan.postgres_protocol,
        "connecting"
    );
    let what = || format!("connecting to postgres at {}:{}", plan.host, plan.port);
    let client = match plan.tls {
        TlsMode::Disable => {
            config.ssl_mode(SslMode::Disable);
            let (client, connection) = config.connect(NoTls).await.with_context(what)?;
            spawn_connection(connection);
            client
        }
        TlsMode::Require | TlsMode::VerifyFull => {
            config.ssl_mode(SslMode::Require);
            let connector =
                tokio_postgres_rustls::MakeRustlsConnect::new(tls::client_config(plan)?);
            let (client, connection) = config.connect(connector).await.with_context(what)?;
            spawn_connection(connection);
            client
        }
    };
    Ok(client)
}

/// The connection future drives the socket; it ends when the client is dropped.
fn spawn_connection<F>(connection: F)
where
    F: std::future::Future<Output = Result<(), tokio_postgres::Error>> + Send + 'static,
{
    tokio::spawn(async move {
        if let Err(err) = connection.await {
            warn!(error = %err, "postgres connection closed with an error");
        }
    });
}

/// Accumulates rows into the column builders and sends a batch when a limit is reached.
struct Batcher {
    schema: arrow_schema::SchemaRef,
    limits: BatchLimits,
    tx: mpsc::Sender<RecordBatch>,
    rows: usize,
    bytes: usize,
}

impl Batcher {
    /// Send the batch if it is full. Returns false when the consumer is gone.
    async fn row_done(&mut self, builders: &mut [PgColumn]) -> anyhow::Result<bool> {
        self.rows += 1;
        if self.limits.full(self.rows, self.bytes) {
            return self.flush(builders).await;
        }
        Ok(true)
    }

    async fn flush(&mut self, builders: &mut [PgColumn]) -> anyhow::Result<bool> {
        if self.rows == 0 {
            return Ok(true);
        }
        let arrays = builders.iter_mut().map(PgColumn::finish).collect();
        let batch = RecordBatch::try_new(self.schema.clone(), arrays)
            .context("assembling a record batch")?;
        self.rows = 0;
        self.bytes = 0;
        Ok(self.tx.send(batch).await.is_ok())
    }
}

/// Returns false if the consumer went away before the end (the writer failed).
async fn stream_copy(
    txn: &Transaction<'_>,
    sql: &str,
    statement: &tokio_postgres::Statement,
    builders: &mut [PgColumn],
    batches: &mut Batcher,
) -> anyhow::Result<bool> {
    let types: Vec<_> = statement
        .columns()
        .iter()
        .map(|c| c.type_().clone())
        .collect();
    let copy = format!("COPY ({sql}) TO STDOUT (FORMAT binary)");
    let stream = txn
        .copy_out(copy.as_str())
        .await
        .context("starting COPY ... TO STDOUT (FORMAT binary); set engine_options.rust.postgres_protocol: cursor if COPY is not available")?;
    let rows = BinaryCopyOutStream::new(stream, &types);
    pin_mut!(rows);
    while let Some(row) = rows.try_next().await.context("reading COPY data")? {
        for (index, column) in builders.iter_mut().enumerate() {
            let value: Option<RawValue<'_>> = row
                .try_get(index)
                .with_context(|| format!("reading column {:?}", column.name))?;
            batches.bytes += value.as_ref().map_or(1, |v| v.0.len() + 1);
            column.append(value.map(|v| v.0))?;
        }
        if !batches.row_done(builders).await? {
            return Ok(false);
        }
    }
    batches.flush(builders).await
}

async fn stream_cursor(
    txn: &Transaction<'_>,
    statement: &tokio_postgres::Statement,
    plan: &SourcePlan,
    builders: &mut [PgColumn],
    batches: &mut Batcher,
) -> anyhow::Result<bool> {
    let portal = txn
        .bind(statement, &[])
        .await
        .context("opening a portal for the source query")?;
    // plan.rs caps batch_size at i32::MAX.
    let fetch = i32::try_from(plan.batch_size).unwrap_or(i32::MAX);
    loop {
        let rows = txn
            .query_portal(&portal, fetch)
            .await
            .context("fetching rows from the portal")?;
        let fetched = rows.len();
        for row in &rows {
            for (index, column) in builders.iter_mut().enumerate() {
                let value: Option<RawValue<'_>> = row
                    .try_get(index)
                    .with_context(|| format!("reading column {:?}", column.name))?;
                batches.bytes += value.as_ref().map_or(1, |v| v.0.len() + 1);
                column.append(value.map(|v| v.0))?;
            }
            if !batches.row_done(builders).await? {
                return Ok(false);
            }
        }
        if fetched < plan.batch_size {
            break;
        }
    }
    batches.flush(builders).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::parse_table;

    #[test]
    fn base_queries() {
        assert_eq!(
            base_query(&parse_table("public.Orders").unwrap()),
            "SELECT * FROM \"public\".\"Orders\""
        );
        assert_eq!(
            base_query(&parse_table("t").unwrap()),
            "SELECT * FROM \"t\""
        );
        assert_eq!(base_query(&Relation::Query("SELECT 1".into())), "SELECT 1");
    }

    #[test]
    fn text_cast_wrapper_keeps_names_and_handles_duplicates() {
        let sql = wrap_with_text_casts(
            "SELECT a.id, b.id, tags FROM a JOIN b USING (k)",
            &["id".into(), "id".into(), "tags".into()],
            &[false, false, true],
        );
        assert_eq!(
            sql,
            "SELECT q.\"c1\" AS \"id\", q.\"c2\" AS \"id\", q.\"c3\"::text AS \"tags\" FROM (SELECT a.id, b.id, tags FROM a JOIN b USING (k)) AS q(\"c1\", \"c2\", \"c3\")"
        );
    }
}
