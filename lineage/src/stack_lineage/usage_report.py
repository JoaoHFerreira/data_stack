"""What uses a column or a table, as text for a terminal."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from stack_lineage.dashboards import Card
from stack_lineage.model import Dataset
from stack_lineage.notes import Note
from stack_lineage.suggest import did_you_mean
from stack_lineage.usage import Usage

NOT_LOOKED_AT = (
    "not looked at: questions and dashboards that somebody made in Metabase itself, notebooks, and"
    " anything else that no given file describes"
)


@dataclass(frozen=True)
class UsageAnswer:
    """What uses a table or a column: only what does, or could. ``cards`` is None when none were given."""

    dataset: Dataset
    column: str | None
    note: Note | None
    tables: list[tuple[Dataset, Usage]]
    cards: list[tuple[Card, Usage]] | None


def affected(usage: Usage) -> bool:
    return usage.is_used or bool(usage.doubts)


def usage_lines(answer: UsageAnswer) -> Iterator[str]:
    yield f"{answer.dataset}  {answer.column}" if answer.column else str(answer.dataset)
    if answer.note:
        yield f"  {answer.note.text}"
        if answer.note.did_you_mean:
            yield f" {did_you_mean(answer.note.did_you_mean)}"
    yield from _section("tables", [(str(dataset), usage) for dataset, usage in answer.tables])
    if answer.cards is None:
        yield "cards of dashboards: give --dashboards to look at them"
    else:
        cards = [(f"{card.dashboard}/{card.name}", usage) for card, usage in answer.cards]
        yield from _section("cards of dashboards", cards)
    yield NOT_LOOKED_AT


def _section(title: str, found: list[tuple[str, Usage]]) -> Iterator[str]:
    yield f"{title}:{'' if found else ' none'}"
    for name, usage in found:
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
