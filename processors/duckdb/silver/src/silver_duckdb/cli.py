"""``duckdb-silver --job FILE | --job-json TEXT``: exit 0/1/2, logs on stderr, JSON result line."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import sys
import uuid
from typing import Any

from . import __version__
from .errors import InvalidJobError, QualityGateError, SilverError
from .pipeline import ENGINE, OPTIONS, Pipeline
from .spec import load_raw, parse_job

log = logging.getLogger("duckdb-silver")


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise InvalidJobError(message)


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


def _iso_utc(value: _dt.datetime) -> str:
    return value.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_argument_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="duckdb-silver", description="Silver curation with DuckDB (SILVER_JOB_SPEC.md v1)"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--job", help="job file (YAML or JSON)")
    group.add_argument("--job-json", help="job as a JSON string")
    parser.add_argument("--version", action="version", version=f"duckdb-silver {__version__}")
    return parser


class SilverCommand:
    """One CLI invocation: run the job and print exactly one JSON result line."""

    def __init__(self) -> None:
        self.started = _utc_now()
        self.result_base: dict[str, Any] = {"engine": ENGINE, "layer": "silver"}
        self.pipeline: Pipeline | None = None

    def execute(self, argv: list[str] | None) -> int:
        try:
            report = self._run_job(argv)
        except QualityGateError as exc:
            return self._report_failure(exc, exc.report)
        except SilverError as exc:
            return self._report_failure(exc, {})
        except Exception as exc:  # noqa: BLE001 - any crash must still produce a result line
            return self._report_crash(exc)
        finally:
            if self.pipeline is not None:
                self.pipeline.close()
        self._emit({"status": "ok", **self.result_base, **report, **self._timestamps()})
        return 0

    def _run_job(self, argv: list[str] | None) -> dict[str, Any]:
        args = _build_argument_parser().parse_args(argv)
        job = parse_job(load_raw(args.job, args.job_json), ENGINE, OPTIONS)
        self.result_base["mode"] = job.target.mode
        run_id = str(uuid.uuid4())
        log.info(
            "run %s: %s -> %s (%s)", run_id, job.source.location.uri, job.target.location.uri, job.target.mode
        )
        self.pipeline = Pipeline(job, run_id, self.started)
        return self.pipeline.run()

    def _timestamps(self) -> dict[str, str]:
        return {"started_at": _iso_utc(self.started), "finished_at": _iso_utc(_utc_now())}

    def _report_failure(self, exc: SilverError, report: dict[str, Any]) -> int:
        log.error("%s", exc)
        self._emit({"status": exc.status, **self.result_base, "error": str(exc), **report})
        return exc.exit_code

    def _report_crash(self, exc: Exception) -> int:
        log.error("unexpected failure", exc_info=exc)
        self._emit({"status": "error", **self.result_base, "error": f"{type(exc).__name__}: {exc}"})
        return 1

    @staticmethod
    def _emit(payload: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(payload, default=str) + "\n")
        sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s duckdb-silver: %(message)s",
    )
    return SilverCommand().execute(argv)
