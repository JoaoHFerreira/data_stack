//! `PostgreSQL` type mapping and binary decoding into Arrow builders.
//!
//! Values arrive in `PostgreSQL`'s binary wire format (both from `COPY ... (FORMAT binary)` and
//! from the extended protocol). [`RawValue`] grabs the raw bytes of any column; a
//! [`PgColumn`] decodes them straight into an Arrow builder, without intermediate Rust values.
//!
//! Types without a decoder here ([`PgKind::CastText`]: arrays, ranges, composites, money,
//! bit strings, geometric types, ...) are cast to `text` by the query itself (see
//! `postgres.rs`), so they arrive as UTF-8 and become strings, as the spec requires.

use std::fmt::Write as _;
use std::sync::Arc;

use anyhow::{Context, anyhow, bail};
use arrow_array::builder::PrimitiveBuilder;
use arrow_array::builder::{
    ArrayBuilder, BinaryBuilder, BooleanBuilder, Date32Builder, Decimal128Builder,
    Decimal256Builder, Float32Builder, Float64Builder, Int16Builder, Int32Builder, Int64Builder,
    StringBuilder, Time64MicrosecondBuilder, TimestampMicrosecondBuilder, UInt32Builder,
};
use arrow_array::{ArrayRef, ArrowPrimitiveType};
use arrow_buffer::i256;
use arrow_schema::{DataType, TimeUnit};
use tokio_postgres::types::{FromSql, Kind, Type};

use crate::decimal::{DecimalInt, fits_precision, pow10};

/// Days between 1970-01-01 and 2000-01-01 (the `PostgreSQL` epoch).
const PG_EPOCH_DAYS: i32 = 10_957;
/// Microseconds between 1970-01-01 and 2000-01-01.
const PG_EPOCH_MICROS: i64 = 946_684_800_000_000;

/// The raw binary value of any column (`accepts` every type).
pub struct RawValue<'a>(pub &'a [u8]);

impl<'a> FromSql<'a> for RawValue<'a> {
    fn from_sql(
        _ty: &Type,
        raw: &'a [u8],
    ) -> Result<Self, Box<dyn std::error::Error + Sync + Send>> {
        Ok(RawValue(raw))
    }

    fn accepts(_ty: &Type) -> bool {
        true
    }
}

/// How a `PostgreSQL` column is decoded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PgKind {
    Bool,
    Int2,
    Int4,
    Int8,
    Oid,
    Float4,
    Float8,
    /// `numeric(p, s)` (or unconstrained numeric with `unconstrained_numeric_scale`).
    Numeric {
        precision: u8,
        scale: i8,
    },
    /// Unconstrained `numeric`: written as its exact decimal text.
    NumericText,
    /// text, varchar, char(n), name, json, xml, enums, citext, ...: UTF-8 as sent.
    Text,
    Jsonb,
    Bytea,
    Date,
    Time,
    TimeTz,
    Timestamp,
    TimestampTz,
    Interval,
    Uuid,
    Inet,
    MacAddr,
    /// The single-byte `"char"` type.
    Char,
    /// No binary decoder: the query casts the column to text.
    CastText,
}

impl PgKind {
    pub fn data_type(self) -> DataType {
        match self {
            PgKind::Bool => DataType::Boolean,
            PgKind::Int2 => DataType::Int16,
            PgKind::Int4 => DataType::Int32,
            PgKind::Int8 => DataType::Int64,
            PgKind::Oid => DataType::UInt32,
            PgKind::Float4 => DataType::Float32,
            PgKind::Float8 => DataType::Float64,
            PgKind::Numeric { precision, scale } if precision <= 38 => {
                DataType::Decimal128(precision, scale)
            }
            PgKind::Numeric { precision, scale } => DataType::Decimal256(precision, scale),
            PgKind::Bytea => DataType::Binary,
            PgKind::Date => DataType::Date32,
            PgKind::Time => DataType::Time64(TimeUnit::Microsecond),
            PgKind::Timestamp => DataType::Timestamp(TimeUnit::Microsecond, None),
            PgKind::TimestampTz => DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
            PgKind::NumericText
            | PgKind::Text
            | PgKind::Jsonb
            | PgKind::TimeTz
            | PgKind::Interval
            | PgKind::Uuid
            | PgKind::Inet
            | PgKind::MacAddr
            | PgKind::Char
            | PgKind::CastText => DataType::Utf8,
        }
    }
}

