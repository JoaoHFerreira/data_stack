//! `MySQL` source (`mysql_async`, binary protocol).
//!
//! 1. Connect (optionally TLS) with session settings: `time_zone = '+00:00'` (TIMESTAMP
//!    values arrive in UTC) and a long `net_write_timeout` (the server must not give up while
//!    the writer is busy uploading).
//! 2. `START TRANSACTION READ ONLY`: bronze never writes to the source.
//! 3. Execute the query as a prepared statement: the column metadata comes before any row,
//!    so an empty result still has a schema; values arrive typed.
//! 4. Rows are read one at a time from the socket (no client-side buffering of the result),
//!    so memory stays bounded whatever the table size.

use std::time::Duration;

use anyhow::{Context, anyhow};
use arrow_array::RecordBatch;
use mysql_async::prelude::Queryable;
use mysql_async::{Conn, OptsBuilder};
use tokio::sync::{mpsc, oneshot};
use tracing::{debug, info, warn};

use super::mysql_types::{ColumnMeta, MyColumn, classify, type_label};
use super::{BatchLimits, ColumnInfo, Opened, quote_mysql, schema_of, tls};
use crate::plan::{Relation, SourcePlan};

pub fn base_query(relation: &Relation) -> String {
    match relation {
        Relation::Table { schema, name, .. } => match schema {
            Some(schema) => format!(
                "SELECT * FROM {}.{}",
                quote_mysql(schema),
                quote_mysql(name)
            ),
            None => format!("SELECT * FROM {}", quote_mysql(name)),
        },
        Relation::Query(query) => query.clone(),
    }
}

pub async fn run(
    plan: SourcePlan,
    schema_tx: oneshot::Sender<Opened>,
    batch_tx: mpsc::Sender<RecordBatch>,
) -> anyhow::Result<()> {
    let mut conn = connect(&plan).await?;
    conn.query_drop("START TRANSACTION READ ONLY")
        .await
        .context("starting a read-only transaction")?;

    let sql = base_query(&plan.relation);
    debug!(query = %sql, "executing query");
    let completed = {
        let mut result = conn
            .exec_iter(sql.as_str(), ())
            .await
            .context("executing the source query")?;
        let columns = result
            .columns()
            .ok_or_else(|| anyhow!("the source query returns no result set"))?;
        if columns.is_empty() {
            return Err(anyhow!("the source query returns no columns"));
        }
        let (infos, mut builders) = column_builders(&columns, &plan)?;
        let schema = schema_of(&infos);
        let _ = schema_tx.send(Opened {
            columns: infos,
            schema: schema.clone(),
        });
        let completed = stream_rows(
            &mut result,
            &schema,
            &mut builders,
            BatchLimits::of(&plan),
            &batch_tx,
        )
        .await?;
        warn_about_nulled_dates(&builders);
        completed
    };
    // When the consumer is gone (the writer failed), stop reading and drop the connection.
    if completed {
        conn.query_drop("COMMIT")
            .await
            .context("closing the read-only transaction")?;
        let _ = conn.disconnect().await;
    }
    Ok(())
}

fn column_builders(
    columns: &[mysql_async::Column],
    plan: &SourcePlan,
) -> anyhow::Result<(Vec<ColumnInfo>, Vec<MyColumn>)> {
    let mut infos = Vec::with_capacity(columns.len());
    let mut builders = Vec::with_capacity(columns.len());
    for column in columns {
        let meta = ColumnMeta::of(column);
        let kind = classify(&meta, plan.tinyint1_as_boolean);
        let name = column.name_str().to_string();
        infos.push(ColumnInfo {
            name: name.clone(),
            source_type: type_label(&meta, kind),
            data_type: kind.data_type(),
        });
        builders.push(MyColumn::new(name, kind, plan.batch_size.min(65_536))?);
    }
    Ok((infos, builders))
}

/// Returns `false` when the receiver hung up before every row was sent.
async fn stream_rows(
    result: &mut mysql_async::QueryResult<'_, '_, mysql_async::BinaryProtocol>,
    schema: &arrow_schema::SchemaRef,
    builders: &mut [MyColumn],
    limits: BatchLimits,
    batch_tx: &mpsc::Sender<RecordBatch>,
) -> anyhow::Result<bool> {
    let (mut rows, mut bytes) = (0usize, 0usize);
    while let Some(row) = result.next().await.context("reading rows")? {
        for (column, value) in builders.iter_mut().zip(row.unwrap()) {
            bytes += column.append(value)?;
        }
        rows += 1;
        if !limits.full(rows, bytes) {
            continue;
        }
        if !send(schema, builders, batch_tx).await? {
            return Ok(false);
        }
        rows = 0;
        bytes = 0;
    }
    if rows > 0 && !send(schema, builders, batch_tx).await? {
        return Ok(false);
    }
    Ok(true)
}

fn warn_about_nulled_dates(builders: &[MyColumn]) {
    for column in builders.iter().filter(|column| column.nulled_invalid > 0) {
        warn!(
            column = %column.name,
            values = column.nulled_invalid,
            "invalid dates (such as 0000-00-00) were written as NULL"
        );
    }
}

async fn send(
    schema: &arrow_schema::SchemaRef,
    builders: &mut [MyColumn],
    tx: &mpsc::Sender<RecordBatch>,
) -> anyhow::Result<bool> {
    let arrays = builders.iter_mut().map(MyColumn::finish).collect();
    let batch =
        RecordBatch::try_new(schema.clone(), arrays).context("assembling a record batch")?;
    Ok(tx.send(batch).await.is_ok())
}

async fn connect(plan: &SourcePlan) -> anyhow::Result<Conn> {
    let timeout = plan.mysql_net_write_timeout_secs;
    let opts = OptsBuilder::default()
        .ip_or_hostname(plan.host.clone())
        .tcp_port(plan.port)
        .user(Some(plan.user.clone()))
        .pass(plan.password.as_ref().map(|p| p.expose().to_string()))
        .db_name(Some(plan.database.clone()))
        .prefer_socket(false)
        .stmt_cache_size(0)
        .tcp_keepalive(Some(Duration::from_secs(60)))
        .ssl_opts(tls::mysql_ssl_opts(plan))
        .init(vec![
            "SET time_zone = '+00:00'".to_string(),
            format!("SET SESSION net_write_timeout = {timeout}"),
            format!("SET SESSION net_read_timeout = {timeout}"),
        ]);
    info!(
        source = %format!("mysql://{}:{}/{}", plan.host, plan.port, plan.database),
        user = %plan.user,
        tls = ?plan.tls,
        "connecting"
    );
    let connecting = Conn::new(opts);
    match tokio::time::timeout(Duration::from_secs(plan.connect_timeout_secs), connecting).await {
        Ok(conn) => {
            conn.with_context(|| format!("connecting to mysql at {}:{}", plan.host, plan.port))
        }
        Err(_) => Err(anyhow!(
            "connecting to mysql at {}:{}: timed out after {}s",
            plan.host,
            plan.port,
            plan.connect_timeout_secs
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::parse_table;

    #[test]
    fn base_queries() {
        assert_eq!(
            base_query(&parse_table("shop.orders").unwrap()),
            "SELECT * FROM `shop`.`orders`"
        );
        assert_eq!(
            base_query(&parse_table("orders").unwrap()),
            "SELECT * FROM `orders`"
        );
    }
}
