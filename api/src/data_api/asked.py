"""The address of a question, as the `Recipe` that the portal asks with. Only what the API's file names."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import parse_qsl

from portal_server.api_checks import WORDS, Api, Version
from portal_server.questions import Recipe

LONGEST = 200
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
PERIODS = ("day", "week", "month")


class AskedError(Exception):
    """The question is wrong. The message says what, with the names that are allowed."""


@dataclass(frozen=True)
class Asked:
    recipe: Recipe
    splits: tuple[str, ...]
    periods: tuple[str | None, ...]
    """For each split: `month` for a date by month, None for a name."""
    numbers: tuple[str, ...]


class Address:
    def __init__(self, api: Api, version: Version, query: str) -> None:
        self._api, self._version = api, version
        self._given = self._parameters(query)

    def asked(self) -> Asked:
        numbers = self._list("numbers", self._version.numbers)
        if not numbers:
            raise AskedError(f"numbers is missing: {', '.join(self._version.numbers)}")
        splits = [self._split(text) for text in _parts(self._given.get("split"))]
        _once([name for name, _ in splits], "split")
        measures = [{"operation": "shared", "column": self._reference(name)} for name in numbers]
        groups = [
            {"column": self._reference(name), **({"by": period} if period else {})} for name, period in splits
        ]
        recipe = {
            "base": self._api.table.id,
            "measures": measures,
            "groups": groups,
            "filters": [*self._names(), *self._days()],
        }
        names, periods = tuple(name for name, _ in splits), tuple(period for _, period in splits)
        return Asked(Recipe.model_validate(recipe), names, periods, tuple(numbers))

    def _parameters(self, query: str) -> dict[str, str]:
        given = parse_qsl(query, keep_blank_values=True)
        _once([name for name, _ in given], "the address")
        date_name = self._date_name
        names = [name for name in self._version.split_by if name != date_name]
        allowed = [word for word in WORDS if date_name or word not in ("from", "to")] + names
        for name, value in given:
            if name not in allowed:
                raise AskedError(f"{_shown(name)} is not known here. Allowed: {', '.join(allowed)}")
            if not value or len(value) > LONGEST or not value.isprintable():
                raise AskedError(f"{name} needs a value of 1 to {LONGEST} characters")
        return dict(given)

    @property
    def _date_name(self) -> str | None:
        splits = self._api.table.splits
        return next((name for name in self._version.split_by if splits[name] == "date"), None)

    def _list(self, word: str, allowed: tuple[str, ...]) -> list[str]:
        names = _parts(self._given.get(word))
        for name in names:
            if name not in allowed:
                raise AskedError(f"{word}: {_shown(name)} is not known. Allowed: {', '.join(allowed)}")
        _once(names, word)
        return names

    def _split(self, text: str) -> tuple[str, str | None]:
        name, colon, period = text.partition(":")
        if name not in self._version.split_by:
            raise AskedError(
                f"split: {_shown(name)} is not known. Allowed: {', '.join(self._version.split_by)}"
            )
        if name != self._date_name:
            if colon:
                raise AskedError(f"split: {name} is not a date, so it has no {_shown(period)}")
            return name, None
        if colon and period not in PERIODS:
            raise AskedError(f"split: {_shown(period)} is not known. Allowed: {', '.join(PERIODS)}")
        return name, period or PERIODS[0]

    def _names(self) -> list[dict[str, Any]]:
        return [self._filter(name, "is", value) for name, value in self._given.items() if name not in WORDS]

    def _days(self) -> list[dict[str, Any]]:
        days = {word: _day(word, self._given[word]) for word in ("from", "to") if word in self._given}
        if len(days) == len(("from", "to")) and days["from"] > days["to"]:
            raise AskedError("from is after to")
        signs = {"from": "at least", "to": "at most"}
        return [self._filter(self._date_name or "", signs[word], day) for word, day in days.items()]

    def _filter(self, name: str, sign: str, value: str) -> dict[str, Any]:
        return {"column": self._reference(name), "is": sign, "value": value}

    def _reference(self, name: str) -> str:
        return f"{self._api.table.id}.{name}"


def _parts(text: str | None) -> list[str]:
    return text.split(",") if text else []


def _once(names: list[str], where: str) -> None:
    if twice := [name for name, times in Counter(names).items() if times > 1]:
        raise AskedError(f"{_shown(twice[0])} is twice in {where}")


def _day(word: str, value: str) -> str:
    try:
        if DAY.fullmatch(value):
            return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    raise AskedError(f"{word}: write the date as year-month-day, such as 2026-05-31")


def _shown(text: str) -> str:
    """What somebody wrote, back to them: short, and in quotes."""
    return repr(text[:40])
