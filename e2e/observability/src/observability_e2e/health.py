"""Checks of a platform where nothing is wrong. Each returns what is wrong, or None."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from observability_e2e.apis import Alertmanager, Grafana, Prometheus
from observability_e2e.chart import ChartExpectations, target_name

FOLDER = "Data stack"
SELECTORS = ("vectorSelector", "matrixSelector")


def target_problem(prometheus: Prometheus, expected: ChartExpectations) -> str | None:
    """Every target of the chart is there, answers, and no other is."""
    targets = [(target_name(target["labels"]), target) for target in prometheus.targets()]
    found = {name for name, _ in targets}
    problems = [f"no target {name}" for name in sorted(expected.targets - found)]
    problems += [f"unexpected target {name}" for name in sorted(found - expected.targets)]
    problems += [
        f"{name} is {target['health']}: {target['lastError'] or 'not read yet'}"
        for name, target in targets
        if target["health"] != "up"
    ]
    return "; ".join(problems) or None


def rule_problem(prometheus: Prometheus, expected_rules: int) -> str | None:
    """Prometheus evaluates every rule of the chart, and everything that a rule selects exists: a rule
    on a name or label that nobody sends looks healthy for ever."""
    rules = [rule for group in prometheus.rule_groups() for rule in group["rules"]]
    if len(rules) != expected_rules:
        return f"Prometheus has {len(rules)} alert rules, the chart {expected_rules}"
    problems = [
        f"{rule['name']} is {rule['health']}: {rule.get('lastError', 'not evaluated yet')}"
        for rule in rules
        if rule["health"] != "ok"
    ]
    selectors = {selector for rule in rules for selector in _selectors(prometheus.parse(rule["query"]))}
    problems += [f"no series {selector}" for selector in sorted(selectors) if not prometheus.query(selector)]
    return "; ".join(problems) or None


def _selectors(node: Any) -> Iterator[str]:
    """Every selector of a syntax tree, without its range and offset."""
    if isinstance(node, list):
        for item in node:
            yield from _selectors(item)
    elif isinstance(node, dict):
        if node.get("type") in SELECTORS:
            matchers = (f'{m["name"]}{m["type"]}"{m["value"]}"' for m in node["matchers"])
            yield f"{{{','.join(matchers)}}}"
        for value in node.values():
            yield from _selectors(value)


def dashboard_problem(grafana: Grafana, expected: ChartExpectations) -> str | None:
    """The dashboards are loaded, and every query of every panel returns numbers."""
    folders = grafana.dashboards()
    problems = [
        f"dashboard {uid} is in folder {folders.get(uid)!r}"
        for uid in sorted(expected.dashboards)
        if folders.get(uid) != FOLDER
    ]
    if problems:
        return "; ".join(problems)
    for uid in sorted(expected.dashboards):
        for panel in grafana.panels(uid):
            problems += [
                f"{uid}, panel '{panel['title']}': {text}" for text in _panel_problems(grafana, panel)
            ]
    return "; ".join(problems) or None


def _panel_problems(grafana: Grafana, panel: dict[str, Any]) -> list[str]:
    queries = panel.get("targets", [])
    if not queries:
        return ["has no query"]
    results = grafana.run_queries(queries)
    answers = [(query, results.get(query["refId"], {})) for query in queries]
    return [
        f"{answer.get('error', 'no data')} for {query['expr']}"
        for query, answer in answers
        if not _has_numbers(answer)
    ]


def _has_numbers(result: dict[str, Any]) -> bool:
    return any(
        value is not None
        for frame in result.get("frames", [])
        for field, column in zip(frame["schema"]["fields"], frame["data"]["values"], strict=False)
        if field["type"] == "number"
        for value in column
    )


def noise(prometheus: Prometheus, alertmanager: Alertmanager) -> str | None:
    """An alert that fires, or whose condition is true and that only waits for its time to pass."""
    problems = [
        f"{rule['name']} is {alert['state']} {alert['labels']}"
        for group in prometheus.rule_groups()
        for rule in group["rules"]
        for alert in rule["alerts"]
    ]
    problems += [f"Alertmanager still has {alert['labels']}" for alert in alertmanager.alerts()]
    return "; ".join(problems) or None
