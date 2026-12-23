"""What a name means at one place of a query: a column of a table, an output name, or nothing proven."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import DIRECT, IDENTITY, Dataset, InputField, Transformation

COPIED = Transformation(DIRECT, IDENTITY)


@dataclass(frozen=True)
class QueryColumn:
    """An output column: its inputs, or the reason why they are unknown."""

    inputs: tuple[InputField, ...] = ()
    unknown: str | None = None
    name: str | None = None  # as the engine writes it, when it differs from the name used to find it
    missing: bool = False  # unknown because it is proven that no such column exists

    def required_inputs(self) -> tuple[InputField, ...]:
        if self.unknown is not None:
            raise UnresolvedError(self.unknown)
        return self.inputs

    def reads_the_same_as(self, other: QueryColumn) -> bool:
        """For the choice of rows it does not matter how a column is read, only which one."""
        if self.unknown is not None or other.unknown is not None:
            return False
        return {(i.dataset, i.column) for i in self.inputs} == {(i.dataset, i.column) for i in other.inputs}


@dataclass
class Relation:
    """Columns that can be read by name from a table, a subquery or the query itself.

    ``table`` is set for a table whose columns are not known: any name is one of them. ``star`` is
    the relation whose remaining columns are passed through by a ``*``.
    """

    columns: dict[str, QueryColumn] = field(default_factory=dict)
    table: Dataset | None = None
    star: Relation | None = None
    unknown_star: str | None = None
    row_inputs: tuple[InputField, ...] = ()
    row_unknowns: tuple[str, ...] = ()
    label: str = "the query"
    # Names that the query writes with capitals although the engine ignores them.
    doubtful_names: Collection[str] = ()

    @property
    def is_closed(self) -> bool:
        """True when ``columns`` is all there is."""
        return self.table is None and self.star is None and self.unknown_star is None

    def lookup(self, name: str) -> QueryColumn:
        if name in self.columns:
            return self.columns[name]
        if self.table is not None and name in self.doubtful_names:
            return QueryColumn(
                unknown=f"the engine ignores capitals, so the real name of `{name}` is not known"
            )
        if self.table is not None:
            return QueryColumn((InputField(self.table, name, COPIED),))
        if self.unknown_star is not None:
            return QueryColumn(unknown=self.unknown_star)
        if self.star is not None:
            return self.star.lookup(name)
        return QueryColumn(unknown=f"{self.label} has no column `{name}`", missing=True)


@dataclass(frozen=True)
class Scope:
    """The FROM relations, the CTEs, the output names that can be used here, and the enclosing query."""

    relations: Mapping[str, Relation] = field(default_factory=dict)
    ctes: Mapping[str, Relation] = field(default_factory=dict)
    merged_columns: Mapping[str, QueryColumn] = field(default_factory=dict)  # by JOIN ... USING
    outer: Scope | None = None
    aliases: Mapping[str, QueryColumn] = field(default_factory=dict)
    alias_may_win: bool = False  # else a source column wins over an output name
    alias_wins: bool = False  # ORDER BY in Trino: an output name wins, also inside an expression
    has_structs: bool = False  # `a.b` can also be the field `b` of a column `a`

    @property
    def is_closed(self) -> bool:
        closed = all(relation.is_closed for relation in self.relations.values())
        return closed and (self.outer is None or self.outer.is_closed)

    def lookup(self, table: str, name: str) -> QueryColumn:
        return self._qualified(table, name) if table else self._unqualified(name)

    def _qualified(self, table: str, name: str) -> QueryColumn:
        if table in self.relations:
            return self.relations[table].lookup(name)
        if self.has_structs and any(not r.is_closed or table in r.columns for r in self.relations.values()):
            return QueryColumn(unknown=f"`{table}.{name}` may be a field of a column `{table}`")
        if self.outer is not None:
            return self.outer.lookup(table, name)
        return QueryColumn(unknown=f"`{table}.{name}` does not name a table of the query")

    def _unqualified(self, name: str) -> QueryColumn:
        if self.alias_wins and name in self.aliases:
            return self.aliases[name]
        if name in self.merged_columns:
            return self._unless_alias_wins(name, self.merged_columns[name])
        owners = [r for r in self.relations.values() if name in r.columns]
        open_relations = [r for r in self.relations.values() if not r.is_closed and name not in r.columns]
        if len(owners) == 1 and not open_relations:
            return self._unless_alias_wins(name, owners[0].lookup(name))
        if not owners and not open_relations and name not in self.relations:
            return self._beyond_the_tables(name)
        return self._one_of(name, owners, open_relations)

    def _one_of(self, name: str, owners: list[Relation], open_relations: list[Relation]) -> QueryColumn:
        if name in self.relations:
            return QueryColumn(unknown=f"`{name}` can be a column or the whole row of the table")
        only = open_relations[0] if len(open_relations) == 1 and not owners else None
        if name in self.aliases:
            return self._alias_or_column(name, only)
        if only is not None and self.outer is None:
            return only.lookup(name)
        return QueryColumn(unknown=f"`{name}` has no table name and can belong to more than one table")

    def _unless_alias_wins(self, name: str, column: QueryColumn) -> QueryColumn:
        alias = self.aliases.get(name)
        if not self.alias_may_win or alias is None or alias.reads_the_same_as(column):
            return column
        return QueryColumn(unknown=f"`{name}` is both an output name and a source column")

    def _beyond_the_tables(self, name: str) -> QueryColumn:
        alias = self.aliases.get(name)
        outside = self.outer.lookup("", name) if self.outer is not None else None
        if alias is None:
            return outside or QueryColumn(
                unknown=f"no table of the query has a column `{name}`", missing=True
            )
        if outside is None or outside.missing:
            return alias
        return QueryColumn(
            unknown=f"`{name}` is both an output name and possibly a column of the outer query"
        )

    def _alias_or_column(self, name: str, relation: Relation | None) -> QueryColumn:
        """A column wins, but the only table may not have it, unless the output itself is made of it."""
        alias = self.aliases[name]
        column = QueryColumn(unknown="") if relation is None else relation.lookup(name)
        read = {(i.dataset, i.column) for i in column.inputs}
        if column.unknown is None and read <= {(i.dataset, i.column) for i in alias.inputs}:
            return self._unless_alias_wins(name, column)
        return QueryColumn(unknown=f"`{name}` is both an output name and possibly a source column")
