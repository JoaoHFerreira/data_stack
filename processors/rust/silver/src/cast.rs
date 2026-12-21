//! Column-level conversions: cleaning, the spec's casts, defaults, canonical text and
//! typed row values for the quality rules. Plain Rust over Arrow arrays.
//!
//! Casts follow one pattern: the output holds the typed value, or NULL when the input
//! cannot be converted; a cast failure is "input NOT NULL and output NULL". String inputs
//! go through the grammars of `types.rs`, never through Arrow's own (more lenient) cast.

use std::fmt::Write as _;
use std::sync::Arc;

use arrow::array::{
    Array, ArrayRef, AsArray, BinaryArray, BooleanArray, Date32Array, Decimal128Array,
    FixedSizeBinaryArray, Float64Array, Int32Array, Int64Array, StringArray,
    TimestampMicrosecondArray,
};
use arrow::compute::cast as arrow_cast;
use arrow::datatypes::{
    ArrowPrimitiveType, DataType, Float32Type, Float64Type, Int8Type, Int16Type, Int32Type,
    Int64Type, UInt8Type, UInt16Type, UInt32Type, UInt64Type,
};
use chrono::DateTime;

use crate::error::{Error, Result};
use crate::job::CastSpec;
use crate::plan::{Category, Column, Plan};
use crate::types::{
    DECIMAL_RE, DOUBLE_RE, INT_RE, SilverType, Value, canonical_double, decimal_text,
    double_to_decimal, micros_to_days, parse_datetime, parse_decimal, pow10, rescale_decimal,
    strip_ws,
};

const DAY_MICROS: i64 = 86_400_000_000;

// ------------------------------------------------------------------ value access

fn ints<T: ArrowPrimitiveType>(array: &ArrayRef) -> Vec<Option<i128>>
where
    T::Native: Into<i128>,
{
    array
        .as_primitive::<T>()
        .iter()
        .map(|v| v.map(Into::into))
        .collect()
}

/// Integer values of any Arrow integer type.
pub fn int_values(array: &ArrayRef) -> Vec<Option<i128>> {
    match array.data_type() {
        DataType::Int8 => ints::<Int8Type>(array),
        DataType::Int16 => ints::<Int16Type>(array),
        DataType::Int32 => ints::<Int32Type>(array),
        DataType::Int64 => ints::<Int64Type>(array),
        DataType::UInt8 => ints::<UInt8Type>(array),
        DataType::UInt16 => ints::<UInt16Type>(array),
        DataType::UInt32 => ints::<UInt32Type>(array),
        DataType::UInt64 => ints::<UInt64Type>(array),
        _ => vec![None; array.len()],
    }
}

/// Float values (float32 widened to double).
pub fn float_values(array: &ArrayRef) -> Vec<Option<f64>> {
    match array.data_type() {
        DataType::Float32 => array
            .as_primitive::<Float32Type>()
            .iter()
            .map(|v| v.map(f64::from))
            .collect(),
        DataType::Float64 => array.as_primitive::<Float64Type>().iter().collect(),
        _ => vec![None; array.len()],
    }
}

fn decimal_parts(array: &ArrayRef) -> (Vec<Option<i128>>, i8) {
    let a = array.as_any().downcast_ref::<Decimal128Array>().unwrap();
    (a.iter().collect(), a.scale())
}

fn strings(array: &ArrayRef) -> &StringArray {
    array.as_string::<i32>()
}

fn binary_hex(array: &ArrayRef, i: usize) -> String {
    let bytes: &[u8] = match array.data_type() {
        DataType::FixedSizeBinary(_) => array
            .as_any()
            .downcast_ref::<FixedSizeBinaryArray>()
            .unwrap()
            .value(i),
        _ => array
            .as_any()
            .downcast_ref::<BinaryArray>()
            .unwrap()
            .value(i),
    };
    bytes.iter().fold(String::new(), |mut hex, b| {
        let _ = write!(hex, "{b:02x}");
        hex
    })
}

