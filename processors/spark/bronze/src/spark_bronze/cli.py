"""Command line: ``spark-bronze --job job.yaml`` or ``spark-bronze --job-json '{...}'``.

Exit codes: 0 success, 1 runtime failure, 2 invalid job (see ``BRONZE_JOB_SPEC.md``).
Logs go to stderr. stdout carries exactly one line, the result as JSON: everything else
the process writes to file descriptor 1 (the Spark JVM, py4j, stray prints) is sent to
stderr, so the result is always the last (and only) line of stdout.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Any, TextIO

from spark_bronze import __version__
from spark_bronze.errors import EXIT_RUNTIME, BronzeError, describe
from spark_bronze.job import ENGINE, LAYER, Job, load_job_file, load_job_json, parse_job
from spark_bronze.runner import run

LOG_LEVEL_ENV = "SPARK_BRONZE_LOG_LEVEL"

log = logging.getLogger("spark_bronze")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spark-bronze",
        description="Extract a PostgreSQL/MySQL table or query to Parquet (bronze job spec v1).",
        epilog="exit codes: 0 ok, 1 runtime failure, 2 invalid job. Result: last line of stdout (JSON).",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--job", metavar="PATH", help="job file (YAML or JSON)")
    group.add_argument("--job-json", metavar="JSON", help="job as an inline JSON string")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def load_job(args: argparse.Namespace) -> Job:
    document = load_job_file(args.job) if args.job is not None else load_job_json(args.job_json)
    return parse_job(document)


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    args = build_parser().parse_args(argv)  # usage errors exit with 2
    configure_logging()
    out = out if out is not None else reserve_stdout()
    try:
        result = run(load_job(args))
    except BronzeError as exc:
        return report_failure(out, exc)
    except Exception as exc:  # a bug: say so loudly, still honour the contract
        log.exception("unexpected error")
        emit(out, error_payload("runtime_error", describe(exc)))
        return EXIT_RUNTIME
    emit(out, result.as_dict())
    return 0


def report_failure(out: TextIO, exc: BronzeError) -> int:
    log.error("%s: %s", exc.kind, exc)
    if exc.__cause__ is not None and log.isEnabledFor(logging.DEBUG):
        log.debug("cause", exc_info=exc.__cause__)
    emit(out, error_payload(exc.kind, str(exc)))
    return exc.exit_code


def error_payload(kind: str, message: str) -> dict[str, Any]:
    return {"status": "error", "engine": ENGINE, "layer": LAYER, "error": kind, "message": message}


def emit(out: TextIO, payload: dict[str, Any]) -> None:
    out.write(json.dumps(payload, ensure_ascii=False) + "\n")
    out.flush()


def reserve_stdout() -> TextIO:
    """Keep the real stdout for the result line and point file descriptor 1 at stderr."""
    sys.stdout.flush()
    result_fd = os.dup(1)
    os.dup2(2, 1)  # inherited by the Spark JVM started later
    return os.fdopen(result_fd, "w", encoding="utf-8")


def configure_logging() -> None:
    level = os.environ.get(LOG_LEVEL_ENV, "INFO").upper()
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    log.setLevel(level if level in logging.getLevelNamesMapping() else "INFO")
    logging.getLogger("py4j").setLevel(logging.WARNING)


def entrypoint() -> None:
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    entrypoint()
