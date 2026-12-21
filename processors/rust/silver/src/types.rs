//! Silver types, date/time formats, the string grammars of `SILVER_JOB_SPEC.md` and the
//! conversion of job-file literals (defaults, `accepted_values`, range bounds).
//!
//! The same grammars drive the column casts in `cast.rs`, so a literal and a column value
//! always follow the same rules. Port of `silver_types.py` (DuckDB/Spark engines).

use std::fmt;
use std::sync::LazyLock;

use chrono::{NaiveDate, NaiveDateTime};
use regex::Regex;

use crate::error::{Error, Result};

pub const KINDS: [&str; 8] = [
    "string",
    "int",
    "bigint",
    "double",
    "decimal",
    "boolean",
    "date",
    "timestamp",
];
pub const NUMERIC_KINDS: [&str; 4] = ["int", "bigint", "double", "decimal"];
pub const DEFAULT_TRUE: [&str; 5] = ["true", "t", "yes", "y", "1"];
pub const DEFAULT_FALSE: [&str; 5] = ["false", "f", "no", "n", "0"];

/// Whitespace removed by `trim` and ignored by casts.
pub const WS_CHARS: [char; 7] = [' ', '\t', '\n', '\r', '\u{0B}', '\u{0C}', '\u{A0}'];

pub const INT_PATTERN: &str = r"^[+-]?[0-9]+$";
pub const DOUBLE_PATTERN: &str = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$";
pub const DECIMAL_PATTERN: &str = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$";
pub const ZONE_PATTERN: &str = r"(Z|[+-][0-9]{2}(?::?[0-9]{2})?)";

pub static INT_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(INT_PATTERN).unwrap());
pub static DOUBLE_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(DOUBLE_PATTERN).unwrap());
pub static DECIMAL_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(DECIMAL_PATTERN).unwrap());
static DECIMAL_TYPE_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^decimal\(\s*([0-9]+)\s*,\s*([0-9]+)\s*\)$").unwrap());

pub fn strip_ws(text: &str) -> &str {
    text.trim_matches(&WS_CHARS[..])
}

// ------------------------------------------------------------------------------ types

/// A silver type of the job file (`transform.cast`), or the silver view of a bronze type.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SilverType {
    String,
    Int,
    BigInt,
    Double,
    Decimal(u8, i8),
    Boolean,
    Date,
    Timestamp,
}

impl SilverType {
    pub fn kind(&self) -> &'static str {
        match self {
            SilverType::String => "string",
            SilverType::Int => "int",
            SilverType::BigInt => "bigint",
            SilverType::Double => "double",
            SilverType::Decimal(..) => "decimal",
            SilverType::Boolean => "boolean",
            SilverType::Date => "date",
            SilverType::Timestamp => "timestamp",
        }
    }

    pub fn is_numeric(&self) -> bool {
        NUMERIC_KINDS.contains(&self.kind())
    }
}

impl fmt::Display for SilverType {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SilverType::Decimal(p, s) => write!(f, "decimal({p},{s})"),
            other => f.write_str(other.kind()),
        }
    }
}

pub fn parse_type(text: &str, place: &str) -> Result<SilverType> {
    let value = text.trim();
    let simple = match value {
        "string" => Some(SilverType::String),
        "int" => Some(SilverType::Int),
        "bigint" => Some(SilverType::BigInt),
        "double" => Some(SilverType::Double),
        "boolean" => Some(SilverType::Boolean),
        "date" => Some(SilverType::Date),
        "timestamp" => Some(SilverType::Timestamp),
        _ => None,
    };
    if let Some(t) = simple {
        return Ok(t);
    }
    if let Some(caps) = DECIMAL_TYPE_RE.captures(value) {
        let precision: u32 = caps[1].parse().unwrap_or(u32::MAX);
        let scale: u32 = caps[2].parse().unwrap_or(u32::MAX);
        if !(1..=38).contains(&precision) {
            return Err(Error::invalid(format!(
                "{place}: decimal precision must be 1..38, got {precision}"
            )));
        }
        if scale > precision {
            return Err(Error::invalid(format!(
                "{place}: decimal scale must be 0..{precision}, got {scale}"
            )));
        }
        return Ok(SilverType::Decimal(
            u8::try_from(precision).expect("checked to be 1..=38"),
            i8::try_from(scale).expect("checked to be at most the precision"),
        ));
    }
    Err(Error::invalid(format!(
        "{place}: unknown type {text:?}; use string, int, bigint, double, decimal(p,s), boolean, date or timestamp"
    )))
}