/// Decide how to decode a column of type `ty` with type modifier `typmod`.
pub fn classify(ty: &Type, typmod: i32, unconstrained_numeric_scale: Option<i8>) -> PgKind {
    match *ty {
        Type::BOOL => PgKind::Bool,
        Type::INT2 => PgKind::Int2,
        Type::INT4 => PgKind::Int4,
        Type::INT8 => PgKind::Int8,
        Type::OID => PgKind::Oid,
        Type::FLOAT4 => PgKind::Float4,
        Type::FLOAT8 => PgKind::Float8,
        Type::NUMERIC => classify_numeric(typmod, unconstrained_numeric_scale),
        Type::TEXT
        | Type::VARCHAR
        | Type::BPCHAR
        | Type::NAME
        | Type::UNKNOWN
        | Type::JSON
        | Type::XML => PgKind::Text,
        Type::JSONB => PgKind::Jsonb,
        Type::BYTEA => PgKind::Bytea,
        Type::DATE => PgKind::Date,
        Type::TIME => PgKind::Time,
        Type::TIMETZ => PgKind::TimeTz,
        Type::TIMESTAMP => PgKind::Timestamp,
        Type::TIMESTAMPTZ => PgKind::TimestampTz,
        Type::INTERVAL => PgKind::Interval,
        Type::UUID => PgKind::Uuid,
        Type::INET | Type::CIDR => PgKind::Inet,
        Type::MACADDR | Type::MACADDR8 => PgKind::MacAddr,
        Type::CHAR => PgKind::Char,
        _ => match ty.kind() {
            Kind::Enum(_) => PgKind::Text,
            Kind::Domain(inner) => classify(inner, typmod, unconstrained_numeric_scale),
            // citext's binary format is its text
            Kind::Simple if ty.name() == "citext" => PgKind::Text,
            _ => PgKind::CastText,
        },
    }
}

/// `numeric(p, s)` typmod: `((p << 16) | (s & 0x7ff)) + 4`; -1 when unconstrained.
/// `PostgreSQL` 15+ allows a negative scale and a scale larger than the precision.
fn classify_numeric(typmod: i32, unconstrained_numeric_scale: Option<i8>) -> PgKind {
    if typmod < 4 {
        return match unconstrained_numeric_scale {
            Some(scale) => PgKind::Numeric {
                precision: 38,
                scale,
            },
            None => PgKind::NumericText,
        };
    }
    let t = typmod - 4;
    let precision = (t >> 16) & 0xffff;
    let scale = ((t & 0x7ff) ^ 1024) - 1024;
    let (precision, scale) = if scale < 0 {
        (precision - scale, 0)
    } else {
        (precision.max(scale), scale)
    };
    // scale <= precision here, so a precision in 1..=76 also fits the scale into an i8.
    match (u8::try_from(precision), i8::try_from(scale)) {
        (Ok(precision @ 1..=76), Ok(scale)) => PgKind::Numeric { precision, scale },
        _ => PgKind::NumericText,
    }
}

/// The `PostgreSQL` type name for the field metadata (`numeric(12,2)`, `jsonb`, `my_enum`).
pub fn type_label(ty: &Type, typmod: i32) -> String {
    if *ty == Type::NUMERIC && typmod >= 4 {
        let t = typmod - 4;
        let scale = ((t & 0x7ff) ^ 1024) - 1024;
        return format!("numeric({},{})", (t >> 16) & 0xffff, scale);
    }
    ty.name().to_string()
}

/// One column being decoded into an Arrow builder.
pub struct PgColumn {
    pub name: String,
    kind: PgKind,
    builder: Builder,
    scratch: String,
    /// Values that `PostgreSQL` can hold but Arrow cannot (`infinity` dates and timestamps,
    /// `NaN`/`Infinity` numerics written to a decimal): they become NULL and are counted.
    pub nulled_specials: u64,
}

enum Builder {
    Bool(BooleanBuilder),
    I16(Int16Builder),
    I32(Int32Builder),
    I64(Int64Builder),
    U32(UInt32Builder),
    F32(Float32Builder),
    F64(Float64Builder),
    D128(Decimal128Builder, u8, i8),
    D256(Decimal256Builder, u8, i8),
    Str(StringBuilder),
    Bin(BinaryBuilder),
    Date(Date32Builder),
    Time(Time64MicrosecondBuilder),
    Ts(TimestampMicrosecondBuilder),
}

impl PgColumn {
    pub fn new(name: impl Into<String>, kind: PgKind, capacity: usize) -> anyhow::Result<Self> {
        let builder = match kind.data_type() {
            DataType::Boolean => Builder::Bool(BooleanBuilder::with_capacity(capacity)),
            DataType::Int16 => Builder::I16(Int16Builder::with_capacity(capacity)),
            DataType::Int32 => Builder::I32(Int32Builder::with_capacity(capacity)),
            DataType::Int64 => Builder::I64(Int64Builder::with_capacity(capacity)),
            DataType::UInt32 => Builder::U32(UInt32Builder::with_capacity(capacity)),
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
            DataType::Time64(_) => Builder::Time(Time64MicrosecondBuilder::with_capacity(capacity)),
            DataType::Timestamp(_, tz) => Builder::Ts(
                TimestampMicrosecondBuilder::with_capacity(capacity).with_timezone_opt(tz),
            ),
            other => bail!("internal: no builder for {other}"),
        };
        Ok(PgColumn {
            name: name.into(),
            kind,
            builder,
            scratch: String::new(),
            nulled_specials: 0,
        })
    }

