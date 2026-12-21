//! `MySQL` type mapping and value decoding into Arrow builders.
//!
//! Rows are read with the binary protocol (a prepared statement), so integers, floats and
//! temporal values arrive typed (`Value::Int`, `Value::Date`, ...) and strings, decimals,
//! JSON and BLOBs as bytes. Column metadata (type, flags, length, decimals, charset) decides
//! the Arrow type, so an empty result still has a precise schema.

use std::fmt::Write as _;
use std::sync::Arc;

use anyhow::{Context, anyhow, bail};
use arrow_array::builder::PrimitiveBuilder;
use arrow_array::builder::{
    ArrayBuilder, BinaryBuilder, BooleanBuilder, Date32Builder, Decimal128Builder,
    Decimal256Builder, Float32Builder, Float64Builder, Int8Builder, Int16Builder, Int32Builder,
    Int64Builder, StringBuilder, TimestampMicrosecondBuilder, UInt8Builder, UInt16Builder,
    UInt32Builder, UInt64Builder,
};
use arrow_array::{ArrayRef, ArrowPrimitiveType};
use arrow_buffer::i256;
use arrow_schema::{DataType, TimeUnit};
use mysql_async::Value;
use mysql_async::consts::{ColumnFlags, ColumnType};

use crate::decimal::{DecimalInt, fits_precision, parse_scaled};

/// `MySQL`'s charset number for `binary` (BINARY, VARBINARY, BLOB, and JSON on the wire).
const BINARY_CHARSET: u16 = 63;

/// The column metadata that the mapping needs (decoupled from `mysql_async::Column` so the
/// mapping can be unit tested).
#[derive(Debug, Clone, Copy)]
pub struct ColumnMeta {
    pub column_type: ColumnType,
    pub flags: ColumnFlags,
    pub length: u32,
    pub decimals: u8,
    pub charset: u16,
}

impl ColumnMeta {
    pub fn of(column: &mysql_async::Column) -> Self {
        ColumnMeta {
            column_type: column.column_type(),
            flags: column.flags(),
            length: column.column_length(),
            decimals: column.decimals(),
            charset: column.character_set(),
        }
    }

    fn unsigned(&self) -> bool {
        self.flags.contains(ColumnFlags::UNSIGNED_FLAG)
    }

