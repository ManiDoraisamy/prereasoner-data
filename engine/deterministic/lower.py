"""Lower the supported typed SQL AST subset into the shared dual-emitter plan."""

from __future__ import annotations

import keyword
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass, replace
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from engine.deterministic.plan import (
    AggregateValue,
    AnalysisPlan,
    AntiJoinView,
    AverageValue,
    BinaryValue,
    CalculatedView,
    ColumnSpec,
    ColumnValue,
    CombinedView,
    CrossView,
    FilteredView,
    FunctionValue,
    JunctionValue,
    LiteralValue,
    MergeKey,
    PredicateValue,
    ProjectedView,
    ReducedView,
    RelationshipSpec,
    RunView,
    SelectedValue,
    SortedView,
    SortValue,
    SpanValue,
    TableSpec,
    Value,
    ViewValue,
)
from engine.numeric import coerce_numeric
from engine.sql_ast import (
    Abs,
    Aggregate,
    BinaryExpr,
    BlankAsZero,
    BooleanExpr,
    ColumnRef,
    Comparison,
    DatePart,
    DateSpan,
    InPredicate,
    Lower,
    Literal,
    LongestRun,
    Rounded,
    RowAverage,
    ScalarSubquery,
    SelectItem,
    SelectQuery,
    Star,
    SubquerySource,
)
from engine.sql_ast import SQLType as ASTType
from engine.sql_ast import and_predicates, share_aggregate
from engine.sql_schema import is_surrogate_key


_UNBOUND: Mapping = MappingProxyType({})


def _outer_nodes(node, kind):
    """Every node of a kind in an AST node, in tree order, not looking inside scalar subqueries."""
    if isinstance(node, kind):
        yield node
    if isinstance(node, ScalarSubquery):
        return
    if is_dataclass(node) and not isinstance(node, type):
        for field in fields(node):
            yield from _outer_nodes(getattr(node, field.name), kind)
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _outer_nodes(item, kind)


class UnsupportedDeterministicPlan(ValueError):
    """The SQL AST is valid, but is not yet in the deliberately small dual subset."""


