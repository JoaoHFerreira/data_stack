"""The part of the catalog that somebody may see.

It is built from the lists below, and nothing is taken out of the whole: a key that nobody put here stays
away, also when a tool adds a new one. What is left out is said, without a name and without a number, so that
nobody takes "used by no other table" for an answer.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from portal_server.access import Json, Rights, domain_of

TABLE = (
    *("id", "name", "title", "layer", "domain", "owner", "meaning", "system", "refresh", "schedule", "age"),
    *("path", "format", "madeBy", "described", "checks", "checksStored", "checksUnread", "numbers"),
    *("numbersUnread", "lake", "unread", "changesOnly", "badDays", "ranDays", "warnDays", "stoppedDays"),
    *("lastRun", "noResults", "lineage", "columnsUnknown", "ask", "noAsk", "watch", "step", "notBroughtIn"),
)
"""Copied as they are. The rest of a table is made below, because it can name another one."""
COLUMN = (
    *("name", "title", "type", "stored", "meaning", "key", "personal", "soundsPersonal", "masked", "missing"),
    *("how", "fromRun", "unknown", "generated", "seenByLineage"),
)
API = (
    *("id", "name", "file", "title", "meaning", "owner", "table", "path", "versions", "stopped", "example"),
    *("columns", "columnsUnknown"),
)
"""The rest of an API: `instead` can name another one."""
FOR_EVERYBODY = ("version", "terms", "owners")
"""They name no table."""
NOT_SHOWN = "this is about something that you may not see"
MADE_FROM_HIDDEN = "it is made from a table that you may not see"
ALSO_FROM_HIDDEN = "also made from a table that you may not see"
ROWS_FROM_HIDDEN = "a table that you may not see also decides it"
HIDDEN_CARD = {"name": "a dashboard that you may not see", "use": "unknown"}
HIDDEN_FILES = "Something that you may not see cannot be read either."
PLACES = (
    re.compile(r"airflow/dags/domains/(\w+)/"),
    re.compile(r"analytics/tables/\w+/(\w+)/"),
    re.compile(r"analytics/(?:dashboards|metrics|apis)/(\w+)/"),
)


def visible(catalog: Json, rights: Rights) -> Json:
    return catalog if rights.everything else _Part(catalog, rights).content()


class _Part:
    def __init__(self, catalog: Json, rights: Rights) -> None:
        self._catalog, self._rights = catalog, rights
        everything: Sequence[Json] = catalog["tables"]
        mine = rights.tables(everything)
        before = {table_id for table in mine for table_id in table["inputs"]}
        sources = [
            table
            for table in everything
            if not domain_of(table) and (rights.builds() or table["id"] in before)
        ]
        ids = {table["id"] for table in (*mine, *sources)}
        self._shown = [table for table in everything if table["id"] in ids]
        self._ids = ids
        hidden = [table for table in everything if table["id"] not in ids]
        self._used_by_hidden = {table_id for table in hidden for table_id in table["inputs"]}
        # A dashboard is shown when somebody may see every table that it reads.
        self._dashboards = {item["name"] for table in hidden for item in table.get("dashboards", [])}
        self._apis = [api for api in catalog.get("apis", []) if _reads_api(rights, api)]
        seen = {api["name"] for api in self._apis}
        self._names = _names(hidden, [api for api in catalog.get("apis", []) if api["name"] not in seen])

    def content(self) -> Json:
        parts: Mapping[str, Callable[[], Any]] = {
            "connections": self._connections,
            "tables": lambda: [self._table(table) for table in self._shown],
            "domains": lambda: [name for name in self._catalog["domains"] if self._rights.reads(name)],
            "problems": self._problems,
            "apis": lambda: [self._api(api) for api in self._apis],
            "pipelines": self._pipelines,
            "monitoring": self._monitoring,
            "proposals": self._proposals,
        }
        if self._rights.builds():
            parts = {**parts, **{key: self._as_it_is(key) for key in ("databases", "sourceTables")}}
        parts = {**parts, **{key: self._as_it_is(key) for key in FOR_EVERYBODY}}
        if self._rights.reads_all():
            whole = ("problems", "pipelines", "monitoring", "proposals")
            parts = {**parts, **{key: self._as_it_is(key) for key in whole}}
        found: Json = _without(
            self._names, {key: make() for key, make in parts.items() if key in self._catalog}
        )
        return found

    def _as_it_is(self, key: str) -> Callable[[], Any]:
        return lambda: self._catalog[key]

    def _connections(self) -> list[Json]:
        """Why a tool is away can name a database, and those are for a builder."""
        return [
            {**one, "why": "It cannot be read now."}
            if one["kind"] == "oltp" and "why" in one and not self._rights.builds()
            else one
            for one in self._catalog["connections"]
        ]

    # -------------------------------------------------------------- one table
    def _table(self, table: Json) -> Json:
        inputs = [table_id for table_id in table["inputs"] if table_id in self._ids]
        from_hidden = len(inputs) < len(table["inputs"])
        dashboards = table.get("dashboards", [])
        shown = [item for item in dashboards if item["name"] not in self._dashboards]
        news: Json = {
            **{key: table[key] for key in TABLE if key in table},
            "inputs": inputs,
            "dashboards": shown,
            "columns": [self._column(column) for column in table["columns"]],
            **self._rows(table),
        }
        if from_hidden:
            news["alsoFrom"] = True
        elif "sql" in table:
            news["sql"] = table["sql"]
        if table["id"] in self._used_by_hidden or len(shown) < len(dashboards):
            news["alsoUsedBy"] = True
        return news

    def _column(self, column: Json) -> Json:
        news = {key: column[key] for key in COLUMN if key in column}
        news["from"] = self._refs(column["from"])
        if len(news["from"]) < len(column["from"]):
            if news["from"]:
                news["how"] = "; ".join(filter(None, (column.get("how"), ALSO_FROM_HIDDEN)))
            else:
                news["unknown"] = MADE_FROM_HIDDEN
        if "cards" in column:
            cards = [card for card in column["cards"] if self._may_see(card)]
            news["cards"] = cards if len(cards) == len(column["cards"]) else [*cards, HIDDEN_CARD]
        return news

    def _rows(self, table: Json) -> Json:
        """Which columns decide the rows."""
        news: Json = {key: list(table[key]) for key in ("rowDeciders", "rowsUnknown") if key in table}
        if "rowDeciders" in news:
            seen = [one for one in news["rowDeciders"] if self._refs([one["column"]])]
            if len(seen) < len(news["rowDeciders"]):
                news["rowDeciders"] = seen
                news["rowsUnknown"] = [*news.get("rowsUnknown", []), ROWS_FROM_HIDDEN]
        return news

    def _refs(self, refs: Sequence[str]) -> list[str]:
        """`<table id>.<column>`: an id has no dot."""
        return [ref for ref in refs if ref.split(".", 1)[0] in self._ids]

    def _may_see(self, card: Json) -> bool:
        if "dashboard" in card:
            return card["dashboard"] not in self._dashboards
        # A dashboard that nobody can read: only its file is known.
        return self._is_mine(card["name"])

    # -------------------------------------------------------------- an API
    def _api(self, api: Json) -> Json:
        news = {key: api[key] for key in API if key in api}
        if "instead" in api:
            seen = any(other["name"] == api["instead"] for other in self._apis)
            news |= {"instead": api["instead"]} if seen else {"insteadHidden": True}
        return news

    # -------------------------------------------------------------- the rest of the page
    def _is_mine(self, text: str) -> bool:
        """Whether every file that it names is in a domain of this person, and at least one is."""
        domains = [name for place in PLACES for name in place.findall(text)]
        return bool(domains) and all(map(self._rights.reads, domains)) and not self._names.search(text)

    def _problems(self) -> list[str]:
        """The page has to say that something is missing, also when it cannot say what."""
        mine = [problem for problem in self._catalog["problems"] if self._is_mine(problem)]
        return mine if len(mine) == len(self._catalog["problems"]) else [*mine, HIDDEN_FILES]

    def _pipelines(self) -> list[Json]:
        steps: dict[str, set[str]] = {}
        for table in self._shown:
            if by := table.get("madeBy"):
                steps.setdefault(by["pipeline"], set()).add(by.get("task", ""))
        return [_pipeline(one, steps[one["id"]]) for one in self._catalog["pipelines"] if one["id"] in steps]

    def _monitoring(self) -> Json:
        alerts = [
            alert
            for alert in self._catalog["monitoring"]["alerts"]
            if alert["tables"] and self._ids.issuperset(alert["tables"])
        ]
        return {"alerts": alerts, "unknown": [], "onlyYours": True}

    def _proposals(self) -> list[Json]:
        return [
            one
            for one in self._catalog["proposals"]
            if one["files"] and all(self._is_mine(file) for file in one["files"])
        ]


def _pipeline(pipeline: Json, steps: Collection[str]) -> Json:
    """Its other steps have the names of the tables that they make."""
    shown = {key: value for key, value in pipeline.items() if key not in ("failed", "retrying")}
    for key in ("failed", "retrying"):
        if names := [name for name in pipeline.get(key, []) if name in steps]:
            shown[key] = names
    return shown


def without_hidden_names(texts: Sequence[str], catalog: Json, rights: Rights) -> list[str]:
    """Sentences about a request: a checker reads all files, and can name any table or API."""
    tables = catalog["tables"]
    seen = {table["id"] for table in rights.tables(tables)}
    names = _names(
        [table for table in tables if domain_of(table) and table["id"] not in seen],
        [api for api in catalog.get("apis", []) if not _reads_api(rights, api)],
    )
    return [_without(names, text) for text in texts]


def _reads_api(rights: Rights, api: Json) -> bool:
    """Whoever may see its table. That can be gone when the API has ended, so its domain decides."""
    return rights.reads(domain_of(api) or "")


def _without(names: re.Pattern[str], value: Any) -> Any:
    """A reason is free text: a tool can put the name of any table in it."""
    if isinstance(value, dict):
        return {key: _without(names, item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without(names, item) for item in value]
    return NOT_SHOWN if isinstance(value, str) and names.search(value) else value


def _names(tables: Sequence[Json], apis: Sequence[Json] = ()) -> re.Pattern[str]:
    """Every way to write one of these: its id, its place, and the name of a table in SQL."""
    names = []
    for api in apis:
        name = re.escape(api["name"])
        # Not every place with this name: `gold/shop/sales` is a table, and `shop/sales` an API.
        names += [re.escape(api["id"]), rf"(?:apis/|data/|(?<!/)){name}"]
    for table in tables:
        names.append(re.escape(table["id"]))
        if path := table.get("path"):
            layer, domain, name = path.split("/")
            names += [re.escape(path), re.escape(f"{layer}_{domain}.{name}")]
    written = "|".join(names) or r"(?!)"
    return re.compile(rf"(?<![\w-])(?:{written})(?![\w-])")