    fn binary(&self) -> bool {
        self.charset == BINARY_CHARSET
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MyKind {
    Bool,
    Int8,
    Int16,
    Int32,
    Int64,
    UInt8,
    UInt16,
    UInt32,
    UInt64,
    Float32,
    Float64,
    Decimal {
        precision: u8,
        scale: i8,
    },
    Utf8,
    Binary,
    Date,
    DateTime,
    Timestamp,
    /// TIME can be negative and exceed 24 h, so it is written as text (`-838:59:59.000000`).
    Time {
        decimals: u8,
    },
    Year,
    /// BIT(n>1) as an unsigned integer.
    Bits,
}

impl MyKind {
    pub fn data_type(self) -> DataType {
        match self {
            MyKind::Bool => DataType::Boolean,
            MyKind::Int8 => DataType::Int8,
            MyKind::Int16 | MyKind::Year => DataType::Int16,
            MyKind::Int32 => DataType::Int32,
            MyKind::Int64 => DataType::Int64,
            MyKind::UInt8 => DataType::UInt8,
            MyKind::UInt16 => DataType::UInt16,
            MyKind::UInt32 => DataType::UInt32,
            MyKind::UInt64 | MyKind::Bits => DataType::UInt64,
            MyKind::Float32 => DataType::Float32,
            MyKind::Float64 => DataType::Float64,
            MyKind::Decimal { precision, scale } if precision <= 38 => {
                DataType::Decimal128(precision, scale)
            }
            MyKind::Decimal { precision, scale } => DataType::Decimal256(precision, scale),
            MyKind::Utf8 | MyKind::Time { .. } => DataType::Utf8,
            MyKind::Binary => DataType::Binary,
            MyKind::Date => DataType::Date32,
            MyKind::DateTime => DataType::Timestamp(TimeUnit::Microsecond, None),
            MyKind::Timestamp => DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
        }
    }
}

/// Decide how to decode a column.
#[expect(
    clippy::match_same_arms,
    reason = "one arm per MySQL type family; the guarded arms depend on this order"
)]
pub fn classify(meta: &ColumnMeta, tinyint1_as_boolean: bool) -> MyKind {
    use ColumnType::{
        MYSQL_TYPE_BIT, MYSQL_TYPE_BLOB, MYSQL_TYPE_DATE, MYSQL_TYPE_DATETIME,
        MYSQL_TYPE_DATETIME2, MYSQL_TYPE_DECIMAL, MYSQL_TYPE_DOUBLE, MYSQL_TYPE_ENUM,
        MYSQL_TYPE_FLOAT, MYSQL_TYPE_GEOMETRY, MYSQL_TYPE_INT24, MYSQL_TYPE_JSON, MYSQL_TYPE_LONG,
        MYSQL_TYPE_LONG_BLOB, MYSQL_TYPE_LONGLONG, MYSQL_TYPE_MEDIUM_BLOB, MYSQL_TYPE_NEWDATE,
        MYSQL_TYPE_NEWDECIMAL, MYSQL_TYPE_NULL, MYSQL_TYPE_SET, MYSQL_TYPE_SHORT,
        MYSQL_TYPE_STRING, MYSQL_TYPE_TIME, MYSQL_TYPE_TIME2, MYSQL_TYPE_TIMESTAMP,
        MYSQL_TYPE_TIMESTAMP2, MYSQL_TYPE_TINY, MYSQL_TYPE_TINY_BLOB, MYSQL_TYPE_VAR_STRING,
        MYSQL_TYPE_VARCHAR, MYSQL_TYPE_VECTOR, MYSQL_TYPE_YEAR,
    };
    let unsigned = meta.unsigned();
    match meta.column_type {
        MYSQL_TYPE_TINY if tinyint1_as_boolean && meta.length == 1 && !unsigned => MyKind::Bool,
        MYSQL_TYPE_TINY if unsigned => MyKind::UInt8,
        MYSQL_TYPE_TINY => MyKind::Int8,
        MYSQL_TYPE_SHORT if unsigned => MyKind::UInt16,
        MYSQL_TYPE_SHORT => MyKind::Int16,
        MYSQL_TYPE_INT24 | MYSQL_TYPE_LONG if unsigned => MyKind::UInt32,
        MYSQL_TYPE_INT24 | MYSQL_TYPE_LONG => MyKind::Int32,
        MYSQL_TYPE_LONGLONG if unsigned => MyKind::UInt64,
        MYSQL_TYPE_LONGLONG => MyKind::Int64,
        MYSQL_TYPE_YEAR => MyKind::Year,
        MYSQL_TYPE_FLOAT => MyKind::Float32,
        MYSQL_TYPE_DOUBLE => MyKind::Float64,
        MYSQL_TYPE_DECIMAL | MYSQL_TYPE_NEWDECIMAL => decimal_kind(meta),
        MYSQL_TYPE_DATE | MYSQL_TYPE_NEWDATE => MyKind::Date,
        MYSQL_TYPE_DATETIME | MYSQL_TYPE_DATETIME2 => MyKind::DateTime,
        MYSQL_TYPE_TIMESTAMP | MYSQL_TYPE_TIMESTAMP2 => MyKind::Timestamp,
        MYSQL_TYPE_TIME | MYSQL_TYPE_TIME2 => MyKind::Time {
            decimals: meta.decimals,
        },
        MYSQL_TYPE_BIT if meta.length == 1 => MyKind::Bool,
        MYSQL_TYPE_BIT => MyKind::Bits,
        MYSQL_TYPE_JSON | MYSQL_TYPE_ENUM | MYSQL_TYPE_SET | MYSQL_TYPE_NULL => MyKind::Utf8,
        MYSQL_TYPE_GEOMETRY | MYSQL_TYPE_VECTOR => MyKind::Binary,
        MYSQL_TYPE_VARCHAR
        | MYSQL_TYPE_VAR_STRING
        | MYSQL_TYPE_STRING
        | MYSQL_TYPE_TINY_BLOB
        | MYSQL_TYPE_MEDIUM_BLOB
        | MYSQL_TYPE_LONG_BLOB
        | MYSQL_TYPE_BLOB
            if meta.binary()
                && !meta
                    .flags
                    .intersects(ColumnFlags::ENUM_FLAG | ColumnFlags::SET_FLAG) =>
        {
            MyKind::Binary
        }
        MYSQL_TYPE_VARCHAR
        | MYSQL_TYPE_VAR_STRING
        | MYSQL_TYPE_STRING
        | MYSQL_TYPE_TINY_BLOB
        | MYSQL_TYPE_MEDIUM_BLOB
        | MYSQL_TYPE_LONG_BLOB
        | MYSQL_TYPE_BLOB => MyKind::Utf8,
        _ if meta.binary() => MyKind::Binary,
        _ => MyKind::Utf8,
    }
}