def lower_select_query(
    slug: str,
    query: SelectQuery,
    schema: Sequence[Mapping[str, object]],
    foreign_keys: Sequence[Mapping[str, object]],
    *,
    expand_stars: bool = False,
) -> AnalysisPlan:
    """Build one linear plan branch without parsing or reverse-engineering rendered SQL.

    ``expand_stars`` is used only when a decomposition leaf has already been selected by
    the typed planner.  The AST's wildcard is expanded against that same schema, in SQL
    source order, so the dual plan has named values for both emitters.  The ordinary
    single-query path keeps rejecting wildcards until it has an explicit projection
    contract; decomposition is the one bounded path where preserving ``SELECT *``
    semantics is required to avoid rejecting an otherwise valid natural-language leaf.
    """
    if isinstance(query.from_table, SubquerySource):
        return _lower_over_groups(slug, query, schema, foreign_keys)
    if not isinstance(query.from_table, str) or query.from_alias is not None:
        raise UnsupportedDeterministicPlan(
            "aliases are not supported"
        )
    scalar_aggregate = (
        bool(query.select)
        and not query.group_by
        and all(isinstance(item.expression, Aggregate) for item in query.select)
    )
    harmless_scalar_order = scalar_aggregate and (
        not query.order_by or query.limit in (None, 1)
    )
    if query.limit is not None and not query.order_by and not harmless_scalar_order:
        raise UnsupportedDeterministicPlan("unordered LIMIT is not supported")
    if any(join.alias is not None or join.kind != "INNER" for join in query.joins):
        raise UnsupportedDeterministicPlan("only unaliased inner joins are supported")
    # A query may rank by a value it does not show ("the customers' names, by total spend"): each such term is
    # computed beside the shown values under a name of its own, and the sort keeps only the shown ones.
    shown_names = _select_names(query.select)
    ranking_only = () if harmless_scalar_order else tuple(dict.fromkeys(
        term.expression for term in query.order_by
        if term.expression not in {item.expression for item in query.select}
    ))
    if ranking_only:
        if query.distinct:
            raise UnsupportedDeterministicPlan("DISTINCT cannot rank by an unprojected expression")
        used = set(shown_names)
        query = replace(query, select=query.select + tuple(
            SelectItem(expression, _next_unique(f"rank_{index}", used))
            for index, expression in enumerate(ranking_only, 1)
        ))

    table_order = (query.from_table,) + tuple(join.table for join in query.joins)
    if len(table_order) != len(set(table_order)):
        raise UnsupportedDeterministicPlan("self joins are not supported")
    columns_by_table: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for column in schema:
        columns_by_table[str(column["table"])].append(column)
    missing = [table for table in table_order if table not in columns_by_table]
    if missing:
        raise UnsupportedDeterministicPlan(f"schema is missing tables: {missing}")
    if expand_stars:
        query = _expand_projection_stars(query, table_order, columns_by_table)

    table_attributes = _unique_names(table_order)
    class_names = _unique_class_names(table_order)
    column_attributes = {
        table: _unique_names(
            tuple(str(column["name"]) for column in columns_by_table[table])
        )
        for table in table_order
    }
    edges = _relationship_edges(query, foreign_keys, set(table_order))
    scalar_edges = []
    for source, target, local, remote in edges:
        if _stable_orm_key(remote, columns_by_table[target]):
            scalar_edges.append((source, target, local, remote))
        elif _stable_orm_key(local, columns_by_table[source]):
            scalar_edges.append((target, source, remote, local))
        else:
            raise UnsupportedDeterministicPlan(
                "join has no proven scalar relationship target"
            )
    edges = tuple(scalar_edges)
    preferred_keys: dict[str, list[tuple[str, ...]]] = defaultdict(list)
    for source, target, local_columns, remote_columns in edges:
        del source, local_columns
        preferred_keys[target].append(remote_columns)
    primary_keys: dict[str, set[str]] = {}
    for table in table_order:
        id_columns = tuple(
            str(column["name"])
            for column in columns_by_table[table]
            if is_surrogate_key(str(column["name"]))
        )
        all_columns = tuple(str(column["name"]) for column in columns_by_table[table])
        candidates = [*preferred_keys[table]]
        candidates.extend((column,) for column in id_columns)
        if id_columns:
            candidates.append(id_columns)
        candidates.append(all_columns)
        selected = next(
            (
                candidate
                for candidate in dict.fromkeys(candidates)
                if _stable_orm_key(candidate, columns_by_table[table])
            ),
            None,
        )
        if selected is None:
            # SQLite's row identity is unique in the request's database, which no statement changes
            # (engine/prepared.py). It keeps duplicate input rows without changing the upload.
            selected = (_row_identity(columns_by_table[table]),)
        primary_keys[table] = set(selected)

    relationships_by_table: dict[str, list[RelationshipSpec]] = defaultdict(list)
    used_relationship_attributes: dict[str, set[str]] = defaultdict(set)
    for source, target, local_columns, remote_columns in edges:
        proposed = (
            column_attributes[source][local_columns[0]]
            if len(local_columns) == 1
            else table_attributes[target]
        )
        attribute = _next_unique(proposed, used_relationship_attributes[source])
        relationships_by_table[source].append(
            RelationshipSpec(attribute, target, local_columns, remote_columns)
        )

    table_specs = tuple(
        TableSpec(
            name=table,
            class_name=class_names[table],
            attribute=table_attributes[table],
            schema="conversation",
            columns=tuple(
                ColumnSpec(
                    name=str(column["name"]),
                    attribute=column_attributes[table][str(column["name"])],
                    type=_column_type(column),
                    primary_key=str(column["name"]) in primary_keys[table],
                    nullable=_column_nullable(column),
                )
                for column in columns_by_table[table]
            )
            + tuple(
                ColumnSpec(
                    identity,
                    _next_unique(
                        "_orm_row_identity", set(column_attributes[table].values())
                    ),
                    ASTType.INTEGER,
                    True,
                    False,
                )
                for identity in sorted(primary_keys[table])
                if identity not in {str(column["name"]) for column in columns_by_table[table]}
            ),
            relationships=tuple(relationships_by_table[table]),
        )
        for table in table_order
    )

    views = [CombinedView(f"{slug}_combined", table_order)]
    # A key no line of a subquery holds (a column NOT IN a SELECT, ANDed into the filter: the program language's
    # absence) keeps the rows an anti-join on that key keeps; the subquery lowers as its own branch, as a scalar
    # subquery does, and the rest of the filter reads the same projected values.
    terms = query.where.terms if isinstance(query.where, BooleanExpr) and query.where.operator == "AND" else (query.where,)
    absent = tuple(term for term in terms if isinstance(term, InPredicate) and term.negated and isinstance(term.left, ColumnRef) and isinstance(term.source, SelectQuery))
    if absent:
        query = replace(query, where=and_predicates(term for term in terms if term not in absent))
    # A row filter may compare with a scalar subquery ("the line after the first line a condition keeps": a line
    # number above the MIN of the kept lines' numbers). Each subquery lowers as its own branch, as a calculation's do;
    # the merge stages take value relations, so the columns the query reads are projected into named values first,
    # crossed with each branch's one value, and every later stage reads those names (`bound`). A longest run holds its lines
    # to a condition of its own, which may compare so too ("the longest streak of days above the average", 2026-12-29).
    anchors = tuple(dict.fromkeys(_outer_nodes(
        (query.where, *(item.expression.predicate for item in query.select if isinstance(item.expression, LongestRun))), ScalarSubquery)))
    bound: dict[object, str] = {}
    if anchors or absent:
        refs = tuple(dict.fromkeys(_outer_nodes(query, ColumnRef)))
        names = _bound_names(refs)
        bound.update(zip(refs, names, strict=True))
        views.append(ProjectedView(rows_view(slug), views[-1].name, tuple(
            SelectedValue(name, ColumnValue(ref.table, ref.name)) for ref, name in zip(refs, names, strict=True))))
        rows = views[-1].name
        for at, anchor in enumerate(anchors, 1):
            if not isinstance(anchor.query, SelectQuery):
                raise UnsupportedDeterministicPlan("a filter compares with a scalar SELECT")
            branch = lower_select_query(f"{slug}_anchor_{at}", anchor.query, schema, foreign_keys)
            table_specs = _with_tables(table_specs, branch)
            views.extend(branch.views)
            rows, bound[anchor] = _beside(views, slug, at, rows, str(branch.output), branch.view_columns()[str(branch.output)])
        # the lines' own conditions first, then the key no line holds, as the reading says them ("where Tier is Gold, and
        # whose Customer no line on orders holds"): kept after it, a condition over no line left showed no sheet (2026-12-25)
        if absent and query.where is not None:
            views.append(FilteredView(f"{slug}_filtered", rows, _predicate(query.where, bound)))
            rows = views[-1].name
        for at, term in enumerate(absent, 1):
            if term.left not in bound:
                raise UnsupportedDeterministicPlan("an absent key is a column the query reads")
            branch = lower_select_query(f"{slug}_held_{at}", term.source, schema, foreign_keys)
            outputs = branch.view_columns()[str(branch.output)]
            if len(outputs) != 1:
                raise UnsupportedDeterministicPlan("a NOT IN subquery has one output")
            table_specs = _with_tables(table_specs, branch)
            views.extend(branch.views)
            views.append(AntiJoinView(f"{slug}_absent_{at}", rows, str(branch.output), (MergeKey(bound[term.left], outputs[0]),)))
            rows = views[-1].name
    views = shared_entries(views)
    if query.where is not None and not absent:
        views.append(
            FilteredView(
                f"{slug}_filtered",
                views[-1].name,
                _predicate(query.where, bound),
            )
        )
    # The longest run of the rows the filter keeps, in order (engine/sql_ast.py LongestRun): one value, selected alone.
    if any(isinstance(item.expression, LongestRun) for item in query.select):
        run = query.select[0].expression
        if len(query.select) != 1 or not isinstance(run, LongestRun) or query.group_by or query.order_by or query.distinct:
            raise UnsupportedDeterministicPlan("a longest run is selected alone")
        views.append(RunView(f"{slug}_run", views[-1].name, _select_names(query.select)[0],
                             _predicate(run.predicate, bound), _value(run.order, bound)))
        try:
            return AnalysisPlan(slug, table_specs, tuple(views))
        except (ValueError, TypeError) as exc:
            raise UnsupportedDeterministicPlan(str(exc)) from exc

    # A share (sql_ast.share_of) is its part, aggregated with the rest, over the same aggregate of every
    # row the query reads: the whole, crossed in after the reduction and divided out.
    shares = {
        index: part
        for index, item in enumerate(query.select)
        if (part := share_aggregate(item.expression, query)) is not None
    }
    # A size of an aggregate ("biggest by size") is its aggregate, reduced with the rest, with the sign dropped after.
    sizes = {
        index: item.expression.operand
        for index, item in enumerate(query.select)
        if isinstance(item.expression, Abs) and isinstance(item.expression.operand, Aggregate)
    }
    # A figure worked out of the groups' own ("each region's returned orders over all of its orders", its March total
    # less its January total, its share of the total of every region): its aggregates are reduced with the rest, each
    # once, and the arithmetic is a column beside them; a value of its own query in it (the total of every region) is
    # crossed in before it.
    worked = {
        index: item.expression
        for index, item in enumerate(query.select)
        if index not in shares and index not in sizes and not isinstance(item.expression, Aggregate)
        and next(_outer_nodes(item.expression, Aggregate), None) is not None
    }
    parts: dict[Aggregate, str] = {}
    for aggregate in _outer_nodes(tuple(worked.values()), Aggregate):
        parts.setdefault(aggregate, f"figure_{len(parts) + 1}")
    if query.having is not None and not worked:
        raise UnsupportedDeterministicPlan("groups are kept only by a figure worked out of their own")
    aggregates = [
        item for index, item in enumerate(query.select)
        if isinstance(item.expression, Aggregate) or index in shares or index in sizes or index in worked
    ]
    if aggregates:
        if any(
            not isinstance(item.expression, (Aggregate, ColumnRef, DatePart)) and index not in shares and index not in sizes and index not in worked
            for index, item in enumerate(query.select)
        ):
            raise UnsupportedDeterministicPlan(
                "grouped projections may contain only group columns and aggregates"
            )
        calculations = []
        aggregate_values = []
        output_names = _select_names(query.select)
        for index, (item, output_name) in enumerate((
            *zip(query.select, output_names, strict=True),
            *((SelectItem(aggregate), name) for aggregate, name in parts.items()),
        )):
            expression = shares.get(index, sizes.get(index, item.expression))
            if index in shares or index in sizes:
                output_name = f"{output_name}_part"
            if not isinstance(expression, Aggregate):
                continue
            if expression.distinct:
                # a column's different values, or the different years or months of a date column's days ("how many
                # different years does the order date cover"): the period is a column of its own first. Each group's own
                # where the query groups ("who worked on every different day": the days of each name, 2026-12-25), beside
                # its other figures and in its order ("different clients and orders for each region", 2026-12-26)
                period = isinstance(expression.operand, DatePart) and isinstance(expression.operand.operand, ColumnRef)
                if expression.function != "COUNT" or not (isinstance(expression.operand, ColumnRef) or period) or query.having is not None or shares:
                    raise UnsupportedDeterministicPlan(
                        "a COUNT(DISTINCT column) counts a column's values, or a date's periods, beside no share"
                    )
            # a figure of a date column's years or months, the different ones counted or the latest or the earliest
            # ("in the last year of the data"): the period is a column of its own first, which the figure then reads
            of_period = (isinstance(expression.operand, DatePart) and isinstance(expression.operand.operand, ColumnRef)
                         and (expression.distinct or expression.function in ("MIN", "MAX")))
            # a figure of each line's span between two of its date columns ("the average days from order date to ship
            # date"): the days are a column of their own first, which the figure then reads
            of_span = isinstance(expression.operand, DateSpan)
            if isinstance(expression.operand, Star):
                operand = None
            elif isinstance(expression.operand, (BinaryExpr, Abs, RowAverage)) or of_period or of_span:
                calculated_name = f"aggregate_operand_{index + 1}"
                calculations.append(
                    SelectedValue(calculated_name, _value(expression.operand, bound))
                )
                operand = ViewValue(calculated_name)
            else:
                operand = _value(expression.operand, bound)
            aggregate_values.append(
                AggregateValue(output_name, expression.function, operand, distinct=expression.distinct, second=_second(expression, bound),
                               where=None if expression.where is None else _predicate(expression.where, bound))
            )
        if calculations:
            views.append(
                CalculatedView(
                    f"{slug}_calculated", views[-1].name, tuple(calculations)
                )
            )
        # A group is a column or a period of a date column ("total amount by month" groups by its year-month).
        group_items = [
            item for item in query.select if isinstance(item.expression, (ColumnRef, DatePart))
        ]
        if (
            {item.expression for item in group_items} != set(query.group_by)
            or list(query.select[: len(group_items)]) != group_items
        ):
            raise UnsupportedDeterministicPlan(
                "projected group columns must match GROUP BY and precede aggregates"
            )
        grouped = [
            SelectedValue(name, _value(item.expression, bound))
            for item, name in zip(query.select, output_names, strict=True)
            if isinstance(item.expression, (ColumnRef, DatePart))
        ]
        views.append(
            ReducedView(
                f"{slug}_total",
                views[-1].name,
                tuple(aggregate_values),
                tuple(grouped),
            )
        )
        if worked:
            figures: dict[object, str] = dict(parts)
            rows = views[-1].name
            for at, whole in enumerate(dict.fromkeys(_outer_nodes(tuple(worked.values()), ScalarSubquery)), len(anchors) + 1):
                branch = lower_select_query(f"{slug}_anchor_{at}", whole.query, schema, foreign_keys)
                table_specs = _with_tables(table_specs, branch)
                views.extend(branch.views)
                rows, figures[whole] = _beside(views, slug, at, rows, str(branch.output), branch.view_columns()[str(branch.output)])
            views.append(CalculatedView(f"{slug}_calculated" + ("_2" if calculations else ""), rows, tuple(     # numbered after the one that works a line's own out
                SelectedValue(output_names[index], _value(expression, figures)) for index, expression in worked.items())))
            if query.having is not None:     # the groups the figure cannot be worked out for are in no answer
                views.append(FilteredView(f"{slug}_kept", views[-1].name, _predicate(query.having, {
                    item.expression: name for item, name in zip(query.select, output_names, strict=True)})))
            views.append(ProjectedView(f"{slug}_result", views[-1].name, tuple(SelectedValue(name, ViewValue(name)) for name in output_names)))
        if sizes:
            views.append(
                CalculatedView(
                    f"{slug}_sizes",
                    views[-1].name,
                    tuple(
                        SelectedValue(output_names[index], FunctionValue("ABS", ViewValue(f"{output_names[index]}_part")))
                        for index in sizes
                    ),
                )
            )
            views.append(
                ProjectedView(
                    f"{slug}_sized",
                    views[-1].name,
                    tuple(SelectedValue(name, ViewValue(name)) for name in output_names),
                )
            )
        if shares:
            wholes = []
            for index, part in shares.items():
                if not isinstance(part.operand, (ColumnRef, Star)) or part.distinct:
                    raise UnsupportedDeterministicPlan("a share of a calculated or distinct aggregate")
                operand = None if isinstance(part.operand, Star) else _value(part.operand)
                wholes.append(AggregateValue(f"{output_names[index]}_whole", part.function, operand, second=_second(part)))
            total = views[-1].name
            views.append(ReducedView(f"{slug}_whole", views[0].name, tuple(wholes)))
            views.append(CrossView(f"{slug}_with_whole", total, views[-1].name))
            views.append(
                CalculatedView(
                    f"{slug}_shares",
                    views[-1].name,
                    tuple(
                        SelectedValue(
                            output_names[index],
                            BinaryValue(
                                ViewValue(f"{output_names[index]}_part"),
                                "/",
                                ViewValue(f"{output_names[index]}_whole"),
                            ),
                        )
                        for index in shares
                    ),
                )
            )
            views.append(
                ProjectedView(
                    f"{slug}_result",
                    views[-1].name,
                    tuple(SelectedValue(name, ViewValue(name)) for name in output_names),
                )
            )
    else:
        if query.group_by:
            raise UnsupportedDeterministicPlan(
                "GROUP BY without an aggregate is not supported"
            )
        if any(isinstance(item.expression, Star) for item in query.select):
            raise UnsupportedDeterministicPlan("SELECT * projection is not supported")
        values = tuple(
            SelectedValue(name, _value(item.expression, bound))
            for item, name in zip(
                query.select, _select_names(query.select), strict=True
            )
        )
        views.append(ProjectedView(f"{slug}_result", views[-1].name, values))
    if query.distinct:
        # DISTINCT identifies the whole projected tuple. Grouping carries all
        # source-row occurrences into that tuple without choosing a duplicate.
        views.append(ReducedView(
            f"{slug}_distinct", views[-1].name, (),
            tuple(SelectedValue(name, ViewValue(name)) for name in _select_names(query.select)),
        ))
    if query.order_by and not harmless_scalar_order:
        output_names = _select_names(query.select)
        order = []
        for term in query.order_by:
            index = next(
                (
                    index
                    for index, item in enumerate(query.select)
                    if item.expression == term.expression
                ),
                None,
            )
            if index is None:
                raise UnsupportedDeterministicPlan(
                    "ORDER BY expressions must be present in the emitted projection"
                )
            order.append(
                SortValue(
                    ViewValue(output_names[index]), term.direction.upper() == "DESC"
                )
            )
        # Deterministic tie order makes Python/SQL previews and downstream
        # Cartesian products stable without changing the requested ranking.
        ordered_names = {
            item.value.name
            for item in order
            if isinstance(item.value, ViewValue)
        }
        for name in output_names:
            if name not in ordered_names:
                order.append(SortValue(ViewValue(name), False))
        views.append(
            SortedView(
                f"{slug}_top_results" if query.limit is not None else f"{slug}_sorted",
                views[-1].name,
                tuple(order),
                query.limit,
                len(query.order_by) if query.with_ties else 0,
                shown_names if ranking_only else (),
                query.offset,
                query.within,
            )
        )
    try:
        return AnalysisPlan(slug, table_specs, tuple(views))
    except (ValueError, TypeError) as exc:
        raise UnsupportedDeterministicPlan(str(exc)) from exc


