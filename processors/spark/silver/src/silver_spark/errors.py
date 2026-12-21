"""Error types. Each maps to one exit code and one ``status`` of the result line."""

from __future__ import annotations

from typing import Any


class SilverError(Exception):
    """Base class of every error the CLI turns into a result line."""

    status = "error"
    exit_code = 1


class InvalidJobError(SilverError):
    """The job file is invalid. Detected before any I/O; exit code 2."""

    status = "invalid"
    exit_code = 2


class JobRuntimeError(SilverError):
    """The job is valid but cannot run: I/O, a missing column, an unsupported cast..."""


class QualityGateError(SilverError):
    """A rule with ``action: fail`` was violated, or a rejection threshold exceeded."""

    status = "failed"

    def __init__(self, message: str, report: dict[str, Any] | None = None):
        super().__init__(message)
        self.report = report or {}
