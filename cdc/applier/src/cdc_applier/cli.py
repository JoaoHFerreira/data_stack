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
from cdc_applier.config import ENGINE, InvalidJobError, Job, load_job
from cdc_applier.metrics import serve
from cdc_applier.runner import Applier, run_maintenance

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
    mode.add_argument(
        "--once", action="store_true", help="drain every partition up to its end at start, then exit"
    )
    mode.add_argument(
        "--maintenance",
        action="store_true",
        help="optimize + vacuum + checkpoint every table, merge the files of the change logs, then exit",
    )
    mode.add_argument("--validate", action="store_true", help="validate the job and exit")
    parser.add_argument(
        "--reset-offsets",
        choices=["earliest"],
        help="read every partition from its earliest retained offset, whatever the group committed. What a "
        "table already has goes to its change log only and is never merged again; without a change log it is "
        "not read. A table without offsets, such as a new one, gets the whole topic",
    )
    parser.add_argument(
        "--metrics-port",
        type=int,
        default=os.environ.get("CDC_APPLIER_METRICS_PORT", "0"),
        help="serve Prometheus metrics on this port in continuous mode (0: off)",
    )
    parser.add_argument("--log-level", default=os.environ.get("CDC_APPLIER_LOG_LEVEL", "INFO"))
    parser.add_argument("--version", action="version", version=f"cdc-applier {__version__}")
    return parser


EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INVALID = 2
MODES = ("once", "maintenance", "validate")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return ApplierCommand(args).execute()


class ApplierCommand:
    """One CLI invocation: load the job, run the selected mode, print the result line."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        mode = next((name for name in MODES if getattr(args, name)), "continuous")
        self.base: dict[str, Any] = {"engine": ENGINE, "layer": "silver", "mode": mode, "started_at": _now()}

    def execute(self) -> int:
        try:
            job = self._load_job()
        except InvalidJobError as exc:
            return self._fail(EXIT_INVALID, "invalid", str(exc), f"invalid job: {exc}")
        try:
            result = self._run(job)
        except InvalidJobError as exc:
            return self._fail(EXIT_INVALID, "invalid", str(exc), f"invalid job: {exc}")
        except KeyboardInterrupt:
            return self._fail(EXIT_FAILED, "error", "interrupted", "interrupted")
        except Exception as exc:
            log.exception("failed")
            return self._fail(EXIT_FAILED, "error", f"{type(exc).__name__}: {exc}")
        _emit({"status": "ok", **self.base, **result, "finished_at": _now()})
        return EXIT_OK

    def _load_job(self) -> Job:
        if not self.args.job and not self.args.job_json:
            raise InvalidJobError("exactly one of --job / --job-json is required")
        if self.args.job:
            return load_job(path=self.args.job, text=self.args.job_json)
        return load_job(text=self.args.job_json)

    def _run(self, job: Job) -> dict[str, Any]:
        if self.args.validate:
            return {"tables": [t.name for t in job.tables]}
        if self.args.maintenance:
            return run_maintenance(job)
        applier = Applier(job, once=self.args.once, reset_offsets=self.args.reset_offsets)
        if self.args.metrics_port and not self.args.once:
            serve(applier.progress, self.args.metrics_port)
            log.info("metrics on :%d/metrics", self.args.metrics_port)
        return applier.run()

    def _fail(self, code: int, status: str, error: str, log_message: str | None = None) -> int:
        if log_message is not None:
            log.error(log_message)
        _emit({"status": status, **self.base, "error": error, "finished_at": _now()})
        return code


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