pub fn date_text(days: i32) -> String {
    DateTime::from_timestamp(i64::from(days) * 86_400, 0)
        .map(|d| d.format("%Y-%m-%d").to_string())
        .unwrap_or_default()
}

pub fn timestamp_text(micros: i64) -> String {
    DateTime::from_timestamp_micros(micros)
        .map(|d| d.format("%Y-%m-%dT%H:%M:%S%.6fZ").to_string())
        .unwrap_or_default()
}

// ---------------------------------------------------------------- canonical text

/// Canonical text of every value (`SILVER_JOB_SPEC.md`, "_`record_hash`"); NULL stays None.
pub fn canonical(array: &ArrayRef, category: Category) -> Result<Vec<Option<String>>> {
    let n = array.len();
    let valid = |i: usize| array.is_valid(i);
    Ok(match category {
        Category::String => strings(array)
            .iter()
            .map(|v| v.map(str::to_string))
            .collect(),
        Category::Integer => int_values(array)
            .into_iter()
            .map(|v| v.map(|x| x.to_string()))
            .collect(),
        Category::Decimal => {
            let (values, scale) = decimal_parts(array);
            values
                .into_iter()
                .map(|v| v.map(|x| decimal_text(x, scale)))
                .collect()
        }
        Category::Float => float_values(array)
            .into_iter()
            .map(|v| v.map(canonical_double))
            .collect(),
        Category::Boolean => array
            .as_boolean()
            .iter()
            .map(|v| v.map(|b| if b { "true" } else { "false" }.to_string()))
            .collect(),
        Category::Date => array
            .as_primitive::<arrow::datatypes::Date32Type>()
            .iter()
            .map(|v| v.map(date_text))
            .collect(),
        Category::Timestamp => array
            .as_primitive::<arrow::datatypes::TimestampMicrosecondType>()
            .iter()
            .map(|v| v.map(timestamp_text))
            .collect(),
        Category::Binary => (0..n)
            .map(|i| valid(i).then(|| binary_hex(array, i)))
            .collect(),
        Category::Other => bail!("no canonical text for {}", array.data_type()),
    })
}

// ------------------------------------------------------------------- cleaning

/// trim -> `null_values` -> `empty_to_null` -> lowercase/uppercase on one string column.
pub fn clean(array: &ArrayRef, name: &str, plan: &Plan, null_values: &[String]) -> ArrayRef {
    let trim = plan.trim.contains(name);
    let nullify = plan.nullify.contains(name) && !null_values.is_empty();
    let empty = plan.empty_to_null.contains(name);
    let lower = plan.lowercase.contains(name);
    let upper = plan.uppercase.contains(name);
    if !(trim || nullify || empty || lower || upper) {
        return array.clone();
    }
    let out: StringArray = strings(array)
        .iter()
        .map(|v| {
            let mut s = v?;
            if trim {
                s = strip_ws(s);
            }
            if nullify && null_values.iter().any(|n| n == s) {
                return None;
            }
            if empty && s.is_empty() {
                return None;
            }
            Some(if lower {
                s.to_lowercase()
            } else if upper {
                s.to_uppercase()
            } else {
                s.to_string()
            })
        })
        .collect();
    Arc::new(out)
}

// ---------------------------------------------------------------------- casts

fn numeric_text(spec: &CastSpec, raw: &str) -> String {
    let mut out = strip_ws(raw).to_string();
    if let Some(sep) = spec.thousands_separator {
        out = out.replace(sep, "");
    }
    if spec.decimal_separator != '.' {
        out = out.replace(spec.decimal_separator, ".");
    }
    out
}

fn int_range(t: SilverType) -> (i128, i128) {
    if t == SilverType::Int {
        (i128::from(i32::MIN), i128::from(i32::MAX))
    } else {
        (i128::from(i64::MIN), i128::from(i64::MAX))
    }
}