    pub fn len(&self) -> usize {
        match &self.builder {
            Builder::Bool(b) => b.len(),
            Builder::I16(b) => b.len(),
            Builder::I32(b) => b.len(),
            Builder::I64(b) => b.len(),
            Builder::U32(b) => b.len(),
            Builder::F32(b) => b.len(),
            Builder::F64(b) => b.len(),
            Builder::D128(b, ..) => b.len(),
            Builder::D256(b, ..) => b.len(),
            Builder::Str(b) => b.len(),
            Builder::Bin(b) => b.len(),
            Builder::Date(b) => b.len(),
            Builder::Time(b) => b.len(),
            Builder::Ts(b) => b.len(),
        }
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Finish the current batch of this column (the builder is reset and reusable).
    pub fn finish(&mut self) -> ArrayRef {
        match &mut self.builder {
            Builder::Bool(b) => Arc::new(b.finish()),
            Builder::I16(b) => Arc::new(b.finish()),
            Builder::I32(b) => Arc::new(b.finish()),
            Builder::I64(b) => Arc::new(b.finish()),
            Builder::U32(b) => Arc::new(b.finish()),
            Builder::F32(b) => Arc::new(b.finish()),
            Builder::F64(b) => Arc::new(b.finish()),
            Builder::D128(b, ..) => Arc::new(b.finish()),
            Builder::D256(b, ..) => Arc::new(b.finish()),
            Builder::Str(b) => Arc::new(b.finish()),
            Builder::Bin(b) => Arc::new(b.finish()),
            Builder::Date(b) => Arc::new(b.finish()),
            Builder::Time(b) => Arc::new(b.finish()),
            Builder::Ts(b) => Arc::new(b.finish()),
        }
    }

    /// Append one value (`None` = SQL NULL) in `PostgreSQL` binary format.
    pub fn append(&mut self, raw: Option<&[u8]>) -> anyhow::Result<()> {
        self.append_inner(raw)
            .with_context(|| format!("column {:?} ({:?})", self.name, self.kind))
    }

    fn append_inner(&mut self, raw: Option<&[u8]>) -> anyhow::Result<()> {
        let Some(raw) = raw else {
            self.append_null();
            return Ok(());
        };
        let nulled = &mut self.nulled_specials;
        match (&mut self.builder, self.kind) {
            (Builder::Bool(b), _) => b.append_value(fixed::<1>(raw)?[0] != 0),
            (Builder::I16(b), _) => b.append_value(i16::from_be_bytes(fixed(raw)?)),
            (Builder::I32(b), _) => b.append_value(i32::from_be_bytes(fixed(raw)?)),
            (Builder::I64(b), _) => b.append_value(i64::from_be_bytes(fixed(raw)?)),
            (Builder::U32(b), _) => b.append_value(u32::from_be_bytes(fixed(raw)?)),
            (Builder::F32(b), _) => b.append_value(f32::from_be_bytes(fixed(raw)?)),
            (Builder::F64(b), _) => b.append_value(f64::from_be_bytes(fixed(raw)?)),
            (Builder::D128(b, precision, scale), _) => {
                let numeric = Numeric::parse(raw)?;
                let value = numeric_to_i128(&numeric, *scale)?;
                append_or_count(
                    b,
                    check_precision(value, &numeric, *precision, *scale)?,
                    nulled,
                );
            }
            (Builder::D256(b, precision, scale), _) => {
                let numeric = Numeric::parse(raw)?;
                let value = numeric.to_scaled::<i256>(*scale)?;
                append_or_count(
                    b,
                    check_precision(value, &numeric, *precision, *scale)?,
                    nulled,
                );
            }
            (Builder::Bin(b), _) => b.append_value(raw),
            (Builder::Date(b), _) => append_or_count(b, decode_date(raw)?, nulled),
            (Builder::Time(b), _) => b.append_value(i64::from_be_bytes(fixed(raw)?)),
            (Builder::Ts(b), _) => append_or_count(b, decode_timestamp(raw)?, nulled),
            (Builder::Str(b), kind) => append_text(b, kind, raw, &mut self.scratch)?,
        }
        Ok(())
    }

    fn append_null(&mut self) {
        match &mut self.builder {
            Builder::Bool(b) => b.append_null(),
            Builder::I16(b) => b.append_null(),
            Builder::I32(b) => b.append_null(),
            Builder::I64(b) => b.append_null(),
            Builder::U32(b) => b.append_null(),
            Builder::F32(b) => b.append_null(),
            Builder::F64(b) => b.append_null(),
            Builder::D128(b, ..) => b.append_null(),
            Builder::D256(b, ..) => b.append_null(),
            Builder::Str(b) => b.append_null(),
            Builder::Bin(b) => b.append_null(),
            Builder::Date(b) => b.append_null(),
            Builder::Time(b) => b.append_null(),
            Builder::Ts(b) => b.append_null(),
        }
    }
}

/// `None` marks a value Arrow cannot hold (infinity, NaN): it becomes NULL and is counted.
fn append_or_count<T: ArrowPrimitiveType>(
    builder: &mut PrimitiveBuilder<T>,
    value: Option<T::Native>,
    nulled_specials: &mut u64,
) {
    if let Some(value) = value {
        builder.append_value(value);
    } else {
        builder.append_null();
        *nulled_specials += 1;
    }
}

fn check_precision<T: DecimalInt>(
    value: Option<T>,
    numeric: &Numeric,
    precision: u8,
    scale: i8,
) -> anyhow::Result<Option<T>> {
    match value {
        Some(v) if !fits_precision(v, precision) => bail!(
            "value {} does not fit decimal({precision},{scale})",
            numeric.to_text()
        ),
        other => Ok(other),
    }
}

/// `infinity` / `-infinity` are `i32::MAX` / `i32::MIN` days.
fn decode_date(raw: &[u8]) -> anyhow::Result<Option<i32>> {
    let days = i32::from_be_bytes(fixed(raw)?);
    if days == i32::MAX || days == i32::MIN {
        return Ok(None);
    }
    days.checked_add(PG_EPOCH_DAYS)
        .map(Some)
        .ok_or_else(|| anyhow!("date out of range"))
}

/// `infinity` / `-infinity` are `i64::MAX` / `i64::MIN` microseconds.
fn decode_timestamp(raw: &[u8]) -> anyhow::Result<Option<i64>> {
    let micros = i64::from_be_bytes(fixed(raw)?);
    if micros == i64::MAX || micros == i64::MIN {
        return Ok(None);
    }
    micros
        .checked_add(PG_EPOCH_MICROS)
        .map(Some)
        .ok_or_else(|| anyhow!("timestamp out of range"))
}

fn append_text(
    builder: &mut StringBuilder,
    kind: PgKind,
    raw: &[u8],
    scratch: &mut String,
) -> anyhow::Result<()> {
    match kind {
        PgKind::Text | PgKind::CastText => builder.append_value(utf8(raw)?),
        PgKind::Jsonb => match raw.split_first() {
            Some((1, json)) => builder.append_value(utf8(json)?),
            _ => bail!("unsupported jsonb binary version"),
        },
        _ => {
            scratch.clear();
            format_special(kind, raw, scratch)?;
            builder.append_value(&*scratch);
        }
    }
    Ok(())
}

fn fixed<const N: usize>(raw: &[u8]) -> anyhow::Result<[u8; N]> {
    raw.try_into()
        .map_err(|_| anyhow!("expected {N} bytes, got {}", raw.len()))
}

fn utf8(raw: &[u8]) -> anyhow::Result<&str> {
    std::str::from_utf8(raw).map_err(|err| anyhow!("invalid UTF-8 text: {err}"))
}

/// Text rendering of the types that become strings.
fn format_special(kind: PgKind, raw: &[u8], out: &mut String) -> anyhow::Result<()> {
    match kind {
        PgKind::NumericText => out.push_str(&Numeric::parse(raw)?.to_text()),
        PgKind::TimeTz => {
            if raw.len() != 12 {
                bail!("expected 12 bytes for timetz, got {}", raw.len());
            }
            let micros = i64::from_be_bytes(fixed(&raw[..8])?);
            // PostgreSQL stores the zone as seconds WEST of UTC
            let zone = i32::from_be_bytes(fixed(&raw[8..])?);
            format_time(micros, out);
            let east = -i64::from(zone);
            let (sign, abs) = if east < 0 { ('-', -east) } else { ('+', east) };
            let _ = write!(out, "{sign}{:02}", abs / 3600);
            if abs % 3600 != 0 {
                let _ = write!(out, ":{:02}", (abs % 3600) / 60);
                if abs % 60 != 0 {
                    let _ = write!(out, ":{:02}", abs % 60);
                }
            }
        }
        PgKind::Interval => {
            if raw.len() != 16 {
                bail!("expected 16 bytes for interval, got {}", raw.len());
            }
            let micros = i64::from_be_bytes(fixed(&raw[..8])?);
            let days = i32::from_be_bytes(fixed(&raw[8..12])?);
            let months = i32::from_be_bytes(fixed(&raw[12..])?);
            format_interval(micros, days, months, out);
        }
        PgKind::Uuid => {
            let b: [u8; 16] = fixed(raw)?;
            for (i, byte) in b.iter().enumerate() {
                if matches!(i, 4 | 6 | 8 | 10) {
                    out.push('-');
                }
                let _ = write!(out, "{byte:02x}");
            }
        }
        PgKind::Inet => format_inet(raw, out)?,
        PgKind::MacAddr => {
            if raw.len() != 6 && raw.len() != 8 {
                bail!("expected 6 or 8 bytes for a MAC address, got {}", raw.len());
            }
            for (i, byte) in raw.iter().enumerate() {
                if i > 0 {
                    out.push(':');
                }
                let _ = write!(out, "{byte:02x}");
            }
        }
        PgKind::Char => match fixed::<1>(raw)?[0] {
            0 => {}
            b if b < 0x80 => out.push(b as char),
            b => {
                let _ = write!(out, "\\{b:03o}");
            }
        },
        other => bail!("internal: {other:?} is not a formatted type"),
    }
    Ok(())
}

/// `HH:MM:SS[.ffffff]` with trailing fractional zeros removed (`PostgreSQL` style).
pub fn format_time(micros: i64, out: &mut String) {
    let secs = micros / 1_000_000;
    let frac = micros % 1_000_000;
    let _ = write!(
        out,
        "{:02}:{:02}:{:02}",
        secs / 3600,
        (secs % 3600) / 60,
        secs % 60
    );
    push_fraction(frac, out);
}

fn push_fraction(frac_micros: i64, out: &mut String) {
    if frac_micros != 0 {
        let digits = format!("{:06}", frac_micros.abs());
        out.push('.');
        out.push_str(digits.trim_end_matches('0'));
    }
}

/// ISO 8601 duration, as `PostgreSQL` prints it with `IntervalStyle = iso_8601`
/// (`P1Y2M3DT4H5M6.5S`, `PT0S`, `P-1DT-1S`).
pub fn format_interval(micros: i64, days: i32, months: i32, out: &mut String) {
    if micros == 0 && days == 0 && months == 0 {
        out.push_str("PT0S");
        return;
    }
    out.push('P');
    let (years, months) = (months / 12, months % 12);
    if years != 0 {
        let _ = write!(out, "{years}Y");
    }
    if months != 0 {
        let _ = write!(out, "{months}M");
    }
    if days != 0 {
        let _ = write!(out, "{days}D");
    }
    if micros != 0 {
        out.push('T');
        let hours = micros / 3_600_000_000;
        let minutes = (micros % 3_600_000_000) / 60_000_000;
        let sec_micros = micros % 60_000_000;
        if hours != 0 {
            let _ = write!(out, "{hours}H");
        }
        if minutes != 0 {
            let _ = write!(out, "{minutes}M");
        }
        if sec_micros != 0 {
            if sec_micros < 0 {
                out.push('-');
            }
            let _ = write!(out, "{}", (sec_micros / 1_000_000).abs());
            push_fraction(sec_micros % 1_000_000, out);
            out.push('S');
        }
    }
}

/// inet / cidr: family (2 = IPv4, 3 = IPv6), bits, `is_cidr`, address length, address.
fn format_inet(raw: &[u8], out: &mut String) -> anyhow::Result<()> {
    if raw.len() < 4 || raw.len() != 4 + raw[3] as usize {
        bail!("malformed inet value");
    }
    let (family, bits, is_cidr, addr) = (raw[0], raw[1], raw[2] != 0, &raw[4..]);
    let full = match family {
        2 => {
            let a: [u8; 4] = fixed(addr)?;
            let _ = write!(out, "{}", std::net::Ipv4Addr::from(a));
            32
        }
        3 => {
            let a: [u8; 16] = fixed(addr)?;
            let _ = write!(out, "{}", std::net::Ipv6Addr::from(a));
            128
        }
        other => bail!("unknown inet family {other}"),
    };
    if is_cidr || bits != full {
        let _ = write!(out, "/{bits}");
    }
    Ok(())
}

const NUMERIC_NEG: u16 = 0x4000;
const NUMERIC_NAN: u16 = 0xC000;
const NUMERIC_PINF: u16 = 0xD000;
const NUMERIC_NINF: u16 = 0xF000;

/// A `numeric` in binary format: base-10000 digits, `weight` = exponent of the first digit.
pub struct Numeric<'a> {
    weight: i16,
    sign: u16,
    dscale: u16,
    digits: &'a [u8],
}

