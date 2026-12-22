"""Which engines a run must have, and what a missing one does."""

from __future__ import annotations

import pytest

from silver_conformance import cli, engines


@pytest.fixture(autouse=True)
def no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """No engine is installed, and nothing is requested (CI sets CI and may run these tests)."""
    for name in ("CI", "ENGINES", "CONFORMANCE_RUNNER"):
        monkeypatch.delenv(name, raising=False)
    for name in engines.ENGINES:
        monkeypatch.setenv(f"{name.upper()}_SILVER_CMD", "/missing")


@pytest.mark.parametrize(
    ("env", "required"),
    [
        ({}, False),
        ({"CI": "", "ENGINES": ""}, False),  # the Makefile exports an empty ENGINES
        ({"CI": "true"}, True),
        ({"ENGINES": "rust"}, True),
    ],
)
def test_missing_engine_fails_only_when_requested(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], env: dict[str, str], required: bool
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert engines.required() is required
    assert cli.main(["run"]) == int(required)
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in lines] == [
        ["FAIL" if required else "SKIP", f"{name}:"] for name in engines.selected()
    ]


def test_engines_option_requests_them(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--engines", "spark"]) == 1
    assert capsys.readouterr().out.startswith("FAIL spark: ")


def test_unknown_engine_is_missing() -> None:
    assert engines.resolve("sprak") == (
        None,
        "unknown engine 'sprak' (expected one of duckdb, spark, rust)",
    )
