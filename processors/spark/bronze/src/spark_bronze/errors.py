"""Errors that map to the exit codes of the bronze job contract."""

from __future__ import annotations

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_INVALID_JOB = 2


class BronzeError(Exception):
    """Base class: every error the CLI turns into an exit code."""

    exit_code = EXIT_RUNTIME
    kind = "runtime_error"


class JobValidationError(BronzeError):
    """The job is invalid (unknown key, missing field, bad value). Raised before any I/O."""

    exit_code = EXIT_INVALID_JOB
    kind = "invalid_job"


class JobRuntimeError(BronzeError):
    """The job is valid but could not run (connection, query, write)."""

    exit_code = EXIT_RUNTIME
    kind = "runtime_error"


def describe(exc: BaseException) -> str:
    """A one-line description of an error, including the root cause of a Java exception."""
    java = getattr(exc, "java_exception", None)  # py4j.protocol.Py4JJavaError
    if java is None:
        text = str(exc).strip() or type(exc).__name__
        return text.splitlines()[0]
    try:
        top = str(java.toString())
        root = java
        while root.getCause() is not None and root.getCause() != root:
            root = root.getCause()
        cause = str(root.toString())
    except Exception:  # noqa: BLE001 - the JVM may already be gone
        return str(exc).strip().splitlines()[-1]
    top = top.splitlines()[0]
    cause = cause.splitlines()[0]
    return top if cause == top or cause in top else f"{top} (caused by {cause})"
