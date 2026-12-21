"""Configuration: YAML file + ``${ENV}`` interpolation + strict validation.

Resolution order for the file: ``--config`` flag, then ``$OLTP_SIM_CONFIG``, then
the built-in defaults below (identical to ``config/simulator.yaml``).

Rules:

* Unknown keys anywhere are an error, so typos never pass silently.
* Passwords are never in the file: ``password_env`` names the env var to read.
* ``${VAR}`` and ``${VAR:-default}`` are expanded in every string value before
  validation, so one file works on the host (ports 15432/13306) and inside
  docker compose (hosts ``postgres``/``mysql``).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

#: locale -> (country code, currency)
SUPPORTED_LOCALES: dict[str, tuple[str, str]] = {"pt_BR": ("BR", "BRL"), "en_US": ("US", "USD")}

#: Default workload mix (relative weights). Keys are scenario names.
DEFAULT_MIX: dict[str, float] = {
    "new_order": 24,
    "payment_progress": 18,
    "fulfil_order": 10,
    "shipment_progress": 20,
    "cancel_order": 2,
    "edit_order": 3,
    "refund_request": 2,
    "refund_progress": 2,
    "price_change": 4,
    "catalog_update": 1,
    "customer_signup": 3,
    "customer_update": 4,
    "customer_delete": 1,
    "stock_adjustment": 3,
    "purchase_order": 1.5,
    "purchase_order_progress": 1.5,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "postgres": {
        "host": "${OLTP_PG_HOST:-localhost}",
        "port": "${OLTP_PG_PORT:-15432}",
        "database": "${OLTP_PG_DATABASE:-commerce}",
        "user": "${OLTP_PG_USER:-oltp}",
        "password_env": "OLTP_PG_PASSWORD",
        "admin_database": "postgres",
        "connect_timeout": 10,
        "cdc": {
            "publication": "dbz_commerce",
            "replica_identity": "full",
            "grant_select_to": ["debezium", "bronze_reader"],
        },
    },
    "mysql": {
        "host": "${OLTP_MYSQL_HOST:-127.0.0.1}",
        "port": "${OLTP_MYSQL_PORT:-13306}",
        "database": "${OLTP_MYSQL_DATABASE:-operations}",
        "user": "${OLTP_MYSQL_USER:-oltp}",
        "password_env": "OLTP_MYSQL_PASSWORD",
        "connect_timeout": 10,
    },
    "seed": {
        "seed": "${OLTP_SEED:-42}",
        "scale": "${OLTP_SEED_SCALE:-1}",
        "locales": {"pt_BR": 0.65, "en_US": 0.35},
        "reference_time": "${OLTP_SEED_REFERENCE_TIME:-2026-12-01T00:00:00Z}",
        "history_days": 365,
        "messiness": 0.05,
        "batch_size": 5000,
        "mysql_load_method": "${OLTP_SEED_MYSQL_LOAD_METHOD:-insert}",
    },
    "workload": {
        "seed": "${OLTP_SIM_SEED:-7}",
        "rate": "${OLTP_SIM_RATE:-5}",
        "duration": "${OLTP_SIM_DURATION:-0}",
        "stats_interval": 10,
        "pool_refresh_every": 500,
        "pool_size": 2000,
        "max_consecutive_errors": 25,
        "mix": dict(DEFAULT_MIX),
    },
}

#: Sections whose value is replaced wholesale by the file instead of merged key by key.
_REPLACED_WHOLESALE = ("mix", "locales")


class ConfigError(ValueError):
    """Invalid configuration (unknown key, bad value, missing password...)."""


_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def interpolate(value: Any, env: Mapping[str, str] | None = None) -> Any:
    """Expand ``${VAR}`` / ``${VAR:-default}`` recursively in strings.

    An empty variable counts as unset, like in docker compose.
    """
    env_map: Mapping[str, str] = os.environ if env is None else env
    if isinstance(value, str):

        def sub(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            if env_map.get(name):
                return env_map[name]
            if default is not None:
                return default
            raise ConfigError(f"environment variable {name} is not set (referenced as ${{{name}}})")

        return _ENV_RE.sub(sub, value)
    if isinstance(value, dict):
        return {k: interpolate(v, env_map) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env_map) for v in value]
    return value


def _merge(base: dict[str, Any], override: dict[str, Any], path: str = "") -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        where = f"{path}{key}"
        if key not in base:
            raise ConfigError(f"unknown config key: {where}")
        if isinstance(base[key], dict) and key not in _REPLACED_WHOLESALE:
            if not isinstance(value, dict):
                raise ConfigError(f"{where} must be a mapping")
            out[key] = _merge(base[key], value, where + ".")
        else:
            out[key] = value
    return out


def _as_int(value: Any, where: str, minimum: int | None = None) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{where} must be an integer, got {value!r}")
    try:
        out = int(str(value).strip())
    except ValueError:
        raise ConfigError(f"{where} must be an integer, got {value!r}") from None
    if minimum is not None and out < minimum:
        raise ConfigError(f"{where} must be >= {minimum}, got {out}")
    return out


def _as_float(value: Any, where: str, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{where} must be a number, got {value!r}")
    try:
        out = float(str(value).strip())
    except ValueError:
        raise ConfigError(f"{where} must be a number, got {value!r}") from None
    if minimum is not None and out < minimum:
        raise ConfigError(f"{where} must be >= {minimum}, got {out}")
    if maximum is not None and out > maximum:
        raise ConfigError(f"{where} must be <= {maximum}, got {out}")
    return out


def _as_str(value: Any, where: str) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool) or str(value).strip() == "":
        raise ConfigError(f"{where} must be a non-empty string, got {value!r}")
    return str(value).strip()


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _as_ident(value: Any, where: str) -> str:
    out = _as_str(value, where)
    if not _IDENT_RE.match(out):
        raise ConfigError(f"{where} must be a plain SQL identifier ([A-Za-z_][A-Za-z0-9_]*), got {out!r}")
    return out


@dataclass(frozen=True)
class PostgresCdc:
    publication: str | None
    replica_identity: str  # "default" | "full"
    grant_select_to: tuple[str, ...]


@dataclass(frozen=True)
class DbConfig:
    kind: str  # "postgres" | "mysql"
    host: str
    port: int
    database: str
    user: str
    password_env: str | None
    connect_timeout: int
    admin_database: str = "postgres"
    cdc: PostgresCdc | None = None

    @property
    def password(self) -> str | None:
        if not self.password_env:
            return None
        value = os.environ.get(self.password_env)
        if value is None:
            raise ConfigError(
                f"{self.kind}.password_env names {self.password_env}, "
                "but that environment variable is not set"
            )
        return value

    def display(self) -> str:
        return f"{self.kind}://{self.user}@{self.host}:{self.port}/{self.database}"


@dataclass(frozen=True)
class SeedConfig:
    seed: int
    scale: float
    locales: dict[str, float]
    reference_time: datetime
    history_days: int
    messiness: float
    batch_size: int
    mysql_load_method: str  # "insert" | "load_data"


@dataclass(frozen=True)
class WorkloadConfig:
    seed: int
    rate: float  # transactions per second, 0 = unthrottled
    duration: float  # seconds, 0 = until stopped
    stats_interval: float
    pool_refresh_every: int
    pool_size: int
    max_consecutive_errors: int
    mix: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    postgres: DbConfig
    mysql: DbConfig
    seed: SeedConfig
    workload: WorkloadConfig
    source: str = "<defaults>"

    def with_overrides(self, **sections: dict[str, Any]) -> Config:
        """Copy with some fields of a section replaced (used by CLI flags and tests)."""
        out = self
        for name, values in sections.items():
            current = getattr(out, name)
            valid = {f.name for f in fields(current)}
            unknown = set(values) - valid
            if unknown:
                raise ConfigError(f"unknown {name} override(s): {sorted(unknown)}")
            out = replace(out, **{name: replace(current, **values)})
        return out


def parse_reference_time(value: Any, where: str = "seed.reference_time") -> datetime:
    """ISO-8601 timestamp (UTC if no offset) or ``today`` (UTC midnight, not deterministic)."""
    text = _as_str(value, where)
    if text == "today":
        return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        out = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ConfigError(f"{where} must be an ISO-8601 timestamp or 'today', got {text!r}") from None
    if out.tzinfo is None:
        out = out.replace(tzinfo=UTC)
    return out.astimezone(UTC)


def validate_mix(mix: Any, where: str = "workload.mix") -> dict[str, float]:
    from oltp_simulator.workload.scenarios import SCENARIOS  # noqa: PLC0415 -- local import avoids a cycle

    if not isinstance(mix, dict) or not mix:
        raise ConfigError(f"{where} must be a non-empty mapping of scenario -> weight")
    out: dict[str, float] = {}
    for name, weight in mix.items():
        if name not in SCENARIOS:
            raise ConfigError(f"{where}: unknown scenario {name!r}; known: {sorted(SCENARIOS)}")
        out[name] = _as_float(weight, f"{where}.{name}", minimum=0)
    if sum(out.values()) <= 0:
        raise ConfigError(f"{where}: at least one scenario needs a positive weight")
    return out


def parse_mix_override(text: str) -> dict[str, float]:
    """``new_order=50,price_change=5`` -> dict (CLI ``--mix``)."""
    out: dict[str, float] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        if "=" not in part:
            raise ConfigError(f"--mix entries must look like scenario=weight, got {part!r}")
        name, weight = part.split("=", 1)
        out[name.strip()] = _as_float(weight, f"--mix {name.strip()}", minimum=0)
    return validate_mix(out, "--mix")


def _build_cdc(raw: Any) -> PostgresCdc:
    c = raw or {}
    if not isinstance(c, dict):
        raise ConfigError("postgres.cdc must be a mapping")
    pub = c.get("publication")
    ri = str(c.get("replica_identity", "default")).strip().lower()
    if ri not in ("default", "full"):
        raise ConfigError(f"postgres.cdc.replica_identity must be 'default' or 'full', got {ri!r}")
    grants = c.get("grant_select_to") or []
    if not isinstance(grants, list):
        raise ConfigError("postgres.cdc.grant_select_to must be a list of role names")
    return PostgresCdc(
        publication=_as_ident(pub, "postgres.cdc.publication") if pub else None,
        replica_identity=ri,
        grant_select_to=tuple(_as_ident(g, "postgres.cdc.grant_select_to[]") for g in grants),
    )


def _build_db(kind: str, raw: dict[str, Any]) -> DbConfig:
    password_env = raw.get("password_env")
    return DbConfig(
        kind=kind,
        host=_as_str(raw["host"], f"{kind}.host"),
        port=_as_int(raw["port"], f"{kind}.port", minimum=1),
        database=_as_ident(raw["database"], f"{kind}.database"),
        user=_as_str(raw["user"], f"{kind}.user"),
        password_env=_as_ident(password_env, f"{kind}.password_env") if password_env else None,
        connect_timeout=_as_int(raw["connect_timeout"], f"{kind}.connect_timeout", minimum=1),
        admin_database=_as_ident(raw["admin_database"], "postgres.admin_database")
        if kind == "postgres"
        else "",
        cdc=_build_cdc(raw["cdc"]) if kind == "postgres" else None,
    )


def build_config(
    raw_override: dict[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    source: str = "<defaults>",
) -> Config:
    """Validate ``raw_override`` (parsed YAML) on top of the defaults."""
    if raw_override is not None and not isinstance(raw_override, dict):
        raise ConfigError("the config file must contain a YAML mapping at the top level")
    raw = interpolate(_merge(DEFAULT_CONFIG, raw_override or {}), env)

    s = raw["seed"]
    locales = s["locales"]
    if not isinstance(locales, dict) or not locales:
        raise ConfigError(
            "seed.locales must be a mapping of locale -> weight, e.g. {pt_BR: 0.65, en_US: 0.35}"
        )
    for loc in locales:
        if loc not in SUPPORTED_LOCALES:
            raise ConfigError(
                f"seed.locales: unsupported locale {loc!r}; supported: {sorted(SUPPORTED_LOCALES)}"
            )
    method = str(s["mysql_load_method"]).strip()
    if method not in ("insert", "load_data"):
        raise ConfigError(f"seed.mysql_load_method must be 'insert' or 'load_data', got {method!r}")
    seed = SeedConfig(
        seed=_as_int(s["seed"], "seed.seed"),
        scale=_as_float(s["scale"], "seed.scale", minimum=0.01, maximum=1000),
        locales={k: _as_float(v, f"seed.locales.{k}", minimum=0) for k, v in locales.items()},
        reference_time=parse_reference_time(s["reference_time"]),
        history_days=_as_int(s["history_days"], "seed.history_days", minimum=30),
        messiness=_as_float(s["messiness"], "seed.messiness", minimum=0, maximum=0.5),
        batch_size=_as_int(s["batch_size"], "seed.batch_size", minimum=100),
        mysql_load_method=method,
    )
    if sum(seed.locales.values()) <= 0:
        raise ConfigError("seed.locales: at least one locale needs a positive weight")

    w = raw["workload"]
    workload = WorkloadConfig(
        seed=_as_int(w["seed"], "workload.seed"),
        rate=_as_float(w["rate"], "workload.rate", minimum=0),
        duration=_as_float(w["duration"], "workload.duration", minimum=0),
        stats_interval=_as_float(w["stats_interval"], "workload.stats_interval", minimum=0),
        pool_refresh_every=_as_int(w["pool_refresh_every"], "workload.pool_refresh_every", minimum=1),
        pool_size=_as_int(w["pool_size"], "workload.pool_size", minimum=10),
        max_consecutive_errors=_as_int(
            w["max_consecutive_errors"], "workload.max_consecutive_errors", minimum=1
        ),
        mix=validate_mix(w["mix"]),
    )
    return Config(
        postgres=_build_db("postgres", raw["postgres"]),
        mysql=_build_db("mysql", raw["mysql"]),
        seed=seed,
        workload=workload,
        source=source,
    )


def load_config(path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None) -> Config:
    """Load the config file (or the built-in defaults when none is given)."""
    env_map: Mapping[str, str] = os.environ if env is None else env
    candidate = path or env_map.get("OLTP_SIM_CONFIG")
    if not candidate:
        return build_config(None, env_map)
    p = Path(candidate)
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    with p.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return build_config(data, env_map, source=str(p))
