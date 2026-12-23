"""Parse and validate a gold job (GOLD_JOB_SPEC.md) into immutable dataclasses.

Validation is strict and happens before any I/O: an unknown key, a wrong type or a query that is
not one SELECT raises ``InvalidJobError`` (exit code 2). What needs the data (does a table or a
column exist?) is a runtime error.

The path, S3 and rule parsing follow the DuckDB silver processor. It is a copy, not a shared
package, so that each image builds from its own folder.
"""

from __future__ import annotations

import datetime as _dt
import itertools
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import duckdb
import yaml

from .errors import InvalidJobError

ACTIONS = ("fail", "warn")
COMPRESSIONS = ("snappy", "zstd", "gzip", "none")
PROCESSED_AT = "_gold_processed_at"
RESULTS = "quality.results"
RULE_KEYS = {
    "not_null": ("columns",),
    "unique": ("columns",),
    "accepted_values": ("column", "values"),
    "range": ("column", "min", "max", "inclusive"),
    "regex": ("column", "pattern"),
    "expression": ("expression",),
}
_INPUT_NAME = re.compile(r"[a-z_][a-z0-9_]*")


@dataclass(frozen=True)
class S3Options:
    endpoint_url: str | None = None
    region: str = "us-east-1"
    allow_http: bool = False


@dataclass(frozen=True)
class Location:
    """A dataset location. ``path`` is absolute for local paths, ``bucket/key`` for S3."""

    uri: str
    is_s3: bool
    path: str

    def contains(self, other: Location) -> bool:
        if self.is_s3 != other.is_s3:
            return False
        return other.path == self.path or other.path.startswith(self.path.rstrip("/") + "/")


@dataclass(frozen=True)
class Rule:
    type: str
    name: str
    action: str
    columns: tuple[str, ...] = ()
    values: tuple[Any, ...] = ()
    min: Any = None
    max: Any = None
    inclusive: bool = True
    pattern: str = ""
    expression: str = ""


@dataclass(frozen=True)
class Results:
    """Where ``quality.results`` keeps what the rules found. ``run_id`` is the caller's name for the run."""

    location: Location
    run_id: str | None


@dataclass(frozen=True)
class Job:
    inputs: Mapping[str, Location]
    query: str
    keys: tuple[str, ...]
    rules: tuple[Rule, ...]
    allow_empty: bool
    results: Results | None
    target: Location
    compression: str
    s3: S3Options


def load_raw(job_path: str | None, job_json: str | None) -> dict[str, Any]:
    """Read ``--job`` (YAML or JSON) or ``--job-json`` into a mapping."""
    if (job_path is None) == (job_json is None):
        raise InvalidJobError("give exactly one of --job or --job-json")
    raw = _load_json(job_json) if job_json is not None else _load_yaml_file(str(job_path))
    if not isinstance(raw, dict):
        raise InvalidJobError("the job must be a mapping at the top level")
    return raw


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidJobError(f"--job-json is not valid JSON: {exc}") from None


def _load_yaml_file(job_path: str) -> Any:
    try:
        with open(job_path, encoding="utf-8") as handle:
            return yaml.safe_load(handle)
    except OSError as exc:
        raise InvalidJobError(f"cannot read job file {job_path}: {exc}") from None
    except yaml.YAMLError as exc:
        raise InvalidJobError(f"{job_path}: invalid YAML: {exc}") from None


def parse_job(raw: Mapping[str, Any]) -> Job:
    top = _mapping(
        raw,
        "",
        ("version", "inputs", "query", "keys", "quality", "target", "s3"),
        ("version", "inputs", "query", "keys", "target"),
    )
    if top["version"] != 1 or isinstance(top["version"], bool):
        raise InvalidJobError(f"version must be 1, got {top['version']!r}")
    inputs = _parse_inputs(top["inputs"])
    quality = _mapping(top.get("quality"), "quality", ("rules", "allow_empty", "results"))
    target = _mapping(top["target"], "target", ("path", "compression"), ("path",))
    target_location = _location(target["path"], "target.path")
    results = _parse_results(quality.get("results"))
    written = {"target": target_location, **({RESULTS: results.location} if results else {})}
    _check_distinct_locations(inputs, written)
    keys = _names(top["keys"], "keys")
    return Job(
        inputs=inputs,
        query=_parse_query(_str(top["query"], "query")),
        keys=keys,
        rules=(*_grain_rules(keys), *_parse_rules(quality.get("rules"), keys)),
        allow_empty=_bool(quality.get("allow_empty"), "quality.allow_empty", False),
        results=results,
        target=target_location,
        compression=_enum(target.get("compression"), "target.compression", COMPRESSIONS, "snappy"),
        s3=_parse_s3(top.get("s3"), any(place.is_s3 for place in (*inputs.values(), *written.values()))),
    )


