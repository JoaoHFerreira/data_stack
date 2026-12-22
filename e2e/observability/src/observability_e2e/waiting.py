"""Wait until a check finds no problem, and say what it is waiting for."""

from __future__ import annotations

import time
from collections.abc import Callable


class CheckError(AssertionError):
    """The cluster does not do what the test expects."""


def log(message: str) -> None:
    print(f"  {message}", flush=True)


class Waiting:
    """Says what a check waits for, each time that changes, and gives up after `timeout` seconds."""

    def __init__(self, what: str, timeout: float) -> None:
        self._what = what
        self._timeout = timeout
        self._started = time.monotonic()
        self._previous: str | None = None

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def report(self, problem: str) -> None:
        if self.elapsed > self._timeout:
            raise CheckError(f"{self._what}, after {self.elapsed:.0f}s: {problem}")
        if problem != self._previous:
            log(f"{self.elapsed:4.0f}s {problem}")
            self._previous = problem


def wait_until_fine(
    find_problem: Callable[[], str | None],
    what: str,
    timeout: float,
    hold: float = 0,
    poll_interval: float = 3,
) -> None:
    """Until `find_problem` returns None, and keeps doing so for `hold` seconds."""
    waiting = Waiting(what, timeout)
    fine_since: float | None = None
    while fine_since is None or time.monotonic() - fine_since < hold:
        problem = _problem_or_error(find_problem)
        if problem is not None:
            fine_since = None
            waiting.report(problem)
        elif fine_since is None:
            fine_since = time.monotonic()
        time.sleep(poll_interval)
    log(f"{what}: ok after {waiting.elapsed:.0f}s")


def _problem_or_error(find_problem: Callable[[], str | None]) -> str | None:
    """A program that is still starting does not answer yet: that is a problem, not the end of the test."""
    try:
        return find_problem()
    except OSError as error:
        return f"{type(error).__name__}: {error}"
