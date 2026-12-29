"""Give Metabase its connection to Trino, and the dashboards defined in Git.

    publish_dashboards.py dashboards.json metrics.json

dashboards.json holds the files of analytics/dashboards by path: {"commerce/sales_and_deliveries": {...}},
and metrics.json those of analytics/metrics: {"commerce/on_time_share": {...}}. In the SQL of a card,
`metric(on_time_share)` stands for the formula of that metric. The chart `metabase` makes both files and
runs this one as it is, so it uses the standard library only.

Everything made here is found again by its name and changed in place, so running it again is safe and
links keep working. It works in one collection, which it makes equal to Git: what is in that collection
and not in Git goes to Metabase's trash. Other collections are never touched.

Environment: METABASE_URL, METABASE_ADMIN_EMAIL, METABASE_ADMIN_PASSWORD, TRINO_HOST, TRINO_PORT.
Logs go to stderr, the result is one JSON line on stdout. Exit codes: 0 ok, 1 failed, 2 the files or
the environment are wrong and nothing was changed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SETTINGS = ("METABASE_URL", "METABASE_ADMIN_EMAIL", "METABASE_ADMIN_PASSWORD", "TRINO_HOST", "TRINO_PORT")
DATABASE = "Gold tables (Trino)"
COLLECTION = "From Git"
COLLECTION_NOTE = (
    "Made from analytics/dashboards at every deployment, which overwrites changes and removes "
    "anything else in this collection. Save your own questions in another one."
)
DASHBOARD_WIDTH = 24
START_TIMEOUT_SECONDS = 600
REQUEST_TIMEOUT_SECONDS = 120

METRIC = re.compile(r"\bmetric\(\s*(\w+)\s*\)")  # lineage/ finds them in the same way

log = logging.getLogger("publish_dashboards")
Json = dict[str, Any]


class DefinitionError(Exception):
    """The files or the settings are wrong."""


class MetabaseError(Exception):
    """Metabase refused a request or cannot be reached."""


class RefusedError(MetabaseError):
    """Metabase answered, with an error."""


def by_name(metrics: Mapping[str, Any]) -> dict[str, Json]:
    """The metrics by path -> by name, which is the last part of the path."""
    return {path.rsplit("/", 1)[-1]: metric for path, metric in metrics.items()}


def _reads_only(table: str, sql: str) -> bool:
    """Is this one SELECT from this one table, named once? A table read twice would double a total.

    There is no SQL parser in the image of this job, so whatever is not plainly right is refused.
    """
    text = re.sub(r"'[^']*'", "''", sql)
    # `TABLE x` reads a table without a SELECT.
    if re.search(r"(?i)--|/\*|\btable\b", text) or len(re.findall(r"(?i)\bselect\b", text)) != 1:
        return False
    # What is in brackets reads no table, as there is no second SELECT: EXTRACT(year FROM day).
    while (shorter := re.sub(r"\([^()]*\)", " ", text)) != text:
        text = shorter
    clauses = re.findall(r"(?is)\bfrom\b(.*?)(?=\b(?:where|group|having|order|limit)\b|$)", text)
    return [clause.strip() for clause in clauses] == [table]


def metric_mistakes(sql: str, metrics: Mapping[str, Json]) -> list[str]:
    """What is wrong with the metrics that a card names. Also asked by tools/check_metrics.py.

    That tool alone looks at the splits and the currency of the card: it has an SQL parser.
    """
    mistakes = []
    for name in dict.fromkeys(METRIC.findall(sql)):
        if name not in metrics:
            mistakes.append(f"there is no metric {name}")
            continue
        layer, domain, table = str(metrics[name]["table"]).split("/")
        if not _reads_only(f"{layer}_{domain}.{table}", sql):
            mistakes.append(
                f"metric {name} needs FROM {layer}_{domain}.{table} and nothing else: "
                "no other table, alias, subquery or comment"
            )
    if re.search(r"(?i)\bmetric\s*\(", METRIC.sub("", sql)):
        mistakes.append("a metric is written as metric(name)")
    return mistakes


def with_formulas(dashboards: Mapping[str, Any], metrics: Mapping[str, Any]) -> dict[str, Any]:
    """The dashboards with the formula in the place of each `metric(name)`."""
    known = by_name(metrics)
    filled = {}
    for path, dashboard in dashboards.items():
        try:
            cards = [_with_formula(card, known) for card in dashboard["cards"]]
        except (KeyError, TypeError, ValueError) as error:
            raise DefinitionError(f"{path}: {type(error).__name__} {error}") from error
        filled[path] = {**dashboard, "cards": cards}
    return filled


def _with_formula(card: Json, metrics: Mapping[str, Json]) -> Json:
    if mistakes := metric_mistakes(card["sql"], metrics):
        raise DefinitionError(f"{card['name']}: {mistakes[0]}")
    # In brackets, so that `1 - metric(x)` is right for every formula.
    formulas = {name: f"({metric['formula']})" for name, metric in metrics.items()}
    sql = METRIC.sub(lambda found: formulas[found[1]], card["sql"])
    return {**card, "sql": sql}


def check_dashboards(dashboards: Mapping[str, Any]) -> None:
    # An empty list would remove every dashboard: a missing file must not look like a decision.
    if not dashboards:
        raise DefinitionError("there are no dashboards")
    names: list[str] = []
    for path, dashboard in dashboards.items():
        try:
            names.append(_head(dashboard, 0)["name"])
            choice = _check_filter(dashboard["filter"])
            for card in dashboard["cards"]:
                names.append(card["name"])
                _check_card(card, choice)
        except (KeyError, TypeError) as error:
            raise DefinitionError(f"{path}: {type(error).__name__} {error}") from error
    if repeated := {name for name in names if names.count(name) > 1}:
        raise DefinitionError(f"names used twice: {sorted(repeated)}")


def _check_filter(dashboard_filter: Json) -> Json:
    if dashboard_filter["default"] not in dashboard_filter["values"]:
        raise DefinitionError(f"{dashboard_filter['name']}: the default is not one of the values")
    return _parameter(dashboard_filter)


def _check_card(card: Json, choice: Json) -> None:
    # Made here only to find a missing key before anything is changed.
    placed, _ = _placed(card, 0, choice, -1), _card(card, choice, 0, 0)
    inside = placed["col"] >= 0 and placed["col"] + placed["size_x"] <= DASHBOARD_WIDTH
    if not inside or placed["row"] < 0 or min(placed["size_x"], placed["size_y"]) < 1:
        raise DefinitionError(f"{card['name']}: does not fit in the dashboard")
    if unknown := set(_variables(card)) - {choice["slug"]}:
        raise DefinitionError(f"{card['name']}: no filter sets {sorted(unknown)}")


def _variables(card: Json) -> list[str]:
    return sorted(set(re.findall(r"\{\{\s*(\w+)\s*\}\}", card["sql"])))


class Metabase:
    """Metabase's HTTP API, as the administrator."""

    def __init__(self, url: str) -> None:
        self._url = url.rstrip("/")
        self._session = ""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        headers = {"Content-Type": "application/json"}
        if self._session:
            headers["X-Metabase-Session"] = self._session
        content = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._url + path, content, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                answer = response.read()
        except urllib.error.HTTPError as error:
            # The request is not repeated here: it can hold the password.
            raise RefusedError(f"{method} {path}: {error.code} {_reason(error.read())}") from error
        except OSError as error:
            raise MetabaseError(f"{method} {path}: {error}") from error
        return json.loads(answer) if answer else None

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while True:
            try:
                self.call("GET", "/api/health")
            except MetabaseError as error:
                if time.monotonic() > deadline:
                    raise MetabaseError(f"did not start in {START_TIMEOUT_SECONDS} s: {error}") from error
                time.sleep(3)
            else:
                return

    def log_in(self, email: str, password: str) -> bool:
        """True when this was the first start, so that the administrator was created."""
        properties = self.call("GET", "/api/session/properties")
        first_start = not properties["has-user-setup"]
        if first_start:
            user = {"email": email, "password": password, "first_name": "Data", "last_name": "Stack"}
            site = {"site_name": "Data stack", "allow_tracking": False}
            body = {
                "token": properties["setup-token"],
                "user": {**user, "site_name": "Data stack"},
                "prefs": site,
            }
            self._session = self.call("POST", "/api/setup", body)["id"]
        else:
            try:
                self._session = self.call("POST", "/api/session", {"username": email, "password": password})[
                    "id"
                ]
            except MetabaseError as error:
                raise MetabaseError(
                    f"cannot log in as {email}. Metabase was set up before with another administrator or "
                    f"password: put those in the Secret of the administrator. {error}"
                ) from error
        return first_start