def _parse_inputs(value: Any) -> dict[str, Location]:
    if not isinstance(value, dict) or not value:
        raise InvalidJobError("inputs must be a non-empty mapping of name -> {path: ...}")
    inputs = {}
    for name, item in value.items():
        if not isinstance(name, str) or not _INPUT_NAME.fullmatch(name):
            raise InvalidJobError(f"inputs: {name!r} must be a snake_case name")
        entry = _mapping(item, f"inputs.{name}", ("path",), ("path",))
        inputs[name] = _location(entry["path"], f"inputs.{name}.path")
    return inputs


def _parse_results(value: Any) -> Results | None:
    if value is None:
        return None
    data = _mapping(value, RESULTS, ("path", "run_id"), ("path",))
    return Results(
        location=_location(data["path"], f"{RESULTS}.path"),
        run_id=_opt_str(data.get("run_id"), f"{RESULTS}.run_id"),
    )


def _parse_query(query: str) -> str:
    """One SELECT statement. Its tables and columns are only known when it runs."""
    with duckdb.connect(":memory:") as parser:
        try:
            kinds = [statement.type for statement in parser.extract_statements(query)]
        except duckdb.Error as exc:
            raise InvalidJobError(f"query: {exc}") from None
    if kinds != [duckdb.StatementType.SELECT]:
        raise InvalidJobError("query must be exactly one SELECT statement")
    return query.strip().rstrip(";")


def _check_distinct_locations(inputs: Mapping[str, Location], written: Mapping[str, Location]) -> None:
    """A folder that is read may be inside another one that is read; one that is written may not."""
    locations = {**inputs, **written}
    for (name_a, place_a), (name_b, place_b) in itertools.combinations(locations.items(), 2):
        is_written = name_a in written or name_b in written
        if place_a == place_b or (is_written and _overlap(place_a, place_b)):
            where = f"{place_a.uri} and {place_b.uri}"
            raise InvalidJobError(f"{name_a} and {name_b} must be different locations ({where})")


def _overlap(a: Location, b: Location) -> bool:
    return a.contains(b) or b.contains(a)


def _location(value: Any, where: str) -> Location:
    text = _str(value, where).strip()
    if text.startswith("s3://"):
        path = text.removeprefix("s3://").strip("/")
        if not path:
            raise InvalidJobError(f"{where}: {text!r} has no bucket")
        return Location(uri=f"s3://{path}", is_s3=True, path=path)
    if "://" in text and not text.startswith("file://"):
        raise InvalidJobError(f"{where}: unsupported scheme in {text!r}; use a local path, file:// or s3://")
    local = os.path.abspath(text.removeprefix("file://"))
    return Location(uri=local, is_s3=False, path=local)


def _env(*names: str) -> str | None:
    values = (os.environ.get(name, "").strip() for name in names)
    return next((value for value in values if value), None)


def _parse_s3(value: Any, uses_s3: bool) -> S3Options:
    """Job values win; for S3 locations unset keys fall back to the AWS_* environment variables."""
    data = _mapping(value, "s3", ("endpoint_url", "region", "allow_http"))
    endpoint = _opt_str(data.get("endpoint_url"), "s3.endpoint_url")
    region = _opt_str(data.get("region"), "s3.region")
    allow_http = _bool(data.get("allow_http"), "s3.allow_http", False)
    if uses_s3:
        endpoint = endpoint or _env("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL")
        region = region or _env("AWS_REGION", "AWS_DEFAULT_REGION")
        if data.get("allow_http") is None:
            allow_http = _env_flag("AWS_ALLOW_HTTP")
    if endpoint is not None:
        _check_endpoint(endpoint, allow_http)
    return S3Options(endpoint, region or S3Options.region, allow_http)


def _env_flag(name: str) -> bool:
    raw = (_env(name) or "false").lower()
    if raw not in ("true", "false"):
        raise InvalidJobError(f"{name} must be true or false, got {raw!r}")
    return raw == "true"


def _check_endpoint(endpoint: str, allow_http: bool) -> None:
    if not endpoint.startswith(("http://", "https://")):
        raise InvalidJobError(f"the S3 endpoint {endpoint!r} must start with http:// or https://")
    if endpoint.startswith("http://") and not allow_http:
        raise InvalidJobError(
            f"the S3 endpoint {endpoint!r} is plain http; set s3.allow_http: true or AWS_ALLOW_HTTP=true"
        )


def _grain_rules(keys: tuple[str, ...]) -> list[Rule]:
    """What ``keys`` promises: never NULL, and one row per combination."""
    not_null = [Rule("not_null", f"not_null:{column}", "fail", (column,)) for column in keys]
    return [*not_null, Rule("unique", f"unique:{','.join(keys)}", "fail", keys)]


