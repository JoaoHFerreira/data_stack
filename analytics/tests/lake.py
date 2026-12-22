"""The chart's view of this folder, for the tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ANALYTICS = Path(__file__).resolve().parents[1]
CHARTS = ANALYTICS.parent / "k8s/charts"


def git_definitions() -> dict[str, Any]:
    """The gold definitions by path, as the chart `trino` passes them to the job."""
    folder = ANALYTICS / "tables"
    return {
        path.relative_to(folder).with_suffix("").as_posix(): yaml.safe_load(path.read_text())
        for path in sorted((folder / "gold").rglob("*.yaml"))
    }


def definition(columns: dict[str, str], description: str = "A table") -> dict[str, Any]:
    """A definition with these columns: {name: type}."""
    return {
        "description": description,
        "owner": "data-team",
        "keys": [next(iter(columns))],
        "columns": [{"name": name, "type": kind, "description": name} for name, kind in columns.items()],
    }
