"""quality-checks: every check of the project on the lake, its results stored, then the exit code.

Exit code 0: all checks were asked, and none found an error. 1: anything else, also a check without an answer.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
import uuid
from importlib.metadata import version
from pathlib import Path
from typing import Any

from quality_checks.project import DbtProject
from quality_checks.results import ResultStore
from quality_checks.verdicts import IncompleteProjectError, TableVerdict, read_verdicts

NEEDED = ("LAKE_SILVER_URI", "LAKE_QUALITY_URI")


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quality-checks", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=version("quality-checks"))
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="folder of dbt_project.yml")
    parser.add_argument("--run-id", default="", help="the same for each attempt of a run")
    options = parser.parse_args(arguments)
    if missing := [name for name in NEEDED if not os.environ.get(name)]:
        parser.error(f"missing in the environment: {', '.join(missing)}")

    started_at = dt.datetime.now(dt.UTC)
    store = ResultStore(
        f"{os.environ['LAKE_QUALITY_URI'].rstrip('/')}/live", options.run_id or str(uuid.uuid4()), started_at
    )
    with tempfile.TemporaryDirectory(prefix="quality-") as output:
        answer = DbtProject(options.project).run("test", Path(output))
        print(answer.text, end="", flush=True)
        try:
            verdicts = read_verdicts(
                answer.read("manifest.json"), answer.read("run_results.json").get("results", [])
            )
        except IncompleteProjectError as error:
            print(json.dumps({"status": "error", "error": str(error)}))
            return 1
    lines = [report(verdict, store) for verdict in verdicts]
    for line in lines:
        print(json.dumps(line))
    # dbt ends with 0 after a warning, so another code means a trouble that the lines may not show.
    good = answer.exit_code == 0 and all(line["status"] == "ok" for line in lines)
    return 0 if good else 1


def report(verdict: TableVerdict, store: ResultStore) -> dict[str, Any]:
    """Stores the verdict, and says so. Without a stored result there is no good end."""
    line: dict[str, Any] = {"target": verdict.target, "status": verdict.status, "quality": verdict.quality}
    if verdict.unanswered:
        return {**line, "error": f"no answer from: {', '.join(verdict.unanswered)}"}
    if verdict.error:
        line["error"] = verdict.error
    try:
        return {**line, "stored": store.write(verdict)}
    except Exception as error:  # noqa: BLE001 - the storage library raises many kinds, and each means the same here
        return {**line, "status": "error", "error": f"its result could not be stored: {error}"}


if __name__ == "__main__":
    sys.exit(main())