// ------------------------------------------------------------------ date/time grammars

/// Parts of a date/time pattern, in the order the engines use them.
pub const PARTS: [char; 8] = ['Y', 'm', 'd', 'H', 'M', 'S', 'f', 'z'];

/// An anchored regex and, for each part, its 1-based capture group.
#[derive(Debug, Clone)]
pub struct DatePattern {
    pub regex_text: String,
    pub regex: Regex,
    groups: [Option<usize>; 8],
}

impl DatePattern {
    fn new(regex_text: String, groups: [Option<usize>; 8]) -> Self {
        let regex = Regex::new(&regex_text).expect("generated date regex");
        DatePattern {
            regex_text,
            regex,
            groups,
        }
    }

    pub fn group(&self, part: char) -> Option<usize> {
        PARTS
            .iter()
            .position(|p| *p == part)
            .and_then(|i| self.groups[i])
    }

    pub fn default_date() -> Self {
        DatePattern::new(
            "^([0-9]{4})-([0-9]{2})-([0-9]{2})$".into(),
            [Some(1), Some(2), Some(3), None, None, None, None, None],
        )
    }

    pub fn default_timestamp() -> Self {
        DatePattern::new(
            format!(
                "^([0-9]{{4}})-([0-9]{{2}})-([0-9]{{2}})(?:[T ]([0-9]{{2}}):([0-9]{{2}})(?::([0-9]{{2}})(?:\\.([0-9]{{1,9}}))?)?)?{ZONE_PATTERN}?$"
            ),
            [
                Some(1),
                Some(2),
                Some(3),
                Some(4),
                Some(5),
                Some(6),
                Some(7),
                Some(8),
            ],
        )
    }
}

static DEFAULT_DATE: LazyLock<DatePattern> = LazyLock::new(DatePattern::default_date);
static DEFAULT_TIMESTAMP: LazyLock<DatePattern> = LazyLock::new(DatePattern::default_timestamp);

fn directive_regex(part: char) -> Option<&'static str> {
    Some(match part {
        'Y' => "([0-9]{4})",
        'm' | 'd' | 'H' | 'M' | 'S' => "([0-9]{1,2})",
        'f' => "([0-9]{1,9})",
        'z' => ZONE_PATTERN,
        _ => return None,
    })
}

/// Turn a strftime-style format into an anchored regex (the spec's directive table).
pub fn compile_format(fmt: &str, kind: &str, place: &str) -> Result<DatePattern> {
    if fmt.is_empty() {
        return Err(Error::invalid(format!(
            "{place}: format must be a non-empty string"
        )));
    }
    let mut regex = String::from("^");
    let mut groups: [Option<usize>; 8] = [None; 8];
    let mut index = 0;
    let mut chars = fmt.chars();
    while let Some(ch) = chars.next() {
        if ch != '%' {
            if ".^$*+?()[]{}|\\".contains(ch) {
                regex.push('\\');
            }
            regex.push(ch);
            continue;
        }
        let Some(directive) = chars.next() else {
            return Err(Error::invalid(format!(
                "{place}: format ends with a lone '%'"
            )));
        };
        if directive == '%' {
            regex.push('%');
            continue;
        }
        let Some(part_regex) = directive_regex(directive) else {
            return Err(Error::invalid(format!(
                "{place}: unknown directive %{directive}; use %Y %m %d %H %M %S %f %z %%"
            )));
        };
        if kind == "date" && "HMSfz".contains(directive) {
            return Err(Error::invalid(format!(
                "{place}: %{directive} is only allowed for timestamps"
            )));
        }
        let slot = PARTS.iter().position(|p| *p == directive).unwrap();
        if groups[slot].is_some() {
            return Err(Error::invalid(format!(
                "{place}: %{directive} appears twice"
            )));
        }
        index += 1;
        groups[slot] = Some(index);
        regex.push_str(part_regex);
    }
    regex.push('$');
    if groups[0].is_none() {
        return Err(Error::invalid(format!("{place}: format must contain %Y")));
    }
    Ok(DatePattern::new(regex, groups))
}

