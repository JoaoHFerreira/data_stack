"""The alerts that must arrive after something broke, and no others."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from observability_e2e.apis import Alertmanager
from observability_e2e.waiting import CheckError, log


@dataclass(frozen=True)
class ExpectedAlert:
    """The name of an alert, and the label that says what it is about."""

    name: str
    label: str
    value: str

    @classmethod
    def parse(cls, text: str) -> ExpectedAlert:
        """From NAME:LABEL=VALUE."""
        name, _, subject = text.partition(":")
        label, _, value = subject.partition("=")
        if not (name and label and value):
            raise ValueError(f"{text!r} is not NAME:LABEL=VALUE")
        return cls(name, label, value)

    def __str__(self) -> str:
        return f"{self.name}:{self.label}={self.value}"

    def matches(self, alert: dict[str, Any]) -> bool:
        labels = alert["labels"]
        return labels["alertname"] == self.name and labels.get(self.label) == self.value


class ArrivalCheck:
    """Compares what has arrived with what is expected, each time it is asked."""

    def __init__(self, expected: Iterable[ExpectedAlert], readers: Mapping[str, Alertmanager]) -> None:
        self._expected = tuple(expected)
        self._readers = readers  # where a person looks -> the API behind it
        self._seen: set[tuple[str, ExpectedAlert]] = set()

    def problem(self) -> str | None:
        """The alerts that are missing. One that is not expected ends the test: a real problem must not
        hide among false ones."""
        missing: list[str] = []
        for place, reader in self._readers.items():
            alerts = reader.alerts()
            self._refuse_unexpected(place, alerts)
            missing += self._missing(place, alerts)
        return "; ".join(missing) or None

    def _refuse_unexpected(self, place: str, alerts: list[dict[str, Any]]) -> None:
        for alert in alerts:
            if not any(expected.matches(alert) for expected in self._expected):
                raise CheckError(
                    f"{place} has an alert that nothing in this test explains: {alert['labels']}"
                )

    def _missing(self, place: str, alerts: list[dict[str, Any]]) -> list[str]:
        missing = []
        for expected in self._expected:
            alert = next((alert for alert in alerts if expected.matches(alert)), None)
            if alert is None:
                missing.append(f"{expected} is not in {place}")
            elif (place, expected) not in self._seen:
                self._seen.add((place, expected))
                self._check_text(alert)
                log(f"{expected} is in {place}: {alert['annotations']['summary']}")
        return missing

    @staticmethod
    def _check_text(alert: dict[str, Any]) -> None:
        """What a person reads. Prometheus puts the error of a template into its text."""
        annotations = alert["annotations"]
        if not annotations.get("summary") or "<error" in annotations["summary"]:
            raise CheckError(f"the summary of {alert['labels']} is {annotations.get('summary')!r}")
        if not annotations.get("runbook_url"):
            raise CheckError(f"{alert['labels']} has no link to the runbook")
