//! Decimal helpers shared by the sources: parse decimal text (`MySQL`) into a scaled integer
//! and check it fits the declared precision.
//!
//! Generic over Arrow's decimal storage types (`i128` for precision <= 38, `i256` above).

use arrow_array::ArrowNativeTypeOp;
use arrow_buffer::i256;

/// Integer storage of an Arrow decimal (`i128` or `i256`).
pub trait DecimalInt: ArrowNativeTypeOp + Ord + Copy {
    fn from_i64(value: i64) -> Self;
}

impl DecimalInt for i128 {
    fn from_i64(value: i64) -> Self {
        i128::from(value)
    }
}

impl DecimalInt for i256 {
    fn from_i64(value: i64) -> Self {
        i256::from_i128(i128::from(value))
    }
}

/// `10^exp` in `T`, or `None` on overflow.
pub fn pow10<T: DecimalInt>(exp: u32) -> Option<T> {
    let ten = T::from_i64(10);
    let mut out = T::ONE;
    for _ in 0..exp {
        out = out.mul_checked(ten).ok()?;
    }
    Some(out)
}

/// True if `|value| < 10^precision`.
pub fn fits_precision<T: DecimalInt>(value: T, precision: u8) -> bool {
    match pow10::<T>(u32::from(precision)) {
        Some(limit) => {
            let neg_limit = T::ZERO.sub_wrapping(limit);
            value < limit && value > neg_limit
        }
        None => true, // 10^precision does not fit T, so every T fits
    }
}

/// Parse decimal text such as `-123.4500`, `1e3` or `.5` into an integer scaled by `scale`.
///
/// Extra fractional digits are rounded half away from zero. Returns `None` for text that is
/// not a decimal number or that overflows `T`.
pub fn parse_scaled<T: DecimalInt>(text: &str, scale: i8) -> Option<T> {
    let text = text.trim();
    let (negative, body) = match text.as_bytes().first()? {
        b'-' => (true, &text[1..]),
        b'+' => (false, &text[1..]),
        _ => (false, text),
    };
    let (mantissa, exponent) = match body.find(['e', 'E']) {
        Some(at) => (&body[..at], body[at + 1..].parse::<i32>().ok()?),
        None => (body, 0),
    };
    let (int_part, frac_part) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    if int_part.is_empty() && frac_part.is_empty() {
        return None;
    }
    if !int_part.bytes().all(|b| b.is_ascii_digit())
        || !frac_part.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }

    // value = digits * 10^(exponent - frac_len); we want value * 10^scale.
    let frac_len = i64::try_from(frac_part.len()).ok()?;
    let shift = i64::from(exponent) - frac_len + i64::from(scale);
    let ten = T::from_i64(10);
    let mut acc = T::ZERO;
    let digits = int_part.bytes().chain(frac_part.bytes());
    let total = i64::try_from(int_part.len() + frac_part.len()).ok()?;
    // When shift < 0 the last `-shift` digits are dropped (with rounding).
    // Index of the first dropped digit; negative when even that digit lies below the
    // rounding position (the value then rounds to zero).
    let keep_signed = if shift < 0 { total + shift } else { total };
    let keep = usize::try_from(keep_signed.max(0)).ok()?;
    let mut round_up = false;
    for (index, digit) in digits.enumerate() {
        let d = i64::from(digit - b'0');
        if index < keep {
            acc = acc
                .mul_checked(ten)
                .ok()?
                .add_checked(T::from_i64(d))
                .ok()?;
        } else if index == keep && keep_signed >= 0 {
            // Half away from zero only depends on the first dropped digit.
            round_up = d >= 5;
        }
    }
    if shift > 0 {
        acc = acc
            .mul_checked(pow10::<T>(u32::try_from(shift).ok()?)?)
            .ok()?;
    }
    if round_up {
        acc = acc.add_checked(T::ONE).ok()?;
    }
    if negative {
        acc = T::ZERO.sub_checked(acc).ok()?;
    }
    Some(acc)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_plain_decimals() {
        assert_eq!(parse_scaled::<i128>("123.45", 2), Some(12345));
        assert_eq!(parse_scaled::<i128>("-123.45", 2), Some(-12345));
        assert_eq!(parse_scaled::<i128>("123.4", 2), Some(12340));
        assert_eq!(parse_scaled::<i128>("123", 2), Some(12300));
        assert_eq!(parse_scaled::<i128>("0.00", 2), Some(0));
        assert_eq!(parse_scaled::<i128>(".5", 1), Some(5));
        assert_eq!(parse_scaled::<i128>("+7", 0), Some(7));
    }

    #[test]
    fn rounds_half_away_from_zero() {
        assert_eq!(parse_scaled::<i128>("1.005", 2), Some(101));
        assert_eq!(parse_scaled::<i128>("1.004", 2), Some(100));
        assert_eq!(parse_scaled::<i128>("-1.005", 2), Some(-101));
        assert_eq!(parse_scaled::<i128>("0.5", 0), Some(1));
        assert_eq!(parse_scaled::<i128>("5e-3", 0), Some(0));
        assert_eq!(parse_scaled::<i128>("0.004", 2), Some(0));
        assert_eq!(parse_scaled::<i128>("0.005", 2), Some(1));
    }

    #[test]
    fn handles_exponents() {
        assert_eq!(parse_scaled::<i128>("1e3", 0), Some(1000));
        assert_eq!(parse_scaled::<i128>("1.5E-1", 2), Some(15));
    }

    #[test]
    fn rejects_garbage() {
        for bad in ["", "-", ".", "abc", "1.2.3", "1,5", "--1"] {
            assert_eq!(parse_scaled::<i128>(bad, 2), None, "{bad}");
        }
    }

    #[test]
    fn handles_wide_values() {
        let text = "12345678901234567890123456789012345678901234567890.123456789";
        let v = parse_scaled::<i256>(text, 9).unwrap();
        assert_eq!(
            v.to_string(),
            "12345678901234567890123456789012345678901234567890123456789"
        );
        assert_eq!(parse_scaled::<i128>(text, 9), None, "overflows i128");
    }

    #[test]
    fn precision_checks() {
        assert!(fits_precision::<i128>(99_999, 5));
        assert!(!fits_precision::<i128>(100_000, 5));
        assert!(fits_precision::<i128>(-99_999, 5));
        assert!(!fits_precision::<i128>(-100_000, 5));
        assert!(fits_precision::<i256>(i256::from_i128(i128::MAX), 76));
    }
}