/// DECIMAL(p, s): the column length is `p + (s > 0 ? 1 : 0) + (unsigned ? 0 : 1)`.
fn decimal_kind(meta: &ColumnMeta) -> MyKind {
    let scale = i64::from(meta.decimals.min(38));
    let mut precision = i64::from(meta.length);
    if scale > 0 {
        precision -= 1;
    }
    if !meta.unsigned() {
        precision -= 1;
    }
    let precision = precision.clamp(scale.max(1), 76);
    MyKind::Decimal {
        precision: u8::try_from(precision).expect("clamped to 1..=76"),
        scale: i8::try_from(scale).expect("capped at 38"),
    }
}

/// Type name for the field metadata (`tinyint(1)`, `decimal(12,2)`, `bigint unsigned`, ...).
pub fn type_label(meta: &ColumnMeta, kind: MyKind) -> String {
    use ColumnType::{
        MYSQL_TYPE_BIT, MYSQL_TYPE_BLOB, MYSQL_TYPE_DATE, MYSQL_TYPE_DATETIME,
        MYSQL_TYPE_DATETIME2, MYSQL_TYPE_DECIMAL, MYSQL_TYPE_DOUBLE, MYSQL_TYPE_FLOAT,
        MYSQL_TYPE_GEOMETRY, MYSQL_TYPE_INT24, MYSQL_TYPE_JSON, MYSQL_TYPE_LONG,
        MYSQL_TYPE_LONG_BLOB, MYSQL_TYPE_LONGLONG, MYSQL_TYPE_MEDIUM_BLOB, MYSQL_TYPE_NEWDATE,
        MYSQL_TYPE_NEWDECIMAL, MYSQL_TYPE_NULL, MYSQL_TYPE_SHORT, MYSQL_TYPE_STRING,
        MYSQL_TYPE_TIME, MYSQL_TYPE_TIME2, MYSQL_TYPE_TIMESTAMP, MYSQL_TYPE_TIMESTAMP2,
        MYSQL_TYPE_TINY, MYSQL_TYPE_TINY_BLOB, MYSQL_TYPE_VAR_STRING, MYSQL_TYPE_VARCHAR,
        MYSQL_TYPE_VECTOR, MYSQL_TYPE_YEAR,
    };
    let unsigned = if meta.unsigned() { " unsigned" } else { "" };
    let base = match meta.column_type {
        MYSQL_TYPE_TINY if meta.length == 1 => "tinyint(1)".to_string(),
        MYSQL_TYPE_TINY => "tinyint".into(),
        MYSQL_TYPE_SHORT => "smallint".into(),
        MYSQL_TYPE_INT24 => "mediumint".into(),
        MYSQL_TYPE_LONG => "int".into(),
        MYSQL_TYPE_LONGLONG => "bigint".into(),
        MYSQL_TYPE_YEAR => return "year".into(),
        MYSQL_TYPE_FLOAT => "float".into(),
        MYSQL_TYPE_DOUBLE => "double".into(),
        MYSQL_TYPE_DECIMAL | MYSQL_TYPE_NEWDECIMAL => match kind {
            MyKind::Decimal { precision, scale } => format!("decimal({precision},{scale})"),
            _ => "decimal".into(),
        },
        MYSQL_TYPE_DATE | MYSQL_TYPE_NEWDATE => return "date".into(),
        MYSQL_TYPE_DATETIME | MYSQL_TYPE_DATETIME2 => return "datetime".into(),
        MYSQL_TYPE_TIMESTAMP | MYSQL_TYPE_TIMESTAMP2 => return "timestamp".into(),
        MYSQL_TYPE_TIME | MYSQL_TYPE_TIME2 => return "time".into(),
        MYSQL_TYPE_BIT => return format!("bit({})", meta.length),
        MYSQL_TYPE_JSON => return "json".into(),
        MYSQL_TYPE_GEOMETRY => return "geometry".into(),
        MYSQL_TYPE_VECTOR => return "vector".into(),
        MYSQL_TYPE_NULL => return "null".into(),
        _ if meta.flags.contains(ColumnFlags::ENUM_FLAG) => return "enum".into(),
        _ if meta.flags.contains(ColumnFlags::SET_FLAG) => return "set".into(),
        MYSQL_TYPE_STRING if meta.binary() => return "binary".into(),
        MYSQL_TYPE_STRING => return "char".into(),
        MYSQL_TYPE_VARCHAR | MYSQL_TYPE_VAR_STRING if meta.binary() => return "varbinary".into(),
        MYSQL_TYPE_VARCHAR | MYSQL_TYPE_VAR_STRING => return "varchar".into(),
        MYSQL_TYPE_TINY_BLOB | MYSQL_TYPE_MEDIUM_BLOB | MYSQL_TYPE_LONG_BLOB | MYSQL_TYPE_BLOB
            if meta.binary() =>
        {
            return "blob".into();
        }
        MYSQL_TYPE_TINY_BLOB | MYSQL_TYPE_MEDIUM_BLOB | MYSQL_TYPE_LONG_BLOB | MYSQL_TYPE_BLOB => {
            return "text".into();
        }
        other => return format!("{other:?}").to_lowercase(),
    };
    format!("{base}{unsigned}")
}

