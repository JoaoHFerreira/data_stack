"""Finds passwords and keys that are written in a pipeline. What it finds never reaches a message."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from pipeline_check.findings import Problem

HIDDEN = "***"
MESSAGE = (
    "has a password or key written in the text. Keep it in a Kubernetes Secret, name that under `secrets:`, "
    "and change it now: Git does not forget."
)
_WORDS = (
    r"password|passwd|passphrase|(?<![a-z])pwd|(?<![a-z])secret|(?<![a-z])token|(?<![a-z])credentials?"
    r"|api_?key|private_?key|secret_?key|access_?key(?:_?id)?"
)
_SECRET_KEY = re.compile(rf"(?:{_WORDS})$", re.IGNORECASE)
_SECRET_ENV_KEY = re.compile(rf"(?:{_WORDS})_env$", re.IGNORECASE)
_VARIABLE_NAME = re.compile(r"[A-Za-z_]\w*")
# Where the pipeline format uses such a word for a name: `{secret: db-commerce, key: password, env: ...}`.
_NAMES_A_SECRET = re.compile(r"(?:^|\.)(?:secrets|env_from|volumes)\[\d+\]\.secret$")
# Blocks of a job whose keys are columns or tables.
_KEYS_ARE_COLUMNS = re.compile(r"^(?:transform\.\w+|inputs)\.[^.]+$")
_FILLED_LATER = re.compile(r"\{\{.*\}\}|\$\{[^}]*\}|\$\(.*\)|\$\w+|<[^>]*>|\*+", re.DOTALL)
_IN_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]*:(?P<secret>[^/\s@'\"]+)@", re.IGNORECASE)
_ASSIGNED = re.compile(
    rf"(?:{_WORDS})=(?P<quote>['\"]?)(?P<secret>\{{\{{.*?\}}\}}|[^\s'\"&;,)]+)(?P=quote)", re.IGNORECASE
)
_IN_JSON = re.compile(rf"(?:{_WORDS})\"\s*:\s*\"(?P<secret>[^\"]+)\"", re.IGNORECASE)
_SHAPES = re.compile(
    r"(?P<secret>\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[^-]*(?:-----END [A-Z ]*-----)?))"
)
_OPTION = re.compile(rf"--?[\w-]*(?:{_WORDS.replace('_?', '[_-]?')})$", re.IGNORECASE)


class CredentialScan:
    """Looks through the settings of one file, and remembers what it found so that it can be hidden."""

    def __init__(self) -> None:
        self.found: set[str] = set()
        self._seen: list[Any] = []

    def problems(self, value: Any, place: str = "") -> Iterator[Problem]:
        """One problem per place. A YAML anchor that several tasks share is looked at once."""
        if isinstance(value, (dict, list)) and any(value is other for other in self._seen):
            return
        if isinstance(value, (dict, list)):
            self._seen.append(value)
        if isinstance(value, dict):
            yield from self._in_mapping(value, place)
        elif isinstance(value, list):
            yield from self._in_list(value, place)
        elif isinstance(value, str) and self._remember(secrets_in(value)):
            yield Problem(MESSAGE, place)

    def in_job(self, job: Any, text: str) -> Iterator[Problem]:
        """``job`` is None when the text cannot be read as one."""
        if job is not None:
            yield from self.problems(job)
        elif self._remember(secrets_in(text) + [match["secret"] for match in _IN_JSON.finditer(text)]):
            yield Problem(MESSAGE, "the job")

    def without_secrets(self, value: Any, place: str = "") -> Any:
        """A copy for the parsers: the key that held a password is gone, any other text has it hidden."""
        if isinstance(value, dict):
            return {
                key: self.without_secrets(item, _join(place, key))
                for key, item in value.items()
                if not _holds_secret(_join(place, key), key, item)
            }
        if isinstance(value, list):
            return [self.without_secrets(item, f"{place}[{index}]") for index, item in enumerate(value)]
        return self.hide(value) if isinstance(value, str) else value

    def hide(self, text: str) -> str:
        for secret in sorted(self.found, key=len, reverse=True):
            text = text.replace(secret, HIDDEN)
        return text

    def hide_in(self, problem: Problem) -> Problem:
        return replace(problem, message=self.hide(problem.message), place=self.hide(problem.place))

    def problems_in_text(self, text: str) -> Iterator[Problem]:
        """What the settings do not show, such as a comment."""
        for number, line in enumerate(text.splitlines(), 1):
            found = [secret for secret in secrets_in(line) if secret not in self.found]
            if self._remember(found):
                yield Problem(MESSAGE, f"line {number}")

    def _in_mapping(self, value: dict[Any, Any], place: str) -> Iterator[Problem]:
        named = value.get("name")
        if isinstance(named, str) and _holds_secret(
            named, named, value.get("value")
        ):  # an env var of Kubernetes
            self._remember([value["value"]])
            yield Problem(MESSAGE, _join(place, named))
            return
        for key, item in value.items():
            where = _join(place, key)
            if _holds_secret(where, key, item):
                self._remember([item])
                yield Problem(MESSAGE, where)
            else:
                yield from self.problems(item, where)

    def _in_list(self, value: list[Any], place: str) -> Iterator[Problem]:
        for index, item in enumerate(value):
            option = value[index - 1] if index else None
            if option == "--job-json":
                continue  # `in_job` says where in the job
            if isinstance(option, str) and _OPTION.fullmatch(option) and _is_literal(item):
                self._remember([item])
                yield Problem(MESSAGE, f"{place} {option}")
            else:
                yield from self.problems(item, f"{place}[{index}]")

    def _remember(self, secrets: list[Any]) -> bool:
        self.found.update(str(secret) for secret in secrets)
        return bool(secrets)


def secrets_in(text: str) -> list[str]:
    """In connection strings, ``password=...`` and keys that can be known by their shape."""
    found = [match["secret"] for pattern in (_IN_URL, _ASSIGNED, _SHAPES) for match in pattern.finditer(text)]
    return [secret for secret in found if _is_literal(secret)]


def _holds_secret(place: str, key: Any, value: Any) -> bool:
    if not _is_literal(value) or _NAMES_A_SECRET.search(place) or _KEYS_ARE_COLUMNS.match(place):
        return False
    if _SECRET_ENV_KEY.search(str(key)):
        return not _VARIABLE_NAME.fullmatch(str(value))
    return bool(_SECRET_KEY.search(str(key)))


def _is_literal(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return False
    text = str(value).strip()
    return bool(text) and not _FILLED_LATER.fullmatch(text)


def _join(place: str, key: Any) -> str:
    return f"{place}.{key}" if place else str(key)