def _parse_rules(value: Any, keys: tuple[str, ...]) -> list[Rule]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise InvalidJobError("quality.rules must be a list")
    rules = [rule for i, item in enumerate(value) for rule in RuleParser(item, f"quality.rules[{i}]").parse()]
    names = [rule.name for rule in (*_grain_rules(keys), *rules)]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise InvalidJobError(
            f"quality.rules: duplicate rule name(s) {', '.join(repeated)} (keys are checked already)"
        )
    return rules


class RuleParser:
    """One ``quality.rules`` entry; ``not_null`` over several columns yields one rule per column."""

    def __init__(self, value: Any, where: str):
        if not isinstance(value, dict) or value.get("type") not in RULE_KEYS:
            raise InvalidJobError(f"{where} must be a mapping with a type: {', '.join(RULE_KEYS)}")
        self.where = where
        self.type: str = value["type"]
        self.data = _mapping(value, where, ("type", "name", "action", *RULE_KEYS[self.type]))
        self.action = _enum(self.data.get("action"), f"{where}.action", ACTIONS, "fail")
        self.name = _opt_str(self.data.get("name"), f"{where}.name")

    def parse(self) -> list[Rule]:
        parsers: dict[str, Callable[[], list[Rule]]] = {
            "not_null": self._column_list_rules,
            "unique": self._column_list_rules,
            "expression": self._expression_rule,
            "accepted_values": self._accepted_values_rule,
            "range": self._range_rule,
            "regex": self._regex_rule,
        }
        return parsers[self.type]()

    def _column_list_rules(self) -> list[Rule]:
        columns = _names(self.data.get("columns"), f"{self.where}.columns")
        if self.type == "not_null" and self.name is None:
            return [Rule("not_null", f"not_null:{column}", self.action, (column,)) for column in columns]
        return [Rule(self.type, self.name or f"{self.type}:{','.join(columns)}", self.action, columns)]

    def _expression_rule(self) -> list[Rule]:
        if self.name is None:
            raise InvalidJobError(f"{self.where}.name is required for expression rules")
        expression = _str(self.data.get("expression"), f"{self.where}.expression")
        return [Rule("expression", self.name, self.action, expression=expression)]

    def _column_rule(self, **checks: Any) -> list[Rule]:
        column = _str(self.data.get("column"), f"{self.where}.column")
        return [Rule(self.type, self.name or f"{self.type}:{column}", self.action, (column,), **checks)]

    def _accepted_values_rule(self) -> list[Rule]:
        values = self.data.get("values")
        if not isinstance(values, list) or not values:
            raise InvalidJobError(f"{self.where}.values must be a non-empty list")
        return self._column_rule(values=tuple(_scalar(v, f"{self.where}.values") for v in values))

    def _range_rule(self) -> list[Rule]:
        low, high = (
            None if self.data.get(key) is None else _scalar(self.data[key], f"{self.where}.{key}")
            for key in ("min", "max")
        )
        if low is None and high is None:
            raise InvalidJobError(f"{self.where} needs min, max or both")
        inclusive = _bool(self.data.get("inclusive"), f"{self.where}.inclusive", True)
        return self._column_rule(min=low, max=high, inclusive=inclusive)

    def _regex_rule(self) -> list[Rule]:
        return self._column_rule(pattern=_str(self.data.get("pattern"), f"{self.where}.pattern"))


def _mapping(value: Any, where: str, allowed: Sequence[str], required: Sequence[str] = ()) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise InvalidJobError(f"{where} must be a mapping")
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        place = where or "job"
        raise InvalidJobError(f"{place}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}")
    missing = [key for key in required if value.get(key) is None]
    if missing:
        raise InvalidJobError(f"{where}.{missing[0]} is required" if where else f"{missing[0]} is required")
    return value


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidJobError(f"{where} must be a non-empty string")
    return value


def _opt_str(value: Any, where: str) -> str | None:
    return None if value is None else _str(value, where)


def _bool(value: Any, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InvalidJobError(f"{where} must be true or false")
    return value


def _enum(value: Any, where: str, choices: Sequence[str], default: str) -> str:
    if value is None:
        return default
    if value not in choices:
        raise InvalidJobError(f"{where} must be one of {', '.join(choices)}; got {value!r}")
    return value


def _names(value: Any, where: str) -> tuple[str, ...]:
    named = isinstance(value, list) and all(isinstance(item, str) and item for item in value)
    if not value or not named:
        raise InvalidJobError(f"{where} must be a non-empty list of column names")
    if len(set(value)) != len(value):
        raise InvalidJobError(f"{where} lists a column twice")
    return tuple(value)


def _scalar(value: Any, where: str) -> Any:
    if isinstance(value, _dt.date):  # YAML reads an unquoted date or timestamp as one
        return str(value)
    if isinstance(value, (str, bool, int, float)):
        return value
    raise InvalidJobError(f"{where} must be a string, number or boolean")