/// One column being decoded into an Arrow builder.
pub struct MyColumn {
    pub name: String,
    kind: MyKind,
    builder: Builder,
    scratch: String,
    /// Zero dates (`0000-00-00`) and other invalid temporal values written as NULL.
    pub nulled_invalid: u64,
}

enum Builder {
    Bool(BooleanBuilder),
    I8(Int8Builder),
    I16(Int16Builder),
    I32(Int32Builder),
    I64(Int64Builder),
    U8(UInt8Builder),
    U16(UInt16Builder),
    U32(UInt32Builder),
    U64(UInt64Builder),
    F32(Float32Builder),
    F64(Float64Builder),
    D128(Decimal128Builder, u8, i8),
    D256(Decimal256Builder, u8, i8),
    Str(StringBuilder),
    Bin(BinaryBuilder),
    Date(Date32Builder),
    Ts(TimestampMicrosecondBuilder),
}

macro_rules! each_builder {
    ($self:expr, $b:ident => $body:expr) => {
        match $self {
            Builder::Bool($b) => $body,
            Builder::I8($b) => $body,
            Builder::I16($b) => $body,
            Builder::I32($b) => $body,
            Builder::I64($b) => $body,
            Builder::U8($b) => $body,
            Builder::U16($b) => $body,
            Builder::U32($b) => $body,
            Builder::U64($b) => $body,
            Builder::F32($b) => $body,
            Builder::F64($b) => $body,
            Builder::D128($b, ..) => $body,
            Builder::D256($b, ..) => $body,
            Builder::Str($b) => $body,
            Builder::Bin($b) => $body,
            Builder::Date($b) => $body,
            Builder::Ts($b) => $body,
        }
    };
}

impl MyColumn {
    pub fn new(name: impl Into<String>, kind: MyKind, capacity: usize) -> anyhow::Result<Self> {
        let builder = match kind.data_type() {
            DataType::Boolean => Builder::Bool(BooleanBuilder::with_capacity(capacity)),
            DataType::Int8 => Builder::I8(Int8Builder::with_capacity(capacity)),
            DataType::Int16 => Builder::I16(Int16Builder::with_capacity(capacity)),
            DataType::Int32 => Builder::I32(Int32Builder::with_capacity(capacity)),
            DataType::Int64 => Builder::I64(Int64Builder::with_capacity(capacity)),
            DataType::UInt8 => Builder::U8(UInt8Builder::with_capacity(capacity)),
            DataType::UInt16 => Builder::U16(UInt16Builder::with_capacity(capacity)),
            DataType::UInt32 => Builder::U32(UInt32Builder::with_capacity(capacity)),
            DataType::UInt64 => Builder::U64(UInt64Builder::with_capacity(capacity)),
            DataType::Float32 => Builder::F32(Float32Builder::with_capacity(capacity)),
            DataType::Float64 => Builder::F64(Float64Builder::with_capacity(capacity)),
            DataType::Decimal128(p, s) => Builder::D128(
                Decimal128Builder::with_capacity(capacity).with_precision_and_scale(p, s)?,
                p,
                s,
            ),
            DataType::Decimal256(p, s) => Builder::D256(
                Decimal256Builder::with_capacity(capacity).with_precision_and_scale(p, s)?,
                p,
                s,
            ),
            DataType::Utf8 => Builder::Str(StringBuilder::with_capacity(capacity, capacity * 16)),
            DataType::Binary => Builder::Bin(BinaryBuilder::with_capacity(capacity, capacity * 16)),
            DataType::Date32 => Builder::Date(Date32Builder::with_capacity(capacity)),
            DataType::Timestamp(_, tz) => Builder::Ts(
                TimestampMicrosecondBuilder::with_capacity(capacity).with_timezone_opt(tz),
            ),
            other => bail!("internal: no builder for {other}"),
        };
        Ok(MyColumn {
            name: name.into(),
            kind,
            builder,
            scratch: String::new(),
            nulled_invalid: 0,
        })
    }

