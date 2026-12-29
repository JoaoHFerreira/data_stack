"""Asks the checkers of the repository about new files, before a person has to look at them.

`airflow/check_pipelines.py` reads a pipeline and its jobs with the code of the processors, and
`analytics/tools/check_tables.py` the description of a table. They run in a copy, as programs of their own.
`analytics/tools/check_metrics.py` reads the shared numbers of the repository itself, before one is asked.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from portal_server.catalog import read_catalog
from portal_server.connectors import FileChange

log = logging.getLogger("portal_server")

DOMAINS = "airflow/dags/domains/"
TABLES = "analytics/tables/"
SECONDS = 60
CANNOT_CHECK = "The files cannot be checked. The log of the portal says why."


def problems(copy: Path, files: Sequence[FileChange], before: Sequence[str]) -> list[str]:
    """Writes the files in the copy. `before`: what was wrong with its catalog without them."""
    for file in files:
        path = copy / file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file.content)
    paths = [file.path for file in files]
    found = [*_pipelines(copy, paths), *_tables(copy, paths)]
    # A mistake that a checker names is the same one here.
    return found or [each for each in read_catalog(copy)["problems"] if each not in before]


def _pipelines(copy: Path, paths: Sequence[str]) -> list[str]:
    chosen = [path for path in paths if path.startswith(DOMAINS) and path.endswith(".yaml")]
    if not chosen:
        return []
    report = _ask(copy, ["airflow/check_pipelines.py", "--json", *chosen])
    if report is None:
        return [CANNOT_CHECK]
    return [
        _sentence(each["file"], each["task"], each["place"], each["message"]) for each in report["mistakes"]
    ]


def _tables(copy: Path, paths: Sequence[str]) -> list[str]:
    chosen = {path.removeprefix(TABLES) for path in paths if path.startswith(TABLES)}
    if not chosen:
        return []
    report = _ask(copy, ["analytics/tools/check_tables.py", "--json"])
    if report is None:
        return [CANNOT_CHECK]
    mistakes = [each for each in report["mistakes"] if each["file"] in chosen]
    return [_sentence(each["file"], each["column"], None, each["message"]) for each in mistakes]


def metric_mistakes(root: Path) -> dict[str, list[str]] | None:
    """What is wrong with each file of analytics/metrics, such as `shop/orders.yaml`. None: not known."""
    report = _ask(root, ["analytics/tools/check_metrics.py", "--json"])
    if report is None:
        return None
    found: dict[str, list[str]] = {}
    for each in report["mistakes"]:
        found.setdefault(each["file"], []).append(each["message"])
    return found


def _sentence(*parts: str | None) -> str:
    return ": ".join(part for part in parts if part)


def _ask(copy: Path, command: Sequence[str]) -> dict[str, Any] | None:
    # Not the settings of the portal: they hold its passwords.
    kept = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR") if key in os.environ}
    environment = {**kept, "PYTHONPATH": "analytics/jobs", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run(
            [sys.executable, *command],
            check=False,  # 1 means that it found a mistake
            cwd=copy,
            env=environment,
            capture_output=True,
            text=True,
            timeout=SECONDS,
        )
        report = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        why = done.stderr.strip()[-1000:] if isinstance(error, json.JSONDecodeError) else ""
        log.warning("%s: %s %s", command[0], type(error).__name__, why)
        return None
    return report if isinstance(report, dict) else None