def _with_tables(specs: tuple[TableSpec, ...], branch: AnalysisPlan) -> tuple[TableSpec, ...]:
    """The plan's tables with those a branch reads; a table the query reads keeps its own spec."""
    held = {spec.name for spec in specs}
    return (*specs, *(table for table in branch.tables if table.name not in held))


def _beside(views: list, prefix: str, at: int, rows: str, last: str, outputs: Sequence[str]) -> tuple[str, str]:
    """A scalar subquery's one value beside every row of a stage: its branch's last view named, then crossed in. The
    stage that holds both, and the value's name there."""
    if len(outputs) != 1:
        raise UnsupportedDeterministicPlan("a scalar subquery has one output")
    name = f"anchor_{at}"
    views.append(ProjectedView(f"{prefix}_{name}_value", last, (SelectedValue(name, ViewValue(outputs[0])),)))
    views.append(CrossView(f"{prefix}_anchored_{at}", rows, views[-1].name))
    return views[-1].name, name


def _lower_over_groups(
    slug: str,
    query: SelectQuery,
    schema: Sequence[Mapping[str, object]],
    foreign_keys: Sequence[Mapping[str, object]],
) -> AnalysisPlan:
    """A query over the rows of a grouped query (a derived table): "how many countries have more than 10 billionaires"
    counts the groups whose own count passes 10, where one statement over the lines can only count lines. The grouped
    query lowers as its own branch, as a scalar subquery does, and the outer query's stages read its outputs by name:
    a filter, then one aggregate row over the groups it keeps, or columns of them in a stated order. The filter may
    compare with a scalar subquery; one over the same groups ("the groups above Alabama's own count") reads the
    groups' stage itself, so the groups are computed once and a group that is not there gives no value, where a count
    over its lines would give 0."""
    source = query.from_table
    if not isinstance(source.query, SelectQuery) or not source.query.group_by:
        raise UnsupportedDeterministicPlan("a derived table is a grouped query")
    groups = lower_select_query(f"{slug}_groups", source.query, schema, foreign_keys)
    held = groups.view_columns()[str(groups.output)]
    tables: dict[str, TableSpec] = {table.name: table for table in groups.tables}
    views: list = list(groups.views)

    def over(prefix: str, outer: SelectQuery, alias: str) -> tuple[str, tuple[str, ...]]:
        """The stages of one query over the groups, appended to the plan: its last view and that view's columns."""
        if (outer.joins or outer.group_by or outer.having is not None or outer.distinct or outer.within
                or outer.from_alias is not None or ((outer.limit is not None or outer.with_ties) and not outer.order_by)):
            raise UnsupportedDeterministicPlan("a query over groups filters them, then counts or lists them")
        refs = tuple(dict.fromkeys(_outer_nodes((outer.select, outer.where, outer.order_by), ColumnRef)))
        if any(ref.table != alias or ref.name not in held for ref in refs):
            raise UnsupportedDeterministicPlan("a query over groups reads the groups' own outputs")
        bound: dict[object, str] = {ref: ref.name for ref in refs}
        rows = str(groups.output)
        for at, anchor in enumerate(dict.fromkeys(_outer_nodes(outer.where, ScalarSubquery)), 1):
            inner = anchor.query
            if not isinstance(inner, SelectQuery):
                raise UnsupportedDeterministicPlan("a filter compares with a scalar SELECT")
            if isinstance(inner.from_table, SubquerySource):
                if inner.from_table.query != source.query:
                    raise UnsupportedDeterministicPlan("a filter of groups compares with a value of the same groups")
                last, outputs = over(f"{prefix}_anchor_{at}", inner, inner.from_table.alias)
            else:
                branch = lower_select_query(f"{prefix}_anchor_{at}", inner, schema, foreign_keys)
                for table in branch.tables:     # a table the query reads keeps its own spec
                    tables.setdefault(table.name, table)
                views.extend(branch.views)
                last, outputs = str(branch.output), branch.view_columns()[str(branch.output)]
            rows, bound[anchor] = _beside(views, prefix, at, rows, last, outputs)
        if outer.where is not None:
            views.append(FilteredView(f"{prefix}_filtered", rows, _predicate(outer.where, bound)))
            rows = views[-1].name
        names = _select_names(outer.select)
        if all(isinstance(item.expression, Aggregate) for item in outer.select):
            if outer.order_by:
                raise UnsupportedDeterministicPlan("the groups a filter keeps are counted or read whole")
            views.append(ReducedView(f"{prefix}_total", rows, tuple(
                AggregateValue(name, item.expression.function,
                               None if isinstance(item.expression.operand, Star) else _value(item.expression.operand, bound),
                               distinct=item.expression.distinct, second=_second(item.expression, bound))
                for item, name in zip(outer.select, names, strict=True))))
            return views[-1].name, names
        # an output as it stands, or arithmetic on the outputs of its own row (a figure told in millions)
        if any(not isinstance(item.expression, (ColumnRef, BinaryExpr)) or next(_outer_nodes(item.expression, (Aggregate, ScalarSubquery)), None) is not None for item in outer.select):
            raise UnsupportedDeterministicPlan("a query over groups shows their outputs or aggregates them")
        # A list of groups may be ordered by an output it does not show ("which countries have more than 10", the
        # largest first): it is projected beside the shown ones and the sort keeps only those.
        ranking = tuple(dict.fromkeys(term.expression for term in outer.order_by
                                      if term.expression not in {item.expression for item in outer.select}))
        if any(not isinstance(expression, ColumnRef) for expression in ranking):
            raise UnsupportedDeterministicPlan("groups are ordered by their outputs")
        used = set(names)
        ranked = tuple(_next_unique(f"rank_{index}", used) for index, _ in enumerate(ranking, 1))
        views.append(ProjectedView(f"{prefix}_result", rows, tuple(
            SelectedValue(name, _value(expression, bound))
            for name, expression in (*zip(names, (item.expression for item in outer.select)), *zip(ranked, ranking)))))
        if outer.order_by:
            shown = dict(zip((item.expression for item in outer.select), names)) | dict(zip(ranking, ranked))
            order = [SortValue(ViewValue(shown[term.expression]), term.direction.upper() == "DESC") for term in outer.order_by]
            ordered = {item.value.name for item in order}
            order.extend(SortValue(ViewValue(name), False) for name in names if name not in ordered)     # a stable tie order
            views.append(SortedView(f"{prefix}_top_results" if outer.limit is not None else f"{prefix}_sorted", views[-1].name,
                                    tuple(order), outer.limit, len(outer.order_by) if outer.with_ties else 0, names if ranking else (), outer.offset))
        return views[-1].name, names

    over(slug, query, source.alias)
    try:
        return AnalysisPlan(slug, tuple(tables.values()), tuple(views))
    except (ValueError, TypeError) as exc:
        raise UnsupportedDeterministicPlan(str(exc)) from exc