    pub fn len(&self) -> usize {
        each_builder!(&self.builder, b => b.len())
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn finish(&mut self) -> ArrayRef {
        each_builder!(&mut self.builder, b => Arc::new(b.finish()) as ArrayRef)
    }

    fn append_null(&mut self) {
        each_builder!(&mut self.builder, b => b.append_null());
    }

    /// Append one value; returns an estimate of its size in bytes (for batch sizing).
    pub fn append(&mut self, value: Value) -> anyhow::Result<usize> {
        let kind = self.kind;
        self.append_inner(value)
            .with_context(|| format!("column {:?} ({kind:?})", self.name))
    }

    fn append_inner(&mut self, value: Value) -> anyhow::Result<usize> {
        if value == Value::NULL {
            self.append_null();
            return Ok(1);
        }
        let nulled = &mut self.nulled_invalid;
        match &mut self.builder {
            Builder::Bool(b) => b.append_value(bool_value(&value)?),
            Builder::I8(b) => b.append_value(int(&value)?),
            Builder::I16(b) => b.append_value(int(&value)?),
            Builder::I32(b) => b.append_value(int(&value)?),
            Builder::I64(b) => b.append_value(int(&value)?),
            Builder::U8(b) => b.append_value(int(&value)?),
            Builder::U16(b) => b.append_value(int(&value)?),
            Builder::U32(b) => b.append_value(int(&value)?),
            Builder::U64(b) => b.append_value(u64_value(&value)?),
            Builder::F32(b) => b.append_value(f32_value(value)?),
            Builder::F64(b) => b.append_value(f64_value(value)?),
            Builder::D128(b, precision, scale) => {
                let (decimal, size) = decimal_value::<i128>(&value, *precision, *scale)?;
                b.append_value(decimal);
                return Ok(size);
            }
            Builder::D256(b, precision, scale) => {
                let (decimal, size) = decimal_value::<i256>(&value, *precision, *scale)?;
                b.append_value(decimal);
                return Ok(size);
            }
            Builder::Str(b) => return append_text(b, &value, self.kind, &mut self.scratch),
            Builder::Bin(b) => return append_binary(b, &value),
            Builder::Date(b) => append_or_count(b, date_days(value)?, nulled),
            Builder::Ts(b) => append_or_count(b, datetime_micros(value)?, nulled),
        }
        Ok(8)
    }
}

/// `None` marks an invalid date such as `0000-00-00`: it becomes NULL and is counted.
fn append_or_count<T: ArrowPrimitiveType>(
    builder: &mut PrimitiveBuilder<T>,
    value: Option<T::Native>,
    nulled_invalid: &mut u64,
) {
    if let Some(value) = value {
        builder.append_value(value);
    } else {
        builder.append_null();
        *nulled_invalid += 1;
    }
}

fn bool_value(value: &Value) -> anyhow::Result<bool> {
    match value {
        Value::Bytes(bits) => Ok(bits.iter().any(|byte| *byte != 0)), // BIT(1)
        _ => Ok(as_i128(value)? != 0),
    }
}

fn u64_value(value: &Value) -> anyhow::Result<u64> {
    match value {
        Value::Bytes(bits) => bits_to_u64(bits), // BIT(n)
        _ => int(value),
    }
}

fn f32_value(value: Value) -> anyhow::Result<f32> {
    Ok(match value {
        Value::Float(f) => f,
        #[expect(
            clippy::cast_possible_truncation,
            reason = "a FLOAT column sent as a double: narrowing back is the column's own precision"
        )]
        Value::Double(f) => f as f32,
        other => text(&other)?.parse()?,
    })
}

fn f64_value(value: Value) -> anyhow::Result<f64> {
    Ok(match value {
        Value::Double(f) => f,
        Value::Float(f) => f64::from(f),
        other => text(&other)?.parse()?,
    })
}

/// The scaled decimal and the size of its text (for batch sizing).
fn decimal_value<T: DecimalInt>(
    value: &Value,
    precision: u8,
    scale: i8,
) -> anyhow::Result<(T, usize)> {
    let s = text(value)?;
    match parse_scaled::<T>(&s, scale) {
        Some(v) if fits_precision(v, precision) => Ok((v, s.len())),
        _ => bail!("value {s} does not fit decimal({precision},{scale})"),
    }
}

