"""The chart's view of this folder, for the tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ANALYTICS = Path(__file__).resolve().parents[1]
CHARTS = ANALYTICS.parent / "k8s/charts"


def git_definitions() -> dict[str, Any]:
    """The definitions by path, as the chart `trino` passes them: no personal column, no live table."""
    tables = ANALYTICS / "tables"
    found = _by_path(tables, "gold/**/*.yaml") | _by_path(tables, "silver/**/*.yaml")
    return {
        path: table
        for path, table in found.items()
        if not table.get("live") and not any(column.get("personal") for column in table["columns"])
    }


def git_dashboards() -> dict[str, Any]:
    """The dashboards by path, as the chart `metabase` passes them to the job."""
    return _by_path(ANALYTICS / "dashboards", "**/*.yaml")


def git_metrics() -> dict[str, Any]:
    """The metrics by path, as the chart `metabase` passes them to the job."""
    return _by_path(ANALYTICS / "metrics", "**/*.yaml")


def _by_path(folder: Path, pattern: str) -> dict[str, Any]:
    return {
        path.relative_to(folder).with_suffix("").as_posix(): yaml.safe_load(path.read_text())
        for path in sorted(folder.glob(pattern))
    }


def definition(columns: dict[str, str], description: str = "A table") -> dict[str, Any]:
    """A definition with these columns: {name: type}."""
    return {
        "description": description,
        "owner": "data-team",
        "keys": [next(iter(columns))],
        "columns": [{"name": name, "type": kind, "description": name} for name, kind in columns.items()],
    }