def lower_calculation(
    slug: str,
    query: SelectQuery,
    schema: Sequence[Mapping[str, object]],
    foreign_keys: Sequence[Mapping[str, object]],
) -> AnalysisPlan:
    """A calculation of scalar subqueries, as a sheet's program states it: ``SELECT (a) - (b)`` over a one-row table,
    nested as (a) / ((b) + (c)). Each subquery lowers as its own branch of the one plan, the branches cross, and the
    calculation reads their values by name. A subquery the calculation states twice, as a change over where it started
    does (((a) - (b)) / (b)), is one branch read twice. Two days subtract to the days between them (a DateSpan from one
    scalar subquery's day to another's): each day is a branch, and the calculation the span between the two. The FROM
    table is only SQL's need for a row and no stage reads it. A branch with no row gives the calculation no row, in
    both programs."""
    if len(query.select) != 1:
        raise UnsupportedDeterministicPlan("a calculation has one output")
    expression = query.select[0].expression
    places = None
    if isinstance(expression, Rounded):     # a figure stated rounded: the calculation, then its rounding
        places, expression = expression.places, expression.operand
    magnitude = isinstance(expression, Abs)
    if magnitude:
        expression = expression.operand
    branches: list[AnalysisPlan] = []
    read_as: dict[SelectQuery, Value] = {}

    def read(node) -> Value:
        if isinstance(node, BinaryExpr):
            left = read(node.left)
            return BinaryValue(left, node.operator, read(node.right))
        if isinstance(node, Literal) and isinstance(node.value, (int, float, Decimal)) and not isinstance(node.value, bool):
            return LiteralValue(Decimal(str(node.value)))      # a stated number a verdict compares with ("above 50")
        if isinstance(node, Literal) and isinstance(node.value, str):
            return LiteralValue(node.value)                     # a stated text an equality verdict compares with ("male")
        if isinstance(node, DateSpan):                          # the days from one branch's day to another's
            if not isinstance(node.start, ScalarSubquery) or not isinstance(node.end, ScalarSubquery):
                raise UnsupportedDeterministicPlan("a calculation's span runs between two scalar subqueries' days")
            start = read(node.start)
            return SpanValue(start, read(node.end), node.unit, node.until, node.timed)
        if not isinstance(node, ScalarSubquery) or not isinstance(node.query, SelectQuery):
            raise UnsupportedDeterministicPlan("a calculation reads scalar subqueries")
        if node.query not in read_as:
            branches.append(lower_select_query(f"{slug}_{len(branches) + 1}", node.query, schema, foreign_keys))
            read_as[node.query] = ViewValue(f"value_{len(branches)}")
        return read_as[node.query]

    calculation = read(expression)
    if not branches:
        raise UnsupportedDeterministicPlan("a calculation reads scalar subqueries")
    tables: dict[str, TableSpec] = {}
    views: list = []
    crossed = None
    for at, branch in enumerate(branches, 1):
        for table in branch.tables:
            tables.setdefault(table.name, table)
        outputs = branch.view_columns()[str(branch.output)]
        if len(outputs) != 1:
            raise UnsupportedDeterministicPlan("a scalar subquery has one output")
        views.extend(branch.views)
        one = ProjectedView(f"{slug}_{at}_value", str(branch.output), (SelectedValue(f"value_{at}", ViewValue(outputs[0])),))
        views.append(one)
        if crossed is None:
            crossed = one.name
        else:
            views.append(CrossView(f"{slug}_{at}_crossed", crossed, one.name))
            crossed = views[-1].name
    if magnitude:
        calculation = FunctionValue("ABS", calculation)
    if places is not None:
        calculation = FunctionValue("ROUND", calculation, places)
    views.append(CalculatedView(f"{slug}_calculated", crossed, (SelectedValue("calculated", calculation),)))
    views.append(ProjectedView(f"{slug}_result", views[-1].name, (SelectedValue(query.select[0].alias or "value", ViewValue("calculated")),)))
    try:
        return AnalysisPlan(slug, tuple(tables.values()), tuple(views))
    except (ValueError, TypeError) as exc:
        raise UnsupportedDeterministicPlan(str(exc)) from exc