/// The date/timestamp grammar: microseconds since the epoch (UTC), or None.
pub fn parse_datetime(text: &str, pattern: &DatePattern) -> Option<i64> {
    let caps = pattern.regex.captures(text)?;
    let part = |name: char, default: &'static str| -> &str {
        pattern
            .group(name)
            .and_then(|g| caps.get(g))
            .map(|m| m.as_str())
            .filter(|s| !s.is_empty())
            .unwrap_or(default)
    };
    let year: i32 = part('Y', "1").parse().ok()?;
    let month: u32 = part('m', "1").parse().ok()?;
    let day: u32 = part('d', "1").parse().ok()?;
    let hour: u32 = part('H', "0").parse().ok()?;
    let minute: u32 = part('M', "0").parse().ok()?;
    let second: u32 = part('S', "0").parse().ok()?;
    let fraction = part('f', "0");
    let mut micros_text: String = fraction.chars().take(6).collect();
    while micros_text.len() < 6 {
        micros_text.push('0');
    }
    let micros: i64 = micros_text.parse().ok()?;
    if year < 1 || hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    let date = NaiveDate::from_ymd_opt(year, month, day)?;
    let datetime: NaiveDateTime = date.and_hms_opt(hour, minute, second)?;
    let offset = zone_minutes(part('z', ""))?;
    let base = datetime.and_utc().timestamp_micros() + micros;
    Some(base - offset * 60_000_000)
}

/// `Z`/empty -> 0, `-03:00` -> -180; None when out of range.
pub fn zone_minutes(zone: &str) -> Option<i64> {
    if zone.is_empty() || zone == "Z" {
        return Some(0);
    }
    let sign = if zone.starts_with('-') { -1 } else { 1 };
    let hours: i64 = zone.get(1..3)?.parse().ok()?;
    let minutes: i64 = if zone.len() > 3 {
        zone.get(zone.len() - 2..)?.parse().ok()?
    } else {
        0
    };
    if minutes > 59 || hours * 60 + minutes > 18 * 60 {
        return None;
    }
    Some(sign * (hours * 60 + minutes))
}

pub const UNIX_EPOCH_DAYS_FROM_CE: i32 = 719_163;

pub fn date_to_days(date: NaiveDate) -> i32 {
    use chrono::Datelike;
    date.num_days_from_ce() - UNIX_EPOCH_DAYS_FROM_CE
}

/// Micros since epoch -> days since epoch (UTC date, floor).
pub fn micros_to_days(micros: i64) -> i32 {
    i32::try_from(micros.div_euclid(86_400_000_000)).expect("i64 micros span fewer than 2^31 days")
}

// ------------------------------------------------------------------ number grammars

/// A plain decimal string (already matching [`DECIMAL_PATTERN`]) as an integer scaled by
/// `10^scale`, rounded half away from zero; None when it needs more than `precision`
/// digits.
pub fn parse_decimal(text: &str, precision: u8, scale: i8) -> Option<i128> {
    let (negative, body) = match text.as_bytes().first() {
        Some(b'-') => (true, &text[1..]),
        Some(b'+') => (false, &text[1..]),
        _ => (false, text),
    };
    let (int_part, frac_part) = match body.split_once('.') {
        Some((i, f)) => (i, f),
        None => (body, ""),
    };
    let int_part = int_part.trim_start_matches('0');
    let scale = usize::from(scale.unsigned_abs());
    if int_part.len() + scale > usize::from(precision) {
        return None;
    }
    let mut digits = String::with_capacity(int_part.len() + scale);
    digits.push_str(int_part);
    let frac: Vec<u8> = frac_part.bytes().collect();
    for i in 0..scale {
        digits.push(char::from(*frac.get(i).unwrap_or(&b'0')));
    }
    let mut value: i128 = if digits.is_empty() {
        0
    } else {
        digits.parse().ok()?
    };
    if frac.get(scale).is_some_and(|d| *d >= b'5') {
        value += 1;
    }
    if value >= pow10(u32::from(precision)) {
        return None;
    }
    Some(if negative { -value } else { value })
}

