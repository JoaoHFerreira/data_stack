//! Column naming (`snake_case`) and hive partition path segments. Same rules as
//! `naming.py` of the DuckDB/Spark engines (`SILVER_JOB_SPEC.md`, "`snake_case`" and "Files").

use std::fmt::Write as _;

use unicode_normalization::UnicodeNormalization;

pub const HIVE_DEFAULT_PARTITION: &str = "__HIVE_DEFAULT_PARTITION__";

/// `Preço Unitário (R$)` -> `preco_unitario_r`.
pub fn snake_case(name: &str) -> String {
    // 1. NFKD, drop non-ASCII.
    let ascii: Vec<char> = name.nfkd().filter(char::is_ascii).collect();
    // 2a. Acronym boundary: ([A-Z]+)([A-Z][a-z]) -> \1_\2 (regex semantics: greedy,
    //     non-overlapping, left to right).
    let step1 = acronym_split(&ascii);
    // 2b. Camel boundary: ([a-z0-9])([A-Z]) -> \1_\2.
    let mut step2: Vec<char> = Vec::with_capacity(step1.len() + 4);
    let mut i = 0;
    while i < step1.len() {
        let c = step1[i];
        step2.push(c);
        if (c.is_ascii_lowercase() || c.is_ascii_digit())
            && step1.get(i + 1).is_some_and(char::is_ascii_uppercase)
        {
            step2.push('_');
            step2.push(step1[i + 1]);
            i += 2;
            continue;
        }
        i += 1;
    }
    // 3. Runs of non-alphanumerics -> "_", strip "_", lowercase.
    let mut out = String::with_capacity(step2.len());
    let mut in_run = false;
    for c in step2 {
        if c.is_ascii_alphanumeric() {
            out.push(c.to_ascii_lowercase());
            in_run = false;
        } else if !in_run {
            out.push('_');
            in_run = true;
        }
    }
    out.trim_matches('_').to_string()
}

/// Python `re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)`.
fn acronym_split(chars: &[char]) -> Vec<char> {
    let mut out = Vec::with_capacity(chars.len() + 4);
    let mut i = 0;
    while i < chars.len() {
        if chars[i].is_ascii_uppercase() {
            // greedy run of uppercase letters, then backtrack to find [A-Z][a-z]
            let mut end = i;
            while end < chars.len() && chars[end].is_ascii_uppercase() {
                end += 1;
            }
            // the match needs at least one char in group 1 and "[A-Z][a-z]" after it:
            // group 1 = chars[i..end-1], group 2 = chars[end-1], chars[end]
            if end - i >= 2 && chars.get(end).is_some_and(char::is_ascii_lowercase) {
                out.extend_from_slice(&chars[i..end - 1]);
                out.push('_');
                out.push(chars[end - 1]);
                out.push(chars[end]);
                i = end + 1;
                continue;
            }
            out.extend_from_slice(&chars[i..end]);
            i = end;
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn needs_escape(c: char) -> bool {
    (c as u32) < 0x20 || "\"#%'*/:=?\\{[]^\u{7f}".contains(c)
}

pub fn escape_partition_value(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if needs_escape(c) {
            let _ = write!(out, "%{:02X}", u32::from(c));
        } else {
            out.push(c);
        }
    }
    out
}

/// Decode `%XX` sequences (as UTF-8 bytes); anything else is kept as is.
pub fn unescape_partition_value(text: &str) -> String {
    if !text.contains('%') {
        return text.to_string();
    }
    let raw = text.as_bytes();
    let mut out = Vec::with_capacity(raw.len());
    let mut i = 0;
    while i < raw.len() {
        if raw[i] == b'%'
            && raw.get(i + 1).is_some_and(u8::is_ascii_hexdigit)
            && raw.get(i + 2).is_some_and(u8::is_ascii_hexdigit)
        {
            let hex = std::str::from_utf8(&raw[i + 1..i + 3]).unwrap();
            out.push(u8::from_str_radix(hex, 16).unwrap());
            i += 3;
        } else {
            out.push(raw[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `col=value` directory for a canonical partition text (`None` = NULL).
pub fn partition_segment(column: &str, text: Option<&str>) -> String {
    let value = match text {
        None | Some("") => HIVE_DEFAULT_PARTITION.to_string(),
        Some(t) => escape_partition_value(t),
    };
    format!("{}={value}", escape_partition_value(column))
}

/// `country=BR` -> `("country", Some("BR"))`; None when not a `k=v` segment.
pub fn parse_partition_segment(segment: &str) -> Option<(String, Option<String>)> {
    let (key, value) = segment.split_once('=')?;
    if key.is_empty() {
        return None;
    }
    let key = unescape_partition_value(key);
    if value == HIVE_DEFAULT_PARTITION {
        return Some((key, None));
    }
    Some((key, Some(unescape_partition_value(value))))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snake_case_table() {
        for (name, expected) in [
            ("OrderID", "order_id"),
            ("customerName", "customer_name"),
            ("HTTPStatusCode", "http_status_code"),
            ("Preço Unitário (R$)", "preco_unitario_r"),
            ("already_snake", "already_snake"),
            ("Address Line 2", "address_line_2"),
            ("  __x--y__ ", "x_y"),
            ("ÇÃO", "cao"),
            ("ABCDef", "abc_def"),
            ("aBCDef", "a_bc_def"),
            ("ID2Name", "id2_name"),
        ] {
            assert_eq!(snake_case(name), expected, "{name}");
        }
        assert_eq!(snake_case("***"), "");
    }

    #[test]
    fn partition_escape_roundtrip() {
        let value = "a/b:c=d%e?\"#";
        let escaped = escape_partition_value(value);
        assert_eq!(escaped, "a%2Fb%3Ac%3Dd%25e%3F%22%23");
        assert_eq!(unescape_partition_value(&escaped), value);
    }

    #[test]
    fn partition_segments() {
        assert_eq!(partition_segment("d", Some("2026-01-02")), "d=2026-01-02");
        assert_eq!(partition_segment("b", Some("true")), "b=true");
        assert_eq!(partition_segment("s", None), "s=__HIVE_DEFAULT_PARTITION__");
        assert_eq!(
            partition_segment("s", Some("")),
            "s=__HIVE_DEFAULT_PARTITION__"
        );
        assert_eq!(
            parse_partition_segment("s=__HIVE_DEFAULT_PARTITION__"),
            Some(("s".into(), None))
        );
        assert_eq!(
            parse_partition_segment("c=S%C3%A3o%20Paulo"),
            Some(("c".into(), Some("São Paulo".into())))
        );
        assert_eq!(parse_partition_segment("plain"), None);
    }
}
