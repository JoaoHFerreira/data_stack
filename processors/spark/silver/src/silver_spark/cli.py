"""``spark-silver --job FILE | --job-json TEXT``: exit 0/1/2, logs on stderr, JSON result line."""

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
from .session import build_session
from .spec import load_raw, parse_job

log = logging.getLogger("spark-silver")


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


def main(argv: list[str] | None = None, stop_session: bool = True) -> int:
    """Run one job. ``stop_session=False`` keeps the SparkSession (tests share one JVM)."""
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s spark-silver: %(message)s",
    )
    logging.getLogger("py4j").setLevel(logging.WARNING)
    started = _now()
    base: dict[str, Any] = {"engine": ENGINE, "layer": "silver"}
    parser = _Parser(prog="spark-silver", description="Silver curation with Spark (SILVER_JOB_SPEC.md v1)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--job", help="job file (YAML or JSON)")
    group.add_argument("--job-json", help="job as a JSON string")
    parser.add_argument("--version", action="version", version=f"spark-silver {__version__}")
    pipeline = None
    spark = None
    try:
        args = parser.parse_args(argv)
        job = parse_job(load_raw(args.job, args.job_json), ENGINE, OPTIONS)
        base["mode"] = job.target.mode
        run_id = str(uuid.uuid4())
        log.info("run %s: %s -> %s (%s)", run_id, job.source.location.uri, job.target.location.uri, job.target.mode)
        spark = build_session(job)
        pipeline = Pipeline(job, run_id, started, spark)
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
        if spark is not None and stop_session:
            spark.stop()