pub fn pow10(exp: u32) -> i128 {
    10i128.pow(exp)
}

/// Rescale a decimal value from `from` to `to` fraction digits, rounding half away from
/// zero; None when the result needs more than `precision` digits.
pub fn rescale_decimal(value: i128, from: i8, to: i8, precision: u8) -> Option<i128> {
    let out = if to >= from {
        value.checked_mul(pow10(u32::from(to.abs_diff(from))))?
    } else {
        let div = pow10(u32::from(from.abs_diff(to)));
        let q = value / div;
        let r = (value % div).abs();
        if r * 2 >= div {
            if value < 0 { q - 1 } else { q + 1 }
        } else {
            q
        }
    };
    (out.abs() < pow10(u32::from(precision))).then_some(out)
}

/// Plain notation with exactly `scale` fraction digits (`12.50`, `-0.50`).
pub fn decimal_text(value: i128, scale: i8) -> String {
    let negative = value < 0;
    let digits = value.unsigned_abs().to_string();
    let scale = usize::from(scale.max(0).unsigned_abs());
    let mut out = String::new();
    if negative {
        out.push('-');
    }
    if scale == 0 {
        out.push_str(&digits);
        return out;
    }
    let padded = if digits.len() <= scale {
        format!("{}{}", "0".repeat(scale + 1 - digits.len()), digits)
    } else {
        digits
    };
    let split = padded.len() - scale;
    out.push_str(&padded[..split]);
    out.push('.');
    out.push_str(&padded[split..]);
    out
}

/// Powers of ten as doubles, correctly rounded (as `DuckDB`'s table).
pub fn double_pow10(exp: i8) -> f64 {
    format!("1e{exp}").parse().unwrap()
}

/// double -> decimal(p,s): `x * 10^s` in double arithmetic, rounded half away from
/// zero (the DuckDB/DataFusion behaviour; see the spec's "Engine differences").
pub fn double_to_decimal(x: f64, precision: u8, scale: i8) -> Option<i128> {
    if !x.is_finite() {
        return None;
    }
    let scaled = (x * double_pow10(scale)).round();
    let limit = double_pow10(precision.cast_signed());
    if scaled >= limit || scaled <= -limit {
        return None;
    }
    #[expect(
        clippy::cast_possible_truncation,
        reason = "a whole number below 10^precision <= 10^38, inside the i128 range"
    )]
    Some(scaled as i128)
}

/// Shortest-ish round-trip digits in normalised scientific notation, exactly as the
/// `DuckDB` and Spark engines compute it: the first of 15, 16 or 17 significant digits
/// that reads back as the same double, trailing zeros removed (`0.1` -> `1e-1`,
/// `150.0` -> `1.5e2`, `0.0`/`-0.0` -> `0e0`).
///
/// This is *not* Ryu's shortest representation for subnormal doubles (whose precision
/// is lower): `5e-324` gives `4.94065645841247e-324` here, as on the other engines.
pub fn canonical_double(x: f64) -> String {
    if x.is_nan() {
        return "NaN".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "Infinity" } else { "-Infinity" }.into();
    }
    if x == 0.0 {
        return "0e0".into();
    }
    let mut sci = format!("{x:.16e}");
    for precision in [14usize, 15] {
        let candidate = format!("{x:.precision$e}");
        if candidate.parse::<f64>().ok() == Some(x) {
            sci = candidate;
            break;
        }
    }
    let (mantissa, exponent) = sci.split_once('e').unwrap();
    let (lead, frac) = match mantissa.split_once('.') {
        Some((l, f)) => (l, f.trim_end_matches('0')),
        None => (mantissa, ""),
    };
    let exp: i32 = exponent.parse().unwrap();
    if frac.is_empty() {
        format!("{lead}e{exp}")
    } else {
        format!("{lead}.{frac}e{exp}")
    }
}

