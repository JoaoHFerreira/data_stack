"""Technical settings in plain words."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

WEEKDAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

ACTIONS = {
    "fail": "If not, the run stops and the table stays as it was",
    "quarantine": "If not, the row is set aside",
    "drop": "If not, the row is left out",
    "warn": "If not, the row is kept and counted",
}


def title_of(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def schedule_text(cron: str | None, tables: Sequence[str] = ()) -> str:
    """When a pipeline runs. A schedule without simple words is shown as it is written."""
    if cron is None:
        names = [title_of(table.rsplit("/", 1)[-1]).lower() for table in tables]
        return f"When {listed(names)} are new" if names else "Only when somebody starts it"
    parts = cron.split()
    if len(parts) != 5:  # noqa: PLR2004 - a cron line has five fields
        return cron
    minute, hour, day, month, weekday = parts
    every_day = day == month == "*"
    if every_day and weekday == "*" and hour == "*" and (every := re.fullmatch(r"\*/(\d+)", minute)):
        return f"Every {every[1]} minutes"
    if every_day and weekday == hour == "*" and minute.isdigit():
        return f"Every hour, at minute {int(minute)}"
    return _once_a_day_or_week(parts) or cron


def _once_a_day_or_week(parts: list[str]) -> str | None:
    minute, hour, day, month, weekday = parts
    if day == month == "*" and minute.isdigit() and hour.isdigit():
        time = f"{int(hour):02}:{int(minute):02} UTC"
        if weekday == "*":
            return f"Every day at {time}"
        if re.fullmatch(r"[0-7]", weekday):
            return f"Every {WEEKDAYS[int(weekday)]} at {time}"
    return None


def listed(names: Sequence[str]) -> str:
    """`orders, items and refunds`."""
    return " and ".join(filter(None, (", ".join(names[:-1]), *names[-1:])))


def action_text(rule: Mapping[str, Any]) -> str:
    """What happens to a row that breaks it. `fail` is the default: processors/SILVER_JOB_SPEC.md."""
    action = rule.get("action", "fail")
    return str(rule.get("otherwise") or ACTIONS.get(action, action))


def reason(rule: Mapping[str, Any]) -> dict[str, str]:
    """Why some rows are known to break it, when somebody wrote that down."""
    return {"reason": rule["reason"]} if "reason" in rule else {}


def rule_text(rule: Mapping[str, Any]) -> str:
    if rule["type"] == "query":
        return str(rule["text"])
    columns = ", ".join(rule.get("columns") or filter(None, [rule.get("column")]))
    if rule["type"] == "expression":
        return f"{title_of(rule.get('name') or 'Rule')}: {rule['expression']}"
    return f"{columns}: {_condition(rule)}"


def _condition(rule: Mapping[str, Any]) -> str:
    match rule["type"]:
        case "not_null":
            return "never empty"
        case "unique":
            return "never twice"
        case "accepted_values":
            return f"one of {', '.join(map(str, rule['values']))}"
        case "range":
            limits = {"at least": rule.get("min"), "at most": rule.get("max")}
            return " and ".join(f"{word} {limit}" for word, limit in limits.items() if limit is not None)
        case "regex":
            return f"looks like {rule['pattern']}"
        case other:
            return str(other)
