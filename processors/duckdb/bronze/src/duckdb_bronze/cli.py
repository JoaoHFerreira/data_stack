"""Command line: ``duckdb-bronze --job FILE | --job-json JSON``.

Exit codes: 0 success, 1 runtime failure, 2 invalid job (before any I/O).
Logs go to stderr; on success the last line of stdout is the JSON result.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from duckdb_bronze import __version__, redact
from duckdb_bronze.config import load_job_file, load_job_text
from duckdb_bronze.errors import BronzeError, JobValidationError
from duckdb_bronze.runner import RunResult, run

log = logging.getLogger("duckdb_bronze")


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact.redact(super().format(record))


def _setup_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        _RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    root.setLevel(level if level in logging.getLevelNamesMapping() else "INFO")
    for noisy in ("botocore", "boto3", "s3transfer", "urllib3"):
        logging.getLogger(noisy).setLevel(max(root.level, logging.WARNING))


class _Parser(argparse.ArgumentParser):
    """argparse that raises instead of exiting, so usage errors become exit code 2 here."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise JobValidationError([f"command line: {message}"])


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="duckdb-bronze",
        description="Extract a PostgreSQL/MySQL table or query to Parquet (bronze job spec v1).",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--job", metavar="FILE", help="job file (YAML, or JSON if it ends in .json)")
    group.add_argument("--job-json", metavar="JSON", help="the job as a JSON string")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


class BronzeCommand:
    """One CLI invocation: parse the arguments, run the job, report the result or the error."""

    def execute(self, argv: list[str] | None) -> int:
        try:
            result = self._run_job(argv)
        except BronzeError as exc:
            return self._report_failure(exc)
        except Exception:
            log.exception("unexpected error")
            return 1
        self._report_success(result)
        return 0

    @staticmethod
    def _run_job(argv: list[str] | None) -> RunResult:
        args = _parser().parse_args(argv)
        job = load_job_file(args.job) if args.job is not None else load_job_text(args.job_json)
        return run(job)

    @staticmethod
    def _report_failure(exc: BronzeError) -> int:
        log.error("%s", exc)
        return exc.exit_code

    @staticmethod
    def _report_success(result: RunResult) -> None:
        log.info("done: %d row(s), %d file(s) in %s", result.rows, len(result.files), result.target)
        sys.stdout.write(json.dumps(result.as_dict()) + "\n")
        sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    return BronzeCommand().execute(argv)
