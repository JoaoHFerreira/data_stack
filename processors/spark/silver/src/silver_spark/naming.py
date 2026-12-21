"""Column naming (snake_case) and hive partition path segments.

Pure functions, no engine. The Rust engine implements exactly the same rules
(``processors/rust/silver/src/naming.rs``); the conformance suite checks both.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import re
import unicodedata
from typing import Any

HIVE_DEFAULT_PARTITION = "__HIVE_DEFAULT_PARTITION__"

_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")

# Characters percent-encoded in partition values (the set Hive and Spark use on Linux).
_ESCAPE = set(chr(c) for c in range(0x20)) | set("\"#%'*/:=?\\{[]^\x7f")
_PERCENT = ord("%")
_HEX_DIGITS = 2


def snake_case(name: str) -> str:
    """``Preço Unitário (R$)`` -> ``preco_unitario_r``; see SILVER_JOB_SPEC.md."""
    ascii_only = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    split_acronyms = _ACRONYM.sub(r"\1_\2", ascii_only)
    split_words = _CAMEL.sub(r"\1_\2", split_acronyms)
    return _NON_ALNUM.sub("_", split_words).strip("_").lower()


def escape_partition_value(text: str) -> str:
    return "".join(f"%{ord(ch):02X}" if ch in _ESCAPE else ch for ch in text)


def unescape_partition_value(text: str) -> str:
    """Decode ``%XX`` sequences (as UTF-8 bytes); anything else is kept as is."""
    if "%" not in text:
        return text
    decoded = bytearray()
    index = 0
    raw = text.encode("utf-8")
    while index < len(raw):
        escaped = raw[index + 1 : index + 1 + _HEX_DIGITS]
        if raw[index] == _PERCENT and _is_hex(escaped):
            decoded.append(int(escaped, 16))
            index += 1 + _HEX_DIGITS
        else:
            decoded.append(raw[index])
            index += 1
    return decoded.decode("utf-8", errors="replace")


def _is_hex(pair: bytes) -> bool:
    return len(pair) == _HEX_DIGITS and all(c in b"0123456789abcdefABCDEF" for c in pair)


def partition_text(value: Any) -> str:
    """Canonical text of a partition value, before escaping."""
    if value is None:
        return HIVE_DEFAULT_PARTITION
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, _dt.datetime):
        raise TypeError("timestamps cannot be partition values")
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        raise TypeError("decimals cannot be partition values")
    text = str(value)
    return text if text != "" else HIVE_DEFAULT_PARTITION


def partition_segment(column: str, value: Any) -> str:
    text = partition_text(value)
    if text != HIVE_DEFAULT_PARTITION:
        text = escape_partition_value(text)
    return f"{escape_partition_value(column)}={text}"


def parse_partition_segment(segment: str) -> tuple | None:
    """``country=BR`` -> ``("country", "BR")``; ``None`` when not a ``k=v`` segment."""
    if "=" not in segment:
        return None
    key, _, value = segment.partition("=")
    if not key:
        return None
    key = unescape_partition_value(key)
    if value == HIVE_DEFAULT_PARTITION:
        return key, None
    return key, unescape_partition_value(value)
