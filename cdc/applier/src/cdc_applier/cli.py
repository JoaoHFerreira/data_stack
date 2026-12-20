"""Command line: ``cdc-applier --job FILE | --job-json JSON [--once | --maintenance | --validate]``.

Exit codes: 0 success, 1 runtime failure, 2 invalid job (before any I/O). Logs go to
stderr; the last line of stdout is one JSON object (status ok | error | invalid).
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from typing import Any

import orjson

from cdc_applier import __version__
from cdc_applier.config import ENGINE, InvalidJob, load_job

log = logging.getLogger("cdc_applier")


def _now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cdc-applier", description="Apply Debezium CDC topics to Delta Lake silver tables."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--job", help="job file (YAML or JSON)")
    source.add_argument("--job-json", help="job as a JSON string")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="drain every partition up to its end at start, then exit")
    mode.add_argument(
        "--maintenance", action="store_true", help="optimize + vacuum + checkpoint every table, then exit"
    )
    mode.add_argument("--validate", action="store_true", help="validate the job and exit")
    parser.add_argument(
        "--reset-offsets",
        choices=["earliest"],
        help="start every partition at its earliest retained offset, ignoring table and group offsets "
        "(rebuild a table from the topic; the position guard keeps it idempotent)",
    )
    parser.add_argument("--log-level", default=os.environ.get("CDC_APPLIER_LOG_LEVEL", "INFO"))
    parser.add_argument("--version", action="version", version=f"cdc-applier {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    mode = "once" if args.once else "maintenance" if args.maintenance else "validate" if args.validate else "continuous"
    base: dict[str, Any] = {"engine": ENGINE, "layer": "silver", "mode": mode, "started_at": _now()}

    try:
        if not args.job and not args.job_json:
            raise InvalidJob("exactly one of --job / --job-json is required")
        job = load_job(path=args.job, text=args.job_json) if args.job else load_job(text=args.job_json)
    except InvalidJob as exc:
        log.error("invalid job: %s", exc)
        _emit({"status": "invalid", **base, "error": str(exc), "finished_at": _now()})
        return 2

    try:
        if args.validate:
            result: dict[str, Any] = {"tables": [t.name for t in job.tables]}
        elif args.maintenance:
            from cdc_applier.runner import run_maintenance

            result = run_maintenance(job)
        else:
            from cdc_applier.runner import Applier

            result = Applier(job, once=args.once, reset_offsets=args.reset_offsets).run()
    except InvalidJob as exc:
        log.error("invalid job: %s", exc)
        _emit({"status": "invalid", **base, "error": str(exc), "finished_at": _now()})
        return 2
    except KeyboardInterrupt:
        log.error("interrupted")
        _emit({"status": "error", **base, "error": "interrupted", "finished_at": _now()})
        return 1
    except Exception as exc:
        log.exception("failed")
        _emit({"status": "error", **base, "error": f"{type(exc).__name__}: {exc}", "finished_at": _now()})
        return 1
    _emit({"status": "ok", **base, **result, "finished_at": _now()})
    return 0


def _emit(document: dict[str, Any]) -> None:
    sys.stdout.write(orjson.dumps(document, default=str).decode() + "\n")
    sys.stdout.flush()


def run() -> None:
    """Console entry point. Exits with os._exit after flushing: native threads of the
    Rust/C++ libraries can otherwise race with interpreter shutdown and abort the process,
    turning a success into exit code 134."""
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    logging.shutdown()
    os._exit(code)