fn int_array(t: SilverType, values: Vec<Option<i128>>) -> ArrayRef {
    let (low, high) = int_range(t);
    let fit = move |v: Option<i128>| v.filter(|x| *x >= low && *x <= high);
    if t == SilverType::Int {
        Arc::new(
            values
                .into_iter()
                .map(|v| fit(v).and_then(|x| i32::try_from(x).ok()))
                .collect::<Int32Array>(),
        )
    } else {
        Arc::new(
            values
                .into_iter()
                .map(|v| fit(v).and_then(|x| i64::try_from(x).ok()))
                .collect::<Int64Array>(),
        )
    }
}

fn decimal_array(p: u8, s: i8, values: Vec<Option<i128>>) -> Result<ArrayRef> {
    Ok(Arc::new(
        values
            .into_iter()
            .collect::<Decimal128Array>()
            .with_precision_and_scale(p, s)?,
    ))
}

fn timestamp_array(values: Vec<Option<i64>>) -> ArrayRef {
    Arc::new(TimestampMicrosecondArray::from(values).with_timezone("UTC"))
}

fn string_array(values: Vec<Option<String>>) -> ArrayRef {
    Arc::new(StringArray::from(values))
}

/// Cast `input` (the cleaned bronze column) with the column's cast spec.
pub fn cast_column(column: &Column, input: &ArrayRef) -> Result<ArrayRef> {
    let spec = column.cast.as_ref().expect("cast column");
    let target = spec.silver_type;
    let cast = match column.category {
        Category::String => return cast_string(spec, input),
        Category::Integer => cast_from_integer(input, target)?,
        Category::Float => cast_from_float(input, target)?,
        Category::Decimal => cast_from_decimal(input, target)?,
        Category::Boolean => cast_from_boolean(input, target),
        Category::Date => cast_from_date(input, target),
        Category::Timestamp => cast_from_timestamp(input, target),
        Category::Binary | Category::Other => None,
    };
    cast.ok_or_else(|| {
        Error::runtime(format!(
            "transform.cast.{}: cannot cast {} to {target}",
            column.name, column.input_type
        ))
    })
}

/// `Ok(None)`: the target type is not a cast of an integer column.
fn cast_from_integer(input: &ArrayRef, target: SilverType) -> Result<Option<ArrayRef>> {
    let values = int_values(input);
    Ok(Some(match target {
        SilverType::String => {
            string_array(values.iter().map(|v| v.map(|x| x.to_string())).collect())
        }
        SilverType::Int | SilverType::BigInt => int_array(target, values),
        SilverType::Double => Arc::new(
            values
                .iter()
                .map(|v| v.map(|x| x as f64))
                .collect::<Float64Array>(),
        ),
        SilverType::Decimal(p, s) => decimal_array(
            p,
            s,
            values
                .iter()
                .map(|v| {
                    v.and_then(|x| x.checked_mul(pow10(u32::from(s.unsigned_abs()))))
                        .filter(|x| x.abs() < pow10(u32::from(p)))
                })
                .collect(),
        )?,
        SilverType::Boolean => Arc::new(
            values
                .iter()
                .map(|v| match v {
                    Some(1) => Some(true),
                    Some(0) => Some(false),
                    _ => None,
                })
                .collect::<BooleanArray>(),
        ),
        _ => return Ok(None),
    }))
}

fn cast_from_float(input: &ArrayRef, target: SilverType) -> Result<Option<ArrayRef>> {
    let values = float_values(input);
    Ok(Some(match target {
        SilverType::Int | SilverType::BigInt => int_array(
            target,
            values
                .iter()
                .map(|v| v.and_then(|x| whole_number(x, target)))
                .collect(),
        ),
        SilverType::Double => Arc::new(values.into_iter().collect::<Float64Array>()),
        SilverType::Decimal(p, s) => decimal_array(
            p,
            s,
            values
                .iter()
                .map(|v| v.and_then(|x| double_to_decimal(x, p, s)))
                .collect(),
        )?,
        _ => return Ok(None),
    }))
}

