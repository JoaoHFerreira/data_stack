"""The nearest right name for a name that is not there. A suggestion is only said, never used."""

from __future__ import annotations

from collections.abc import Iterable
from difflib import SequenceMatcher

_NEAR = 0.8  # one or two letters wrong in a name of ordinary length
_AS_NEAR_AS_THE_BEST = 0.03


def near(name: str, candidates: Iterable[str], count: int = 1) -> tuple[str, ...]:
    """The candidates that are nearly ``name``, the nearest first. Capitals do not count."""
    scores = {found: likeness(name, found) for found in candidates if found != name}
    return nearest(scores, count)


def nearest(scores: dict[str, float], count: int) -> tuple[str, ...]:
    best = max(scores.values(), default=0.0)
    least = max(_NEAR, best - _AS_NEAR_AS_THE_BEST)
    ranked = sorted(scores, key=lambda found: (-scores[found], found))
    return tuple(found for found in ranked if scores[found] >= least)[:count]


def likeness(left: str, right: str) -> float:
    return SequenceMatcher(None, left.lower(), right.lower(), autojunk=False).ratio()


def did_you_mean(found: tuple[str, ...]) -> str:
    """The end of a message, empty without a suggestion."""
    if not found:
        return ""
    *first, last = found
    names = f"{', '.join(first)} or {last}" if first else last
    return f" Did you mean {names}?"