def _row_identity(columns: Sequence[Mapping[str, object]]) -> str:
    """The name SQLite reads a table's row identity by: rowid, or one of its other names when the table has a
    column called that (SQLite compares names without case)."""
    taken = {str(column["name"]).lower() for column in columns}
    for name in ("rowid", "_rowid_", "oid"):
        if name not in taken:
            return name
    raise UnsupportedDeterministicPlan("the table's columns hide every name of its row identity")


def _relationship_edges(query, foreign_keys, included):
    declared = []
    for foreign_key in foreign_keys:
        local = foreign_key.get("from_cols") or (foreign_key.get("from_col"),)
        remote = foreign_key.get("to_cols") or (foreign_key.get("to_col"),)
        if None not in local and None not in remote:
            edge = (
                str(foreign_key["from_table"]),
                str(foreign_key["to_table"]),
                tuple(map(str, local)),
                tuple(map(str, remote)),
            )
            if edge[0] in included and edge[1] in included:
                declared.append(edge)

    edges = []
    joined = {query.from_table}
    for join in query.joins:
        pairs = join.predicates
        new_table = join.table
        if all(
            left.table == new_table and right.table in joined for left, right in pairs
        ):
            owners = {right.table for _, right in pairs}
            if len(owners) != 1:
                raise UnsupportedDeterministicPlan(
                    "a composite join must have one existing owner"
                )
            fallback = (
                new_table,
                owners.pop(),
                tuple(left.name for left, _ in pairs),
                tuple(right.name for _, right in pairs),
            )
        elif all(
            right.table == new_table and left.table in joined for left, right in pairs
        ):
            owners = {left.table for left, _ in pairs}
            if len(owners) != 1:
                raise UnsupportedDeterministicPlan(
                    "a composite join must have one existing owner"
                )
            fallback = (
                new_table,
                owners.pop(),
                tuple(right.name for _, right in pairs),
                tuple(left.name for left, _ in pairs),
            )
        else:
            raise UnsupportedDeterministicPlan(
                "join does not extend the existing table graph"
            )
        join_pairs = {
            (left.table, left.name, right.table, right.name) for left, right in pairs
        }
        matching = [
            edge
            for edge in declared
            if join_pairs
            == {
                (edge[0], local, edge[1], remote)
                for local, remote in zip(edge[2], edge[3], strict=True)
            }
            or join_pairs
            == {
                (edge[1], remote, edge[0], local)
                for local, remote in zip(edge[2], edge[3], strict=True)
            }
        ]
        edge = matching[0] if matching else fallback
        if edge not in edges:
            edges.append(edge)
        joined.add(new_table)
    return tuple(edges)