def _reason(answer: bytes) -> str:
    """The message inside an error answer. A failed query comes with pages of Java around it."""
    text = answer.decode(errors="replace")
    with contextlib.suppress(ValueError, KeyError, TypeError):
        text = str(json.loads(text)["error"])
    return text[:500]


class Publisher:
    """Creates or changes one thing at a time; `actions` tells what was done with each."""

    def __init__(self, metabase: Metabase) -> None:
        self._metabase = metabase
        self.actions: dict[str, str] = {}

    def put(self, kind: str, existing: Mapping[str, int], body: Json) -> int:
        """Change the one with this name, or create it. Gives its id."""
        name = body["name"]
        if name in existing:
            self._metabase.call("PUT", f"/api/{kind}/{existing[name]}", body)
            self.actions[name] = "updated"
            return existing[name]
        self.actions[name] = "created"
        return int(self._metabase.call("POST", f"/api/{kind}", body)["id"])

    def connect(self, host: str, port: int) -> int:
        """The connection to Trino. Metabase tries it and refuses one that does not work."""
        databases = self._metabase.call("GET", "/api/database")["data"]
        details = {"host": host, "port": port, "catalog": "lake", "user": "metabase", "ssl": False}
        found = {item["name"]: item["id"] for item in databases}
        database = self.put("database", found, {"name": DATABASE, "engine": "starburst", "details": details})
        # Lists the tables, for people who make their own questions. The cards below do not need it.
        self._metabase.call("POST", f"/api/database/{database}/sync_schema")
        return database

    def collection(self) -> int:
        found = {
            item["name"]: item["id"]
            for item in self._metabase.call("GET", "/api/collection")
            if item["id"] != "root" and not item.get("archived")
        }
        return self.put("collection", found, {"name": COLLECTION, "description": COLLECTION_NOTE})

    def contents(self, collection: int, kind: str) -> dict[str, int]:
        items = self._metabase.call("GET", f"/api/collection/{collection}/items?models={kind}&limit=1000")
        return {item["name"]: item["id"] for item in items["data"]}

    def dashboard(self, definition: Json, database: int, collection: int) -> int:
        """The cards, then the dashboard that shows them."""
        cards = self.contents(collection, "card")
        choice = _parameter(definition["filter"])
        placed = [
            _placed(card, self.put("card", cards, _card(card, choice, database, collection)), choice, -index)
            for index, card in enumerate(definition["cards"], start=1)
        ]
        head = _head(definition, collection)
        dashboard = self.put("dashboard", self.contents(collection, "dashboard"), head)
        # The list replaces the cards of the dashboard. Negative ids mean new ones.
        body = {**head, "parameters": [choice], "dashcards": placed}
        self._metabase.call("PUT", f"/api/dashboard/{dashboard}", body)
        return dashboard

    def remove_others(self, collection: int, wanted: set[str]) -> None:
        for kind in ("dashboard", "card"):
            for name, number in self.contents(collection, kind).items():
                if name not in wanted:
                    self._metabase.call("PUT", f"/api/{kind}/{number}", {"archived": True})
                    self.actions[name] = "removed"

    def failing_cards(self, dashboard: int) -> Json:
        """The cards that give an error with the default filter, and the message."""
        failing = {}
        content = self._metabase.call("GET", f"/api/dashboard/{dashboard}")
        choice = content["parameters"][0]
        for placed in content["dashcards"]:
            path = f"/api/dashboard/{dashboard}/dashcard/{placed['id']}/card/{placed['card_id']}/query"
            chosen = [
                {"id": choice["id"], "value": choice["default"], "target": mapping["target"]}
                for mapping in placed["parameter_mappings"]
            ]
            # A query that fails: some versions answer 202 with the error inside, newer ones 400.
            try:
                answer = self._metabase.call("POST", path, {"parameters": chosen})
            except RefusedError as error:
                failing[placed["card"]["name"]] = str(error)
                continue
            if answer.get("status") != "completed":
                failing[placed["card"]["name"]] = str(answer.get("error"))
        return failing