// ------------------------------------------------------------------ literal values

/// A scalar of the job file (defaults, `accepted_values`, range bounds).
#[derive(Debug, Clone, PartialEq)]
pub enum Scalar {
    Str(String),
    Bool(bool),
    Int(i128),
    Float(f64),
}

impl Scalar {
    /// The text the cast-from-string rules start from (Python `str()`/`repr()` forms).
    pub fn text(&self) -> String {
        match self {
            Scalar::Str(s) => s.clone(),
            Scalar::Bool(b) => if *b { "true" } else { "false" }.into(),
            Scalar::Int(i) => i.to_string(),
            Scalar::Float(f) => python_float_repr(*f),
        }
    }
}

/// Python's `repr(float)`: shortest round-trip digits, `1.0`, `1e+20`, `1e-05`.
pub fn python_float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.into();
    }
    let sci = format!("{x:e}"); // shortest digits: "1.5e2"
    let (mantissa, exponent) = sci.split_once('e').unwrap();
    let exp: i32 = exponent.parse().unwrap();
    if (-4..16).contains(&exp) {
        let plain = format!("{x}");
        if plain.contains('.') {
            plain
        } else {
            format!("{plain}.0")
        }
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{mantissa}e{sign}{:02}", exp.abs())
    }
}

/// A literal converted to a silver type.
#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Str(String),
    Int(i128),
    Double(f64),
    /// Scaled integer at the type's scale.
    Decimal(i128),
    Bool(bool),
    /// Days since the epoch.
    Date(i32),
    /// Microseconds since the epoch, UTC.
    Timestamp(i64),
}

#[derive(Debug)]
pub struct LiteralError(pub String);

/// `Err` holds the reason, appended to the shown literal by the caller.
fn integer_literal(text: &str, target: SilverType) -> std::result::Result<Value, String> {
    if !INT_RE.is_match(text) {
        return Err("is not an integer".to_string());
    }
    let out_of_range = || format!("is out of range for {target}");
    let number: i128 = text.parse().map_err(|_| out_of_range())?;
    let (low, high) = if target == SilverType::Int {
        (i128::from(i32::MIN), i128::from(i32::MAX))
    } else {
        (i128::from(i64::MIN), i128::from(i64::MAX))
    };
    if number < low || number > high {
        return Err(out_of_range());
    }
    Ok(Value::Int(number))
}