def _predicate(value, bound: Mapping = _UNBOUND) -> PredicateValue:
    if isinstance(value, BooleanExpr):
        return JunctionValue(
            value.operator, tuple(_predicate(term, bound) for term in value.terms), value.held
        )
    if not isinstance(value, Comparison):
        raise UnsupportedDeterministicPlan(
            "only one non-aggregate comparison is supported"
        )
    if value.operator not in {"=", "!=", "<>", ">", "<", ">=", "<=", "IS", "IS NOT", "LIKE", "NOT LIKE"}:
        raise UnsupportedDeterministicPlan(
            f"comparison {value.operator!r} is not supported"
        )
    if value.operator in {"IS", "IS NOT", "LIKE", "NOT LIKE"}:
        return PredicateValue(_value(value.left, bound), value.operator, _value(value.right, bound))
    return PredicateValue(_compared(value.left, value.right, bound), value.operator,
                          _compared(value.right, value.left, bound))


# A SQL numeric literal written as text: what SQLite's column affinity reads as a number.
_SQL_NUMBER = re.compile(r"\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\s*")


def _compared(value, other, bound: Mapping = _UNBOUND) -> Value:
    """``value`` as a comparison with ``other`` reads it. A number written as text and compared with a numeric
    column is that number, as SQLite's column affinity reads it, so the Python program finds the rows the SQL
    program finds: "the names of goods that receive a rating of 10." compared rating with '10.' and the Python
    program kept none (Spider calibration through the request database, 2026-10-27)."""
    if (isinstance(value, Literal) and isinstance(value.value, str) and isinstance(other, ColumnRef)
            and other.type.numeric and _SQL_NUMBER.fullmatch(value.value)):
        return LiteralValue(Decimal(value.value.strip()))
    # SQLite applies a TEXT column's affinity to an integer literal as well.
    # An identifier stored among text values therefore compares with text;
    # comparing Python str/int either silently misses equality or raises.
    if (isinstance(value, Literal) and type(value.value) is int and isinstance(other, ColumnRef)
            and other.type in {ASTType.TEXT, ASTType.DATE}):
        return LiteralValue(str(value.value))
    return _value(value, bound)


