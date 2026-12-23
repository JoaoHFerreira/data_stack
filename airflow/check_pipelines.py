"""Says what is wrong with a pipeline before a container does (airflow/README.md, "Checking a pipeline").

    uv run airflow/check_pipelines.py [--json] [FILE ...]     without FILE: every pipeline of every domain

Exit codes: 0 no mistake, 1 at least one, 2 the check cannot run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

AIRFLOW = Path(__file__).resolve().parent
sys.path[:0] = [str(AIRFLOW), str(AIRFLOW / "dags")]

from dag_factory.config import discover  # noqa: E402
from pipeline_check.findings import Finding  # noqa: E402
from pipeline_check.jobs import forget_aws_settings  # noqa: E402
from pipeline_check.pipeline import PipelineCheck, check_defaults, clashes  # noqa: E402
from pipeline_check.repository import Repository, SetupError  # noqa: E402
from pipeline_check.waiting import Waiting  # noqa: E402


def main(argv: list[str] | None = None, repository: Repository | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("files", nargs="*", metavar="FILE", help="a pipeline; default: all")
    parser.add_argument("--json", action="store_true", help="the findings as one JSON object")
    options = parser.parse_args(argv)
    repository = repository or Repository(AIRFLOW.parent)
    forget_aws_settings()
    try:
        files = _chosen(options.files, list(discover(repository.domains)))
        mistakes, not_checked = _check(repository, files)
    except SetupError as exc:
        print(f"the check cannot run: {exc}", file=sys.stderr)
        return 2
    if options.json:
        print(_as_json(files, mistakes, not_checked))
    else:
        for finding in mistakes:
            print(finding)
        for finding in not_checked:
            print(f"not checked: {finding}")
        print(f"{len(files)} pipeline(s) checked, {len(mistakes)} mistake(s)")
    return 1 if mistakes else 0


def _chosen(names: list[str], pipelines: list[Path]) -> list[Path]:
    """A file may be given from the current folder, from airflow/ or from the root of the repository."""
    if not names:
        if not pipelines:
            raise SetupError("there is no pipeline in airflow/dags/domains")
        return pipelines
    chosen = []
    for name in names:
        places = [(folder / name).resolve() for folder in (Path.cwd(), AIRFLOW, AIRFLOW.parent)]
        path = next((place for place in places if place in pipelines), None)
        if path is None:
            raise SetupError(f"{name} is not a pipeline: give a file of airflow/dags/domains/<domain>/")
        chosen.append(path)
    return chosen


def _check(repository: Repository, files: list[Path]) -> tuple[list[Finding], list[Finding]]:
    checks = [PipelineCheck(repository, path).run() for path in files]
    mistakes = list(clashes(repository, files))
    for folder in dict.fromkeys(path.parent for path in files):
        mistakes += check_defaults(folder)
    mistakes += [finding for check in checks for finding in check.mistakes]
    mistakes += Waiting(repository).mistakes(files)
    return mistakes, [finding for check in checks for finding in check.not_checked]


def _as_json(files: list[Path], mistakes: list[Finding], not_checked: list[Finding]) -> str:
    report = {
        "ok": not mistakes,
        "pipelines": [f"{path.parent.name}/{path.name}" for path in files],
        "mistakes": [finding.as_dict() for finding in mistakes],
        "not_checked": [finding.as_dict() for finding in not_checked],
    }
    return json.dumps(report, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())