fn append_text(
    builder: &mut StringBuilder,
    value: &Value,
    kind: MyKind,
    scratch: &mut String,
) -> anyhow::Result<usize> {
    match (value, kind) {
        (Value::Bytes(bytes), _) => {
            builder.append_value(
                std::str::from_utf8(bytes).map_err(|err| anyhow!("invalid UTF-8 text: {err}"))?,
            );
            return Ok(bytes.len());
        }
        (Value::Time(neg, days, hours, minutes, seconds, micros), MyKind::Time { decimals }) => {
            scratch.clear();
            format_time(
                *neg, *days, *hours, *minutes, *seconds, *micros, decimals, scratch,
            );
            builder.append_value(&*scratch);
        }
        (other, _) => builder.append_value(text(other)?),
    }
    Ok(8)
}

fn append_binary(builder: &mut BinaryBuilder, value: &Value) -> anyhow::Result<usize> {
    if let Value::Bytes(bytes) = value {
        builder.append_value(bytes);
        return Ok(bytes.len());
    }
    builder.append_value(text(value)?.as_bytes());
    Ok(8)
}

fn date_days(value: Value) -> anyhow::Result<Option<i32>> {
    match value {
        Value::Date(y, m, d, ..) => Ok(days_from_civil(y, m, d)
            .map(|days| i32::try_from(days).expect("a u16 year keeps the day number within i32"))),
        other => bail!("expected a date, got {other:?}"),
    }
}

fn datetime_micros(value: Value) -> anyhow::Result<Option<i64>> {
    match value {
        Value::Date(y, m, d, hh, mm, ss, us) => Ok(days_from_civil(y, m, d).map(|days| {
            days * 86_400_000_000
                + i64::from(hh) * 3_600_000_000
                + i64::from(mm) * 60_000_000
                + i64::from(ss) * 1_000_000
                + i64::from(us)
        })),
        other => bail!("expected a datetime, got {other:?}"),
    }
}

fn as_i128(value: &Value) -> anyhow::Result<i128> {
    Ok(match value {
        Value::Int(v) => i128::from(*v),
        Value::UInt(v) => i128::from(*v),
        other => text(other)?.trim().parse()?,
    })
}

fn int<T: TryFrom<i128>>(value: &Value) -> anyhow::Result<T> {
    let v = as_i128(value)?;
    T::try_from(v).map_err(|_| anyhow!("integer {v} out of range"))
}

fn bits_to_u64(bits: &[u8]) -> anyhow::Result<u64> {
    if bits.len() > 8 {
        bail!("BIT value wider than 64 bits");
    }
    Ok(bits
        .iter()
        .fold(0u64, |acc, byte| (acc << 8) | u64::from(*byte)))
}

/// Text form of a value (bytes as UTF-8, numbers formatted).
fn text(value: &Value) -> anyhow::Result<std::borrow::Cow<'_, str>> {
    Ok(match value {
        Value::Bytes(bytes) => std::borrow::Cow::Borrowed(
            std::str::from_utf8(bytes).map_err(|err| anyhow!("invalid UTF-8 text: {err}"))?,
        ),
        Value::Int(v) => v.to_string().into(),
        Value::UInt(v) => v.to_string().into(),
        Value::Float(v) => v.to_string().into(),
        Value::Double(v) => v.to_string().into(),
        Value::NULL => bail!("unexpected NULL"),
        other => other.as_sql(true).trim_matches('\'').to_string().into(),
    })
}

/// `[-]HHH:MM:SS[.ffffff]`, with as many fractional digits as the column declares.
#[allow(clippy::too_many_arguments)]
pub fn format_time(
    negative: bool,
    days: u32,
    hours: u8,
    minutes: u8,
    seconds: u8,
    micros: u32,
    decimals: u8,
    out: &mut String,
) {
    if negative {
        out.push('-');
    }
    let hours = u64::from(days) * 24 + u64::from(hours);
    let _ = write!(out, "{hours:02}:{minutes:02}:{seconds:02}");
    let digits = if decimals <= 6 {
        decimals as usize
    } else if micros != 0 {
        6 // computed columns report 31 ("not fixed")
    } else {
        0
    };
    if digits > 0 {
        let frac = format!("{micros:06}");
        out.push('.');
        out.push_str(&frac[..digits]);
    }
}

