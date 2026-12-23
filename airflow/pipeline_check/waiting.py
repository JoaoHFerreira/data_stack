"""Checks what a pipeline waits for (`schedule: {tables: [...]}`) against what the other pipelines write."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

import yaml
from dag_factory.config import ConfigError, discover, load_pipeline
from dag_factory.tables import written_table

from pipeline_check.findings import Finding, Problem, nearest
from pipeline_check.pipeline import short_name
from pipeline_check.repository import Repository

PLACE = "schedule.tables"


class Waiting:
    """All pipelines, also when only one is checked: the others write its tables."""

    def __init__(self, repository: Repository) -> None:
        self._repository = repository
        self._waits: dict[Path, tuple[str, ...]] = {}
        self._writers: dict[str, set[Path]] = {}
        for path in discover(repository.domains):
            self._waits[path] = _waits_for(path)
            for table in _written(path):
                self._writers.setdefault(table, set()).add(path)

    def mistakes(self, chosen: list[Path]) -> Iterator[Finding]:
        for path in chosen:
            for problem in self._problems(path):
                yield Finding(short_name(path), None, problem)

    def _problems(self, path: Path) -> Iterator[Problem]:
        for table in self._waits[path]:
            if table not in self._writers:
                yield self._not_written(path, table)
        if circle := self._circle(path):
            names = ", which waits for ".join(short_name(other) for other in circle)
            yield Problem(f"makes a circle, so none of them ever starts: {names}.", PLACE)

    def _not_written(self, path: Path, table: str) -> Problem:
        if table in self._repository.live_tables:
            message = (
                "is a live table: it follows a database and is never finished, so nothing can wait for it."
            )
            return Problem(f'"{table}" {message}', PLACE)
        # Without the layer, which would make any two tables look alike, and without its own tables.
        others = {
            name.partition("/")[2]: name for name, writers in self._writers.items() if writers != {path}
        }
        near = others.get(nearest(table.partition("/")[2], others) or "")
        hint = f"Use {near}." if near else "The jobs of the pipelines name the tables they write."
        return Problem(f'no pipeline writes "{table}". {hint}', PLACE, near)

    def _circle(self, start: Path) -> list[Path]:
        """The shortest way from a pipeline back to itself, through what each one waits for."""
        ways = [[start]]
        seen: set[Path] = set()
        for way in ways:
            for writer in sorted(self._before(way[-1])):
                if writer == start:
                    return [*way, start]
                if writer not in seen:
                    seen.add(writer)
                    ways.append([*way, writer])
        return []

    def _before(self, path: Path) -> set[Path]:
        return {writer for table in self._waits[path] for writer in self._writers.get(table, ())}


def _waits_for(path: Path) -> tuple[str, ...]:
    """Empty when the DAG factory refuses the file: that is a mistake of its own."""
    try:
        return load_pipeline(path).waits_for
    except ConfigError:
        return ()


def _written(path: Path) -> Iterator[str]:
    """Also of a file with a mistake, so that the pipelines that wait for its tables do not get one too."""
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return
    tasks = content.get("tasks") if isinstance(content, Mapping) else None
    for task in tasks if isinstance(tasks, list) else []:
        table = written_table(task.get("arguments")) if isinstance(task, Mapping) else None
        if table:
            yield table
