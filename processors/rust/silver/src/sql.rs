//! SQL predicates (`source.where`, `transform.filters`, `expression` rules) with
//! `DataFusion`'s SQL parser, type coercion and physical expressions.
//!
//! Only expressions are used: `DataFusion` parses the text against the schema of the rows
//! it applies to and evaluates it on Arrow record batches. Every other step is plain Rust
//! over Arrow arrays (see README, "Why `DataFusion` for SQL only").

use std::sync::Arc;

use arrow::array::{Array, BooleanArray, RecordBatch};
use arrow::datatypes::{DataType, Schema};
use datafusion::common::DFSchema;
use datafusion::physical_expr::PhysicalExpr;
use datafusion::prelude::{SessionConfig, SessionContext};

use crate::error::{Error, Result};

pub struct Predicate {
    pub text: String,
    expr: Arc<dyn PhysicalExpr>,
}

fn context() -> SessionContext {
    let mut config = SessionConfig::new();
    // identifiers are matched exactly (the spec's portable subset is snake_case)
    config.options_mut().sql_parser.enable_ident_normalization = false;
    SessionContext::new_with_config(config)
}

impl Predicate {
    /// Parse and type-check `text` against `schema`; it must be boolean.
    pub fn compile(text: &str, schema: &Schema, place: &str) -> Result<Predicate> {
        let ctx = context();
        let fail = |e: datafusion::error::DataFusionError| {
            Error::runtime(format!("{place}: SQL error: {e}"))
        };
        let df_schema = DFSchema::try_from(schema.clone()).map_err(fail)?;
        let logical = ctx.parse_sql_expr(text, &df_schema).map_err(fail)?;
        let expr = ctx
            .create_physical_expr(logical, &df_schema)
            .map_err(fail)?;
        let data_type = expr.data_type(schema).map_err(fail)?;
        if data_type != DataType::Boolean && data_type != DataType::Null {
            return Err(Error::runtime(format!(
                "{place}: SQL expression {text:?} is {data_type}, not a boolean"
            )));
        }
        Ok(Predicate {
            text: text.to_string(),
            expr,
        })
    }

    /// TRUE / FALSE / NULL per row.
    pub fn evaluate(&self, batch: &RecordBatch) -> Result<BooleanArray> {
        let rows = batch.num_rows();
        let value = self
            .expr
            .evaluate(batch)
            .and_then(|v| v.into_array(rows))
            .map_err(|e| Error::runtime(format!("SQL error in {:?}: {e}", self.text)))?;
        if value.data_type() == &DataType::Null {
            return Ok(BooleanArray::new_null(rows));
        }
        value
            .as_any()
            .downcast_ref::<BooleanArray>()
            .cloned()
            .ok_or_else(|| Error::runtime(format!("SQL expression {:?} is not boolean", self.text)))
    }

    /// Per row: the predicate is TRUE.
    pub fn is_true(&self, batch: &RecordBatch) -> Result<Vec<bool>> {
        let values = self.evaluate(batch)?;
        Ok((0..values.len())
            .map(|i| values.is_valid(i) && values.value(i))
            .collect())
    }

    /// Per row: the predicate is FALSE (NULL is not false).
    pub fn is_false(&self, batch: &RecordBatch) -> Result<Vec<bool>> {
        let values = self.evaluate(batch)?;
        Ok((0..values.len())
            .map(|i| values.is_valid(i) && !values.value(i))
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow::array::{ArrayRef, Date32Array, Int64Array, StringArray, TimestampMicrosecondArray};
    use arrow::datatypes::{Field, TimeUnit};

    fn batch() -> RecordBatch {
        let ts = TimestampMicrosecondArray::from(vec![Some(1_766_133_000_000_000), None])
            .with_timezone("UTC");
        RecordBatch::try_from_iter(vec![
            (
                "status",
                Arc::new(StringArray::from(vec![Some("ok"), Some("test")])) as ArrayRef,
            ),
            (
                "amount",
                Arc::new(Int64Array::from(vec![Some(10), None])) as ArrayRef,
            ),
            (
                "d",
                Arc::new(Date32Array::from(vec![Some(20441), Some(20000)])) as ArrayRef,
            ),
            ("ts", Arc::new(ts) as ArrayRef),
            (
                "Mixed",
                Arc::new(Int64Array::from(vec![Some(1), Some(2)])) as ArrayRef,
            ),
        ])
        .unwrap()
    }

    fn eval(text: &str) -> Vec<Option<bool>> {
        let b = batch();
        let p = Predicate::compile(text, &b.schema(), "t").unwrap();
        p.evaluate(&b).unwrap().iter().collect()
    }

    #[test]
    fn portable_subset() {
        assert_eq!(eval("status <> 'test'"), [Some(true), Some(false)]);
        assert_eq!(eval("amount < 50"), [Some(true), None]);
        assert_eq!(
            eval("amount IS NULL OR status IN ('x', 'test')"),
            [Some(false), Some(true)]
        );
        assert_eq!(eval("d >= DATE '2025-12-19'"), [Some(true), Some(false)]);
        assert_eq!(
            eval("ts >= TIMESTAMP '2025-12-19 08:30:00'"),
            [Some(true), None]
        );
        assert_eq!(
            eval("ts > TIMESTAMP '2025-12-19 08:30:00'"),
            [Some(false), None]
        );
        assert_eq!(
            eval("length(status) = 2 AND upper(status) LIKE 'O%'"),
            [Some(true), Some(false)]
        );
        assert_eq!(
            eval("substring(status, 2, 1) || 'x' = 'kx'"),
            [Some(true), Some(false)]
        );
        assert_eq!(
            eval("coalesce(amount, 0) * 2 + 1 > 20"),
            [Some(true), Some(false)]
        );
        assert_eq!(
            eval("abs(amount - 20) = 10 AND round(CAST(amount AS DOUBLE) * 1.5, 0) = 15"),
            [Some(true), None]
        );
        assert_eq!(
            eval("CASE WHEN amount BETWEEN 5 AND 10 THEN TRUE ELSE FALSE END"),
            [Some(true), Some(false)]
        );
        assert_eq!(
            eval("CAST(amount AS DECIMAL(5,2)) = 10.00 AND trim(' ok ') = status"),
            [Some(true), Some(false)]
        );
        assert_eq!(eval("Mixed = 1"), [Some(true), Some(false)]);
    }

    #[test]
    fn errors() {
        let b = batch();
        let err = Predicate::compile("no_such_col > 1", &b.schema(), "transform.filters[0]")
            .err()
            .unwrap();
        assert!(err.to_string().contains("SQL error"), "{err}");
        let err = Predicate::compile("amount + 1", &b.schema(), "x")
            .err()
            .unwrap();
        assert!(err.to_string().contains("not a boolean"), "{err}");
        let schema = Schema::new(vec![Field::new(
            "t",
            DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
            true,
        )]);
        assert!(Predicate::compile("t IS NULL", &schema, "x").is_ok());
    }
}