def _value(value, bound: Mapping = _UNBOUND) -> Value:
    """An AST value as a plan value. `bound` names the values a stage reads in place of columns and scalar subqueries
    (lower_select_query's filter on a scalar subquery); without it a column is its table's column."""
    if isinstance(value, (ColumnRef, ScalarSubquery, Aggregate, BinaryExpr)) and value in bound:
        return ViewValue(bound[value])
    if isinstance(value, ColumnRef):
        return ColumnValue(value.table, value.name)
    if isinstance(value, Literal):
        literal = value.value
        if value.type is ASTType.DATE and isinstance(literal, str):
            try:
                literal = date.fromisoformat(literal)
            except ValueError as exc:
                raise UnsupportedDeterministicPlan(
                    f"invalid ISO date literal: {literal!r}"
                ) from exc
        elif isinstance(literal, float):
            literal = Decimal(str(literal))
        return LiteralValue(literal)
    if isinstance(value, BinaryExpr):
        return BinaryValue(_value(value.left, bound), value.operator, _value(value.right, bound))
    if isinstance(value, DatePart) and value.part == "day":     # the day of the month
        return FunctionValue("DAY", _value(value.operand, bound))
    if isinstance(value, DatePart):
        return FunctionValue({"year_month": "YEAR_MONTH", "year": "YEAR", "weekday": "WEEKDAY"}.get(value.part, "MONTH"), _value(value.operand, bound))
    if isinstance(value, Lower):
        return FunctionValue("LOWER", _value(value.operand, bound))
    if isinstance(value, Abs):
        return FunctionValue("ABS", _value(value.operand, bound))
    if isinstance(value, BlankAsZero):
        return FunctionValue("BLANK_ZERO", _value(value.operand, bound))
    if isinstance(value, RowAverage):
        return AverageValue(tuple(_value(cell, bound) for cell in value.operands))
    if isinstance(value, DateSpan):
        return SpanValue(_value(value.start, bound), None if value.end is None else _value(value.end, bound), value.unit,
                         value.until, value.timed)
    raise UnsupportedDeterministicPlan(
        f"expression {type(value).__name__} is not supported"
    )


def _second(aggregate: Aggregate, bound: Mapping = _UNBOUND) -> Value | None:
    """The second argument of a two-argument aggregate as a plan value (a percentile's level, a correlation's other
    column: sql_ast.Aggregate.second); none of any other aggregate."""
    return None if aggregate.second is None else _value(aggregate.second, bound)


def _select_names(items: Sequence[SelectItem]) -> tuple[str, ...]:
    proposed = []
    for item in items:
        if item.alias:
            proposed.append(item.alias)
        elif isinstance(item.expression, ColumnRef):
            proposed.append(item.expression.name)
        elif isinstance(item.expression, Aggregate):
            proposed.append(item.expression.function.lower())
        else:
            proposed.append("value")
    return _unique_identifiers(tuple(proposed))


def _expand_projection_stars(
    query: SelectQuery,
    table_order: Sequence[str],
    columns_by_table: Mapping[str, Sequence[Mapping[str, object]]],
) -> SelectQuery:
    """Replace top-level projection wildcards with the visible schema columns.

    This is an AST-preserving normalization, not SQL parsing: a wildcard projects every
    column from the FROM table followed by every joined table, exactly as the SQL AST
    renderer does.  Duplicate physical names receive the normal deterministic output
    suffix later in ``_select_names``.  Aggregate ``COUNT(*)`` remains untouched because
    only top-level ``SelectItem(Star())`` nodes are expanded.
    """
    expanded: list[SelectItem] = []
    changed = False
    for item in query.select:
        if not isinstance(item.expression, Star):
            expanded.append(item)
            continue
        if item.alias is not None:
            raise UnsupportedDeterministicPlan(
                "aliased wildcard projections are not supported"
            )
        changed = True
        expanded.extend(
            SelectItem(
                ColumnRef(
                    table,
                    str(column["name"]),
                    _column_type(column),
                )
            )
            for table in table_order
            for column in columns_by_table[table]
        )
    return replace(query, select=tuple(expanded)) if changed else query