/// A double that is exactly an integer inside the range of `target`.
fn whole_number(x: f64, target: SilverType) -> Option<i128> {
    let (low, high) = int_range(target);
    let (low, high) = (low as f64, high as f64 + 1.0);
    #[expect(
        clippy::float_cmp,
        reason = "exactness test: the value must have no fraction"
    )]
    let is_whole = x.trunc() == x;
    if !(x.is_finite() && is_whole && x >= low && x < high) {
        return None;
    }
    #[expect(
        clippy::cast_possible_truncation,
        reason = "a whole number inside the i64 range"
    )]
    Some(x as i128)
}

fn cast_from_decimal(input: &ArrayRef, target: SilverType) -> Result<Option<ArrayRef>> {
    let (values, scale) = decimal_parts(input);
    Ok(Some(match target {
        SilverType::String => string_array(
            values
                .iter()
                .map(|v| v.map(|x| decimal_text(x, scale)))
                .collect(),
        ),
        SilverType::Int | SilverType::BigInt => {
            let div = pow10(u32::from(scale.max(0).unsigned_abs()));
            int_array(
                target,
                values
                    .iter()
                    .map(|v| v.filter(|x| x % div == 0).map(|x| x / div))
                    .collect(),
            )
        }
        SilverType::Double => Arc::new(
            values
                .iter()
                .map(|v| v.and_then(|x| decimal_text(x, scale).parse::<f64>().ok()))
                .collect::<Float64Array>(),
        ),
        SilverType::Decimal(p, s) => decimal_array(
            p,
            s,
            values
                .iter()
                .map(|v| v.and_then(|x| rescale_decimal(x, scale, s, p)))
                .collect(),
        )?,
        _ => return Ok(None),
    }))
}

fn cast_from_boolean(input: &ArrayRef, target: SilverType) -> Option<ArrayRef> {
    let values: Vec<Option<bool>> = input.as_boolean().iter().collect();
    Some(match target {
        SilverType::String => string_array(
            values
                .iter()
                .map(|v| v.map(|b| if b { "true" } else { "false" }.to_string()))
                .collect(),
        ),
        SilverType::Int | SilverType::BigInt => {
            int_array(target, values.iter().map(|v| v.map(i128::from)).collect())
        }
        SilverType::Double => Arc::new(
            values
                .iter()
                .map(|v| v.map(|b| if b { 1.0 } else { 0.0 }))
                .collect::<Float64Array>(),
        ),
        SilverType::Boolean => input.clone(),
        _ => return None,
    })
}

fn cast_from_date(input: &ArrayRef, target: SilverType) -> Option<ArrayRef> {
    let values: Vec<Option<i32>> = input
        .as_primitive::<arrow::datatypes::Date32Type>()
        .iter()
        .collect();
    Some(match target {
        SilverType::String => string_array(values.iter().map(|v| v.map(date_text)).collect()),
        SilverType::Date => input.clone(),
        SilverType::Timestamp => timestamp_array(
            values
                .iter()
                .map(|v| v.and_then(|d| i64::from(d).checked_mul(DAY_MICROS)))
                .collect(),
        ),
        _ => return None,
    })
}

fn cast_from_timestamp(input: &ArrayRef, target: SilverType) -> Option<ArrayRef> {
    let values: Vec<Option<i64>> = input
        .as_primitive::<arrow::datatypes::TimestampMicrosecondType>()
        .iter()
        .collect();
    Some(match target {
        SilverType::String => string_array(values.iter().map(|v| v.map(timestamp_text)).collect()),
        SilverType::Timestamp => input.clone(),
        SilverType::Date => Arc::new(Date32Array::from(
            values
                .iter()
                .map(|v| v.map(micros_to_days))
                .collect::<Vec<_>>(),
        )),
        _ => return None,
    })
}

