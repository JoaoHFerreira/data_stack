"""Error types. Each maps to one exit code and one ``status`` of the result line."""

from __future__ import annotations

from typing import Any


class GoldError(Exception):
    """Base class of every error the CLI turns into a result line."""

    status = "error"
    exit_code = 1


class InvalidJobError(GoldError):
    """The job is invalid. Detected before any I/O; exit code 2."""

    status = "invalid"
    exit_code = 2


class JobRuntimeError(GoldError):
    """The job is valid but cannot run: I/O, a missing column, a SQL error..."""


class QualityGateError(GoldError):
    """The result broke its grain, was empty, or violated a rule with ``action: fail``."""

    status = "failed"

    def __init__(self, message: str, report: dict[str, Any]):
        super().__init__(message)
        self.report = report
