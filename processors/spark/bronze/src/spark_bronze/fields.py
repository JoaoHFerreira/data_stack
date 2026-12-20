"""Strict, typed access to one mapping of the job file.

Every section of the job (``source``, ``target``, ``engine_options.spark``...) is read
through :class:`Fields`, which rejects unknown keys up front and checks each value's type,
so a typo fails with exit code 2 and a message naming the exact key.
"""

from __future__ import annotations

import datetime as dt
import difflib
from collections.abc import Iterable, Mapping
from typing import Any

from spark_bronze.errors import JobValidationError

Scalar = str | int | float | bool


class Fields:
    """A mapping from the job file, with its dotted path for error messages."""

    def __init__(self, data: Any, path: str, allowed: Iterable[str]) -> None:
        if not isinstance(data, Mapping):
            raise JobValidationError(f"{path}: must be a mapping, got {_type_name(data)}")
        self.path = path
        self._data = dict(data)
        allowed = tuple(allowed)
        for key in self._data:
            if not isinstance(key, str):
                raise JobValidationError(f"{path}: keys must be strings, got {key!r}")
            if key not in allowed:
                raise JobValidationError(f"{self.where(key)}: unknown key{_suggestion(key, allowed)}")

    def where(self, key: str) -> str:
        return f"{self.path}.{key}" if self.path else key

    def has(self, key: str) -> bool:
        return self._data.get(key) is not None

    def raw(self, key: str) -> Any:
        return self._data.get(key)

    # ------------------------------------------------------------------ scalars

    def string(self, key: str, *, required: bool = False, default: str | None = None) -> str | None:
        value = self._data.get(key)
        if value is None:
            if required:
                raise JobValidationError(f"{self.where(key)}: is required")
            return default
        if not isinstance(value, str) or not value.strip():
            raise JobValidationError(f"{self.where(key)}: must be a non-empty string, got {value!r}")
        return value

    def integer(
        self, key: str, *, default: int | None = None, minimum: int | None = None, maximum: int | None = None
    ) -> int | None:
        value = self._data.get(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int):
            raise JobValidationError(f"{self.where(key)}: must be an integer, got {value!r}")
        if minimum is not None and value < minimum:
            raise JobValidationError(f"{self.where(key)}: must be >= {minimum}, got {value}")
        if maximum is not None and value > maximum:
            raise JobValidationError(f"{self.where(key)}: must be <= {maximum}, got {value}")
        return value

    def boolean(self, key: str, *, default: bool) -> bool:
        value = self._data.get(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise JobValidationError(f"{self.where(key)}: must be true or false, got {value!r}")
        return value

    def choice(
        self, key: str, choices: Iterable[str], *, default: str | None = None, required: bool = False
    ) -> str | None:
        choices = tuple(choices)
        value = self.string(key, required=required, default=default)
        if value is not None and value not in choices:
            raise JobValidationError(
                f"{self.where(key)}: must be one of {', '.join(choices)}, got {value!r}{_suggestion(value, choices)}"
            )
        return value

    def bound(self, key: str) -> int | str | None:
        """A JDBC partition bound: an integer, or a date / timestamp (YAML or ISO string)."""
        value = self._data.get(key)
        if value is None:
            return None
        if isinstance(value, bool):
            raise JobValidationError(f"{self.where(key)}: must be an integer, a date or a timestamp, got {value!r}")
        if isinstance(value, int):
            return value
        if isinstance(value, dt.datetime):
            return value.isoformat(sep=" ")
        if isinstance(value, dt.date):
            return value.isoformat()
        if isinstance(value, str) and value.strip():
            return value.strip()
        raise JobValidationError(f"{self.where(key)}: must be an integer, a date or a timestamp, got {value!r}")

    # -------------------------------------------------------------- collections

    def str_list(self, key: str, *, unique: bool = True) -> tuple[str, ...]:
        value = self._data.get(key)
        if value is None:
            return ()
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise JobValidationError(f"{self.where(key)}: must be a list of non-empty strings, got {value!r}")
        if unique and len(set(value)) != len(value):
            raise JobValidationError(f"{self.where(key)}: has duplicate entries: {value!r}")
        return tuple(value)

    def str_mapping(self, key: str) -> dict[str, str]:
        """A mapping of string keys to scalar values, returned with the values as strings."""
        value = self._data.get(key)
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise JobValidationError(f"{self.where(key)}: must be a mapping, got {_type_name(value)}")
        result = {}
        for name, item in value.items():
            if not isinstance(name, str) or not name.strip():
                raise JobValidationError(f"{self.where(key)}: keys must be non-empty strings, got {name!r}")
            if not isinstance(item, (str, int, float, bool)):
                raise JobValidationError(f"{self.where(key)}.{name}: must be a string, number or boolean")
            result[name] = _scalar_to_str(item)
        return result

    def section(self, key: str, allowed: Iterable[str]) -> Fields:
        """A nested mapping (an absent or null section reads as empty)."""
        value = self._data.get(key)
        return Fields({} if value is None else value, self.where(key), allowed)


def _scalar_to_str(value: Scalar) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _suggestion(value: str, choices: Iterable[str]) -> str:
    match = difflib.get_close_matches(value, list(choices), n=1)
    return f" (did you mean {match[0]!r}?)" if match else ""


def _type_name(value: Any) -> str:
    return "null" if value is None else type(value).__name__
