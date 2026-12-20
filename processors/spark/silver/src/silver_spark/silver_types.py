"""Silver types, date/time formats and the string grammars of SILVER_JOB_SPEC.md.

Engine-neutral. The grammars are written in the regex subset shared by RE2 (DuckDB),
java.util.regex (Spark) and the Rust ``regex`` crate, because every engine applies them
with its own regex library.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import InvalidJob

KINDS = ("string", "int", "bigint", "double", "decimal", "boolean", "date", "timestamp")
NUMERIC_KINDS = ("int", "bigint", "double", "decimal")
INT_RANGES = {"int": (-(2**31), 2**31 - 1), "bigint": (-(2**63), 2**63 - 1)}

DEFAULT_TRUE = ("true", "t", "yes", "y", "1")
DEFAULT_FALSE = ("false", "f", "no", "n", "0")

# Whitespace removed by trim and ignored by casts: space, \t, \n, \r, \v, \f, U+00A0.
WS_CLASS = r"[ \t\n\r\x0B\x0C\xA0]"
TRIM_PATTERN = rf"^{WS_CLASS}+|{WS_CLASS}+$"
WS_CHARS = " \t\n\r\x0b\x0c\xa0"

INT_PATTERN = r"^[+-]?[0-9]+$"
DOUBLE_PATTERN = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$"
DECIMAL_PATTERN = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$"
ZONE_PATTERN = r"(Z|[+-][0-9]{2}(?::?[0-9]{2})?)"

_DECIMAL_RE = re.compile(r"^decimal\(\s*(\d+)\s*,\s*(\d+)\s*\)$")


@dataclass(frozen=True)
class SilverType:
    kind: str
    precision: int | None = None
    scale: int | None = None

    def __str__(self) -> str:
        if self.kind == "decimal":
            return f"decimal({self.precision},{self.scale})"
        return self.kind


def parse_type(text: object, where: str) -> SilverType:
    if not isinstance(text, str):
        raise InvalidJob(f"{where}: type must be a string such as 'bigint' or 'decimal(12,2)'")
    value = text.strip()
    if value in KINDS and value != "decimal":
        return SilverType(value)
    match = _DECIMAL_RE.match(value)
    if match:
        precision, scale = int(match.group(1)), int(match.group(2))
        if not 1 <= precision <= 38:
            raise InvalidJob(f"{where}: decimal precision must be 1..38, got {precision}")
        if not 0 <= scale <= precision:
            raise InvalidJob(f"{where}: decimal scale must be 0..{precision}, got {scale}")
        return SilverType("decimal", precision, scale)
    raise InvalidJob(
        f"{where}: unknown type {text!r}; use string, int, bigint, double, decimal(p,s), boolean, date or timestamp"
    )


# ------------------------------------------------------------------ date/time grammars

# Group names in the order the engines use them.
PARTS = ("Y", "m", "d", "H", "M", "S", "f", "z")
_DIRECTIVE_REGEX = {
    "Y": "([0-9]{4})",
    "m": "([0-9]{1,2})",
    "d": "([0-9]{1,2})",
    "H": "([0-9]{1,2})",
    "M": "([0-9]{1,2})",
    "S": "([0-9]{1,2})",
    "f": "([0-9]{1,9})",
    "z": ZONE_PATTERN,
}
_TIME_DIRECTIVES = set("HMSfz")
_REGEX_META = set(".^$*+?()[]{}|\\")


@dataclass(frozen=True)
class DatePattern:
    """An anchored regex and, for each part, its 1-based capture group (or None)."""

    regex: str
    groups: tuple[tuple[str, int | None], ...]

    def group(self, part: str) -> int | None:
        return dict(self.groups)[part]


DEFAULT_DATE = DatePattern(
    "^([0-9]{4})-([0-9]{2})-([0-9]{2})$",
    (("Y", 1), ("m", 2), ("d", 3), ("H", None), ("M", None), ("S", None), ("f", None), ("z", None)),
)
DEFAULT_TIMESTAMP = DatePattern(
    "^([0-9]{4})-([0-9]{2})-([0-9]{2})"
    "(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\\.([0-9]{1,9}))?)?)?" + ZONE_PATTERN + "?$",
    (("Y", 1), ("m", 2), ("d", 3), ("H", 4), ("M", 5), ("S", 6), ("f", 7), ("z", 8)),
)


def compile_format(fmt: str, kind: str, where: str) -> DatePattern:
    """Turn a strftime-style format into an anchored regex (see the spec's table)."""
    if not isinstance(fmt, str) or not fmt:
        raise InvalidJob(f"{where}: format must be a non-empty string")
    regex: list[str] = ["^"]
    groups: dict[str, int] = {}
    index = 0
    i = 0
    while i < len(fmt):
        ch = fmt[i]
        if ch == "%":
            if i + 1 >= len(fmt):
                raise InvalidJob(f"{where}: format ends with a lone '%'")
            directive = fmt[i + 1]
            i += 2
            if directive == "%":
                regex.append("%")
                continue
            if directive not in _DIRECTIVE_REGEX:
                raise InvalidJob(f"{where}: unknown directive %{directive}; use %Y %m %d %H %M %S %f %z %%")
            if kind == "date" and directive in _TIME_DIRECTIVES:
                raise InvalidJob(f"{where}: %{directive} is only allowed for timestamps")
            if directive in groups:
                raise InvalidJob(f"{where}: %{directive} appears twice")
            index += 1
            groups[directive] = index
            regex.append(_DIRECTIVE_REGEX[directive])
            continue
        regex.append("\\" + ch if ch in _REGEX_META else ch)
        i += 1
    regex.append("$")
    if "Y" not in groups:
        raise InvalidJob(f"{where}: format must contain %Y")
    return DatePattern("".join(regex), tuple((part, groups.get(part)) for part in PARTS))


# ---------------------------------------------------- reference conversions (literals)
#
# Used for literals of the job file (defaults, accepted_values, range bounds), and by the
# unit tests as the executable form of the spec. Engines apply the same rules to columns.


class LiteralError(ValueError):
    pass


def literal_text(value: object) -> str:
    """A YAML scalar as the string the cast rules start from."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


def strip_ws(text: str) -> str:
    return text.strip(WS_CHARS)


def convert_literal(value: object, target: SilverType):
    """Convert a job-file scalar to ``target`` with the cast-from-string rules."""
    text = strip_ws(literal_text(value))
    kind = target.kind
    if kind == "string":
        return literal_text(value)
    if kind in INT_RANGES:
        if not re.match(INT_PATTERN, text):
            raise LiteralError(f"{value!r} is not an integer")
        number = int(text)
        low, high = INT_RANGES[kind]
        if not low <= number <= high:
            raise LiteralError(f"{value!r} is out of range for {kind}")
        return number
    if kind == "double":
        if not re.match(DOUBLE_PATTERN, text):
            raise LiteralError(f"{value!r} is not a number")
        real = float(text)
        if real in (float("inf"), float("-inf")):
            raise LiteralError(f"{value!r} overflows a double")
        return real
    if kind == "decimal":
        if not re.match(DECIMAL_PATTERN, text):
            raise LiteralError(f"{value!r} is not a decimal number")
        assert target.precision is not None and target.scale is not None
        try:
            exact = Decimal(text).quantize(Decimal(1).scaleb(-target.scale), rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:  # pragma: no cover - quantize of huge values
            raise LiteralError(f"{value!r} does not fit {target}") from exc
        if len(exact.as_tuple().digits) > target.precision and exact != 0:
            raise LiteralError(f"{value!r} does not fit {target}")
        return exact
    if kind == "boolean":
        lowered = text.lower()
        if lowered in DEFAULT_TRUE:
            return True
        if lowered in DEFAULT_FALSE:
            return False
        raise LiteralError(f"{value!r} is not a boolean")
    if kind == "date":
        parsed = parse_datetime(text, DEFAULT_DATE)
        if parsed is None:
            raise LiteralError(f"{value!r} is not a date (YYYY-MM-DD)")
        return parsed.date()
    if kind == "timestamp":
        parsed = parse_datetime(text, DEFAULT_TIMESTAMP)
        if parsed is None:
            raise LiteralError(f"{value!r} is not a timestamp")
        return parsed
    raise LiteralError(f"cannot convert to {target}")  # pragma: no cover


def parse_datetime(text: str, pattern: DatePattern) -> _dt.datetime | None:
    """Reference implementation of the date/timestamp grammar: aware UTC datetime or None."""
    match = re.match(pattern.regex, text)
    if not match:
        return None

    def part(name: str, default: str) -> str:
        group = pattern.group(name)
        value = match.group(group) if group else None
        return value if value else default

    year, month, day = int(part("Y", "1")), int(part("m", "1")), int(part("d", "1"))
    hour, minute, second = int(part("H", "0")), int(part("M", "0")), int(part("S", "0"))
    micros = int((part("f", "0") + "000000")[:6])
    if year < 1 or hour > 23 or minute > 59 or second > 59:
        return None
    try:
        value = _dt.datetime(year, month, day, hour, minute, second, micros, tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    offset = zone_minutes(part("z", ""))
    if offset is None:
        return None
    return value - _dt.timedelta(minutes=offset)


def zone_minutes(zone: str) -> int | None:
    """``Z``/empty -> 0, ``-03:00`` -> -180; None when out of range."""
    if zone in ("", "Z"):
        return 0
    sign = -1 if zone[0] == "-" else 1
    hours = int(zone[1:3])
    minutes = int(zone[-2:]) if len(zone) > 3 else 0
    if minutes > 59 or hours * 60 + minutes > 18 * 60:
        return None
    return sign * (hours * 60 + minutes)
