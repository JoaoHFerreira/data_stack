"""What the check says: mistakes, and what it did not look at."""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Problem:
    """``place`` is where in the task or in its job; the message says what is wrong there."""

    message: str
    place: str = ""
    suggestion: str | None = None


@dataclass(frozen=True)
class Finding:
    """One line of the output."""

    file: str
    task: str | None
    problem: Problem

    def __str__(self) -> str:
        task = f", task {self.task}" if self.task else ""
        text = " ".join(filter(None, (self.problem.place, self.problem.message)))
        return f"{self.file}{task}: {' '.join(text.split())}"

    def as_dict(self) -> dict[str, str | None]:
        """For ``--json``: always the same keys."""
        return {
            "file": self.file,
            "task": self.task,
            "place": self.problem.place or None,
            "message": self.problem.message,
            "suggestion": self.problem.suggestion,
        }


def nearest(name: object, known: Iterable[str]) -> str | None:
    """The known name that somebody probably meant."""
    return next(iter(difflib.get_close_matches(str(name), list(known), n=1)), None)


def unknown_name(place: str, name: object, known: Iterable[str]) -> Problem:
    """``<place> "overwite" is not known. Use overwrite or append.``, the nearest name first."""
    near = nearest(name, known := list(known))
    known.sort(key=lambda other: other != near)
    names = " or ".join(filter(None, (", ".join(known[:-1]), *known[-1:])))
    return Problem(f'"{name}" is not known. Use {names}.', place, near)
