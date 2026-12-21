"""Error types. The exit code of the CLI is chosen by the type of the error."""

from __future__ import annotations


class BronzeError(Exception):
    """Base class: every error the processor raises on purpose."""

    exit_code = 1


class JobValidationError(BronzeError):
    """The job is invalid (unknown key, missing field, bad value). Raised before any I/O."""

    exit_code = 2

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("invalid job:\n  - " + "\n  - ".join(problems))


class JobRuntimeError(BronzeError):
    """The job is valid but failed while running (connection, query, write, environment)."""

    exit_code = 1
