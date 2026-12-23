"""``duckdb-gold --job FILE | --job-json TEXT``: exit 0/1/2, logs on stderr, JSON result line."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import sys
from typing import Any

from . import __version__
from .errors import GoldError, InvalidJobError, QualityGateError
from .pipeline import ENGINE, Pipeline
from .spec import load_raw, parse_job

log = logging.getLogger("duckdb-gold")


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise InvalidJobError(message)


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


def _iso_utc(value: _dt.datetime) -> str:
    return value.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_argument_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="duckdb-gold", description="Gold tables with DuckDB (GOLD_JOB_SPEC.md v1)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--job", help="job file (YAML or JSON)")
    group.add_argument("--job-json", help="job as a JSON string")
    parser.add_argument("--version", action="version", version=f"duckdb-gold {__version__}")
    return parser


class GoldCommand:
    """One CLI invocation: run the job and print exactly one JSON result line."""

    def __init__(self) -> None:
        self.started = _utc_now()
        self.result_base: dict[str, Any] = {"engine": ENGINE, "layer": "gold"}
        self.pipeline: Pipeline | None = None

    def execute(self, argv: list[str] | None) -> int:
        try:
            report = self._run_job(argv)
        except QualityGateError as exc:
            return self._report_failure(exc, exc.report)
        except GoldError as exc:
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
        job = parse_job(load_raw(args.job, args.job_json))
        self.result_base["target"] = job.target.uri
        log.info("%s -> %s", ", ".join(job.inputs), job.target.uri)
        self.pipeline = Pipeline(job, self.started)
        return self.pipeline.run()

    def _timestamps(self) -> dict[str, str]:
        return {"started_at": _iso_utc(self.started), "finished_at": _iso_utc(_utc_now())}

    def _report_failure(self, exc: GoldError, report: dict[str, Any]) -> int:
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
        format="%(asctime)s %(levelname)s duckdb-gold: %(message)s",
    )
    return GoldCommand().execute(argv)
