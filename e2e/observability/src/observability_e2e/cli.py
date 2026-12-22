"""Commands that scripts/kind-observability-e2e.sh runs outside the cluster."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import yaml

from observability_e2e.alerts import ArrivalCheck, ExpectedAlert
from observability_e2e.apis import Alertmanager, Grafana, JsonApi, Prometheus
from observability_e2e.chart import CHART, ChartExpectations, rules_of
from observability_e2e.health import dashboard_problem, noise, rule_problem, target_problem
from observability_e2e.rules import rule_differences
from observability_e2e.waiting import CheckError, wait_until_fine

# Longer than a round of scrapes and evaluations, so a flapping alert does not pass between two looks.
QUIET_SECONDS = 60


class ClusterCheck:
    """The three programs of the chart, at the addresses the script gives."""

    def __init__(self, arguments: argparse.Namespace) -> None:
        self._prometheus = Prometheus(JsonApi(os.environ["PROMETHEUS_URL"]))
        self._alertmanager = Alertmanager(JsonApi(os.environ["ALERTMANAGER_URL"]))
        self._grafana = Grafana(JsonApi(os.environ["GRAFANA_URL"], "admin", os.environ["GRAFANA_PASSWORD"]))
        self._expected = ChartExpectations.load()
        self._arguments = arguments
        self._timeout: float = arguments.timeout

    def healthy(self) -> None:
        """Everything is read, every rule and panel has data, and no alert fires."""
        expected_rules = len(rules_of(self._arguments.rules))
        self._wait_for_targets()
        wait_until_fine(
            lambda: rule_problem(self._prometheus, expected_rules), "rules and what they read", self._timeout
        )
        wait_until_fine(lambda: dashboard_problem(self._grafana, self._expected), "dashboards", self._timeout)
        self._wait_for_silence()

    def fires(self) -> None:
        """Exactly the given alerts reach Alertmanager, and the alert page of Grafana."""
        readers = {"Alertmanager": self._alertmanager, "Grafana": self._grafana.alertmanager()}
        check = ArrivalCheck(self._arguments.alerts, readers)
        wait_until_fine(check.problem, "the expected alerts and no others", self._timeout)

    def quiet(self) -> None:
        """Everything is read again and no alert is left."""
        self._wait_for_targets()
        self._wait_for_silence()

    def _wait_for_targets(self) -> None:
        wait_until_fine(lambda: target_problem(self._prometheus, self._expected), "targets", self._timeout)

    def _wait_for_silence(self) -> None:
        wait_until_fine(
            lambda: noise(self._prometheus, self._alertmanager), "no alert", self._timeout, QUIET_SECONDS
        )


def check_same_rules(arguments: argparse.Namespace) -> None:
    """The values of this test change how long the alerts wait, and nothing else."""
    windows = tuple(
        yaml.safe_load(file.read_text())["alerts"]["window"]
        for file in (CHART / "values.yaml", arguments.values)
    )
    default, shortened = rules_of(arguments.default), rules_of(arguments.shortened)
    if differences := rule_differences(default, shortened, (windows[0], windows[1])):
        raise CheckError(f"the values of the test change the rules: {'; '.join(differences)}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="observability-e2e", description=__doc__)
    commands = parser.add_subparsers(required=True)
    same_rules = commands.add_parser("same-rules", help="compare two rendered PrometheusRules")
    same_rules.add_argument("default", type=Path)
    same_rules.add_argument("shortened", type=Path)
    same_rules.add_argument("--values", type=Path, required=True, help="the values that shorten the waiting")
    same_rules.set_defaults(run=check_same_rules)
    for command in (ClusterCheck.healthy, ClusterCheck.fires, ClusterCheck.quiet):
        subparser = commands.add_parser(command.__name__, help=command.__doc__)
        subparser.add_argument("--timeout", type=float, default=300, help="seconds each check may take")
        subparser.set_defaults(run=lambda arguments, command=command: command(ClusterCheck(arguments)))
        if command is ClusterCheck.healthy:
            subparser.add_argument("--rules", type=Path, required=True, help="the rendered PrometheusRule")
        if command is ClusterCheck.fires:
            subparser.add_argument("alerts", nargs="+", type=ExpectedAlert.parse, metavar="NAME:LABEL=VALUE")
    return parser


def main() -> int:
    arguments = build_parser().parse_args()
    try:
        arguments.run(arguments)
    except CheckError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    return 0
