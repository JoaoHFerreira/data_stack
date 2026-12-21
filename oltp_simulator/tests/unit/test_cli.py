"""CLI behaviour that needs no database."""

from __future__ import annotations

from pathlib import Path

import pytest

from oltp_simulator.cli import main


def test_scenarios_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["scenarios"]) == 0
    out = capsys.readouterr().out
    assert "new_order" in out and "shipment_progress" in out


def test_invalid_config_exits_2(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("seed:\n  scael: 3\n")
    assert main(["--config", str(bad), "scenarios"]) == 2


def test_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["seed", "--reset", "--if-empty"])
    assert exc.value.code == 2


def test_unreachable_database_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLTP_PG_PORT", "1")
    monkeypatch.setenv("OLTP_PG_PASSWORD", "x")
    monkeypatch.setenv("OLTP_MYSQL_PASSWORD", "x")
    assert main(["schema", "apply", "--target", "postgres"]) == 1
