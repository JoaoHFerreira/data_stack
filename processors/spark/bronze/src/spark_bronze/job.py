"""The bronze job file (spec v1): loading, strict validation and typed access.

See ``processors/BRONZE_JOB_SPEC.md``. Everything here runs before any I/O, so every
problem it finds is an invalid job (exit code 2).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from spark_bronze.dialects import DIALECTS, Dialect, get_dialect
from spark_bronze.dialects.base import SPARK_JDBC_OPTIONS
from spark_bronze.errors import JobValidationError
from spark_bronze.fields import Fields
from spark_bronze.spark_options import SparkOptions, parse_spark_options
from spark_bronze.storage import LakeLocation, parse_location

SPEC_VERSION = 1
ENGINE = "spark"
LAYER = "bronze"

MODES = ("overwrite", "append", "error_if_exists")
COMPRESSIONS = ("snappy", "zstd", "gzip", "none")
DEFAULT_FETCH_SIZE = 10_000
DEFAULT_REGION = "us-east-1"

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class SourceSpec:
    type: str
    host: str
    port: int
    database: str
    user: str
    password_env: str | None
    table: str | None
    query: str | None
    fetch_size: int

    @property
    def dialect(self) -> Dialect:
        return get_dialect(self.type)

    @property
    def uri(self) -> str:
        """The ``_source`` value: ``<type>://<host>:<port>/<database>/<table or 'query'>``."""
        return (
            f"{self.type}://{self.host}:{self.port}/{self.database}/{self.table if self.table else 'query'}"
        )

    @property
    def jdbc_url(self) -> str:
        return self.dialect.jdbc_url(self.host, self.port, self.database)

    @property
    def relation(self) -> str:
        return self.dialect.relation(self.table, self.query)


@dataclass(frozen=True)
class S3Spec:
    endpoint_url: str | None = None
    region: str = DEFAULT_REGION
    allow_http: bool = False


@dataclass(frozen=True)
class TargetSpec:
    path: str
    location: LakeLocation
    mode: str
    compression: str
    partition_by: tuple[str, ...]
    add_metadata_columns: bool
    s3: S3Spec


@dataclass(frozen=True)
class Job:
    source: SourceSpec
    target: TargetSpec
    spark: SparkOptions
    run_log: LakeLocation | None = None  # folder of the run records; uses target.s3
    document: Mapping[str, Any] = field(default_factory=dict, repr=False)  # the job as it was given

    def password(self, environ: Mapping[str, str] | None = None) -> str | None:
        """The database password, read from the env var named by ``source.password_env``."""
        name = self.source.password_env
        if name is None:
            return None
        environ = os.environ if environ is None else environ
        if name not in environ:
            raise JobValidationError(f"source.password_env: environment variable {name} is not set")
        return environ[name]


