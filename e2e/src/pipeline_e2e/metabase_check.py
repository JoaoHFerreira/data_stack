"""Ask the dashboard what a person sees on it, and compare the answer with the source rows.

The question goes the whole way: Metabase, its connection, Trino, the registered table, the gold file.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any

import requests

from pipeline_e2e.lake_check import SourceDatabases
from pipeline_e2e.trino_check import Totals, expected_totals

DASHBOARD = "Sales and deliveries"
TIMEOUT_SECONDS = 120
CENT = Decimal("0.01")


class Dashboard:
    """The dashboard, read through Metabase's API as the administrator."""

    def __init__(self, environment: Mapping[str, str]) -> None:
        self._url = f"http://127.0.0.1:{environment['METABASE_PORT']}"
        self._http = requests.Session()
        login = {"username": environment["METABASE_EMAIL"], "password": environment["METABASE_PASSWORD"]}
        self._http.headers["X-Metabase-Session"] = self.call("POST", "/api/session", login)["id"]
        found = self.call("GET", f"/api/search?models=dashboard&q={DASHBOARD}")["data"]
        self.id: int = next(item["id"] for item in found if item["name"] == DASHBOARD)
        self._path = f"/api/dashboard/{self.id}"
        content = self.call("GET", self._path)
        self.collection: int = content["collection_id"]
        self._filter = content["parameters"][0]["id"]
        self._cards = {card["card"]["name"]: card for card in content["dashcards"]}

    def call(self, method: str, path: str, body: Any = None) -> Any:
        answer = self._http.request(method, self._url + path, json=body, timeout=TIMEOUT_SECONDS)
        answer.raise_for_status()
        return answer.json()

    @property
    def link(self) -> str:
        return f"{self._url}/dashboard/{self.id}"

    def number(self, card: str, currency: str) -> Decimal:
        """The single number of a card, with the currency chosen in the filter."""
        placed = self._cards[card]
        chosen = [
            {"id": self._filter, "value": [currency], "target": mapping["target"]}
            for mapping in placed["parameter_mappings"]
        ]
        path = f"{self._path}/dashcard/{placed['id']}/card/{placed['card_id']}/query"
        ((value,),) = self.call("POST", path, {"parameters": chosen})["data"]["rows"]
        return Decimal(str(value)).quantize(CENT)


def wrong_numbers(expected: Totals, dashboard: Dashboard) -> Iterator[str]:
    for currency, (orders, amount) in sorted(expected.items()):
        for card, wanted in (("Orders", Decimal(orders)), ("Net sales", amount)):
            shown = dashboard.number(card, currency)
            if shown != wanted:
                yield f"{card} in {currency}: expected {wanted}, the dashboard shows {shown}"


def check_metabase() -> bool:
    """Print what is wrong, or the numbers; True when the dashboard shows what the sources say."""
    expected = expected_totals(SourceDatabases(os.environ))
    if not expected:
        print("metabase: the source has no sales, so nothing was tested")
        return False
    problems = list(wrong_numbers(expected, Dashboard(os.environ)))
    for problem in problems:
        print(f"metabase: {problem}")
    if not problems:
        print(f"metabase: ok, orders and net sales of {', '.join(sorted(expected))}")
    return not problems