/// Days since 1970-01-01 for a civil date, `None` for invalid dates such as `0000-00-00`.
pub fn days_from_civil(year: u16, month: u8, day: u8) -> Option<i64> {
    if !(1..=12).contains(&month) || day == 0 || day > days_in_month(year, month) {
        return None;
    }
    // Howard Hinnant's algorithm
    let y = i64::from(year) - i64::from(month <= 2);
    let era = (if y >= 0 { y } else { y - 399 }) / 400;
    let yoe = y - era * 400;
    let m = i64::from(month);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + i64::from(day) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    Some(era * 146_097 + doe - 719_468)
}

fn days_in_month(year: u16, month: u8) -> u8 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        _ if (year.is_multiple_of(4) && !year.is_multiple_of(100)) || year.is_multiple_of(400) => {
            29
        }
        _ => 28,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_array::{Array, Decimal128Array, StringArray, TimestampMicrosecondArray};

    fn meta(
        column_type: ColumnType,
        flags: ColumnFlags,
        length: u32,
        decimals: u8,
        charset: u16,
    ) -> ColumnMeta {
        ColumnMeta {
            column_type,
            flags,
            length,
            decimals,
            charset,
        }
    }
    const UTF8MB4: u16 = 255;

    #[test]
    fn integer_mapping_keeps_width_and_sign() {
        let none = ColumnFlags::empty();
        let uns = ColumnFlags::UNSIGNED_FLAG;
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_TINY, none, 1, 0, 63), true),
            MyKind::Bool
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_TINY, none, 1, 0, 63), false),
            MyKind::Int8
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_TINY, none, 4, 0, 63), true),
            MyKind::Int8
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_TINY, uns, 3, 0, 63), true),
            MyKind::UInt8
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_SHORT, none, 6, 0, 63), true),
            MyKind::Int16
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_INT24, uns, 8, 0, 63), true),
            MyKind::UInt32
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_LONG, none, 11, 0, 63), true),
            MyKind::Int32
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_LONGLONG, uns, 20, 0, 63), true),
            MyKind::UInt64
        );
        assert_eq!(
            classify(&meta(ColumnType::MYSQL_TYPE_YEAR, uns, 4, 0, 63), true),
            MyKind::Year
        );
    }

    #[test]
    fn decimal_precision_comes_from_the_length() {
        let none = ColumnFlags::empty();
        // DECIMAL(12,2) signed: length 14
        assert_eq!(
            classify(
                &meta(ColumnType::MYSQL_TYPE_NEWDECIMAL, none, 14, 2, 63),
                true
            ),
            MyKind::Decimal {
                precision: 12,
                scale: 2
            }
        );
        // DECIMAL(10,0) unsigned: length 10
        assert_eq!(
            classify(
                &meta(
                    ColumnType::MYSQL_TYPE_NEWDECIMAL,
                    ColumnFlags::UNSIGNED_FLAG,
                    10,
                    0,
                    63
                ),
                true
            ),
            MyKind::Decimal {
                precision: 10,
                scale: 0
            }
        );
        // DECIMAL(65,30) signed: length 67 -> decimal256
        let k = classify(
            &meta(ColumnType::MYSQL_TYPE_NEWDECIMAL, none, 67, 30, 63),
            true,
        );
        assert_eq!(
            k,
            MyKind::Decimal {
                precision: 65,
                scale: 30
            }
        );
        assert_eq!(k.data_type(), DataType::Decimal256(65, 30));
    }

    #[test]
    fn strings_versus_binary() {
        let none = ColumnFlags::empty();
        let binary = ColumnFlags::BINARY_FLAG;
        let cases = [
            (
                ColumnType::MYSQL_TYPE_VAR_STRING,
                none,
                400,
                UTF8MB4,
                MyKind::Utf8,
            ),
            (
                ColumnType::MYSQL_TYPE_VAR_STRING,
                binary,
                16,
                63,
                MyKind::Binary,
            ),
            (
                ColumnType::MYSQL_TYPE_BLOB,
                none,
                65535,
                UTF8MB4,
                MyKind::Utf8,
            ),
            (
                ColumnType::MYSQL_TYPE_BLOB,
                binary,
                65535,
                63,
                MyKind::Binary,
            ),
            (ColumnType::MYSQL_TYPE_JSON, binary, 0, 63, MyKind::Utf8),
            (
                ColumnType::MYSQL_TYPE_STRING,
                ColumnFlags::ENUM_FLAG,
                4,
                UTF8MB4,
                MyKind::Utf8,
            ),
            (ColumnType::MYSQL_TYPE_BIT, none, 1, 63, MyKind::Bool),
            (ColumnType::MYSQL_TYPE_BIT, none, 12, 63, MyKind::Bits),
        ];
        for (column_type, flags, length, charset, expected) in cases {
            let column = meta(column_type, flags, length, 0, charset);
            assert_eq!(
                classify(&column, true),
                expected,
                "{column_type:?} {flags:?}"
            );
        }
        let enum_column = meta(
            ColumnType::MYSQL_TYPE_STRING,
            ColumnFlags::ENUM_FLAG,
            4,
            0,
            UTF8MB4,
        );
        assert_eq!(type_label(&enum_column, MyKind::Utf8), "enum");
    }

    #[test]
    fn labels() {
        let uns = ColumnFlags::UNSIGNED_FLAG;
        let m = meta(ColumnType::MYSQL_TYPE_LONGLONG, uns, 20, 0, 63);
        assert_eq!(type_label(&m, classify(&m, true)), "bigint unsigned");
        let m = meta(
            ColumnType::MYSQL_TYPE_NEWDECIMAL,
            ColumnFlags::empty(),
            14,
            2,
            63,
        );
        assert_eq!(type_label(&m, classify(&m, true)), "decimal(12,2)");
        let m = meta(ColumnType::MYSQL_TYPE_TINY, ColumnFlags::empty(), 1, 0, 63);
        assert_eq!(type_label(&m, classify(&m, true)), "tinyint(1)");
    }

    #[test]
    fn civil_dates() {
        assert_eq!(days_from_civil(1970, 1, 1), Some(0));
        assert_eq!(days_from_civil(2000, 1, 1), Some(10_957));
        assert_eq!(days_from_civil(1969, 12, 31), Some(-1));
        assert_eq!(days_from_civil(2024, 2, 29), Some(19_782));
        assert_eq!(days_from_civil(1000, 1, 1), Some(-354_285));
        assert_eq!(days_from_civil(0, 0, 0), None);
        assert_eq!(days_from_civil(2023, 2, 29), None);
    }

    #[test]
    fn values_decode() {
        let mut timestamps = MyColumn::new("ts", MyKind::Timestamp, 2).unwrap();
        timestamps
            .append(Value::Date(2024, 1, 2, 3, 4, 5, 123_456))
            .unwrap();
        timestamps.append(Value::Date(0, 0, 0, 0, 0, 0, 0)).unwrap();
        let array = timestamps.finish();
        let array = array
            .as_any()
            .downcast_ref::<TimestampMicrosecondArray>()
            .unwrap();
        assert_eq!(array.value(0), 1_704_164_645_123_456);
        assert!(array.is_null(1));
        assert_eq!(array.timezone(), Some("UTC"));
        assert_eq!(timestamps.nulled_invalid, 1);

        let mut decimals = MyColumn::new(
            "d",
            MyKind::Decimal {
                precision: 12,
                scale: 2,
            },
            2,
        )
        .unwrap();
        decimals.append(Value::Bytes(b"-1234.50".to_vec())).unwrap();
        decimals.append(Value::NULL).unwrap();
        let array = decimals.finish();
        let array = array.as_any().downcast_ref::<Decimal128Array>().unwrap();
        assert_eq!(array.value(0), -123_450);
        assert!(array.is_null(1));

        let mut times = MyColumn::new("t", MyKind::Time { decimals: 3 }, 1).unwrap();
        times
            .append(Value::Time(true, 1, 2, 3, 4, 500_000))
            .unwrap();
        let array = times.finish();
        assert_eq!(
            array
                .as_any()
                .downcast_ref::<StringArray>()
                .unwrap()
                .value(0),
            "-26:03:04.500"
        );

        let mut bits = MyColumn::new("b", MyKind::Bits, 1).unwrap();
        bits.append(Value::Bytes(vec![0x01, 0x02])).unwrap();
        let array = bits.finish();
        assert_eq!(
            array
                .as_any()
                .downcast_ref::<arrow_array::UInt64Array>()
                .unwrap()
                .value(0),
            258
        );

        let mut tiny = MyColumn::new("i", MyKind::Int8, 1).unwrap();
        assert!(tiny.append(Value::Int(300)).is_err());
        let mut unsigned = MyColumn::new("u", MyKind::UInt64, 1).unwrap();
        unsigned.append(Value::UInt(u64::MAX)).unwrap();
    }
}