fn cast_string(spec: &CastSpec, input: &ArrayRef) -> Result<ArrayRef> {
    let values = strings(input);
    let target = spec.silver_type;
    Ok(match target {
        SilverType::String => input.clone(),
        SilverType::Int | SilverType::BigInt => int_array(
            target,
            values.iter().map(|v| parse_int_text(spec, v?)).collect(),
        ),
        SilverType::Double => Arc::new(
            values
                .iter()
                .map(|v| parse_double_text(spec, v?))
                .collect::<Float64Array>(),
        ),
        SilverType::Decimal(p, s) => decimal_array(
            p,
            s,
            values
                .iter()
                .map(|v| parse_decimal_text(spec, v?, p, s))
                .collect(),
        )?,
        SilverType::Boolean => Arc::new(
            values
                .iter()
                .map(|v| parse_bool_text(spec, v?))
                .collect::<BooleanArray>(),
        ),
        SilverType::Date | SilverType::Timestamp => {
            let pattern = spec.pattern.as_ref().expect("date pattern");
            let micros: Vec<Option<i64>> = values
                .iter()
                .map(|v| parse_datetime(strip_ws(v?), pattern))
                .collect();
            if target == SilverType::Date {
                Arc::new(Date32Array::from(
                    micros
                        .iter()
                        .map(|v| v.map(micros_to_days))
                        .collect::<Vec<_>>(),
                ))
            } else {
                timestamp_array(micros)
            }
        }
    })
}

fn parse_int_text(spec: &CastSpec, value: &str) -> Option<i128> {
    let text = numeric_text(spec, value);
    INT_RE.is_match(&text).then(|| text.parse::<i128>().ok())?
}

fn parse_double_text(spec: &CastSpec, value: &str) -> Option<f64> {
    let text = numeric_text(spec, value);
    if !DOUBLE_RE.is_match(&text) {
        return None;
    }
    text.parse::<f64>().ok().filter(|x| x.is_finite())
}

fn parse_decimal_text(spec: &CastSpec, value: &str, precision: u8, scale: i8) -> Option<i128> {
    let text = numeric_text(spec, value);
    DECIMAL_RE
        .is_match(&text)
        .then(|| parse_decimal(&text, precision, scale))?
}

fn parse_bool_text(spec: &CastSpec, value: &str) -> Option<bool> {
    let lowered = strip_ws(value).to_lowercase();
    if spec.true_values.contains(&lowered) {
        Some(true)
    } else if spec.false_values.contains(&lowered) {
        Some(false)
    } else {
        None
    }
}

/// An uncast column in its output type (string/timestamp normalisation, default widening).
pub fn passthrough(column: &Column, input: &ArrayRef) -> Result<ArrayRef> {
    if input.data_type() == &column.output_type {
        return Ok(input.clone());
    }
    arrow_cast(input, &column.output_type).map_err(|e| {
        Error::runtime(format!(
            "column {}: cannot convert {} to {}: {e}",
            column.name,
            input.data_type(),
            column.output_type
        ))
    })
}

/// A one-element array holding `value` in `data_type`.
pub fn value_array(value: &Value, data_type: &DataType) -> Result<ArrayRef> {
    let array: ArrayRef = match value {
        Value::Str(s) => Arc::new(StringArray::from(vec![s.as_str()])),
        Value::Int(i) => {
            let wide: ArrayRef = Arc::new(Int64Array::from(vec![
                i64::try_from(*i).map_err(|_| Error::runtime(format!("{i} is out of range")))?,
            ]));
            wide
        }
        Value::Double(f) => Arc::new(Float64Array::from(vec![*f])),
        Value::Decimal(v) => {
            let DataType::Decimal128(p, s) = data_type else {
                bail!("decimal literal for a {data_type} column");
            };
            Arc::new(Decimal128Array::from(vec![*v]).with_precision_and_scale(*p, *s)?)
        }
        Value::Bool(b) => Arc::new(BooleanArray::from(vec![*b])),
        Value::Date(d) => Arc::new(Date32Array::from(vec![*d])),
        Value::Timestamp(t) => timestamp_array(vec![Some(*t)]),
    };
    if array.data_type() == data_type {
        return Ok(array);
    }
    let out = arrow_cast(&array, data_type)?;
    if out.is_null(0) {
        bail!("literal {value:?} does not fit {data_type}");
    }
    Ok(out)
}