def load_job_file(path: str | Path) -> dict[str, Any]:
    """Read a job from a YAML or JSON file (JSON is valid YAML)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise JobValidationError(f"cannot read job file {path}: {exc.strerror or exc}") from None
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise JobValidationError(f"job file {path} is not valid YAML/JSON: {exc}") from None
    return _as_document(document)


def load_job_json(text: str) -> dict[str, Any]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JobValidationError(f"--job-json is not valid JSON: {exc}") from None
    return _as_document(document)


def _as_document(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise JobValidationError("the job must be a mapping at the top level")
    return document


def parse_job(document: Mapping[str, Any]) -> Job:
    """Validate a job document and return it typed. Raises :class:`JobValidationError`."""
    top = Fields(document, "", ("version", "source", "target", "engine_options", "run_log"))
    version = top.raw("version")
    if version is None:
        raise JobValidationError("version: is required (must be 1)")
    if isinstance(version, bool) or version != SPEC_VERSION:
        raise JobValidationError(f"version: must be {SPEC_VERSION}, got {version!r}")
    if not top.has("source"):
        raise JobValidationError("source: is required")
    if not top.has("target"):
        raise JobValidationError("target: is required")

    source = _parse_source(top.section("source", SOURCE_KEYS))
    target = _parse_target(top.section("target", TARGET_KEYS))
    spark = _parse_engine_options(top.raw("engine_options"))
    _check_options_for_source(spark, source.dialect)
    run_log = _parse_run_log(top.section("run_log", RUN_LOG_KEYS), target) if top.has("run_log") else None
    return Job(source=source, target=target, spark=spark, run_log=run_log, document=document)


SOURCE_KEYS = ("type", "host", "port", "database", "user", "password_env", "table", "query", "fetch_size")
TARGET_KEYS = ("path", "mode", "compression", "partition_by", "add_metadata_columns", "s3")
RUN_LOG_KEYS = ("path",)
S3_KEYS = ("endpoint_url", "region", "allow_http")


def _parse_source(fields: Fields) -> SourceSpec:
    source_type = fields.choice("type", tuple(DIALECTS), required=True)
    assert source_type is not None
    dialect = get_dialect(source_type)

    table = fields.string("table")
    query = fields.string("query")
    if (table is None) == (query is None):
        raise JobValidationError(f"{fields.path}: set exactly one of 'table' or 'query'")
    if table is not None and not dialect.is_valid_table(table):
        raise JobValidationError(
            f"{fields.where('table')}: {table!r} is not a [schema.]table name "
            f"(quote unusual names with {dialect.quote}; use 'query' for anything else)"
        )
    if query is not None and not query.strip().rstrip(";").strip():
        raise JobValidationError(f"{fields.where('query')}: is empty")

    password_env = fields.string("password_env")
    if password_env is not None and not _ENV_NAME_RE.match(password_env):
        raise JobValidationError(
            f"{fields.where('password_env')}: {password_env!r} is not an environment variable name"
        )

    return SourceSpec(
        type=source_type,
        host=_required(fields, "host"),
        port=fields.integer("port", default=dialect.default_port, minimum=1, maximum=65535)
        or dialect.default_port,
        database=_required(fields, "database"),
        user=_required(fields, "user"),
        password_env=password_env,
        table=table,
        query=query,
        fetch_size=fields.integer("fetch_size", default=DEFAULT_FETCH_SIZE, minimum=1) or DEFAULT_FETCH_SIZE,
    )


def _parse_target(fields: Fields) -> TargetSpec:
    path = _required(fields, "path")
    location = parse_location(path, fields.where("path"))
    s3_fields = fields.section("s3", S3_KEYS)
    s3 = _S3SpecResolver(s3_fields, use_env=path.strip().startswith("s3://")).resolve()
    return TargetSpec(
        path=path,
        location=location,
        mode=fields.choice("mode", MODES, default="overwrite") or "overwrite",
        compression=fields.choice("compression", COMPRESSIONS, default="snappy") or "snappy",
        partition_by=fields.str_list("partition_by"),
        add_metadata_columns=fields.boolean("add_metadata_columns", default=True),
        s3=s3,
    )


def _parse_run_log(fields: Fields, target: TargetSpec) -> LakeLocation:
    where = fields.where("path")
    location = parse_location(_required(fields, "path"), where)
    if location.scheme != target.location.scheme:
        raise JobValidationError(
            f"{where}: must be on the same storage as target.path (both s3:// or both local)"
        )
    if f"{location.uri}/".startswith(f"{target.location.uri}/"):
        raise JobValidationError(f"{where}: must be outside target.path, where overwrite would delete it")
    return location


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


class _S3SpecResolver:
    """Job values win; for an S3 target unset keys fall back to the AWS_* variables."""

    def __init__(self, fields: Fields, *, use_env: bool) -> None:
        self._fields = fields
        self._use_env = use_env

    def resolve(self) -> S3Spec:
        endpoint_url = self._fields.string("endpoint_url")
        source = ""
        if endpoint_url is None:
            endpoint_url = self._env("AWS_ENDPOINT_URL_S3") or self._env("AWS_ENDPOINT_URL")
            source = " (from AWS_ENDPOINT_URL_S3/AWS_ENDPOINT_URL)" if endpoint_url else ""
        allow_http = self._allow_http()
        if endpoint_url is not None:
            self._check_endpoint(endpoint_url, source, allow_http=allow_http)
        region = (
            self._fields.string("region")
            or self._env("AWS_REGION")
            or self._env("AWS_DEFAULT_REGION")
            or DEFAULT_REGION
        )
        return S3Spec(
            endpoint_url=endpoint_url.rstrip("/") if endpoint_url else None,
            region=region,
            allow_http=allow_http,
        )

    def _env(self, name: str) -> str | None:
        return _env(name) if self._use_env else None

    def _allow_http(self) -> bool:
        if self._fields.has("allow_http"):
            return self._fields.boolean("allow_http", default=False)
        raw = self._env("AWS_ALLOW_HTTP")
        if raw is not None and raw.lower() not in ("true", "false"):
            raise JobValidationError(f"AWS_ALLOW_HTTP: must be true or false, got {raw!r}")
        return raw is not None and raw.lower() == "true"

    def _check_endpoint(self, endpoint_url: str, source: str, *, allow_http: bool) -> None:
        where = f"{self._fields.where('endpoint_url')}{source}"
        if not re.match(r"^https?://[^/\s]+/?$", endpoint_url):
            raise JobValidationError(f"{where}: must be http(s)://host[:port], got {endpoint_url!r}")
        if endpoint_url.startswith("http://") and not allow_http:
            raise JobValidationError(
                f"{where}: is plain http; "
                f"set {self._fields.where('allow_http')}: true or AWS_ALLOW_HTTP=true to allow it"
            )


def _parse_engine_options(raw: Any) -> SparkOptions:
    if raw is None:
        return SparkOptions()
    if not isinstance(raw, Mapping):
        raise JobValidationError("engine_options: must be a mapping of engine name to options")
    # Each engine reads its own entry and ignores the others (spec: "engine_options").
    return parse_spark_options(raw.get(ENGINE))


def _check_options_for_source(options: SparkOptions, dialect: Dialect) -> None:
    where = "engine_options.spark"
    if options.tinyint1_as_boolean is not None and dialect.name != "mysql":
        raise JobValidationError(f"{where}.tinyint1_as_boolean: only applies to mysql sources")
    for key in options.connection_properties:
        if key.lower() in SPARK_JDBC_OPTIONS:
            hint = " (credentials never go in the job file)" if key.lower() in ("user", "password") else ""
            raise JobValidationError(f"{where}.connection_properties.{key}: is not a driver property{hint}")
        if key in dialect.protected_properties:
            raise JobValidationError(
                f"{where}.connection_properties.{key}: is managed by the processor for {dialect.name}"
            )


def _required(fields: Fields, key: str) -> str:
    value = fields.string(key, required=True)
    assert value is not None
    return value