def _head(dashboard: Json, collection: int) -> Json:
    return {
        "name": dashboard["name"],
        "description": dashboard["description"],
        "collection_id": collection,
    }


def _parameter(dashboard_filter: Json) -> Json:
    """The filter at the top of the dashboard: a list to choose one value from."""
    return {
        "id": _stable_id(dashboard_filter["variable"])[:8],
        "name": dashboard_filter["name"],
        "slug": dashboard_filter["variable"],
        "type": "string/=",
        "sectionId": "string",
        "isMultiSelect": False,
        "required": True,
        "default": [dashboard_filter["default"]],
        "values_query_type": "list",
        "values_source_type": "static-list",
        "values_source_config": {"values": dashboard_filter["values"]},
    }


def _stable_id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"data-stack/{name}"))


def _card(card: Json, choice: Json, database: int, collection: int) -> Json:
    tags = {
        variable: {
            "id": _stable_id(variable),
            "name": variable,
            "display-name": choice["name"],
            "type": "text",
            "required": True,
            "default": choice["default"][0],
        }
        for variable in _variables(card)
    }
    native = {"query": card["sql"], "template-tags": tags}
    return {
        "name": card["name"],
        "description": card["description"],
        "display": card["display"],
        "collection_id": collection,
        "dataset_query": {"type": "native", "database": database, "native": native},
        "visualization_settings": card.get("settings", {}),
    }


