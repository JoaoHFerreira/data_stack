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
from .errors import InvalidJob, QualityGateFailed, SilverError
from .pipeline import ENGINE, OPTIONS, Pipeline
from .spec import load_raw, parse_job

log = logging.getLogger("duckdb-silver")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise InvalidJob(message)


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _iso(value: _dt.datetime) -> str:
    return value.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, default=str) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s duckdb-silver: %(message)s",
    )
    started = _now()
    base: dict[str, Any] = {"engine": ENGINE, "layer": "silver"}
    parser = _Parser(prog="duckdb-silver", description="Silver curation with DuckDB (SILVER_JOB_SPEC.md v1)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--job", help="job file (YAML or JSON)")
    group.add_argument("--job-json", help="job as a JSON string")
    parser.add_argument("--version", action="version", version=f"duckdb-silver {__version__}")
    pipeline = None
    try:
        args = parser.parse_args(argv)
        job = parse_job(load_raw(args.job, args.job_json), ENGINE, OPTIONS)
        base["mode"] = job.target.mode
        run_id = str(uuid.uuid4())
        log.info("run %s: %s -> %s (%s)", run_id, job.source.location.uri, job.target.location.uri, job.target.mode)
        pipeline = Pipeline(job, run_id, started)
        report = pipeline.run()
        _emit({"status": "ok", **base, **report, "started_at": _iso(started), "finished_at": _iso(_now())})
        return 0
    except QualityGateFailed as exc:
        log.error("%s", exc)
        _emit({"status": exc.status, **base, "error": str(exc), **exc.report})
        return exc.exit_code
    except SilverError as exc:
        log.error("%s", exc)
        _emit({"status": exc.status, **base, "error": str(exc)})
        return exc.exit_code
    except Exception as exc:
        log.exception("unexpected failure")
        _emit({"status": "error", **base, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        if pipeline is not None:
            pipeline.close()
