"""The vocabulary of column lineage, independent of the job specs and of OpenLineage's JSON."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

DIRECT = "DIRECT"
INDIRECT = "INDIRECT"

# Subtypes of the OpenLineage column lineage facet.
IDENTITY = "IDENTITY"
TRANSFORMATION = "TRANSFORMATION"
AGGREGATION = "AGGREGATION"
JOIN = "JOIN"
GROUP_BY = "GROUP_BY"
FILTER = "FILTER"
SORT = "SORT"
WINDOW = "WINDOW"
CONDITIONAL = "CONDITIONAL"


@dataclass(frozen=True, order=True)
class Dataset:
    """A dataset under OpenLineage's naming rules."""

    namespace: str
    name: str

    def __str__(self) -> str:
        return f"{self.namespace}{'' if self.name.startswith('/') else '/'}{self.name}"


@dataclass(frozen=True)
class Column:
    name: str
    type: str | None = None  # the type name in the job specs, None when it is not known

    @property
    def is_string(self) -> bool | None:
        """Whether a silver engine cleans it as text; None when that is not known.

        "other" can be text too: the rust engine reads a dictionary of strings as strings, duckdb does not.
        """
        return None if self.type in (None, "other") else self.type == "string"


@dataclass(frozen=True)
class Transformation:
    """How an input column takes part. ``subtype`` is None when that cannot be proven."""

    type: str
    subtype: str | None
    description: str = ""
    masking: bool = False


@dataclass(frozen=True)
class InputField:
    """One column an output (or the choice of its rows) depends on."""

    dataset: Dataset
    column: str
    how: Transformation

    def changed(self, how: Transformation) -> InputField:
        return replace(self, how=how)


@dataclass(frozen=True)
class Gap:
    """Something the job does not tell. ``column`` is None when it concerns the whole dataset."""

    scope: str  # "columns" | "rows" | "transformation"
    reason: str
    column: str | None = None


@dataclass
class OutputLineage:
    """Lineage of one written dataset.

    A column missing from ``columns`` is unknown, never "without inputs": a generated column is
    present with an empty tuple. ``schema`` is set only when every column is known.
    """

    dataset: Dataset
    columns: dict[str, tuple[InputField, ...]] = field(default_factory=dict)
    row_inputs: tuple[InputField, ...] = ()
    gaps: tuple[Gap, ...] = ()
    schema: tuple[Column, ...] | None = None
    # Inputs of a column that is not in ``columns`` but is known to exist; None: still unknown.
    other_column: Callable[[str], tuple[InputField, ...] | None] | None = None

    @property
    def is_complete(self) -> bool:
        return not self.gaps


@dataclass
class JobLineage:
    name: str
    layer: str
    inputs: tuple[Dataset, ...]
    outputs: tuple[OutputLineage, ...]
    input_schema: tuple[Column, ...] | None = None  # of the only input, when all of it is known
    query: str | None = None
    query_dialect: str | None = None
    is_stream: bool = False

    def output(self, dataset: Dataset) -> OutputLineage | None:
        return next((o for o in self.outputs if o.dataset == dataset), None)


def unique_inputs(inputs: Iterable[InputField]) -> tuple[InputField, ...]:
    """The inputs without repetitions, in first-seen order."""
    return tuple(dict.fromkeys(inputs))
