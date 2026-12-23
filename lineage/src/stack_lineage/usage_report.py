"""What uses a column or a table, as text for a terminal."""

from __future__ import annotations

from collections.abc import Iterator

from stack_lineage.usage import Usage, UsageFinder

NOT_LOOKED_AT = (
    "not looked at: questions and dashboards that somebody made in Metabase itself, notebooks, and"
    " anything else that no given file describes"
)


def usage_lines(finder: UsageFinder, with_cards: bool) -> Iterator[str]:
    yield from _section("tables", ((str(dataset), usage) for dataset, usage in finder.tables()))
    if with_cards:
        cards = ((f"{card.dashboard}/{card.name}", usage) for card, usage in finder.cards())
        yield from _section("cards of dashboards", cards)
    else:
        yield "cards of dashboards: give --dashboards to look at them"
    yield NOT_LOOKED_AT


def _section(title: str, found: Iterator[tuple[str, Usage]]) -> Iterator[str]:
    affected = [(name, usage) for name, usage in found if usage.is_used or usage.doubts]
    yield f"{title}:{'' if affected else ' none'}"
    for name, usage in affected:
        yield f"  {name}"
        yield from (f"    {line}" for line in _effects(usage))


def _effects(usage: Usage) -> Iterator[str]:
    if usage.reads_table:
        yield "reads it, directly or through other tables"
    if usage.values:
        yield f"value: {', '.join(usage.values)}"
    if usage.decided:
        yield f"only decides the value: {', '.join(usage.decided)}"
    if usage.decides_rows:
        yield "decides which rows count"
    places: dict[str, list[str]] = {}
    for doubt in usage.doubts:
        places.setdefault(doubt.reason, []).append(doubt.where)
    yield from (f"cannot tell: {', '.join(where)}: {reason}" for reason, where in places.items())
