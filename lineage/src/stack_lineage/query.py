"""Column lineage of a query: a bronze ``source.query`` (PostgreSQL, MySQL), a gold ``query`` (DuckDB) or
the ``sql`` of a dashboard card (Trino).

The schema of a source database is never known here, so the resolver only answers what the text alone
proves. A column of ``SELECT * FROM orders`` is followed because there is one table it can come
from; an unqualified column of a join of two tables is not, because it could belong to either. The
columns of a silver table can be known, and then such names are certain.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

from stack_lineage.errors import UnresolvedError
from stack_lineage.model import (
    AGGREGATION,
    CONDITIONAL,
    DIRECT,
    FILTER,
    GROUP_BY,
    INDIRECT,
    JOIN,
    SORT,
    TRANSFORMATION,
    WINDOW,
    Column,
    Dataset,
    Gap,
    InputField,
    Transformation,
    unique_inputs,
)
from stack_lineage.scope import COPIED, QueryColumn, Relation, Scope

_COMPUTED = Transformation(DIRECT, TRANSFORMATION)
_AGGREGATED = Transformation(DIRECT, AGGREGATION)
_CONDITION = Transformation(INDIRECT, CONDITIONAL)
_WINDOWED = Transformation(INDIRECT, WINDOW)
_ORDERED = Transformation(INDIRECT, SORT, "the order inside the aggregate")

DUCKDB = "duckdb"
TRINO = "trino"

# The databases call these without parentheses, and the parser returns some as columns.
_VALUES_WITHOUT_COLUMN = frozenset(
    {"user", "current_user", "session_user", "system_user", "current_role", "current_catalog"}
    | {"current_schema", "current_date", "current_time", "current_timestamp", "localtime"}
    | {"localtimestamp", "utc_date", "utc_time", "utc_timestamp"}
)
# In Trino the others are plain names: a column can be called `user`.
_VALUES_WITHOUT_COLUMN_IN_TRINO = frozenset(
    {"current_date", "current_time", "current_timestamp", "localtime", "localtimestamp"}
    | {"current_user", "current_catalog", "current_schema"}
)
_SELECT_CLAUSES = frozenset(
    {"expressions", "from_", "joins", "where", "group", "having", "order", "limit", "offset", "distinct"}
    | {"with_", "locks", "hint"}
)
_TABLE_CLAUSES = frozenset({"this", "db", "catalog", "alias"})
_JOIN_CLAUSES = frozenset({"this", "on", "using", "side", "kind"})
_JOIN_KINDS = frozenset({"", "INNER", "OUTER", "CROSS", "STRAIGHT"})
_NOT_SUPPORTED = (exp.Star, exp.UDTF, exp.Lambda, exp.Command, exp.Dot, exp.Placeholder, exp.Parameter)
# DuckDB: columns by a pattern or a position, and functions whose arguments the parser does not keep.
_NOT_SUPPORTED_IN_DUCKDB = (exp.Columns, exp.PositionalColumn, exp.Comprehension, exp.DateBin, exp.Decode)
# The parser cannot tell the unit `'month'` from a column `month`, so only the text shows which one it is.
_FUNCTIONS_WITH_UNIT = {
    DUCKDB: frozenset({"date_trunc", "datetrunc", "date_diff", "datediff"}),
    TRINO: frozenset({"date_trunc", "date_diff", "date_add"}),
}
_CTE_QUERIES = (exp.Select, exp.SetOperation, exp.Subquery)

# Key of an expression without alias: it has a position, but the database chooses its name.
_UNNAMED = "?"
# Key of the later ones of a name that is there twice: each output keeps its position.
_REPEATED = "="
_WITHOUT_NAME = (_UNNAMED, _REPEATED)

TableNamer = Callable[[str | None, str], Dataset]
SchemaReader = Callable[[Dataset], Sequence[Column] | None]


@dataclass(frozen=True)
class QueryLineage:
    relation: Relation
    tables: tuple[Dataset, ...]
    is_duckdb: bool = False

    def column(self, name: str) -> QueryColumn:
        """``name`` as the engine writes it."""
        key = name.lower() if self.is_duckdb else name
        if key in self.relation.columns:
            return self.relation.columns[key]
        if self._unnamed:
            return QueryColumn(unknown=f"`{name}` may be an expression without alias")
        if self.is_duckdb and not self.relation.is_closed:
            return self._column_behind_star(name)
        return self.relation.lookup(key)

    def _column_behind_star(self, name: str) -> QueryColumn:
        original = re.sub(r"_\d+$", "", name).lower()
        if original != name.lower() and original in self.relation.columns:
            return QueryColumn(unknown=f"`{name}` may be a second column `{original}`, which DuckDB renames")
        if name != name.lower():
            return QueryColumn(unknown=f"the engine ignores capitals: the source of `{name}` is not certain")
        return self.relation.lookup(name)

    def written_name(self, name: str) -> str:
        """The name of the output column as the engine writes it."""
        return self.relation.columns[name].name or name if name in self.relation.columns else name

    @property
    def named_columns(self) -> tuple[str, ...]:
        return tuple(name for name in self.relation.columns if not name.startswith(_WITHOUT_NAME))

    @property
    def names_all_columns(self) -> bool:
        return self.relation.is_closed and not self._unnamed

    @property
    def _unnamed(self) -> list[str]:
        return [name for name in self.relation.columns if name.startswith(_UNNAMED)]

    def row_gaps(self) -> tuple[Gap, ...]:
        return tuple(Gap("rows", reason) for reason in self.relation.row_unknowns)


def resolve_query(
    text: str, dialect: str, name_table: TableNamer, read_columns: SchemaReader = lambda _: None
) -> QueryLineage:
    """Raises :class:`UnresolvedError` when nothing at all can be said about the query.

    ``read_columns`` gives the columns of a table, or None when they are not known.
    """
    try:
        statements = sqlglot.parse(text, read=dialect)
    except SqlglotError:
        raise UnresolvedError("the query cannot be parsed") from None
    if len(statements) != 1 or not isinstance(statements[0], _CTE_QUERIES):
        raise UnresolvedError("the query is not one SELECT")
    if dialect in _FUNCTIONS_WITH_UNIT:
        _refuse_computed_units(text, dialect)
    resolver = _QueryResolver(dialect, name_table, read_columns)
    relation = resolver.resolve(statements[0], Scope())
    return QueryLineage(relation, tuple(dict.fromkeys(resolver.tables)), resolver.is_duckdb)


def _refuse_computed_units(text: str, dialect: str) -> None:
    functions = _FUNCTIONS_WITH_UNIT[dialect]
    tokens = sqlglot.tokenize(text, read=dialect)
    for name, bracket, unit in zip(tokens, tokens[1:], tokens[2:], strict=False):
        is_call = name.text.lower() in functions and bracket.token_type == TokenType.L_PAREN
        if is_call and unit.token_type != TokenType.STRING:
            raise UnresolvedError(f"the unit of `{name.text}` is not a plain text")


class _QueryResolver:
    def __init__(self, dialect: str, name_table: TableNamer, read_columns: SchemaReader):
        self._dialect = dialect
        self._name_table = name_table
        self._read_columns = read_columns
        self._names_with_capitals: set[str] = set()
        self.tables: list[Dataset] = []

    @property
    def is_duckdb(self) -> bool:
        return self._dialect == DUCKDB

    @property
    def is_trino(self) -> bool:
        return self._dialect == TRINO

    @property
    def is_lake_engine(self) -> bool:
        """DuckDB and Trino ignore capitals, have columns with fields, and know what USING merges."""
        return self.is_duckdb or self.is_trino

    @property
    def values_without_column(self) -> frozenset[str]:
        return _VALUES_WITHOUT_COLUMN_IN_TRINO if self.is_trino else _VALUES_WITHOUT_COLUMN

    def add_column(self, columns: dict[str, QueryColumn], name: str | None, column: QueryColumn) -> None:
        """One entry for each output, in their order: UNION and positions count them."""
        position = len(columns) + 1
        if name is None:
            name = f"{_UNNAMED}{position}"
        elif name in columns:
            if self.is_lake_engine:  # DuckDB: the first one keeps the name. Trino refuses to read either.
                name = f"{_UNNAMED}{position}"
            else:
                columns[name] = QueryColumn(unknown=f"two columns are named `{name}`")
                name = f"{_REPEATED}{position}"
        columns[name] = column

    def resolve(self, query: exp.Expression, scope: Scope) -> Relation:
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
        """The name to find it by. PostgreSQL stores unquoted names in lower case, and the engines of the
        lake ignore case."""
        name: str = node.name
        if self.is_lake_engine:
            if name != name.lower():
                self._names_with_capitals.add(name.lower())
            return name.lower()
        quoted = bool(node.args.get("quoted"))
        return name.lower() if self._dialect == "postgres" and not quoted else name

    def _with_ctes(self, query: exp.Expression, scope: Scope) -> Scope:
        clause = query.args.get("with_")
        if clause is None:
            return scope
        ctes = dict(scope.ctes)
        for cte in clause.expressions:
            name = self.identifier(cte.args["alias"].this)
            inside = Scope(ctes=ctes, outer=scope.outer, has_structs=self.is_lake_engine)
            ctes[name] = self._cte(cte, inside, bool(clause.args.get("recursive")))
        return replace(scope, ctes=ctes)

    def _cte(self, cte: exp.CTE, scope: Scope, recursive: bool) -> Relation:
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
        columns: dict[str, QueryColumn] = {}
        for name, column in zip([*names, *kept], relation.columns.values(), strict=True):
            unnamed = name.startswith(_WITHOUT_NAME)
            self.add_column(columns, None if unnamed else name, column)
        return Relation(columns, row_inputs=relation.row_inputs, row_unknowns=relation.row_unknowns)

    def _set_operation(self, query: exp.SetOperation, scope: Scope) -> Relation:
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
            name: replace(_merged([first, second]), name=first.name)
            for (name, first), second in zip(left.columns.items(), right.columns.values(), strict=True)
        }
        if query.args.get("distinct"):
            inputs, unknowns = _as_row_inputs(columns.values(), GROUP_BY, "UNION without ALL")
            row_inputs += inputs
            row_unknowns = (*row_unknowns, *unknowns)
        return Relation(columns, row_inputs=unique_inputs(row_inputs), row_unknowns=row_unknowns)

    def from_item(self, item: exp.Expression, scope: Scope) -> tuple[str, Relation]:
        if isinstance(item, exp.Table):
            return self._table(item, scope)
        if isinstance(item, exp.Subquery):
            alias = item.args.get("alias")
            # DuckDB lets a subquery read the tables before it, as if it said LATERAL.
            outer = scope if self.is_duckdb and (scope.relations or scope.outer) else None
            inside = Scope(ctes=scope.ctes, outer=outer, has_structs=self.is_lake_engine)
            relation = self._renamed(self.resolve(item, inside), alias)
            return (self.identifier(alias.this) if alias and alias.this else ""), relation
        raise UnresolvedError(f"the query reads from {type(item).__name__.upper()}")

    def _table(self, item: exp.Table, scope: Scope) -> tuple[str, Relation]:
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
        return label, self._renamed(self._table_relation(dataset, name), alias)

    def _table_relation(self, dataset: Dataset, name: str) -> Relation:
        columns = self._read_columns(dataset)
        if columns is None:
            return Relation(table=dataset, doubtful_names=self._names_with_capitals)
        known = {
            column.name.lower(): QueryColumn((InputField(dataset, column.name, COPIED),), name=column.name)
            for column in columns
        }
        return Relation(known, label=f"the table `{name}`")


class _SelectResolver:
    def __init__(self, queries: _QueryResolver, select: exp.Select, scope: Scope):
        _refuse_unknown_clauses(select, _SELECT_CLAUSES | ({"qualify"} if queries.is_duckdb else set()))
        self._queries = queries
        self._select = select
        self._scope = Scope(ctes=scope.ctes, outer=scope.outer, has_structs=queries.is_lake_engine)
        self._row_inputs: list[InputField] = []
        self._row_unknowns: list[str] = []
        self._columns: dict[str, QueryColumn] = {}
        self._open_stars: list[Relation] = []
        self._aliases: dict[str, QueryColumn] = {}

    def resolve(self) -> Relation:
        self._read_sources()
        for item in self._select.expressions:
            self._add_projection(item)
        self._read_row_clauses()
        star, unknown_star = self._star()
        return Relation(
            self._columns,
            star=star,
            unknown_star=unknown_star,
            row_inputs=unique_inputs(self._row_inputs),
            row_unknowns=tuple(dict.fromkeys(self._row_unknowns)),
        )

    def _read_sources(self) -> None:
        source = self._select.args.get("from_")
        if source is not None:
            self._add_relation(source.this)
        joins = self._select.args.get("joins") or []
        if self._queries.is_lake_engine:
            for join in joins:
                self._add_joined_relation(join)
                self._add_join(join)
            return
        merged = {}
        for join in joins:
            self._add_joined_relation(join)
            for node in join.args.get("using") or []:
                name = self._queries.identifier(node)
                merged[name] = QueryColumn(unknown=f"`{name}` is merged from two tables by USING")
        self._scope = replace(self._scope, merged_columns=merged)
        for join in joins:
            self._add_join(join)

    def _add_joined_relation(self, join: exp.Join) -> None:
        _refuse_unknown_clauses(join, _JOIN_CLAUSES)
        if (join.args.get("kind") or "").upper() not in _JOIN_KINDS:
            raise UnresolvedError(f"the query uses {join.args['kind']} JOIN, which is not supported")
        before = self._scope
        label, relation = self._add_relation(join.this)
        if self._queries.is_lake_engine:
            for node in join.args.get("using") or []:
                self._merge_column(join, self._queries.identifier(node), before, relation)

    def _add_relation(self, item: exp.Expression) -> tuple[str, Relation]:
        label, relation = self._queries.from_item(item, self._scope)
        if label in self._scope.relations:
            raise UnresolvedError(f"two tables of the query are named `{label}`")
        self._scope = replace(self._scope, relations={**self._scope.relations, label: relation})
        self._row_inputs += relation.row_inputs
        self._row_unknowns += relation.row_unknowns
        return label, relation

    def _add_join(self, join: exp.Join) -> None:
        self._add_row_expression(join.args.get("on"), JOIN, "JOIN ON")
        if self._queries.is_lake_engine:
            return
        relations = self._scope.relations
        for node in join.args.get("using") or []:
            name = self._queries.identifier(node)
            if len(relations) > 2:  # noqa: PLR2004 - with two tables, both own the column
                self._row_unknowns.append(f"JOIN USING `{name}`: more than two tables can own it")
                continue
            self._add_row_columns([r.lookup(name) for r in relations.values()], JOIN, "JOIN USING")

    def _merge_column(self, join: exp.Join, name: str, before: Scope, joined: Relation) -> None:
        """The value of a USING column without a table name: Trino takes the first of both that is not NULL,
        and in DuckDB it depends on the side of the join."""
        left, right = replace(before, outer=None).lookup("", name), joined.lookup(name)
        self._add_row_columns([left, right], JOIN, "JOIN USING")
        side = "FULL" if self._queries.is_trino else (join.args.get("side") or "").upper()
        both = QueryColumn(unique_inputs(i.changed(_COMPUTED) for i in (*left.inputs, *right.inputs)))
        value = {"RIGHT": right, "FULL": both}.get(side, left)
        if side == "FULL" and (left.unknown or right.unknown):
            value = QueryColumn(unknown=left.unknown or right.unknown)
        self._scope = replace(self._scope, merged_columns={**self._scope.merged_columns, name: value})

    def _read_row_clauses(self) -> None:
        arguments = self._select.args
        plain = self._scope
        self._scope = self._with_aliases()
        self._add_row_expression(_inner(arguments.get("where")), FILTER, "WHERE")
        self._scope = self._with_aliases(alias_may_win=True)
        self._add_row_expression(_inner(arguments.get("having")), FILTER, "HAVING")
        self._scope = self._with_aliases()
        self._add_grouping(arguments.get("group"))
        self._add_row_expression(_inner(arguments.get("qualify")), FILTER, "QUALIFY")
        distinct = arguments.get("distinct")
        if distinct is not None:
            self._add_distinct(distinct)
        limits = [clause for clause in (arguments.get("limit"), arguments.get("offset")) if clause]
        if any(clause.find(exp.Column, exp.Query) for clause in limits):
            self._row_unknowns.append("the number of rows in LIMIT or OFFSET is computed")
        if limits or (distinct and distinct.args.get("on")):
            self._add_order(arguments.get("order"))
        self._scope = plain

    def _with_aliases(self, alias_may_win: bool = False) -> Scope:
        """DuckDB accepts an output name almost everywhere; the others only in GROUP BY and ORDER BY."""
        if not self._queries.is_duckdb:
            return self._scope
        return replace(self._scope, aliases=self._aliases, alias_may_win=alias_may_win)

    def _add_grouping(self, group: exp.Group | None) -> None:
        if group is None:
            return
        _refuse_unknown_clauses(group, frozenset({"expressions", "all"}))
        if group.args.get("all"):
            self._add_grouping_by_all()
        for item in group.expressions:
            # In DuckDB a source column wins, as everywhere in its scope: only ORDER BY differs.
            by_name = self._queries.is_duckdb and not item.is_int
            column = self._expression(item) if by_name else self._by_position_or_name(item)
            self._add_row_columns([column], GROUP_BY, "GROUP BY")

    def _add_grouping_by_all(self) -> None:
        """Every output without an aggregate is a key."""
        if any(_is_star(item) for item in self._select.expressions):
            self._row_unknowns.append("GROUP BY ALL groups by the columns of a `*`")
            return
        aggregated: set[str] = set()
        for item, column in zip(self._select.expressions, self._columns.values(), strict=True):
            names = {self._queries.identifier(c.this) for c in item.find_all(exp.Column) if not c.table}
            used = [name for name in aggregated & names]
            sources = [replace(self._scope, aliases={}, outer=None).lookup("", name) for name in used]
            if any(not source.missing for source in sources):
                self._row_unknowns.append("GROUP BY ALL: a column may use the output name of an aggregate")
            elif not used and not _has_aggregate(item):
                self._add_row_columns([column], GROUP_BY, "GROUP BY ALL")
            elif isinstance(item, exp.Alias):
                aggregated.add(self._queries.identifier(item.args["alias"]))

    def _add_distinct(self, distinct: exp.Distinct) -> None:
        chosen = distinct.args.get("on")
        if chosen is not None:
            for item in chosen.expressions if isinstance(chosen, exp.Tuple) else [_unwrapped(chosen)]:
                self._add_row_columns([self._by_position_or_name(item)], GROUP_BY, "DISTINCT ON")
            return
        if self._open_stars:
            self._row_unknowns.append("SELECT DISTINCT compares the columns of a `*`")
        self._add_row_columns(self._columns.values(), GROUP_BY, "DISTINCT")

    def _add_order(self, order: exp.Order | None) -> None:
        if self._queries.is_trino:
            self._scope = replace(self._scope, aliases=self._aliases, alias_wins=True)
        for item in order.expressions if order else []:
            if isinstance(item.this, exp.Var):
                self._row_unknowns.append("ORDER BY ALL with a row limit")
                continue
            column = self._by_position_or_name(item.this)
            if self._queries.is_duckdb and isinstance(item.this, exp.Column) and not item.this.table:
                column = self._aliases.get(self._queries.identifier(item.this.this), column)
            self._add_row_columns([column], SORT, "ORDER BY with a row limit")

    def _by_position_or_name(self, node: exp.Expression) -> QueryColumn:
        """GROUP BY and ORDER BY accept an output column by its number or its alias. For Trino the scope says
        whether the alias counts."""
        if node.is_int:
            position = int(node.this) - 1
            columns = list(self._columns.values())
            if self._open_stars or position >= len(columns):
                return QueryColumn(unknown=f"position {node.this} counts the columns of a `*`")
            return columns[position]
        if isinstance(node, exp.Column) and not node.table and not self._queries.is_trino:
            name = self._queries.identifier(node.this)
            if name in self._aliases:
                return self._alias_or_input(name, node)
        return self._expression(node)

    def _alias_or_input(self, name: str, node: exp.Column) -> QueryColumn:
        """The databases and the clauses disagree on which one wins, so both must be the same."""
        output, source = self._aliases[name], self._expression(node)
        if source.unknown is None and output.reads_the_same_as(source):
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

    def _add_projection(self, item: exp.Expression) -> None:
        if _is_star(item):
            for relation in self._star_sources(item):
                self._add_star(relation)
            return
        if self._queries.is_lake_engine:
            _refuse_several_columns_or_rows(item)
        value = item.this if isinstance(item, exp.Alias) else item
        scope = self._scope
        self._scope = self._with_aliases()
        column = replace(self._expression(value), name=self._written_name(item))
        self._scope = scope
        name = self._output_name(item)
        self._add_column(name, column)
        # Trino's ORDER BY finds every output by its name, also the ones without alias.
        if name is not None and (isinstance(item, exp.Alias) or self._queries.is_trino):
            repeated = QueryColumn(unknown=f"two columns are named `{name}`")
            self._aliases[name] = repeated if name in self._aliases else column

    def _add_column(self, name: str | None, column: QueryColumn) -> None:
        if name is not None and name not in self._columns and self._open_stars and self._queries.is_duckdb:
            reason = f"the `*` before `{name}` may have a column with this name, and the first one wins"
            column = QueryColumn(unknown=f"{reason}; the columns of the table are not known")
        self._queries.add_column(self._columns, name, column)

    def _add_star(self, relation: Relation) -> None:
        for name, column in relation.columns.items():
            self._add_column(None if name.startswith(_WITHOUT_NAME) else name, column)
        if not relation.is_closed:
            self._open_stars.append(relation)

    def _star_sources(self, item: exp.Expression) -> list[Relation]:
        """The relations whose columns a ``*`` passes through."""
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

    def _star(self) -> tuple[Relation | None, str | None]:
        """One open relation can sit behind the ``*``; with two, a column could be from either."""
        if not self._open_stars:
            return None, None
        if len(self._open_stars) > 1:
            return None, "a `*` over more than one table: its columns can belong to any of them"
        return self._open_stars[0], None

    def _written_name(self, item: exp.Expression) -> str | None:
        if isinstance(item, exp.Alias):
            return str(item.alias)
        if isinstance(item, exp.Column) and self._queries.is_duckdb:
            table = self._queries.identifier(item.args["table"]) if item.table else ""
            return self._scope.lookup(table, self._queries.identifier(item.this)).name
        if isinstance(item, exp.Column) and self._queries.is_trino:
            return str(item.name)
        return None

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

    def __init__(self, queries: _QueryResolver, scope: Scope):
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
        is_plain = not table and not node.this.args.get("quoted")
        if is_plain and name.lower() in self._queries.values_without_column:
            yield from self._value_or_column(name.lower())
            return
        yield from self._scope.lookup(table, name).required_inputs()

    def _value_or_column(self, name: str) -> Iterator[InputField]:
        """In DuckDB a real column named, for example, ``user`` wins over the value."""
        if not self._queries.is_duckdb:
            return
        if not self._scope.is_closed:
            raise UnresolvedError(f"`{name}` is a column if a table has one with this name")
        found = self._scope.lookup("", name)
        if not found.missing:
            yield from found.required_inputs()

    def _computed(self, node: exp.Expression) -> Iterator[InputField]:
        if isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc)):
            self._refuse_unknown_function(node)
            return
        unsupported = _NOT_SUPPORTED_IN_DUCKDB if self._queries.is_duckdb else ()
        if isinstance(node, (*_NOT_SUPPORTED, *unsupported)):
            raise UnresolvedError(f"`{node.sql()}` is not supported")
        if isinstance(node, exp.Func) and node.sql_name().lower() in self._queries.values_without_column:
            yield from self._value_or_column(node.sql_name().lower())
        yield from self._all(node.iter_expressions(), _COMPUTED)

    def _refuse_unknown_function(self, node: exp.Expression) -> None:
        """In DuckDB, ``error()`` gives no value, it stops the job; and nobody can define a function there."""
        if self._queries.is_duckdb and (node.name.lower() == "error" or not node.expressions):
            return
        raise UnresolvedError(f"it calls `{node.name}`, a function the parser does not know")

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
        ordered = [
            item.this for child in arguments if isinstance(child, exp.Order) for item in child.expressions
        ]
        if isinstance(node, (exp.ArgMax, exp.ArgMin)):  # the row with the highest or lowest second argument
            ordered.append(node.expression)
            arguments = [child for child in arguments if child is not node.expression]
        values = [child.this if isinstance(child, exp.Order) else child for child in arguments]
        yield from self._all(values, _AGGREGATED)
        yield from self._all(ordered, _ORDERED)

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
        spec = node.args.get("spec")
        frame = [value for value in spec.args.values() if isinstance(value, exp.Expression)] if spec else []
        yield from self._all([*(node.args.get("partition_by") or []), *ordering, *frame], _WINDOWED)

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

    def _inner_scope(self) -> Scope:
        return Scope(ctes=self._scope.ctes, outer=self._scope, has_structs=self._queries.is_lake_engine)

    def _inner_relation(self, node: exp.Expression) -> Relation:
        relation = self._queries.resolve(node, self._inner_scope())
        if relation.row_unknowns:
            raise UnresolvedError(relation.row_unknowns[0])
        return relation


def _refuse_unknown_clauses(node: exp.Expression, known: frozenset[str]) -> None:
    unknown = sorted(name for name, value in node.args.items() if value and name not in known)
    if unknown:
        raise UnresolvedError(f"the query uses {unknown[0].strip('_').upper()}, which is not supported")


def _refuse_several_columns_or_rows(item: exp.Expression) -> None:
    """DuckDB and Trino: one item of the SELECT can stand for many columns, or make many rows of one."""
    for node in _nodes_of_this_query(item):
        is_star = isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count)
        makes_rows = isinstance(node, exp.Anonymous) and node.name.lower() == "generate_subscripts"
        if is_star or makes_rows or isinstance(node, (exp.Columns, exp.UDTF)):
            raise UnresolvedError(f"`{item.sql(DUCKDB)}` can give more than one column or row")


def _nodes_of_this_query(item: exp.Expression) -> Iterator[exp.Expr]:
    for node in item.walk(prune=lambda node: isinstance(node, exp.Query)):
        if not isinstance(node, exp.Query):
            yield node


def _has_aggregate(item: exp.Expression) -> bool:
    return any(isinstance(node, exp.AggFunc) for node in _nodes_of_this_query(item))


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