impl<'a> Numeric<'a> {
    pub fn parse(raw: &'a [u8]) -> anyhow::Result<Self> {
        if raw.len() < 8 {
            bail!("numeric value too short");
        }
        let ndigits = u16::from_be_bytes([raw[0], raw[1]]) as usize;
        let numeric = Numeric {
            weight: i16::from_be_bytes([raw[2], raw[3]]),
            sign: u16::from_be_bytes([raw[4], raw[5]]),
            dscale: u16::from_be_bytes([raw[6], raw[7]]),
            digits: &raw[8..],
        };
        if numeric.digits.len() != ndigits * 2 {
            bail!("numeric value has a wrong length");
        }
        Ok(numeric)
    }

    fn ndigits(&self) -> usize {
        self.digits.len() / 2
    }

    /// Base-10000 digit at `index` (0 outside the stored digits).
    fn digit(&self, index: i64) -> i64 {
        let Some(i) = usize::try_from(index).ok().filter(|&i| i < self.ndigits()) else {
            return 0;
        };
        i64::from(u16::from_be_bytes([
            self.digits[2 * i],
            self.digits[2 * i + 1],
        ]))
    }

    fn is_special(&self) -> bool {
        matches!(self.sign, NUMERIC_NAN | NUMERIC_PINF | NUMERIC_NINF)
    }

