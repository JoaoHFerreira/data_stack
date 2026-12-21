from __future__ import annotations

from pathlib import Path

import pytest

from oltp_simulator.config import (
    DEFAULT_MIX,
    ConfigError,
    build_config,
    interpolate,
    load_config,
    parse_mix_override,
)
from oltp_simulator.workload.scenarios import SCENARIOS

ROOT = Path(__file__).resolve().parents[2]


def test_defaults_match_the_shipped_yaml() -> None:
    env: dict[str, str] = {}
    assert load_config(ROOT / "config" / "simulator.yaml", env=env) == build_config(
        None, env, source=str(ROOT / "config" / "simulator.yaml")
    )


def test_defaults_target_the_compose_ports() -> None:
    cfg = build_config(None, {})
    assert (cfg.postgres.port, cfg.mysql.port) == (15432, 13306)
    assert cfg.postgres.cdc is not None and cfg.postgres.cdc.publication == "dbz_commerce"


def test_env_interpolation_and_types() -> None:
    cfg = build_config(None, {"OLTP_PG_HOST": "postgres", "OLTP_PG_PORT": "5432", "OLTP_SEED_SCALE": "2.5"})
    assert cfg.postgres.host == "postgres" and cfg.postgres.port == 5432 and cfg.seed.scale == 2.5


def test_interpolate_missing_without_default_fails() -> None:
    with pytest.raises(ConfigError, match="NOPE"):
        interpolate("${NOPE}", {})
    assert interpolate("${NOPE:-x}", {"NOPE": ""}) == "x"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"postgres": {"hots": "x"}}, "unknown config key: postgres.hots"),
        ({"seed": {"scale": 0}}, "seed.scale"),
        ({"seed": {"locales": {"fr_FR": 1}}}, "unsupported locale"),
        ({"seed": {"mysql_load_method": "copy"}}, "mysql_load_method"),
        ({"workload": {"mix": {"teleport": 1}}}, "unknown scenario"),
        ({"workload": {"mix": {"new_order": 0}}}, "positive weight"),
        ({"postgres": {"database": "bad-name"}}, "identifier"),
        ({"postgres": {"cdc": {"replica_identity": "half"}}}, "replica_identity"),
        ({"workload": {"rate": "fast"}}, "workload.rate"),
    ],
)
def test_invalid_values_are_rejected(override: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        build_config(override, {})


def test_mix_is_replaced_wholesale() -> None:
    cfg = build_config({"workload": {"mix": {"new_order": 1}}}, {})
    assert cfg.workload.mix == {"new_order": 1.0}


def test_default_mix_covers_every_scenario() -> None:
    assert set(DEFAULT_MIX) == set(SCENARIOS)


def test_parse_mix_override() -> None:
    assert parse_mix_override("new_order=5, price_change=1") == {"new_order": 5.0, "price_change": 1.0}
    with pytest.raises(ConfigError):
        parse_mix_override("new_order")


def test_password_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = build_config(None, {})
    monkeypatch.delenv("OLTP_PG_PASSWORD", raising=False)
    with pytest.raises(ConfigError, match="OLTP_PG_PASSWORD"):
        _ = cfg.postgres.password
    monkeypatch.setenv("OLTP_PG_PASSWORD", "s3cret")
    assert cfg.postgres.password == "s3cret"


def test_reference_time_parsing() -> None:
    cfg = build_config({"seed": {"reference_time": "2026-06-01T12:00:00"}}, {})
    assert cfg.seed.reference_time.tzinfo is not None
    assert cfg.seed.reference_time.hour == 12
    today = build_config({"seed": {"reference_time": "today"}}, {})
    assert today.seed.reference_time.hour == 0
    with pytest.raises(ConfigError):
        build_config({"seed": {"reference_time": "yesterday-ish"}}, {})


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml", env={})
