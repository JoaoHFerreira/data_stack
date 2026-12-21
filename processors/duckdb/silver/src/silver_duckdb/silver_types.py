"""Silver types, date/time formats and the string grammars of SILVER_JOB_SPEC.md.

Engine-neutral. The grammars are written in the regex subset shared by RE2 (DuckDB),
java.util.regex (Spark) and the Rust ``regex`` crate, because every engine applies them
with its own regex library.
"""

from __future__ import annotations

import datetime as _dt
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from .errors import InvalidJobError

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

MAX_DECIMAL_PRECISION = 38
MAX_HOUR, MAX_MINUTE, MAX_SECOND = 23, 59, 59
MAX_ZONE_OFFSET_MINUTES = 18 * 60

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
        raise InvalidJobError(f"{where}: type must be a string such as 'bigint' or 'decimal(12,2)'")
    value = text.strip()
    if value in KINDS and value != "decimal":
        return SilverType(value)
    match = _DECIMAL_RE.match(value)
    if not match:
        raise InvalidJobError(
            f"{where}: unknown type {text!r}; use string, int, bigint, double, decimal(p,s), "
            "boolean, date or timestamp"
        )
    precision, scale = int(match.group(1)), int(match.group(2))
    if not 1 <= precision <= MAX_DECIMAL_PRECISION:
        raise InvalidJobError(
            f"{where}: decimal precision must be 1..{MAX_DECIMAL_PRECISION}, got {precision}"
        )
    if not 0 <= scale <= precision:
        raise InvalidJobError(f"{where}: decimal scale must be 0..{precision}, got {scale}")
    return SilverType("decimal", precision, scale)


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


class FormatCompiler:
    """Turns a strftime-style format into an anchored regex (see the spec's table)."""

    def __init__(self, fmt: str, kind: str, where: str):
        self.fmt = fmt
        self.kind = kind
        self.where = where
        self.regex: list[str] = ["^"]
        self.groups: dict[str, int] = {}

    def compile(self) -> DatePattern:
        if not isinstance(self.fmt, str) or not self.fmt:
            raise InvalidJobError(f"{self.where}: format must be a non-empty string")
        position = 0
        while position < len(self.fmt):
            position = self._consume(position)
        self.regex.append("$")
        if "Y" not in self.groups:
            raise InvalidJobError(f"{self.where}: format must contain %Y")
        return DatePattern("".join(self.regex), tuple((part, self.groups.get(part)) for part in PARTS))

    def _consume(self, position: int) -> int:
        char = self.fmt[position]
        if char != "%":
            self.regex.append("\\" + char if char in _REGEX_META else char)
            return position + 1
        if position + 1 >= len(self.fmt):
            raise InvalidJobError(f"{self.where}: format ends with a lone '%'")
        self._add_directive(self.fmt[position + 1])
        return position + 2

    def _add_directive(self, directive: str) -> None:
        if directive == "%":
            self.regex.append("%")
            return
        if directive not in _DIRECTIVE_REGEX:
            raise InvalidJobError(
                f"{self.where}: unknown directive %{directive}; use %Y %m %d %H %M %S %f %z %%"
            )
        if self.kind == "date" and directive in _TIME_DIRECTIVES:
            raise InvalidJobError(f"{self.where}: %{directive} is only allowed for timestamps")
        if directive in self.groups:
            raise InvalidJobError(f"{self.where}: %{directive} appears twice")
        self.groups[directive] = len(self.groups) + 1
        self.regex.append(_DIRECTIVE_REGEX[directive])


def compile_format(fmt: str, kind: str, where: str) -> DatePattern:
    return FormatCompiler(fmt, kind, where).compile()


# Reference conversions: used for literals of the job file (defaults, accepted_values,
# range bounds), and by the unit tests as the executable form of the spec. Engines apply
# the same rules to columns.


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


class LiteralConverter:
    """Converts a job-file scalar to a silver type with the cast-from-string rules."""

    def __init__(self, value: object, target: SilverType):
        self.value = value
        self.target = target
        self.text = strip_ws(literal_text(value))

    def convert(self) -> Any:
        converters: dict[str, Callable[[], Any]] = {
            "string": lambda: literal_text(self.value),
            "int": self._to_integer,
            "bigint": self._to_integer,
            "double": self._to_double,
            "decimal": self._to_decimal,
            "boolean": self._to_boolean,
            "date": self._to_date,
            "timestamp": self._to_timestamp,
        }
        return converters[self.target.kind]()

    def _require(self, pattern: str, message: str) -> None:
        if not re.match(pattern, self.text):
            raise LiteralError(f"{self.value!r} {message}")

    def _to_integer(self) -> int:
        self._require(INT_PATTERN, "is not an integer")
        number = int(self.text)
        low, high = INT_RANGES[self.target.kind]
        if not low <= number <= high:
            raise LiteralError(f"{self.value!r} is out of range for {self.target.kind}")
        return number

    def _to_double(self) -> float:
        self._require(DOUBLE_PATTERN, "is not a number")
        real = float(self.text)
        if real in (float("inf"), float("-inf")):
            raise LiteralError(f"{self.value!r} overflows a double")
        return real

    def _to_decimal(self) -> Decimal:
        self._require(DECIMAL_PATTERN, "is not a decimal number")
        precision, scale = self.target.precision, self.target.scale
        assert precision is not None
        assert scale is not None
        try:
            exact = Decimal(self.text).quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:  # pragma: no cover - quantize of huge values
            raise LiteralError(f"{self.value!r} does not fit {self.target}") from exc
        if len(exact.as_tuple().digits) > precision and exact != 0:
            raise LiteralError(f"{self.value!r} does not fit {self.target}")
        return exact

    def _to_boolean(self) -> bool:
        lowered = self.text.lower()
        if lowered in DEFAULT_TRUE:
            return True
        if lowered in DEFAULT_FALSE:
            return False
        raise LiteralError(f"{self.value!r} is not a boolean")

    def _to_date(self) -> _dt.date:
        parsed = parse_datetime(self.text, DEFAULT_DATE)
        if parsed is None:
            raise LiteralError(f"{self.value!r} is not a date (YYYY-MM-DD)")
        return parsed.date()

    def _to_timestamp(self) -> _dt.datetime:
        parsed = parse_datetime(self.text, DEFAULT_TIMESTAMP)
        if parsed is None:
            raise LiteralError(f"{self.value!r} is not a timestamp")
        return parsed


def convert_literal(value: object, target: SilverType) -> Any:
    return LiteralConverter(value, target).convert()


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
    if year < 1 or hour > MAX_HOUR or minute > MAX_MINUTE or second > MAX_SECOND:
        return None
    try:
        value = _dt.datetime(year, month, day, hour, minute, second, micros, tzinfo=_dt.UTC)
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
    minutes = int(zone[-2:]) if len(zone) > len("+HH") else 0
    if minutes > MAX_MINUTE or hours * 60 + minutes > MAX_ZONE_OFFSET_MINUTES:
        return None
    return sign * (hours * 60 + minutes)