    /// The value times `10^scale`, rounded half away from zero; `None` for NaN / ±Infinity.
    /// `Err` when it overflows `T`.
    pub fn to_scaled<T: DecimalInt>(&self, scale: i8) -> anyhow::Result<Option<T>> {
        if self.is_special() {
            return Ok(None);
        }
        let overflow = || anyhow!("numeric {} overflows decimal storage", self.to_text());
        let scale = i64::from(scale);
        let weight = i64::from(self.weight);
        // Keep the digit groups down to the first decimal digit below the scale (for
        // rounding); groups below that cannot change the result.
        let mut used = 0i64;
        let mut acc = T::ZERO;
        let base = T::from_i64(10_000);
        for index in (0i64..).take(self.ndigits()) {
            if 4 * (weight - index) + 3 < -(scale + 1) {
                break;
            }
            acc = acc
                .mul_checked(base)
                .and_then(|v| v.add_checked(T::from_i64(self.digit(index))))
                .map_err(|_| overflow())?;
            used += 1;
        }
        // acc * 10^(4 * (weight - used + 1)) is the value; we want value * 10^scale.
        let exp10 = 4 * (weight - used + 1) + scale;
        let power = u32::try_from(exp10.unsigned_abs())
            .ok()
            .and_then(pow10::<T>)
            .ok_or_else(overflow)?;
        let mut value = if exp10 >= 0 {
            acc.mul_checked(power).map_err(|_| overflow())?
        } else {
            let divisor = power;
            let quotient = acc.div_wrapping(divisor);
            let remainder = acc.sub_wrapping(quotient.mul_wrapping(divisor));
            // round half away from zero (acc is non-negative here)
            if remainder.mul_wrapping(T::from_i64(2)) >= divisor {
                quotient.add_wrapping(T::ONE)
            } else {
                quotient
            }
        };
        if self.sign == NUMERIC_NEG {
            value = T::ZERO.sub_checked(value).map_err(|_| overflow())?;
        }
        Ok(Some(value))
    }

