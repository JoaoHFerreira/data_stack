"""Column lineage of a bronze ``source.query``: any SQL of PostgreSQL or MySQL.

The schema of the source is never known here, so the resolver only answers what the text alone
proves. A column of ``SELECT * FROM orders`` is followed because there is one table it can come
from; an unqualified column of a join of two tables is not, because it could belong to either.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import (
    AGGREGATION,
    CONDITIONAL,
    DIRECT,
    FILTER,
    GROUP_BY,
    IDENTITY,
    INDIRECT,
    JOIN,
    SORT,
    TRANSFORMATION,
    WINDOW,
    Dataset,
    Gap,
    InputField,
    Transformation,
    unique_inputs,
)

_COPIED = Transformation(DIRECT, IDENTITY)
_COMPUTED = Transformation(DIRECT, TRANSFORMATION)
_AGGREGATED = Transformation(DIRECT, AGGREGATION)
_CONDITION = Transformation(INDIRECT, CONDITIONAL)
_WINDOWED = Transformation(INDIRECT, WINDOW)

# PostgreSQL and MySQL call these without parentheses, and the parser returns some as columns.
_VALUES_WITHOUT_COLUMN = frozenset(
    {"user", "current_user", "session_user", "system_user", "current_role", "current_catalog"}
    | {"current_schema", "current_date", "current_time", "current_timestamp", "localtime"}
    | {"localtimestamp", "utc_date", "utc_time", "utc_timestamp"}
)
_SELECT_CLAUSES = frozenset(
    {"expressions", "from_", "joins", "where", "group", "having", "order", "limit", "offset", "distinct"}
    | {"with_", "locks", "hint"}
)
_TABLE_CLAUSES = frozenset({"this", "db", "catalog", "alias"})
_JOIN_CLAUSES = frozenset({"this", "on", "using", "side", "kind"})
_CTE_QUERIES = (exp.Select, exp.SetOperation, exp.Subquery)

# Key of an expression without alias: it has a position, but the database chooses its name.
_UNNAMED = "?"

TableNamer = Callable[[str | None, str], Dataset]


@dataclass(frozen=True)
class QueryColumn:
    """An output column: its inputs, or the reason why they are unknown."""

    inputs: tuple[InputField, ...] = ()
    unknown: str | None = None

    def required_inputs(self) -> tuple[InputField, ...]:
        if self.unknown is not None:
            raise UnresolvedError(self.unknown)
        return self.inputs


@dataclass
class Relation:
    """Columns that can be read by name from a table, a subquery or the query itself.

    ``table`` is set for a table of the source: any name is one of its columns. ``star`` is the
    relation whose remaining columns are passed through by a ``*``.
    """

    columns: dict[str, QueryColumn] = field(default_factory=dict)
    table: Dataset | None = None
    star: Relation | None = None
    unknown_star: str | None = None
    row_inputs: tuple[InputField, ...] = ()
    row_unknowns: tuple[str, ...] = ()

    @property
    def is_closed(self) -> bool:
        """True when ``columns`` is all there is."""
        return self.table is None and self.star is None and self.unknown_star is None

    def lookup(self, name: str) -> QueryColumn:
        if name in self.columns:
            return self.columns[name]
        if self.table is not None:
            return QueryColumn((InputField(self.table, name, _COPIED),))
        if self.unknown_star is not None:
            return QueryColumn(unknown=self.unknown_star)
        if self.star is not None:
            return self.star.lookup(name)
        return QueryColumn(unknown=f"the query has no column `{name}`")


@dataclass(frozen=True)
class QueryLineage:
    relation: Relation
    tables: tuple[Dataset, ...]

    def column(self, name: str) -> QueryColumn:
        found = self.relation.lookup(name)
        if name not in self.relation.columns and self._unnamed:
            return QueryColumn(unknown=f"`{name}` may be an expression without alias")
        return found

    @property
    def named_columns(self) -> tuple[str, ...]:
        return tuple(name for name in self.relation.columns if not name.startswith(_UNNAMED))

    @property
    def names_all_columns(self) -> bool:
        return self.relation.is_closed and not self._unnamed

    @property
    def _unnamed(self) -> list[str]:
        return [name for name in self.relation.columns if name.startswith(_UNNAMED)]

    def row_gaps(self) -> tuple[Gap, ...]:
        return tuple(Gap("rows", reason) for reason in self.relation.row_unknowns)


def resolve_query(text: str, dialect: str, name_table: TableNamer) -> QueryLineage:
    """Raises :class:`UnresolvedError` when nothing at all can be said about the query."""
    try:
        statements = sqlglot.parse(text, read=dialect)
    except SqlglotError:
        raise UnresolvedError("source.query cannot be parsed") from None
    if len(statements) != 1 or not isinstance(statements[0], _CTE_QUERIES):
        raise UnresolvedError("source.query is not one SELECT")
    resolver = _QueryResolver(dialect, name_table)
    relation = resolver.resolve(statements[0], _Scope())
    return QueryLineage(relation, tuple(dict.fromkeys(resolver.tables)))


@dataclass(frozen=True)
class _Scope:
    """What names mean at one place: the FROM relations, the CTEs and the enclosing query."""

    relations: Mapping[str, Relation] = field(default_factory=dict)
    ctes: Mapping[str, Relation] = field(default_factory=dict)
    merged_columns: frozenset[str] = frozenset()  # named in JOIN ... USING
    outer: _Scope | None = None

    def lookup(self, table: str, name: str) -> QueryColumn:
        return self._qualified(table, name) if table else self._unqualified(name)

    def _qualified(self, table: str, name: str) -> QueryColumn:
        if table in self.relations:
            return self.relations[table].lookup(name)
        if self.outer is not None:
            return self.outer.lookup(table, name)
        return QueryColumn(unknown=f"`{table}.{name}` does not name a table of the query")

    def _unqualified(self, name: str) -> QueryColumn:
        if name in self.merged_columns:
            return QueryColumn(unknown=f"`{name}` is merged from two tables by USING")
        if name in self.relations:
            return QueryColumn(unknown=f"`{name}` can be a column or the whole row of the table")
        owners = [r for r in self.relations.values() if name in r.columns]
        open_relations = [r for r in self.relations.values() if not r.is_closed and name not in r.columns]
        if len(owners) == 1 and not open_relations:
            return owners[0].lookup(name)
        if not owners and not open_relations and self.outer is not None:
            return self.outer.lookup("", name)
        if len(owners) + len(open_relations) == 1 and self.outer is None:
            return open_relations[0].lookup(name)
        return QueryColumn(unknown=f"`{name}` has no table name and can belong to more than one table")


class _QueryResolver:
    def __init__(self, dialect: str, name_table: TableNamer):
        self._dialect = dialect
        self._name_table = name_table
        self.tables: list[Dataset] = []

    def resolve(self, query: exp.Expression, scope: _Scope) -> Relation:
        scope = self._with_ctes(query, scope)
        if isinstance(query, exp.Subquery):
            _refuse_unknown_clauses(query, frozenset({"this", "alias", "with_"}))
            return self.resolve(query.this, scope)
        if isinstance(query, exp.SetOperation):
            return self._set_operation(query, scope)
        if isinstance(query, exp.Select):
            return _SelectResolver(self, query, scope).resolve()
        raise UnresolvedError(f"the query reads from {type(query).__name__.upper()}")

    def identifier(self, node: exp.Expression) -> str:
        """The name as the database stores it: PostgreSQL folds unquoted names to lower case."""
        name: str = node.name
        quoted = bool(node.args.get("quoted"))
        return name.lower() if self._dialect == "postgres" and not quoted else name

    def _with_ctes(self, query: exp.Expression, scope: _Scope) -> _Scope:
        clause = query.args.get("with_")
        if clause is None:
            return scope
        ctes = dict(scope.ctes)
        for cte in clause.expressions:
            name = self.identifier(cte.args["alias"].this)
            ctes[name] = self._cte(
                cte, _Scope(ctes=ctes, outer=scope.outer), bool(clause.args.get("recursive"))
            )
        return _Scope(scope.relations, ctes, scope.merged_columns, scope.outer)

    def _cte(self, cte: exp.CTE, scope: _Scope, recursive: bool) -> Relation:
        name = self.identifier(cte.args["alias"].this)
        if recursive:
            return Relation(
                unknown_star=f"`{name}` is a recursive query", row_unknowns=(f"`{name}` is recursive",)
            )
        if not isinstance(cte.this, _CTE_QUERIES):
            reason = f"`{name}` is not a SELECT"
            return Relation(unknown_star=reason, row_unknowns=(reason,))
        return self._renamed(self.resolve(cte.this, scope), cte.args["alias"])

    def _renamed(self, relation: Relation, alias: exp.TableAlias | None) -> Relation:
        """``AS t(a, b)`` renames the columns by position."""
        names = [self.identifier(node) for node in (alias.args.get("columns") or [])] if alias else []
        if not names:
            return relation
        if not relation.is_closed or len(names) > len(relation.columns):
            return Relation(
                unknown_star="columns renamed by position over a `*`",
                row_inputs=relation.row_inputs,
                row_unknowns=relation.row_unknowns,
            )
        kept = list(relation.columns)[len(names) :]
        columns = dict(zip([*names, *kept], relation.columns.values(), strict=True))
        return Relation(columns, row_inputs=relation.row_inputs, row_unknowns=relation.row_unknowns)

    def _set_operation(self, query: exp.SetOperation, scope: _Scope) -> Relation:
        _refuse_unknown_clauses(query, frozenset({"this", "expression", "distinct", "with_", "order"}))
        left = self.resolve(query.this, scope)
        right = self.resolve(query.expression, scope)
        row_inputs = [*left.row_inputs, *right.row_inputs]
        row_unknowns = (*left.row_unknowns, *right.row_unknowns)
        if not left.is_closed or not right.is_closed or len(left.columns) != len(right.columns):
            reason = "a UNION, INTERSECT or EXCEPT over a `*` pairs columns by position"
            return Relation(unknown_star=reason, row_unknowns=(*row_unknowns, reason))
        if not isinstance(query, exp.Union):
            comparison = [*left.columns.values(), *right.columns.values()]
            inputs, unknowns = _as_row_inputs(comparison, FILTER, type(query).__name__.upper())
            return Relation(
                left.columns,
                row_inputs=unique_inputs([*row_inputs, *inputs]),
                row_unknowns=(*row_unknowns, *unknowns),
            )
        columns = {
            name: _merged([first, second])
            for (name, first), second in zip(left.columns.items(), right.columns.values(), strict=True)
        }
        if query.args.get("distinct"):
            inputs, unknowns = _as_row_inputs(columns.values(), GROUP_BY, "UNION without ALL")
            row_inputs += inputs
            row_unknowns = (*row_unknowns, *unknowns)
        return Relation(columns, row_inputs=unique_inputs(row_inputs), row_unknowns=row_unknowns)

    def from_item(self, item: exp.Expression, scope: _Scope) -> tuple[str, Relation]:
        if isinstance(item, exp.Table):
            return self._table(item, scope)
        if isinstance(item, exp.Subquery):
            alias = item.args.get("alias")
            relation = self._renamed(self.resolve(item, _Scope(ctes=scope.ctes)), alias)
            return (self.identifier(alias.this) if alias and alias.this else ""), relation
        raise UnresolvedError(f"the query reads from {type(item).__name__.upper()}")

    def _table(self, item: exp.Table, scope: _Scope) -> tuple[str, Relation]:
        _refuse_unknown_clauses(item, _TABLE_CLAUSES)
        if not isinstance(item.this, exp.Identifier):
            raise UnresolvedError("the query reads from a table function")
        if item.args.get("catalog"):
            raise UnresolvedError("the query reads a table of another database")
        name = self.identifier(item.this)
        schema = self.identifier(item.args["db"]) if item.args.get("db") else None
        alias = item.args.get("alias")
        label = self.identifier(alias.this) if alias else name
        if schema is None and name in scope.ctes:
            return label, self._renamed(scope.ctes[name], alias)
        dataset = self._name_table(schema, name)
        self.tables.append(dataset)
        return label, self._renamed(Relation(table=dataset), alias)


class _SelectResolver:
    def __init__(self, queries: _QueryResolver, select: exp.Select, scope: _Scope):
        _refuse_unknown_clauses(select, _SELECT_CLAUSES)
        self._queries = queries
        self._select = select
        self._ctes = scope.ctes
        self._outer = scope.outer
        self._scope = _Scope(ctes=scope.ctes, outer=scope.outer)
        self._row_inputs: list[InputField] = []
        self._row_unknowns: list[str] = []
        self._columns: dict[str, QueryColumn] = {}

    def resolve(self) -> Relation:
        self._read_sources()
        stars = [self._add_projection(item) for item in self._select.expressions]
        self._read_row_clauses()
        star, unknown_star = self._star([relation for group in stars for relation in group])
        return Relation(
            self._columns,
            star=star,
            unknown_star=unknown_star,
            row_inputs=unique_inputs(self._row_inputs),
            row_unknowns=tuple(dict.fromkeys(self._row_unknowns)),
        )

    def _read_sources(self) -> None:
        source = self._select.args.get("from_")
        joins = self._select.args.get("joins") or []
        relations: dict[str, Relation] = {}
        for item in [*([source.this] if source else []), *(join.this for join in joins)]:
            label, relation = self._queries.from_item(item, self._scope)
            if label in relations:
                raise UnresolvedError(f"two tables of the query are named `{label}`")
            relations[label] = relation
            self._row_inputs += relation.row_inputs
            self._row_unknowns += relation.row_unknowns
        merged = [self._queries.identifier(name) for join in joins for name in join.args.get("using") or []]
        self._scope = _Scope(relations, self._ctes, frozenset(merged), self._outer)
        for join in joins:
            self._add_join(join, relations)

    def _add_join(self, join: exp.Join, relations: Mapping[str, Relation]) -> None:
        _refuse_unknown_clauses(join, _JOIN_CLAUSES)
        self._add_row_expression(join.args.get("on"), JOIN, "JOIN ON")
        for node in join.args.get("using") or []:
            name = self._queries.identifier(node)
            if len(relations) > 2:  # noqa: PLR2004 - with two tables, both own the column
                self._row_unknowns.append(f"JOIN USING `{name}`: more than two tables can own it")
                continue
            self._add_row_columns([r.lookup(name) for r in relations.values()], JOIN, "JOIN USING")

    def _read_row_clauses(self) -> None:
        arguments = self._select.args
        self._add_row_expression(_inner(arguments.get("where")), FILTER, "WHERE")
        self._add_row_expression(_inner(arguments.get("having")), FILTER, "HAVING")
        self._add_grouping(arguments.get("group"))
        distinct = arguments.get("distinct")
        if distinct is not None:
            self._add_distinct(distinct)
        if arguments.get("limit") or arguments.get("offset") or (distinct and distinct.args.get("on")):
            self._add_order(arguments.get("order"))

    def _add_grouping(self, group: exp.Group | None) -> None:
        if group is None:
            return
        _refuse_unknown_clauses(group, frozenset({"expressions"}))
        for item in group.expressions:
            self._add_row_columns([self._by_position_or_name(item)], GROUP_BY, "GROUP BY")

    def _add_distinct(self, distinct: exp.Distinct) -> None:
        chosen = distinct.args.get("on")
        if chosen is not None:
            for item in chosen.expressions if isinstance(chosen, exp.Tuple) else [_unwrapped(chosen)]:
                self._add_row_columns([self._by_position_or_name(item)], GROUP_BY, "DISTINCT ON")
            return
        if any(_is_star(item) for item in self._select.expressions):
            self._row_unknowns.append("SELECT DISTINCT compares the columns of a `*`")
        self._add_row_columns(self._columns.values(), GROUP_BY, "DISTINCT")

    def _add_order(self, order: exp.Order | None) -> None:
        for item in order.expressions if order else []:
            self._add_row_columns([self._by_position_or_name(item.this)], SORT, "ORDER BY with a row limit")

    def _by_position_or_name(self, node: exp.Expression) -> QueryColumn:
        """GROUP BY and ORDER BY accept an output column by its number or its alias."""
        if node.is_int:
            position = int(node.this) - 1
            columns = list(self._columns.values())
            hidden = any(_is_star(item) for item in self._select.expressions)
            if hidden or position >= len(columns):
                return QueryColumn(unknown=f"position {node.this} counts the columns of a `*`")
            return columns[position]
        if isinstance(node, exp.Column) and not node.table:
            name = self._queries.identifier(node.this)
            aliases = {
                self._output_name(item) for item in self._select.expressions if isinstance(item, exp.Alias)
            }
            if name in aliases:
                return self._alias_or_input(name, node)
        return self._expression(node)

    def _alias_or_input(self, name: str, node: exp.Column) -> QueryColumn:
        """The databases disagree on which one wins, so both must be the same."""
        output, source = self._columns[name], self._expression(node)
        if source.unknown is None and set(source.inputs) == set(output.inputs):
            return output
        if all(relation.is_closed for relation in self._scope.relations.values()) and source.unknown:
            return output
        return QueryColumn(unknown=f"`{name}` is both an output name and possibly a source column")

    def _add_row_expression(self, node: exp.Expression | None, subtype: str, clause: str) -> None:
        if node is not None:
            self._add_row_columns([self._expression(node)], subtype, clause)

    def _add_row_columns(self, columns: Iterable[QueryColumn], subtype: str, clause: str) -> None:
        inputs, unknowns = _as_row_inputs(columns, subtype, clause)
        self._row_inputs += inputs
        self._row_unknowns += unknowns

    def _add_projection(self, item: exp.Expression) -> list[Relation]:
        """Adds one output column, or returns the relations whose columns a ``*`` passes through."""
        if _is_star(item):
            return self._star_sources(item)
        name = self._output_name(item)
        if name is None:
            self._columns[f"{_UNNAMED}{len(self._columns) + 1}"] = self._expression(item)
            return []
        value = item.this if isinstance(item, exp.Alias) else item
        repeated = name in self._columns
        self._columns[name] = (
            QueryColumn(unknown=f"two columns are named `{name}`") if repeated else self._expression(value)
        )
        return []

    def _star_sources(self, item: exp.Expression) -> list[Relation]:
        star = item.this if isinstance(item, exp.Column) else item
        if any(value for value in star.args.values()):
            raise UnresolvedError("the query uses a `*` with exceptions")
        if isinstance(item, exp.Column):
            label = self._queries.identifier(item.args["table"])
            if label not in self._scope.relations:
                raise UnresolvedError(f"`{label}.*` does not name a table of the query")
            return [self._scope.relations[label]]
        if self._scope.merged_columns:
            return [Relation(unknown_star="a `*` over JOIN ... USING merges columns")]
        return list(self._scope.relations.values())

    def _star(self, sources: list[Relation]) -> tuple[Relation | None, str | None]:
        """One open relation can sit behind the ``*``; with two, a column could be from either."""
        for relation in sources:
            for name, column in relation.columns.items():
                clash = name in self._columns
                self._columns[name] = (
                    QueryColumn(unknown=f"two columns are named `{name}`") if clash else column
                )
        open_sources = [relation for relation in sources if not relation.is_closed]
        if not open_sources:
            return None, None
        if len(open_sources) > 1:
            return None, "a `*` over more than one table: its columns can belong to any of them"
        return open_sources[0], None

    def _output_name(self, item: exp.Expression) -> str | None:
        if isinstance(item, exp.Alias):
            return self._queries.identifier(item.args["alias"])
        if isinstance(item, exp.Column) and not isinstance(item.this, exp.Star):
            return self._queries.identifier(item.this)
        return None

    def _expression(self, node: exp.Expression) -> QueryColumn:
        try:
            return QueryColumn(unique_inputs(_ExpressionInputs(self._queries, self._scope).read(node)))
        except UnresolvedError as reason:
            return QueryColumn(unknown=str(reason))


class _ExpressionInputs:
    """Walks one expression and yields the columns behind its value."""

    def __init__(self, queries: _QueryResolver, scope: _Scope):
        self._queries = queries
        self._scope = scope

    def read(self, node: exp.Expression) -> Iterator[InputField]:
        node = _unwrapped(node)
        if isinstance(node, exp.Column):
            yield from self._column(node)
            return
        readers: tuple[tuple[Any, Callable[..., Iterator[InputField]]], ...] = (
            (exp.Case, self._case),
            (exp.If, self._if),
            (exp.Exists, self._condition_query),
            (exp.In, self._membership),
            (exp.Subquery, self._scalar_query),
            (exp.Query, self._scalar_query),
            (exp.Filter, self._filtered_aggregate),
            (exp.WithinGroup, self._ordered_aggregate),
            (exp.Window, self._window),
            (exp.AggFunc, self._aggregate),
        )
        reader = next((reader for kind, reader in readers if isinstance(node, kind)), self._computed)
        yield from reader(node)

    def _column(self, node: exp.Column) -> Iterator[InputField]:
        if node.args.get("db") or isinstance(node.this, exp.Star):
            raise UnresolvedError(f"`{node.sql()}` is not a plain column")
        table = self._queries.identifier(node.args["table"]) if node.table else ""
        name = self._queries.identifier(node.this)
        if not table and not node.this.args.get("quoted") and name.lower() in _VALUES_WITHOUT_COLUMN:
            return
        yield from self._scope.lookup(table, name).required_inputs()

    def _computed(self, node: exp.Expression) -> Iterator[InputField]:
        if isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc)):
            raise UnresolvedError(f"it calls `{node.name}`, a function the parser does not know")
        if isinstance(node, (exp.Star, exp.UDTF, exp.Lambda, exp.Command, exp.Dot)):
            raise UnresolvedError(f"`{node.sql()}` is not supported")
        yield from self._all(node.iter_expressions(), _COMPUTED)

    def _all(self, nodes: Iterable[exp.Expression | None], how: Transformation) -> Iterator[InputField]:
        for node in nodes:
            if node is not None:
                yield from (_combined(found, how) for found in self.read(node))

    def _case(self, node: exp.Case) -> Iterator[InputField]:
        branches = node.args["ifs"]
        yield from self._all([node.this or None, *(branch.this for branch in branches)], _CONDITION)
        yield from self._all(
            [*(branch.args["true"] for branch in branches), node.args.get("default")], _COMPUTED
        )

    def _if(self, node: exp.If) -> Iterator[InputField]:
        yield from self._all([node.this], _CONDITION)
        yield from self._all([node.args.get("true"), node.args.get("false")], _COMPUTED)

    def _aggregate(self, node: exp.Expression) -> Iterator[InputField]:
        arguments = [child for child in node.iter_expressions() if not isinstance(child, exp.Star)]
        yield from self._all(arguments, _AGGREGATED)

    def _filtered_aggregate(self, node: exp.Filter) -> Iterator[InputField]:
        yield from self.read(node.this)
        yield from self._all([_inner(node.expression)], _CONDITION)

    def _ordered_aggregate(self, node: exp.WithinGroup) -> Iterator[InputField]:
        yield from self._all([node.this, *(item.this for item in node.expression.expressions)], _AGGREGATED)

    def _window(self, node: exp.Window) -> Iterator[InputField]:
        if node.args.get("alias") is not None:
            raise UnresolvedError("it uses a named WINDOW")
        yield from self._all([node.this], _COMPUTED)
        order = node.args.get("order")
        ordering = [item.this for item in order.expressions] if order else []
        yield from self._all([*(node.args.get("partition_by") or []), *ordering], _WINDOWED)

    def _membership(self, node: exp.In) -> Iterator[InputField]:
        query = node.args.get("query")
        if query is None:
            yield from self._computed(node)
            return
        yield from self._all([node.this], _COMPUTED)
        yield from self._query_as_condition(query)

    def _condition_query(self, node: exp.Exists) -> Iterator[InputField]:
        relation = self._inner_relation(node.this)
        yield from (_combined(found, _CONDITION) for found in relation.row_inputs)

    def _query_as_condition(self, query: exp.Expression) -> Iterator[InputField]:
        yield from (_combined(found, _CONDITION) for found in self._scalar_query(query))

    def _scalar_query(self, node: exp.Expression) -> Iterator[InputField]:
        relation = self._inner_relation(node)
        if not relation.is_closed or len(relation.columns) != 1:
            raise UnresolvedError("a subquery does not name its one column")
        column = next(iter(relation.columns.values()))
        yield from (_combined(found, _COMPUTED) for found in column.required_inputs())
        yield from relation.row_inputs

    def _inner_relation(self, node: exp.Expression) -> Relation:
        relation = self._queries.resolve(node, _Scope(ctes=self._scope.ctes, outer=self._scope))
        if relation.row_unknowns:
            raise UnresolvedError(relation.row_unknowns[0])
        return relation


def _refuse_unknown_clauses(node: exp.Expression, known: frozenset[str]) -> None:
    unknown = sorted(name for name, value in node.args.items() if value and name not in known)
    if unknown:
        raise UnresolvedError(f"the query uses {unknown[0].strip('_').upper()}, which is not supported")


def _unwrapped(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _inner(clause: exp.Expression | None) -> exp.Expression | None:
    return None if clause is None else clause.this


def _is_star(item: exp.Expression) -> bool:
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star))


def _combined(found: InputField, how: Transformation) -> InputField:
    """``how`` applied on top of an input that may already be aggregated or indirect."""
    if found.how.type == INDIRECT:
        return found
    if how.type == DIRECT and found.how.subtype == AGGREGATION:
        return found
    return found.changed(how)


def _merged(columns: Iterable[QueryColumn]) -> QueryColumn:
    columns = list(columns)
    unknown = next((column.unknown for column in columns if column.unknown is not None), None)
    if unknown is not None:
        return QueryColumn(unknown=unknown)
    return QueryColumn(unique_inputs(found for column in columns for found in column.inputs))


def _as_row_inputs(
    columns: Iterable[QueryColumn], subtype: str, clause: str
) -> tuple[list[InputField], list[str]]:
    """The columns as reasons why a row is there, and the ones that cannot be resolved."""
    how = Transformation(INDIRECT, subtype, clause)
    inputs: list[InputField] = []
    unknowns: list[str] = []
    for column in columns:
        if column.unknown is not None:
            unknowns.append(f"{clause}: {column.unknown}")
        inputs += [found.changed(how) for found in column.inputs]
    return inputs, unknowns
