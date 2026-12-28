"""What dbt found, per table: the entries of "Stored results" (processors/SILVER_JOB_SPEC.md)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

ACTIONS = {"ERROR": "fail", "WARN": "warn"}
ANSWERED = {"pass", "warn", "fail"}  # any other status means that dbt could not ask


class IncompleteProjectError(Exception):
    """The files of dbt do not say what was checked."""


@dataclass
class TableVerdict:
    target: str
    quality: list[dict[str, Any]] = field(default_factory=list)
    unanswered: list[str] = field(default_factory=list)

    @property
    def error(self) -> str | None:
        broken = [one for one in self.quality if one["action"] == "fail" and one["violations"]]
        listed = "; ".join(f"{one['rule']} (action fail): {one['violations']} violation(s)" for one in broken)
        return f"quality gate failed: {listed}" if broken else None

    @property
    def status(self) -> str:
        """`error` is never stored: a check without an answer is no verdict."""
        if self.unanswered:
            return "error"
        return "failed" if self.error else "ok"


def read_verdicts(manifest: Mapping[str, Any], results: Iterable[Mapping[str, Any]]) -> list[TableVerdict]:
    """One per table. A check of the project that has no result counts as unanswered."""
    tests = [node for node in manifest.get("nodes", {}).values() if node["resource_type"] == "test"]
    if not tests:
        raise IncompleteProjectError("dbt found no check")
    found = {one["unique_id"]: one for one in results}
    verdicts: dict[str, TableVerdict] = {}
    for test in tests:
        source = manifest["sources"][_table_of(test)]
        target = source["meta"]["delta_table_path"]
        verdict = verdicts.setdefault(target, TableVerdict(target))
        result = found.get(test["unique_id"], {})
        if result.get("status") not in ANSWERED:
            verdict.unanswered.append(rule_name(test))
            continue
        action = ACTIONS[test["config"]["severity"].upper()]
        verdict.quality.append(
            {"rule": rule_name(test), "action": action, "violations": int(result["failures"])}
        )
    return list(verdicts.values())


def rule_name(test: Mapping[str, Any]) -> str:
    """`unique:event_id`, as the silver engines name such a rule, or the name of the file of the query."""
    ready_made = test.get("test_metadata")
    return f"{ready_made['name']}:{test['column_name']}" if ready_made else str(test["name"])


def _table_of(test: Mapping[str, Any]) -> str:
    """The source that a check is about. A query over several tables names it in its `meta`."""
    sources: list[str] = test["depends_on"]["nodes"]
    if len(set(sources)) == 1:
        return sources[0]
    named = [one for one in sources if one.split(".", 2)[2] == test["config"]["meta"].get("about")]
    if not named:
        raise IncompleteProjectError(
            f"{test['name']} reads several tables: its meta must say `about` which one"
        )
    return named[0]