    /// Exact decimal text, as `PostgreSQL` prints it (`-12.3400`, `NaN`, `Infinity`).
    pub fn to_text(&self) -> String {
        match self.sign {
            NUMERIC_NAN => return "NaN".into(),
            NUMERIC_PINF => return "Infinity".into(),
            NUMERIC_NINF => return "-Infinity".into(),
            _ => {}
        }
        let mut out = String::new();
        if self.sign == NUMERIC_NEG {
            out.push('-');
        }
        if self.weight < 0 {
            out.push('0');
        } else {
            for index in 0..=i64::from(self.weight) {
                let d = self.digit(index);
                if index == 0 {
                    let _ = write!(out, "{d}");
                } else {
                    let _ = write!(out, "{d:04}");
                }
            }
        }
        if self.dscale > 0 {
            out.push('.');
            let mut remaining = self.dscale as usize;
            let mut index = i64::from(self.weight) + 1;
            while remaining > 0 {
                let group = format!("{:04}", self.digit(index));
                let take = remaining.min(4);
                out.push_str(&group[..take]);
                remaining -= take;
                index += 1;
            }
        }
        out
    }
}

/// `i128` fast path, falling back to `i256` for intermediate values wider than 38 digits.
fn numeric_to_i128(numeric: &Numeric<'_>, scale: i8) -> anyhow::Result<Option<i128>> {
    match numeric.to_scaled::<i128>(scale) {
        Ok(v) => Ok(v),
        Err(_) => match numeric.to_scaled::<i256>(scale)? {
            None => Ok(None),
            Some(wide) => wide
                .to_i128()
                .map(Some)
                .ok_or_else(|| anyhow!("numeric {} overflows decimal128", numeric.to_text())),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_array::{Array, Decimal128Array, StringArray};

    /// Encode a decimal string the way `PostgreSQL`'s `numeric_send` does (test helper).
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_possible_wrap,
        reason = "test inputs are short decimal literals"
    )]
    fn numeric_bytes(text: &str) -> Vec<u8> {
        let (sign, body) = match text.strip_prefix('-') {
            Some(rest) => (NUMERIC_NEG, rest),
            None => (0u16, text),
        };
        let (int, frac) = body.split_once('.').unwrap_or((body, ""));
        let dscale = frac.len() as u16;
        let int = int.trim_start_matches('0');
        // pad the integer part on the left and the fraction on the right to groups of 4
        let int_pad = (4 - int.len() % 4) % 4;
        let frac_pad = (4 - frac.len() % 4) % 4;
        let all = format!(
            "{}{}{}{}",
            "0".repeat(int_pad),
            int,
            frac,
            "0".repeat(frac_pad)
        );
        let mut groups: Vec<u16> = all
            .as_bytes()
            .chunks(4)
            .map(|c| std::str::from_utf8(c).unwrap().parse().unwrap())
            .collect();
        let mut weight = ((int.len() + int_pad) / 4) as i16 - 1;
        while groups.first() == Some(&0) {
            groups.remove(0);
            weight -= 1;
        }
        while groups.last() == Some(&0) {
            groups.pop();
        }
        if groups.is_empty() {
            weight = 0;
        }
        let mut out = Vec::new();
        out.extend((groups.len() as u16).to_be_bytes());
        out.extend(weight.to_be_bytes());
        out.extend(sign.to_be_bytes());
        out.extend(dscale.to_be_bytes());
        for g in groups {
            out.extend(g.to_be_bytes());
        }
        out
    }

    #[test]
    fn numeric_text_round_trips() {
        for text in [
            "0",
            "1",
            "-1",
            "12345.6789",
            "0.0001",
            "0.00000001",
            "-98765432109876.5",
            "10000",
            "1.10",
            "100000000.000",
        ] {
            let raw = numeric_bytes(text);
            assert_eq!(Numeric::parse(&raw).unwrap().to_text(), text, "{text}");
        }
    }

    #[test]
    fn numeric_to_scaled_integers() {
        let n = |t: &str, s: i8| {
            numeric_to_i128(&Numeric::parse(&numeric_bytes(t)).unwrap(), s)
                .unwrap()
                .unwrap()
        };
        assert_eq!(n("12345.67", 2), 1_234_567);
        assert_eq!(n("-12345.67", 2), -1_234_567);
        assert_eq!(n("0.0001", 4), 1);
        assert_eq!(n("10000", 0), 10_000);
        assert_eq!(n("10000", 3), 10_000_000);
        assert_eq!(n("1.005", 2), 101, "rounds half away from zero");
        assert_eq!(n("-1.005", 2), -101);
        assert_eq!(n("1.004999", 2), 100);
        assert_eq!(
            n("0.000000001", 2),
            0,
            "digits far below the scale are ignored"
        );
        assert_eq!(
            n("99999999999999999999.999999999999999999", 18),
            99_999_999_999_999_999_999_999_999_999_999_999_999i128
        );
    }

    #[test]
    fn numeric_special_values() {
        let nan = [0, 0, 0, 0, 0xC0, 0, 0, 0];
        let n = Numeric::parse(&nan).unwrap();
        assert_eq!(n.to_text(), "NaN");
        assert_eq!(n.to_scaled::<i128>(2).unwrap(), None);
        let inf = [0, 0, 0, 0, 0xD0, 0, 0, 0];
        assert_eq!(Numeric::parse(&inf).unwrap().to_text(), "Infinity");
    }

    #[test]
    fn numeric_typmods() {
        let typmod = |p: i32, s: i32| ((p << 16) | (s & 0x7ff)) + 4;
        assert_eq!(
            classify_numeric(typmod(12, 2), None),
            PgKind::Numeric {
                precision: 12,
                scale: 2
            }
        );
        assert_eq!(
            classify_numeric(typmod(50, 10), None),
            PgKind::Numeric {
                precision: 50,
                scale: 10
            }
        );
        assert_eq!(
            classify_numeric(typmod(5, -2), None),
            PgKind::Numeric {
                precision: 7,
                scale: 0
            }
        );
        assert_eq!(
            classify_numeric(typmod(2, 5), None),
            PgKind::Numeric {
                precision: 5,
                scale: 5
            }
        );
        assert_eq!(classify_numeric(typmod(1000, 0), None), PgKind::NumericText);
        assert_eq!(classify_numeric(-1, None), PgKind::NumericText);
        assert_eq!(
            classify_numeric(-1, Some(6)),
            PgKind::Numeric {
                precision: 38,
                scale: 6
            }
        );
        assert_eq!(type_label(&Type::NUMERIC, typmod(12, 2)), "numeric(12,2)");
    }

    #[test]
    fn classify_maps_common_types() {
        assert_eq!(classify(&Type::INT8, -1, None), PgKind::Int8);
        assert_eq!(classify(&Type::TIMESTAMPTZ, -1, None), PgKind::TimestampTz);
        assert_eq!(classify(&Type::JSONB, -1, None), PgKind::Jsonb);
        assert_eq!(classify(&Type::INT4_ARRAY, -1, None), PgKind::CastText);
        assert_eq!(classify(&Type::MONEY, -1, None), PgKind::CastText);
        assert_eq!(
            PgKind::TimestampTz.data_type(),
            DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()))
        );
        assert_eq!(
            PgKind::Numeric {
                precision: 40,
                scale: 2
            }
            .data_type(),
            DataType::Decimal256(40, 2)
        );
    }

    #[test]
    fn decimal_column_decodes_and_checks_precision() {
        let mut col = PgColumn::new(
            "amount",
            PgKind::Numeric {
                precision: 5,
                scale: 2,
            },
            4,
        )
        .unwrap();
        col.append(Some(&numeric_bytes("123.45"))).unwrap();
        col.append(None).unwrap();
        col.append(Some(&[0, 0, 0, 0, 0xC0, 0, 0, 0])).unwrap(); // NaN -> NULL
        assert!(
            col.append(Some(&numeric_bytes("1234.5"))).is_err(),
            "exceeds precision 5"
        );
        assert_eq!(col.nulled_specials, 1);
        let array = col.finish();
        let array = array.as_any().downcast_ref::<Decimal128Array>().unwrap();
        assert_eq!(array.value(0), 12345);
        assert!(array.is_null(1) && array.is_null(2));
        assert_eq!(array.precision(), 5);
    }

    #[test]
    fn dates_and_timestamps_shift_epoch_and_null_infinity() {
        let mut d = PgColumn::new("d", PgKind::Date, 2).unwrap();
        d.append(Some(&0i32.to_be_bytes())).unwrap();
        d.append(Some(&i32::MAX.to_be_bytes())).unwrap();
        let a = d.finish();
        let a = a
            .as_any()
            .downcast_ref::<arrow_array::Date32Array>()
            .unwrap();
        assert_eq!(a.value(0), PG_EPOCH_DAYS);
        assert!(a.is_null(1));
        assert_eq!(d.nulled_specials, 1);

        let mut t = PgColumn::new("t", PgKind::TimestampTz, 1).unwrap();
        t.append(Some(&1_000_000i64.to_be_bytes())).unwrap();
        let a = t.finish();
        let a = a
            .as_any()
            .downcast_ref::<arrow_array::TimestampMicrosecondArray>()
            .unwrap();
        assert_eq!(a.value(0), PG_EPOCH_MICROS + 1_000_000);
        assert_eq!(a.timezone(), Some("UTC"));
    }

    #[test]
    fn strings_of_special_types() {
        let render = |kind: PgKind, raw: &[u8]| {
            let mut col = PgColumn::new("x", kind, 1).unwrap();
            col.append(Some(raw)).unwrap();
            let a = col.finish();
            a.as_any()
                .downcast_ref::<StringArray>()
                .unwrap()
                .value(0)
                .to_string()
        };
        let uuid = [
            0x12, 0x34, 0x56, 0x78, 0x9a, 0xbc, 0xde, 0xf0, 0x12, 0x34, 0x56, 0x78, 0x9a, 0xbc,
            0xde, 0xf0,
        ];
        assert_eq!(
            render(PgKind::Uuid, &uuid),
            "12345678-9abc-def0-1234-56789abcdef0"
        );
        assert_eq!(render(PgKind::Jsonb, b"\x01{\"a\": 1}"), "{\"a\": 1}");
        assert_eq!(
            render(PgKind::Inet, &[2, 32, 0, 4, 10, 0, 0, 1]),
            "10.0.0.1"
        );
        assert_eq!(
            render(PgKind::Inet, &[2, 24, 1, 4, 10, 0, 0, 0]),
            "10.0.0.0/24"
        );
        assert_eq!(
            render(PgKind::MacAddr, &[8, 0, 0x2b, 1, 2, 3]),
            "08:00:2b:01:02:03"
        );
        assert_eq!(render(PgKind::Char, b"A"), "A");
        let mut timetz = 45_296_500_000i64.to_be_bytes().to_vec(); // 12:34:56.5
        timetz.extend((-19_800i32).to_be_bytes()); // +05:30
        assert_eq!(render(PgKind::TimeTz, &timetz), "12:34:56.5+05:30");
        assert_eq!(
            render(PgKind::NumericText, &numeric_bytes("-0.0100")),
            "-0.0100"
        );
    }

    #[test]
    fn intervals_use_iso_8601() {
        let fmt = |micros, days, months| {
            let mut s = String::new();
            format_interval(micros, days, months, &mut s);
            s
        };
        assert_eq!(fmt(0, 0, 0), "PT0S");
        assert_eq!(fmt(14_706_500_000, 3, 14), "P1Y2M3DT4H5M6.5S");
        assert_eq!(fmt(-1_000_000, -1, 0), "P-1DT-1S");
        assert_eq!(fmt(-500_000, 0, 0), "PT-0.5S");
    }

    #[test]
    fn invalid_utf8_and_lengths_are_errors() {
        let mut col = PgColumn::new("x", PgKind::Text, 1).unwrap();
        assert!(col.append(Some(&[0xff, 0xfe])).is_err());
        let mut col = PgColumn::new("x", PgKind::Int4, 1).unwrap();
        let err = col.append(Some(&[1, 2])).unwrap_err();
        assert!(format!("{err:#}").contains("expected 4 bytes"));
    }
}
