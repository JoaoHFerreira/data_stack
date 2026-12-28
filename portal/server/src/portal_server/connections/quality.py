"""Quality results: what each check found, from the files that the silver and gold jobs keep in the lake.

    PORTAL_QUALITY_URI   the folder of the results, all layers; default <PORTAL_LAKE_URI>/quality

The endpoint and the key are the ones of the lake (connectors/object_store.py). The files have counts and rule
names only ("Stored results" in processors/SILVER_JOB_SPEC.md and GOLD_JOB_SPEC.md). Rejected rows are in
another folder, which the portal never reads. A day without a result is told apart from a day on which all
checks passed. A run that was stopped is told apart from both: a gold run without rows breaks no rule. The
checks on a live table run beside it, so they never stop it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow.fs as pafs
import pyarrow.parquet as pq

from portal_server.connections import Additions, AwayError, Json
from portal_server.connections.lake import DEADLINE
from portal_server.connectors.object_store import LAKE_ERRORS, Store, away
from portal_server.live_checks import jobs_with_checks
from portal_server.pipelines import dataset
from portal_server.words import ACTIONS, action_text, reason, rule_text

DAYS = 14
FILES = 3000
"""One file per run and table: enough for hourly runs of every table."""
CAST = "cast_failed:"
VERDICT = ["started_at", "target", "status", "rule", "action", "violations"]
COLUMNS = [*VERDICT, "rows_in", "rows_rejected", "rows_out"]
LAYERS = ("silver", "gold")
NO_RESULTS = "Nothing checks this table, so there are no results."
UNREAD = "The checks of this table could not be read, so its results are not shown."


class Quality:
    kind, title = "quality", "The results of the checks"

    def __init__(self, store: Store, folder: str, repository: Path):
        self.store, self.folder, self.repository = store, folder, repository

    def read(self, tables: Sequence[Json]) -> Additions:
        now = datetime.now(UTC)
        results = self._results(now)
        jobs = {job.target.id: job for job in jobs_with_checks(self.repository).found}
        news = {}
        for table in tables:
            if table["layer"] not in LAYERS:
                continue
            if not table["checksStored"]:
                news[table["id"]] = {"noResults": UNREAD if table.get("checksUnread") else NO_RESULTS}
            else:
                job, rows = jobs[table["id"]], results.get(table["path"], [])
                found = _news(job.rules, rows, now.date())
                news[table["id"]] = (
                    _beside(found, job.rules, rows, now.date()) if job.follows_changes else found
                )
        return Additions(news)

    def routes(self) -> None:
        return None

    def _results(self, now: datetime) -> dict[str, list[Json]]:
        """The rows of the result files of the last days, by table."""
        since = now - timedelta(days=DAYS + 1)
        try:
            self.store.check()
            files = [
                info.path
                for info in self.store.files(self.folder, recursive=True)
                if _is_result(info) and info.mtime >= since
            ]
            if len(files) > FILES:
                raise AwayError("There are too many results of checks to read them.")
            pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="quality")
            asked = [pool.submit(self._file, path) for path in files]
            done, open_ = wait(asked, timeout=DEADLINE)
            pool.shutdown(wait=False, cancel_futures=True)
            if open_:
                raise AwayError("The results of the checks did not arrive in time.")
            return _by_table(row for answer in done for row in answer.result())
        except LAKE_ERRORS as error:
            raise away(error) from None

    def _file(self, path: str) -> list[Json]:
        return pq.read_table(path, filesystem=self.store.fs, columns=COLUMNS, partitioning=None).to_pylist()


def _is_result(info: pafs.FileInfo) -> bool:
    """The folder also has the reports about new columns (`columns/`), which are not results of checks."""
    named = info.base_name.startswith("result-") and info.base_name.endswith(".parquet")
    return named and info.type == pafs.FileType.File


def _by_table(rows: Iterable[Json]) -> dict[str, list[Json]]:
    found: dict[str, list[Json]] = {}
    for row in rows:
        found.setdefault(_table_of(row["target"]), []).append(row)
    return found


def _table_of(target: str) -> str:
    """`silver/commerce/orders`, as `path` of a table; empty when the target is not one."""
    try:
        found = dataset(target)
    except ValueError:
        return ""
    return f"{found.layer}/{found.domain}/{found.name}"


def _named(rule: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """The names under which an engine reports this rule, each with the part of the rule it is about."""
    columns = rule.get("columns") or [rule.get("column")]
    if rule.get("name"):
        return [(rule["name"], rule)]
    if rule["type"] == "not_null":
        return [(f"not_null:{column}", {**rule, "columns": [column]}) for column in columns]
    listed = ",".join(map(str, columns))
    return [(f"{rule['type']}:{listed}", rule)]


def _checks(rules: Sequence[Mapping[str, Any]], found: Mapping[str, Json]) -> list[Json]:
    """One line per rule, named as the engines name its result. `found`: rule name -> row of the last run."""
    checks = []
    for rule in rules:
        for name, part in _named(rule):
            check = {"text": rule_text(part), "action": action_text(rule), **reason(rule)}
            checks.append(_with_result(check, found.get(name)))
    # A value that cannot be read as its type is shown only when there is one.
    for name, row in sorted(found.items()):
        if name.startswith(CAST) and row["violations"]:
            text = f"{name.removeprefix(CAST)}: can be read as its type"
            action = ACTIONS.get(row["action"], "If not, the value is left empty")
            checks.append(_with_result({"text": text, "action": action}, row))
    return checks


def _with_result(check: Json, row: Json | None) -> Json:
    if row is None:
        return check
    aside = row["action"] in ("quarantine", "drop")
    return {**check, "failed": row["violations"], "aside": aside}


def _why_stopped(rows: Sequence[Json]) -> str | None:
    """What stopped the run, from the gates of the job specs; None when its result does not show it."""
    if any(row["action"] == "fail" and row["violations"] for row in rows):
        return "check"
    one = rows[0]
    # Only a gold job has no rows_in, and without a broken rule it stops for an empty result alone.
    if one["rows_in"] is None:
        return "no rows" if one["rows_out"] == 0 else None
    # A silver job has one other gate: its limit of rejected rows.
    return "limit" if one["rows_rejected"] else None


def _days_ago(row: Json, today: date) -> int:
    started: datetime = row["started_at"]
    return (today - started.date()).days


def _news(rules: Sequence[Mapping[str, Any]], rows: Sequence[Json], today: date) -> Json:
    """What the page shows of one table: its last run, and each of the last days."""
    recent = [row for row in rows if _days_ago(row, today) < DAYS]
    ran = sorted({_days_ago(row, today) for row in recent})
    bad = sorted({_days_ago(row, today) for row in recent if row["status"] == "failed" or row["violations"]})
    stopped = sorted({_days_ago(row, today) for row in recent if row["status"] == "failed"})
    news: Json = {"ranDays": ran, "badDays": bad, "stoppedDays": stopped}
    if not recent:
        return {**news, "checks": _checks(rules, {})}
    last = max(row["started_at"] for row in recent)
    found = {row["rule"]: row for row in recent if row["started_at"] == last}
    one = next(iter(found.values()))
    news["checks"] = _checks(rules, found)
    news["lastRun"] = {
        "at": last.isoformat(),
        "rowsIn": one["rows_in"],
        "rejected": one["rows_rejected"],
        "rowsOut": one["rows_out"],
        "stopped": one["status"] == "failed",
    }
    if news["lastRun"]["stopped"] and (why := _why_stopped(list(found.values()))):
        news["lastRun"]["why"] = why
    return news


def _beside(news: Json, rules: Sequence[Mapping[str, Any]], rows: Sequence[Json], today: date) -> Json:
    """The same for checks that run beside a live table. `failed` means that they found an error, not
    that a run of the table was stopped, and they count no rows but the wrong ones. A
    warning is something to know, so its day is not a bad one."""
    errors = {_days_ago(row, today) for row in rows if row["status"] == "failed"}
    news["warnDays"] = [day for day in news["badDays"] if day not in errors]
    news["badDays"] = [day for day in news["badDays"] if day in errors]
    news["stoppedDays"] = []
    warnings = {rule_text(rule) for rule in rules if rule["action"] == "warn"}
    news["checks"] = [
        {**check, "warning": True} if check["text"] in warnings else check for check in news["checks"]
    ]
    if last := news.get("lastRun"):
        started = datetime.fromisoformat(last["at"])
        error = any(row["status"] == "failed" for row in rows if row["started_at"] == started)
        news["lastRun"] = {"at": last["at"], "beside": True, "stopped": False, "error": error}
    return news


def connect(settings: Mapping[str, str], repository: Path) -> Quality | None:
    if uri := settings.get("PORTAL_QUALITY_URI"):
        return Quality(Store(settings, uri), "", repository)
    lake = settings.get("PORTAL_LAKE_URI")
    return Quality(Store(settings, lake), "quality", repository) if lake else None