/// Replace NULLs where `fill[i]` with the default value.
pub fn fill_default(array: &ArrayRef, value: &Value, fill: &[bool]) -> Result<ArrayRef> {
    let scalar = value_array(value, array.data_type())?;
    let mask: BooleanArray = (0..array.len())
        .map(|i| Some(fill[i] && array.is_null(i)))
        .collect();
    Ok(arrow::compute::kernels::zip::zip(
        &mask,
        &arrow::array::Scalar::new(scalar),
        array,
    )?)
}

// ----------------------------------------------------------- row values (rules)

/// Typed values of a column for literal comparisons (`accepted_values`, range).
pub fn row_values(array: &ArrayRef, category: Category) -> Result<Vec<Option<Value>>> {
    Ok(match category {
        Category::String => strings(array)
            .iter()
            .map(|v| v.map(|s| Value::Str(s.to_string())))
            .collect(),
        Category::Integer => int_values(array)
            .into_iter()
            .map(|v| v.map(Value::Int))
            .collect(),
        Category::Float => float_values(array)
            .into_iter()
            .map(|v| v.map(Value::Double))
            .collect(),
        Category::Decimal => decimal_parts(array)
            .0
            .into_iter()
            .map(|v| v.map(Value::Decimal))
            .collect(),
        Category::Boolean => array
            .as_boolean()
            .iter()
            .map(|v| v.map(Value::Bool))
            .collect(),
        Category::Date => array
            .as_primitive::<arrow::datatypes::Date32Type>()
            .iter()
            .map(|v| v.map(Value::Date))
            .collect(),
        Category::Timestamp => array
            .as_primitive::<arrow::datatypes::TimestampMicrosecondType>()
            .iter()
            .map(|v| v.map(Value::Timestamp))
            .collect(),
        Category::Binary | Category::Other => {
            bail!("rules cannot compare {} values", array.data_type())
        }
    })
}

fn cmp_f64(a: f64, b: f64) -> std::cmp::Ordering {
    // SQL engines: NaN is the greatest value and equals itself; -0.0 = 0.0
    match (a.is_nan(), b.is_nan()) {
        (true, true) => std::cmp::Ordering::Equal,
        (true, false) => std::cmp::Ordering::Greater,
        (false, true) => std::cmp::Ordering::Less,
        _ => a.partial_cmp(&b).unwrap(),
    }
}