def _column_type(column: Mapping[str, object]) -> ASTType:
    if column.get("is_date"):
        return ASTType.DATE
    return {
        "INTEGER": ASTType.INTEGER,
        "REAL": ASTType.REAL,
        "BOOLEAN": ASTType.BOOLEAN,
        "TEXT": ASTType.TEXT,
    }.get(str(column.get("affinity", "TEXT")).upper(), ASTType.UNKNOWN)


def _column_nullable(column: Mapping[str, object]) -> bool:
    values = column.get("values")
    return not isinstance(values, Sequence) or any(
        value is None or (isinstance(value, str) and not value.strip())
        for value in values
    )


def _stable_orm_key(
    candidate: tuple[str, ...], columns: Sequence[Mapping[str, object]]
) -> bool:
    if not candidate:
        return False
    by_name = {str(column["name"]): column for column in columns}
    raw_values = [by_name[name].get("values") for name in candidate]
    if any(
        not isinstance(values, Sequence) or isinstance(values, (str, bytes))
        for values in raw_values
    ):
        return False
    lengths = {len(values) for values in raw_values}
    if len(lengths) != 1:
        return False
    seen = set()
    for row in zip(*raw_values, strict=True):
        # Identity must be unique after the same numeric coercion used by upload.
        row = tuple(
            coerce_numeric(value, str(by_name[name].get("affinity", "TEXT")))
            if by_name[name].get("affinity") in {"INTEGER", "REAL"}
            else value
            for name, value in zip(candidate, row, strict=True)
        )
        if any(
            value is None or (isinstance(value, str) and not value.strip())
            for value in row
        ):
            return False
        if row in seen:
            return False
        seen.add(row)
    return True


def _unique_names(values: Sequence[str]) -> dict[str, str]:
    used = set()
    result = {}
    for value in values:
        result[value] = _next_unique(_identifier(value), used)
    return result


def rows_view(slug: str) -> str:
    """The stage of a filter on a scalar subquery or of an absence that holds the lines the query reads, crossed with
    each subquery's value or anti-joined with its keys. The own-data trail adds the upload's other columns to it
    (engine/program/lowering.py _entered): its sheets keep the upload's columns, as every filtered sheet does."""
    return f"{slug}_rows"


def shared_entries(views) -> list:
    """``views`` with each join of two or more tables, or stack of sheets, that an earlier view makes alike left out, its readers reading
    that one: a subquery's branch (an anchored reading, an absence) joins the query's tables again, and its sheets
    showed the one join twice, "combined" and "anchor 1 combined" (2026-12-16). An entry over one table is read by each
    as it is (AnalysisPlan.inlined_entries): shared, it would be a sheet repeating the upload. Called where a plan's
    entries are final: here, and by the own-data trail once it has joined its sides (engine/program/lowering.py)."""
    kept: dict[object, str] = {}
    renamed: dict[str, str] = {}
    for view in views:
        if isinstance(view, CombinedView) and (len(view.tables) > 1 or view.stacked):
            renamed.setdefault(view.name, kept.setdefault(replace(view, name="entry"), view.name))
    renamed = {old: new for old, new in renamed.items() if old != new}
    if not renamed:
        return list(views)
    return [replace(view, **{field: renamed[getattr(view, field)] for field in ("source", "left", "right")
                             if isinstance(getattr(view, field, None), str) and getattr(view, field) in renamed})
            for view in views if view.name not in renamed]


def _bound_names(refs) -> tuple[str, ...]:
    """Each column a stage of rows_view projects, under the name the combined sheet gives it (``{table}__{column}``),
    so its sheets head and badge it as the combined sheet does (engine/tables.py StoreNames reads `_t0__c2_n` as the
    orders' Amount): ``_identifier`` dropped the store table's leading underscore, and the anchored reading's sheets
    were headed without their table and labelled "where t0__c2_n > anchor_1" (2026-12-16). A name that is no plain
    lower-case identifier is made one, as before."""
    used: set[str] = set()
    names = []
    for ref in refs:
        name = f"{ref.table}__{ref.name}"
        plain = name.isidentifier() and not keyword.iskeyword(name) and name == name.lower()
        names.append(_next_unique(name if plain else _identifier(name), used))
    return tuple(names)


def _unique_identifiers(values: Sequence[str]) -> tuple[str, ...]:
    used = set()
    return tuple(_next_unique(_identifier(value), used) for value in values)


def _unique_class_names(values: Sequence[str]) -> dict[str, str]:
    used = set()
    result = {}
    for value in values:
        singular = _singular(value)
        proposed = "".join(
            piece.capitalize() for piece in _identifier(singular).split("_")
        )
        result[value] = _next_unique(proposed or "Generated", used)
    return result


def _next_unique(proposed: str, used: set[str]) -> str:
    candidate = proposed
    suffix = 2
    while candidate in used:
        candidate = f"{proposed}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _identifier(value: str) -> str:
    name = re.sub(r"\W+", "_", str(value), flags=re.UNICODE).strip("_").lower()
    if not name:
        name = "value"
    if name[0].isdigit():
        name = "value_" + name
    if keyword.iskeyword(name) or name in {"base", "metadata", "registry", "session"}:
        name += "_value"
    return name


def _singular(value: str) -> str:
    if value.endswith("ies") and len(value) > 3:
        return value[:-3] + "y"
    if value.endswith("ses") and len(value) > 3:
        return value[:-2]
    if value.endswith("s") and not value.endswith("ss"):
        return value[:-1]
    return value
