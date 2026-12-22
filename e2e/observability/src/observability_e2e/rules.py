"""The test shortens how long the alerts wait. This proves that it changes nothing else."""

from __future__ import annotations

from typing import Any

Rule = dict[str, Any]


def rule_differences(default: list[Rule], shortened: list[Rule], windows: tuple[str, str]) -> list[str]:
    """What differs besides `for` and the window of the averages. `windows`: the default, the shortened."""
    if len(default) != len(shortened):
        return [f"{len(default)} rules by default, {len(shortened)} in the test"]
    return [
        f"{rule['alert']}: {rule['expr'].strip()} became {other['expr'].strip()}"
        for rule, other in zip(default, shortened, strict=True)
        if _without_waiting(rule, windows[0]) != _without_waiting(other, windows[1])
    ]


def _without_waiting(rule: Rule, window: str) -> Rule:
    # A rule that starts or stops to wait has changed its meaning, so only the length is ignored.
    return {**rule, "for": "for" in rule, "expr": rule["expr"].replace(f"[{window}]", "[WINDOW]")}