/// Convert a job-file scalar to `target` with the cast-from-string rules.
pub fn convert_literal(
    value: &Scalar,
    target: SilverType,
) -> std::result::Result<Value, LiteralError> {
    let raw = value.text();
    let text = strip_ws(&raw);
    let shown = match value {
        Scalar::Str(s) => format!("'{s}'"),
        other => other.text(),
    };
    let fail = |what: &str| LiteralError(format!("{shown} {what}"));
    match target {
        SilverType::String => Ok(Value::Str(raw.clone())),
        SilverType::Int | SilverType::BigInt => {
            integer_literal(text, target).map_err(|why| fail(&why))
        }
        SilverType::Double => {
            if !DOUBLE_RE.is_match(text) {
                return Err(fail("is not a number"));
            }
            let real: f64 = text.parse().map_err(|_| fail("is not a number"))?;
            if real.is_infinite() {
                return Err(fail("overflows a double"));
            }
            Ok(Value::Double(real))
        }
        SilverType::Decimal(p, s) => {
            if !DECIMAL_RE.is_match(text) {
                return Err(fail("is not a decimal number"));
            }
            parse_decimal(text, p, s)
                .map(Value::Decimal)
                .ok_or_else(|| fail(&format!("does not fit {target}")))
        }
        SilverType::Boolean => {
            let lowered = text.to_lowercase();
            if DEFAULT_TRUE.contains(&lowered.as_str()) {
                Ok(Value::Bool(true))
            } else if DEFAULT_FALSE.contains(&lowered.as_str()) {
                Ok(Value::Bool(false))
            } else {
                Err(fail("is not a boolean"))
            }
        }
        SilverType::Date => parse_datetime(text, &DEFAULT_DATE)
            .map(|micros| Value::Date(micros_to_days(micros)))
            .ok_or_else(|| fail("is not a date (YYYY-MM-DD)")),
        SilverType::Timestamp => parse_datetime(text, &DEFAULT_TIMESTAMP)
            .map(Value::Timestamp)
            .ok_or_else(|| fail("is not a timestamp")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ts(y: i32, mo: u32, d: u32, h: u32, mi: u32, s: u32, us: i64) -> i64 {
        NaiveDate::from_ymd_opt(y, mo, d)
            .unwrap()
            .and_hms_opt(h, mi, s)
            .unwrap()
            .and_utc()
            .timestamp_micros()
            + us
    }

    #[test]
    fn parse_types() {
        assert_eq!(
            parse_type("decimal( 12 , 2 )", "x").unwrap(),
            SilverType::Decimal(12, 2)
        );
        assert_eq!(parse_type("bigint", "x").unwrap().to_string(), "bigint");
        for bad in ["integer", "decimal(39,2)", "decimal(5,6)", "decimal"] {
            assert!(
                matches!(parse_type(bad, "x"), Err(Error::Invalid(_))),
                "{bad}"
            );
        }
    }

    #[test]
    fn default_timestamp_grammar() {
        let p = DatePattern::default_timestamp();
        let cases = [
            ("2026-12-19", Some(ts(2026, 12, 19, 0, 0, 0, 0))),
            ("2026-12-19 08:30", Some(ts(2026, 12, 19, 8, 30, 0, 0))),
            (
                "2026-12-19T08:30:15.5Z",
                Some(ts(2026, 12, 19, 8, 30, 15, 500_000)),
            ),
            (
                "2026-12-19T08:30:15-03:00",
                Some(ts(2026, 12, 19, 11, 30, 15, 0)),
            ),
            (
                "2026-12-19T08:30:15.1234567+0100",
                Some(ts(2026, 12, 19, 7, 30, 15, 123_456)),
            ),
            ("2026-12-19 8:30", None),
            ("2026-02-30", None),
            ("2026-12-19 24:00", None),
            ("2026-12-19T00:00+19:00", None),
        ];
        for (text, expected) in cases {
            assert_eq!(parse_datetime(text, &p), expected, "{text}");
        }
    }

    #[test]
    fn default_date_grammar() {
        let p = DatePattern::default_date();
        assert!(parse_datetime("2026-12-19", &p).is_some());
        assert!(parse_datetime("2026-12-19 10:00", &p).is_none());
    }

    #[test]
    fn compile_formats() {
        let p = compile_format("%d/%m/%Y %H:%M", "timestamp", "f").unwrap();
        assert_eq!(
            p.regex_text,
            "^([0-9]{1,2})/([0-9]{1,2})/([0-9]{4}) ([0-9]{1,2}):([0-9]{1,2})$"
        );
        assert_eq!(p.group('Y'), Some(3));
        assert_eq!(p.group('S'), None);
        assert_eq!(
            parse_datetime("19/12/2026 8:05", &p),
            Some(ts(2026, 12, 19, 8, 5, 0, 0))
        );
        assert_eq!(parse_datetime("31/02/2026 08:30", &p), None);
        assert_eq!(
            compile_format("%Y.%m", "date", "f").unwrap().regex_text,
            r"^([0-9]{4})\.([0-9]{1,2})$"
        );
        for bad in ["%d/%m", "%Y %q", "%Y %Y", "%Y %H", "%Y%"] {
            assert!(compile_format(bad, "date", "f").is_err(), "{bad}");
        }
    }

    #[test]
    fn literals() {
        let s = |t: &str| Scalar::Str(t.into());
        assert_eq!(
            convert_literal(&s(" 42 "), SilverType::Int).unwrap(),
            Value::Int(42)
        );
        assert_eq!(
            convert_literal(&s("1.235"), SilverType::Decimal(5, 2)).unwrap(),
            Value::Decimal(124)
        );
        assert_eq!(
            convert_literal(&s("-1.235"), SilverType::Decimal(5, 2)).unwrap(),
            Value::Decimal(-124)
        );
        assert_eq!(
            convert_literal(&Scalar::Bool(true), SilverType::String).unwrap(),
            Value::Str("true".into())
        );
        assert_eq!(
            convert_literal(&s("Y"), SilverType::Boolean).unwrap(),
            Value::Bool(true)
        );
        assert_eq!(
            convert_literal(&s("2026-01-01"), SilverType::Date).unwrap(),
            Value::Date(20454)
        );
        for (value, kind) in [
            ("42.0", SilverType::Int),
            ("1e400", SilverType::Double),
            ("1234.5", SilverType::Decimal(5, 2)),
            ("maybe", SilverType::Boolean),
            ("3000000000", SilverType::Int),
        ] {
            assert!(convert_literal(&s(value), kind).is_err(), "{value}");
        }
        assert!(convert_literal(&Scalar::Float(5.0), SilverType::Int).is_err());
    }

    #[test]
    fn decimals() {
        assert_eq!(parse_decimal("999.994", 5, 2), Some(99999));
        assert_eq!(parse_decimal("999.995", 5, 2), None);
        assert_eq!(parse_decimal("1.225", 5, 2), Some(123));
        assert_eq!(parse_decimal(".5", 3, 0), Some(1));
        assert_eq!(parse_decimal("-0.004", 3, 2), Some(0));
        assert_eq!(decimal_text(-50, 2), "-0.50");
        assert_eq!(decimal_text(1250, 2), "12.50");
        assert_eq!(decimal_text(12, 0), "12");
        assert_eq!(decimal_text(5, 3), "0.005");
        assert_eq!(rescale_decimal(125, 2, 1, 5), Some(13));
        assert_eq!(rescale_decimal(-125, 2, 1, 5), Some(-13));
        assert_eq!(rescale_decimal(12345, 0, 1, 4), None);
        // DuckDB: x * 10^s in double, then half away from zero
        assert_eq!(double_to_decimal(0.125, 5, 2), Some(13));
        assert_eq!(double_to_decimal(1.005, 5, 2), Some(100));
        assert_eq!(double_to_decimal(2.675, 5, 2), Some(268));
        assert_eq!(double_to_decimal(-2.5, 5, 0), Some(-3));
        assert_eq!(double_to_decimal(f64::NAN, 5, 0), None);
    }

    #[test]
    fn canonical_doubles() {
        let cases = [
            (0.1, "1e-1"),
            (150.0, "1.5e2"),
            (-0.0, "0e0"),
            (0.1 + 0.2, "3.0000000000000004e-1"),
            (1e20, "1e20"),
            (-2.5e-7, "-2.5e-7"),
            (f64::NAN, "NaN"),
            (f64::INFINITY, "Infinity"),
            (f64::NEG_INFINITY, "-Infinity"),
            (123_456_789.125, "1.23456789125e8"),
            // subnormal: 15 significant digits, like DuckDB/Spark (not Ryu's "5e-324")
            (5e-324, "4.94065645841247e-324"),
            (1e-310, "9.99999999999997e-311"),
            (1.23456e-318, "1.23456135451519e-318"),
            (2.225_073_858_507_201_4e-308, "2.2250738585072014e-308"),
        ];
        for (value, expected) in cases {
            assert_eq!(canonical_double(value), expected, "{value}");
        }
    }

    #[test]
    fn python_repr() {
        assert_eq!(python_float_repr(5.0), "5.0");
        assert_eq!(python_float_repr(0.1), "0.1");
        assert_eq!(python_float_repr(1e20), "1e+20");
        assert_eq!(python_float_repr(1e-5), "1e-05");
        assert_eq!(python_float_repr(123.5), "123.5");
    }
}