def _placed(card: Json, number: int, choice: Json, new_id: int) -> Json:
    place = card["position"]
    return {
        "id": new_id,
        "card_id": number,
        "row": place["row"],
        "col": place["col"],
        "size_x": place["width"],
        "size_y": place["height"],
        "visualization_settings": {},
        "parameter_mappings": [
            {
                "parameter_id": choice["id"],
                "card_id": number,
                "target": ["variable", ["template-tag", variable]],
            }
            for variable in _variables(card)
        ],
    }


def publish(
    dashboards: Mapping[str, Any], metrics: Mapping[str, Any], environment: Mapping[str, str]
) -> Json:
    dashboards = with_formulas(dashboards, metrics)
    check_dashboards(dashboards)
    if missing := [name for name in SETTINGS if not environment.get(name)]:
        raise DefinitionError(f"not set: {', '.join(missing)}")
    trino_host, trino_port = environment["TRINO_HOST"], int(environment["TRINO_PORT"])
    metabase = Metabase(environment["METABASE_URL"])
    metabase.wait_until_ready()
    first_start = metabase.log_in(environment["METABASE_ADMIN_EMAIL"], environment["METABASE_ADMIN_PASSWORD"])
    publisher = Publisher(metabase)
    database = publisher.connect(trino_host, trino_port)
    collection = publisher.collection()
    published = {
        name["name"]: publisher.dashboard(name, database, collection)
        for _, name in sorted(dashboards.items())
    }
    wanted = {card["name"] for dashboard in dashboards.values() for card in dashboard["cards"]}
    publisher.remove_others(collection, wanted | set(published))
    if first_start:
        # The page people see after the login. Only once: later it is the administrator's choice.
        home = {"custom-homepage": True, "custom-homepage-dashboard": next(iter(published.values()))}
        metabase.call("PUT", "/api/setting", home)
    failing: Json = {}
    for dashboard in published.values():
        failing |= publisher.failing_cards(dashboard)
    for name, problem in failing.items():
        # Not a failure: after a type changes, the files have the old one until the gold job runs.
        log.warning("card %s gives an error: %s", name, problem)
    return {"status": "ok", "dashboards": published, "actions": publisher.actions, "failing": failing}


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="publish_dashboards.py")
    parser.add_argument("dashboards", type=Path, help="JSON file with the dashboards by path")
    parser.add_argument("metrics", type=Path, help="JSON file with the metrics by path")
    arguments = parser.parse_args()
    try:
        dashboards = json.loads(arguments.dashboards.read_text())
        metrics = json.loads(arguments.metrics.read_text())
        result = publish(dashboards, metrics, os.environ)
    except (DefinitionError, OSError, ValueError) as error:
        result, code = {"status": "invalid", "error": str(error)}, 2
    except MetabaseError as error:
        result, code = {"status": "error", "error": str(error)}, 1
    else:
        code = 0
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
