"""The comparison of the dashboard with the sources, and that it asks for cards that exist."""

from decimal import Decimal

import yaml

from pipeline_e2e.metabase_check import DASHBOARD, wrong_numbers
from pipeline_e2e.pipeline import ROOT

EXPECTED = {"BRL": (4, Decimal("110.00")), "USD": (1, Decimal("7.50"))}


class FakeDashboard:
    def __init__(self, **changed):
        self.numbers = {
            "Orders": {"BRL": 4, "USD": 1},
            "Net sales": {"BRL": 110, "USD": Decimal("7.5")},
        } | changed

    def number(self, card, currency):
        return Decimal(self.numbers[card][currency])


def test_equal_numbers_are_right():
    assert list(wrong_numbers(EXPECTED, FakeDashboard())) == []


def test_a_wrong_number_names_the_card_and_the_currency():
    dashboard = FakeDashboard(**{"Net sales": {"BRL": 110, "USD": Decimal("7.51")}})
    problem = "Net sales in USD: expected 7.50, the dashboard shows 7.51"
    assert list(wrong_numbers(EXPECTED, dashboard)) == [problem]


def test_the_dashboard_in_git_has_these_cards():
    files = [yaml.safe_load(path.read_text()) for path in (ROOT / "analytics/dashboards").rglob("*.yaml")]
    cards = {card["name"] for file in files if file["name"] == DASHBOARD for card in file["cards"]}
    assert {"Orders", "Net sales"} <= cards