/// Compare a column value with a literal of the same silver type.
pub fn compare(a: &Value, b: &Value) -> Option<std::cmp::Ordering> {
    use Value::{Bool, Date, Decimal, Double, Int, Str, Timestamp};
    Some(match (a, b) {
        (Str(x), Str(y)) => x.as_bytes().cmp(y.as_bytes()),
        (Int(x), Int(y)) | (Decimal(x), Decimal(y)) => x.cmp(y),
        (Double(x), Double(y)) => cmp_f64(*x, *y),
        (Int(x), Double(y)) => cmp_f64(*x as f64, *y),
        (Double(x), Int(y)) => cmp_f64(*x, *y as f64),
        (Bool(x), Bool(y)) => x.cmp(y),
        (Date(x), Date(y)) => x.cmp(y),
        (Timestamp(x), Timestamp(y)) => x.cmp(y),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::job::parse_cast;
    use serde_json::json;

    fn column(spec: &serde_json::Value, input_type: DataType) -> Column {
        let cast = parse_cast("x", spec).unwrap();
        let output = crate::plan::arrow_type(cast.silver_type);
        Column {
            name: "x".into(),
            source: "x".into(),
            category: Category::of(&input_type),
            input_type,
            silver_type: Some(cast.silver_type),
            output_category: Category::of(&output),
            output_type: output,
            cast: Some(cast),
        }
    }

    fn texts(values: &[Option<&str>]) -> ArrayRef {
        Arc::new(StringArray::from(values.to_vec()))
    }

    /// Cast string inputs and return the canonical text of the outputs.
    fn cast_strings(spec: &serde_json::Value, values: &[Option<&str>]) -> Vec<Option<String>> {
        let col = column(spec, DataType::Utf8);
        let out = cast_column(&col, &texts(values)).unwrap();
        canonical(&out, col.output_category).unwrap()
    }

    fn some(values: &[&str]) -> Vec<Option<String>> {
        values
            .iter()
            .map(|v| (!v.is_empty()).then(|| v.to_string()))
            .collect()
    }

    #[test]
    fn int() {
        let input = [
            " 42 ",
            "+7",
            "-0",
            "42.0",
            "1e3",
            "4 2",
            "2147483648",
            "",
            "007",
        ];
        let mut values: Vec<Option<&str>> = input.iter().map(|v| Some(*v)).collect();
        values[7] = None;
        assert_eq!(
            cast_strings(&json!("int"), &values),
            some(&["42", "7", "0", "", "", "", "", "", "7"])
        );
    }

    #[test]
    fn bigint_with_thousands() {
        assert_eq!(
            cast_strings(
                &json!({"type": "bigint", "thousands_separator": "."}),
                &[Some("1.234.567"), Some("12,5")]
            ),
            some(&["1234567", ""])
        );
    }

    #[test]
    fn double() {
        let values = ["1.5", ".5", "1.", "1e3", "NaN", "inf", "1e400", "1,5"];
        let col = column(&json!("double"), DataType::Utf8);
        let out = cast_column(&col, &texts(&values.map(Some))).unwrap();
        let got: Vec<Option<f64>> = out.as_primitive::<Float64Type>().iter().collect();
        assert_eq!(
            got,
            [
                Some(1.5),
                Some(0.5),
                Some(1.0),
                Some(1000.0),
                None,
                None,
                None,
                None
            ]
        );
        assert_eq!(
            cast_strings(
                &json!({"type": "double", "decimal_separator": ","}),
                &[Some("1,5")]
            ),
            some(&["1.5e0"])
        );
    }

    #[test]
    fn decimal_rounding() {
        let values = [
            "1.235", "-1.235", "1.225", "1e2", "1234.5", "999.994", "999.995",
        ];
        assert_eq!(
            cast_strings(&json!("decimal(5,2)"), &values.map(Some)),
            some(&["1.24", "-1.24", "1.23", "", "", "999.99", ""])
        );
        assert_eq!(
            cast_strings(
                &json!({"type": "decimal(12,2)", "decimal_separator": ",", "thousands_separator": "."}),
                &[Some("1.234,56")]
            ),
            some(&["1234.56"])
        );
    }

    #[test]
    fn boolean() {
        assert_eq!(
            cast_strings(
                &json!("boolean"),
                &[
                    Some("TRUE"),
                    Some(" y "),
                    Some("0"),
                    Some("No"),
                    Some("maybe"),
                    None
                ]
            ),
            some(&["true", "true", "false", "false", "", ""])
        );
        assert_eq!(
            cast_strings(
                &json!({"type": "boolean", "true_values": ["S", "Sim"], "false_values": ["N", "Não"]}),
                &[Some("s"), Some("SIM"), Some("não"), Some("y")]
            ),
            some(&["true", "true", "false", ""])
        );
    }

    #[test]
    fn date() {
        assert_eq!(
            cast_strings(
                &json!("date"),
                &[
                    "2026-12-19",
                    "2026-02-30",
                    "0000-01-01",
                    "2026-1-1",
                    " 2026-01-01 "
                ]
                .map(Some)
            ),
            some(&["2026-12-19", "", "", "", "2026-01-01"])
        );
        assert_eq!(
            cast_strings(
                &json!({"type": "date", "format": "%d/%m/%Y"}),
                &[Some("1/2/2026"), Some("31/02/2026")]
            ),
            some(&["2026-02-01", ""])
        );
    }

    #[test]
    fn timestamp_default() {
        let values = [
            "2026-12-19",
            "2026-12-19 08:30",
            "2026-12-19T08:30:15.5Z",
            "2026-12-19T08:30:15-03:00",
            "2026-12-19 8:30",
            "2026-12-19 24:00",
            "2026-12-19T00:00:00+19:00",
            "2026-12-19T08:30:15.1234567",
        ];
        assert_eq!(
            cast_strings(&json!("timestamp"), &values.map(Some)),
            some(&[
                "2026-12-19T00:00:00.000000Z",
                "2026-12-19T08:30:00.000000Z",
                "2026-12-19T08:30:15.500000Z",
                "2026-12-19T11:30:15.000000Z",
                "",
                "",
                "",
                "2026-12-19T08:30:15.123456Z",
            ])
        );
    }

    #[test]
    fn timestamp_format() {
        assert_eq!(
            cast_strings(
                &json!({"type": "timestamp", "format": "%d/%m/%Y %H:%M:%S.%f %z"}),
                &[Some("19/12/2026 08:30:00.25 +01:00")]
            ),
            some(&["2026-12-19T07:30:00.250000Z"])
        );
    }

    fn cast_any(spec: &serde_json::Value, input: &ArrayRef) -> Vec<Option<String>> {
        let col = column(spec, input.data_type().clone());
        let out = cast_column(&col, input).unwrap();
        canonical(&out, col.output_category).unwrap()
    }

    #[test]
    fn numeric_sources() {
        let floats: ArrayRef = Arc::new(Float64Array::from(vec![42.0, 42.5, 3e10]));
        assert_eq!(cast_any(&json!("int"), &floats), some(&["42", "", ""]));
        let decimals: ArrayRef = Arc::new(
            Decimal128Array::from(vec![4200, 4250])
                .with_precision_and_scale(10, 2)
                .unwrap(),
        );
        assert_eq!(cast_any(&json!("int"), &decimals), some(&["42", ""]));
        let ints: ArrayRef = Arc::new(Int64Array::from(vec![1, 0, 2]));
        assert_eq!(
            cast_any(&json!("boolean"), &ints),
            some(&["true", "false", ""])
        );
        let ints: ArrayRef = Arc::new(Int64Array::from(vec![123, 12345]));
        assert_eq!(
            cast_any(&json!("decimal(4,1)"), &ints),
            some(&["123.0", ""])
        );
        let decimals: ArrayRef = Arc::new(
            Decimal128Array::from(vec![-50])
                .with_precision_and_scale(10, 2)
                .unwrap(),
        );
        assert_eq!(cast_any(&json!("string"), &decimals), some(&["-0.50"]));
        let bools: ArrayRef = Arc::new(BooleanArray::from(vec![true, false]));
        assert_eq!(cast_any(&json!("int"), &bools), some(&["1", "0"]));
        let ts: ArrayRef = Arc::new(
            TimestampMicrosecondArray::from(vec![1_767_323_045_500_000]).with_timezone("UTC"),
        );
        assert_eq!(
            cast_any(&json!("string"), &ts),
            some(&["2026-01-02T03:04:05.500000Z"])
        );
        let doubles: ArrayRef = Arc::new(Float64Array::from(vec![2.675, 1.005, f64::NAN]));
        assert_eq!(
            cast_any(&json!("decimal(5,2)"), &doubles),
            some(&["2.68", "1.00", ""])
        );
        let unsigned: ArrayRef = Arc::new(arrow::array::UInt64Array::from(vec![u64::MAX, 7]));
        assert_eq!(cast_any(&json!("bigint"), &unsigned), some(&["", "7"]));
    }

    #[test]
    fn trim_whitespace_set() {
        assert_eq!(strip_ws("\t\u{a0} a b \n\r"), "a b");
    }

    #[test]
    fn defaults_and_values() {
        let a: ArrayRef = Arc::new(Int64Array::from(vec![Some(1), None, None]));
        let out = fill_default(&a, &Value::Int(0), &[true, true, false]).unwrap();
        let got: Vec<Option<i64>> = out.as_primitive::<Int64Type>().iter().collect();
        assert_eq!(got, [Some(1), Some(0), None]);
        assert!(value_array(&Value::Int(1 << 40), &DataType::Int32).is_err());
        assert_eq!(
            compare(&Value::Double(f64::NAN), &Value::Double(1e300)),
            Some(std::cmp::Ordering::Greater)
        );
    }
}
