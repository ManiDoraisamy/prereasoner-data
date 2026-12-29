"""Public orchestration API for deterministic dual emission and execution."""

from __future__ import annotations

import math
import re
from copy import deepcopy
from decimal import Decimal
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import Connection, Engine

from engine import request_timing
from engine.deterministic.emitter import (
    GeneratedPackage,
    GeneratedSQL,
    PythonEmitter,
    SQLEmitter,
)
from engine.deterministic.plan import (
    AnalysisPlan,
    AntiJoinView,
    AverageValue,
    BinaryValue,
    CalculatedView,
    ColumnValue,
    CombinedView,
    CrossView,
    EnrichedView,
    FilteredView,
    FunctionValue,
    JunctionValue,
    LiteralValue,
    ProjectedView,
    ReducedView,
    RunView,
    SortedView,
    SpanValue,
    ViewValue,
)
from engine.deterministic.runtime import (
    ExecutionMode,
    VerificationMismatch,
    assert_equivalent,
    choose_execution_mode,
    debug_generation_enabled,
    execute_python,
    execute_sql_views,
    materialized_python_views,
    python_source_trace,
)

from engine.numeric import canonical_decimal, wire_value
from engine.sql_ast import like_parts, weekday_name

DEFAULT_DEBUG_ROOT = Path(__file__).with_name("_gen") / "py"
_ENTITY = re.compile(r"Q\d+")


def _wire_cell(value):
    """A displayed cell as the wire carries it (engine.numeric): an exact JSON scalar for a decimal, ISO text
    for a date. The server and the stream used to convert these on the way out and log each as a leak."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return wire_value(value)


# the plan's functions no sheet's formula or condition names (_operand): how a value is stored or read, not what the
# sheet computes; tests/test_datasets.py sheet_contract holds every header to it
STORAGE_FUNCTIONS = frozenset({"LOWER", "TEXT", "BLANK_ZERO"})


def _operand(value):
    # LOWER and TEXT are storage details, not the condition. MONTH is the condition: "signed in August" compares
    # month(signed), and a label without it read "where signed = 8" (2026-10-02). BLANK_ZERO is how a spreadsheet's
    # + and - already read a blank: orders-tiers' discount sheet on 00552-yej was headed
    # "blank_zero(amount → USD) - ...", an engine function in a formula (the Chrome check of U1a.2, 2026-12-16).
    while isinstance(value, FunctionValue) and value.function in STORAGE_FUNCTIONS:
        value = value.operand
    return value


def _names_reference(value, references):
    value = _operand(value)
    if isinstance(value, ColumnValue):
        return f"{value.table}__{value.column}" in references
    return isinstance(value, ViewValue) and value.name in references


def _comparisons(predicate):
    if isinstance(predicate, JunctionValue):
        for child in predicate.predicates:
            yield from _comparisons(child)
    else:
        yield predicate


def _filter_entities(predicate, references):
    """The stored entities a filter compares with a reference column; its label shows them resolved."""
    for comparison in _comparisons(predicate):
        for side, other in ((comparison.left, comparison.right), (comparison.right, comparison.left)):
            literal = _operand(other)
            if (_names_reference(side, references) and isinstance(literal, LiteralValue)
                    and isinstance(literal.value, str) and _ENTITY.fullmatch(literal.value)):
                yield literal.value


def _in_quotes(value) -> str:
    """A text between quotation marks as a person writes one: 'James', and "it's" where it holds one of them; of a text that
    holds both the single one twice. Its other signs stand as they are, a line break and a no-break space as one space: a
    label read "contains 'back\\\\slash'" and "= 'Elm\\xa0St'" (2026-12-26)."""
    text = "".join(" " if sign.isspace() else sign for sign in str(value))
    return f'"{text}"' if "'" in text and '"' not in text else "'" + text.replace("'", "''") + "'"


def _term(value, labels, names=None, heads=None):
    """``value`` as a sheet's formula: a column by its header, a figure an earlier sheet computed by that sheet's header
    in brackets, as a spreadsheet table's formula names a column (``heads``: a stage's column -> its header; a share
    read `value_1 / value_2`, the outside review of U1's dataset suite, 2026-12-15)."""
    value = _operand(value)
    if isinstance(value, ColumnValue):
        named = names.column(value.table, value.column) if names is not None else None
        return named if named is not None else value.column
    if isinstance(value, ViewValue) and (heads or {}).get(value.name):
        return f"[{heads[value.name]}]"
    if isinstance(value, ViewValue):
        named = names.column(*value.name.split("__", 1)) if names is not None and "__" in value.name else None
        return named if named is not None else value.name     # named: a store column a calculated sheet computes
    if isinstance(value, LiteralValue):
        if value.value is None:
            return "NULL"
        if not isinstance(value.value, str) and value.value in labels:     # a time or a day as its column writes one ("4:30", "May 2")
            return str(labels[value.value])
        if isinstance(value.value, str):
            return _in_quotes(labels.get(value.value, value.value))
        if isinstance(value.value, Decimal) and value.value.is_finite():
            return canonical_decimal(value.value)     # "> 50", not "> 50.0"
        if isinstance(value.value, float) and math.isfinite(value.value):
            return canonical_decimal(Decimal(repr(value.value)))
        return str(value.value)
    if isinstance(value, BinaryValue):
        left, right = _sides(value.left, value.right, labels, names, heads)
        return f"({left} {value.operator} {right})"
    if isinstance(value, FunctionValue) and value.function in _PERIODS_IN_WORDS:
        # a date's year or year-month a condition compares with a figure of the column's own ("year of Day = [MAX(year
        # of Day)]"), in the words its column is headed by (DATE_KEYS); a month of any year and a day of the week keep
        # the function's form, which the client reads ("month(signed) = 8": "signed is in August")
        return f"{DATE_KEYS[value.function]} {_term(value.operand, labels, names, heads)}"
    if isinstance(value, FunctionValue):
        # a figure rounded to a tenth or to tens is no whole number: "round([SUM(Score)], -1)" is 30 of 28, as a sheet's own ROUND(28, -1)
        return f"{value.function.lower()}({_term(value.operand, labels, names, heads)}{f', {value.places}' if value.places else ''})"
    if isinstance(value, AverageValue):
        return f"average({', '.join(_term(cell, labels, names, heads) for cell in value.operands)})"
    if isinstance(value, SpanValue):
        if value.until is None:     # from one day to another, as a calculation reads two days: no date stands in for either
            start, end = _sides(value.start, value.end, labels, names, heads)
            return f"{value.unit}s from {start} to {end}"
        until = value.until if value.end is None else f"{_term(value.end, labels, names, heads)} or {value.until}"
        return f"{value.unit}s from {_term(value.start, labels, names, heads)} to {until}"
    return str(value)


def _sides(left, right, labels, names, heads):
    """The two sides of a comparison or a length, as a sheet's formula names them. Two columns whose cells write a time
    beside their day, held or counted by the days alone, are the days of them, "day of Start = day of End": a sheet of
    lines shows each cell with its time, and "Start = End" stood over a trip from 08:00 to 09:30 (2026-12-26)."""
    said = tuple(_term(side, labels, names, heads) for side in (left, right))
    alone = names is not None and all(isinstance(side, ColumnValue) and names.untimed(side.table, side.column) for side in map(_operand, (left, right)))
    return tuple(f"day of {side}" for side in said) if alone else said


def _spelled(predicate, names):
    """{a literal a comparison holds -> its spelling in the column it is compared with}: the own-data path's programs
    compare a column's folds ("france"); its label shows the sheet's spelling ("France"), as rule 5 shows an entity's
    label for its stored QID, and a time or a day with no year as the column's cells write one ("Hours < 4:30")."""
    spelled = {}
    if names is None:
        return spelled
    for comparison in _comparisons(predicate):
        for side, other in ((comparison.left, comparison.right), (comparison.right, comparison.left)):
            column, literal = _operand(side), _operand(other)
            if isinstance(column, ColumnValue) and isinstance(literal, LiteralValue) and literal.value is not None:
                shown = names.value(column.table, column.column, literal.value)
                if shown != literal.value:
                    spelled[literal.value] = shown
    return spelled


def _orders(stages, carried, figures, names) -> dict[str, dict[str, object]]:
    """{ordering stage -> how it orders the lines of the sheet it reads}: each term the column of that sheet it ranks by
    and its direction, a term that is a line's own order (a tie's line, a group's first line) marked as the line order,
    one that is a date column's moments, each cell's day and time of day (StoreNames.timed), as timed, where a date
    orders by its day (``figures``: a group's first or last of them is one too, _figures);
    its limit, offset, the number of leading terms whose ties it keeps, and the number of those that make the groups its
    limit holds inside. The record states each term in the sheet's
    own headers (ExecutionResult.record), so an ordering is recomputed from the sheet it reads (tests/test_datasets.py:
    a top results sheet showing the lowest line under "highest", and a reversed ordering, passed every rule)."""
    from engine.program.store import LINE

    by_name = {view.name: view for view in stages}
    out: dict[str, dict[str, object]] = {}
    for view in stages:
        if not isinstance(view, SortedView):
            continue
        source, held = by_name.get(view.source), carried.get(view.source, {})
        firsts = set()
        if isinstance(source, ReducedView):
            below = carried.get(source.source, {})
            for aggregate in source.aggregates:
                operand = _operand(aggregate.operand) if aggregate.operand is not None else None
                column = ((operand.table, operand.column) if isinstance(operand, ColumnValue)
                          else below.get(operand.name) if isinstance(operand, ViewValue) else None)
                if aggregate.function.upper() == "MIN" and column is not None and names.line_column(*column):
                    firsts.add(aggregate.name)
        terms = []
        for term in view.order:
            value = _operand(term.value)
            name = value.name if isinstance(value, ViewValue) else value.column if isinstance(value, ColumnValue) else None
            # the line's own order is its place (or row id): a label's length, which puts the shortest label a
            # reading names first, is no line order (the census of the program forms' sheets, 2026-12-16: the cell on
            # a "Total" line was recorded as the first line among "Subtotal Steel" and "Total")
            line = name in firsts or (name in held and held[name][1] in (LINE, "rowid") and bool(names.line_column(*held[name])))
            column = held.get(name) or figures.get(view.source, {}).get(name)
            terms.append((name, bool(term.descending), line, column is not None and names.timed(*column)))
        out[view.name] = {"source": view.source, "terms": terms, "limit": view.limit,
                          "offset": getattr(view, "offset", 0) or 0, "ties": view.ties_on, "within": view.within}
    return out


def _merged(view, out, shapes) -> dict:
    """What a cross or anti-join sheet holds of its inputs' columns, by its own column names: an anti-join the left's
    columns as they are; a cross the left's and the right's, a right column under the cross's prefix where the left has
    its name (engine/deterministic/plan.py view_columns). The decomposition's pair sheets headed `value`
    (the dataset suite, 2026-12-15)."""
    left = dict(out.get(view.left, {}))
    if isinstance(view, AntiJoinView):
        return left
    named = set(shapes.get(view.left, ()))
    return {**left, **{view.right_prefix + name if name in named else name: held
                       for name, held in out.get(view.right, {}).items()}}


def _carried(stages, names, shapes=None) -> dict[str, dict[str, tuple[str, str]]]:
    """{stage -> {its column -> (store table, store column)}}: a stage's column that carries a store column as it is,
    through a filter or a sort, or as a grouping key or a projected value ("key", "value" of a stage that groups by
    a city's fold). Its cells are spelled as the store column's (ExecutionResult.record); the own-data path's
    grouped stages showed "paris" for Paris."""
    out: dict[str, dict[str, tuple[str, str]]] = {}
    for view in stages:
        if isinstance(view, (CrossView, AntiJoinView)):
            out[view.name] = _merged(view, out, shapes or {})
            continue
        source = out.get(getattr(view, "source", None) or "", {})
        if isinstance(view, (FilteredView, SortedView, EnrichedView, CalculatedView)):
            out[view.name] = dict(source)
            continue
        selected = (view.group_by if isinstance(view, ReducedView) else view.values
                    if isinstance(view, ProjectedView) else ())
        held = {}
        for item in selected:
            value = _operand(item.value)
            if isinstance(value, ColumnValue):
                held[item.name] = (value.table, value.column)
            elif isinstance(value, ViewValue) and value.name in source:
                held[item.name] = source[value.name]
            elif isinstance(value, ViewValue) and "__" in value.name and names.column(*value.name.split("__", 1)) is not None:
                # a store column a calculated sheet computes (lowering.trail: a converted amount), named as _term names it:
                # each rep's quota in CAD was headed by the plan's `figure` (the outside review of R2, 2026-12-15). Only a
                # store column: a decomposition leaf's figure (`spend__value`) keeps its formula, where it was headed
                # `value` (the dataset suite, 2026-12-15)
                held[item.name] = tuple(value.name.split("__", 1))
        for aggregate in view.aggregates if isinstance(view, ReducedView) else ():
            # the first or last of a line's own column is one line's (the line after Bob's reads the place of Bob's
            # first line): it carries that column, which no sheet shows and a condition names as the request does; the
            # step read "where line > anchor_1" (the census of the program forms' sheets, 2026-12-16)
            value = _operand(aggregate.operand) if aggregate.operand is not None else None
            column = ((value.table, value.column) if isinstance(value, ColumnValue)
                      else source.get(value.name) if isinstance(value, ViewValue) else None)
            if aggregate.function.upper() in ("MIN", "MAX") and column is not None and names.line_column(*column):
                held[aggregate.name] = column
        out[view.name] = held
    return out


def _figures(stages, carried, shapes=None) -> dict[str, dict[str, tuple[str, str]]]:
    """{stage -> {its column -> (store table, store column)}}: a figure that is a value of a store column's own kind, the
    month of its days, of one year or of any, the first or the last of them, a total, an average, a lowest or a highest of
    its numbers. It is written as that column's values are (StoreNames.value): the races of "May 2" stood in the month
    2001-05, in a year no cell of theirs names, and the longest shift was 9.416666666666666 beside its 9:25 (made-up
    sheets, 2026-12-25); the month with the most orders stood as 8 above a Result of "August" (2026-12-28)."""
    out: dict[str, dict[str, tuple[str, str]]] = {}
    for view in stages:
        if isinstance(view, (CrossView, AntiJoinView)):
            out[view.name] = _merged(view, out, shapes or {})
            continue
        source = out.get(getattr(view, "source", None) or "", {})
        stored = carried.get(getattr(view, "source", None) or "", {})
        held = dict(source) if isinstance(view, (FilteredView, SortedView, EnrichedView, CalculatedView)) else {}

        def column_of(value):
            value = _operand(value)
            return (value.table, value.column) if isinstance(value, ColumnValue) else stored.get(value.name) or source.get(value.name) if isinstance(value, ViewValue) else None
        for item in view.group_by if isinstance(view, ReducedView) else getattr(view, "values", ()):
            value = _operand(item.value)
            column = column_of(value.operand if isinstance(value, FunctionValue) and value.function in ("YEAR_MONTH", "MONTH") else value)
            if column is not None:
                held[item.name] = column
        for aggregate in view.aggregates if isinstance(view, ReducedView) else ():
            column = column_of(aggregate.operand) if aggregate.operand is not None and aggregate.function.upper() in ("MIN", "MAX", "SUM", "AVG", "MEDIAN") else None
            if column is not None:
                held[aggregate.name] = column
        out[view.name] = held
    return out


# a grouping step's name by the function of the figures it shows (the client's step chip and sentence,
# web/public/lib/turn-renderer.js stepLabel)
_STEP_WORDS = {"SUM": "total", "AVG": "average", "COUNT": "count", "MEDIAN": "median", "STDEV": "standard deviation",
               "MAX": "highest", "MIN": "lowest", "PERCENTILE": "percentile", "CORREL": "correlation"}


def _computes(stages, formulas, carried, names) -> dict[str, str]:
    """{grouping stage -> what it computes, as the trail names a step}: the functions of the figures it shows
    ("average", "total and count"; a highest with a lowest is "extremes"), or, where it shows no figure, "each Product
    once" by the columns it groups. Each figure its sheet does not show (a group's first line, which orders the groups)
    is left out: an average was named "total" and a breakdown "lowest" (the outside review of U1, 2026-12-15)."""
    out = {}
    for view in stages:
        if not isinstance(view, ReducedView):
            continue
        shown = formulas.get(view.name, {})
        functions = list(dict.fromkeys(item.function.upper() for item in view.aggregates if shown.get(item.name) is not None))
        if "MAX" in functions and "MIN" in functions:
            functions = [("EXTREMES" if function == "MAX" else function) for function in functions if function != "MIN"]
        words = [{"EXTREMES": "extremes", **_STEP_WORDS}[function] for function in functions]
        held = carried.get(view.name, {})
        groups = [names.column(*held[item.name]) if item.name in held else shown.get(item.name) for item in view.group_by
                  if item.name not in held or not names.line_column(*held[item.name])]
        if words:
            out[view.name] = " and ".join(words)
        elif any(groups):
            out[view.name] = f"each {', '.join(group for group in groups if group)} once"
    return out


# The lines of each sheet the run's record carries: its first RECORD_LINES, beside how many it holds ("lines")
RECORD_LINES = 50
# The label of a filter that keeps a sheet's records and leaves its total and heading lines out: the store's, no
# condition the person stated (tests/test_datasets.py sheet_contract counts the filters a reading owes without it)
RECORD_GUARD = "where the line is a record of the sheet, not a total or heading line"
# The label of a cross that puts one line's figures beside each line of another sheet: "beside Amount where Customer =
# 'Bob'" (web/public/lib/turn-renderer.js names its step by it)
BESIDE = "beside "
# The label of an absence: "whose Customer is on no line where City = 'Paris'" (the client describes the step by it)
WHOSE = "whose "
# The longest run's figure, headed by the condition each line of the run meets: "most lines in a row where Score > 3"
# (tests/test_datasets.py sheet_contract recomputes the run from the sheet it reads, line after line)
RUN = "most lines in a row "
# A grouping key a date part computes, headed in words: "month of Day" groups by '2026-08', "year of Day" by 2026,
# "calendar month of Day" by the month of any year and "day of the week of Day" by the day of any week, Monday 1 to
# Sunday 7 (tests/test_datasets.py sheet_contract recomputes the groups by it)
DATE_KEYS = {"YEAR_MONTH": "month of", "YEAR": "year of", "MONTH": "calendar month of", "WEEKDAY": "day of the week of"}
_PERIODS_IN_WORDS = frozenset({"YEAR_MONTH", "YEAR"})     # the periods a formula names in those words too (_term)


def _names_a_day(formula) -> bool:
    """Whether a column's formula is a day of the week a grouping computes (DATE_KEYS): its cells show the day's name."""
    return isinstance(formula, str) and formula.startswith(DATE_KEYS["WEEKDAY"] + " ")
_SHEET_FUNCTIONS = {"SUM": "SUM", "AVG": "AVERAGE", "MIN": "MIN", "MAX": "MAX", "MEDIAN": "MEDIAN", "STDEV": "STDEV", "COUNT": "COUNT",
                    "PERCENTILE": "PERCENTILE", "CORREL": "CORREL"}


def _kept_by(name, stages, wheres, figure=None, shapes=None) -> list[str]:
    """The conditions ``name``'s lines were kept by: each filter's condition (``wheres``) on the stages it reads, back
    to its tables, nearest the tables first. Of a cross, those the lines of one of its columns were kept by (``figure``;
    ``shapes``: a stage -> its columns): each comes from one side, and from one of each cross that side is. Every line's
    Sales, beside April's place and then beside June's Sales, was headed "Sales where Month = 'April'" (2026-12-29)."""
    by_name = {view.name: view for view in stages}
    while figure is not None and isinstance(view := by_name.get(name), CrossView):
        if figure in shapes.get(view.left, ()):
            name = view.left
        else:
            name, figure = view.right, figure if figure in shapes.get(view.right, ()) else figure.removeprefix(view.right_prefix)
    kept, pending, seen = [], [name], set()
    while pending:
        current = pending.pop()
        if current in seen or current not in by_name:
            continue
        seen.add(current)
        view = by_name[current]
        if current in wheres:
            kept.append(wheres[current])
        pending.extend(read for read in (getattr(view, "source", None), getattr(view, "left", None),
                                         getattr(view, "right", None)) if read)
    return list(dict.fromkeys(reversed(kept)))


def _tables_of(name, stages, names) -> list[str]:
    """The request's tables ``name``'s lines are made of, as it names them."""
    by_name = {view.name: view for view in stages}
    found, pending, seen = [], [name], set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        view = by_name.get(current)
        if view is None:
            found.extend(names.table_names(current))
            continue
        pending.extend(read for read in (*reversed(getattr(view, "tables", None) or ()), getattr(view, "source", None), getattr(view, "left", None), getattr(view, "right", None)) if read)
    return list(dict.fromkeys(found))


def _groups_of(name, stages) -> ReducedView | None:
    """The grouping or the total ``name``'s lines are made by, itself or the nearest it reads."""
    by_name = {view.name: view for view in stages}
    view = by_name.get(name)
    while view is not None and not isinstance(view, ReducedView):
        view = by_name.get(getattr(view, "source", None) or getattr(view, "left", None))
    return view
def _named(carried, names) -> dict[str, str]:
    """{a stage's column -> the request's name of the store column it carries}, a line's own column left out but its
    place ("row position"), which no sheet shows and a condition names: a line-order reading compares each line's place
    with the place of the line it names, and its condition read "where line > line" (2026-12-16)."""
    from engine.program.store import LINE

    return {column: names.column(*held) for column, held in carried.items()
            if (not names.line_column(*held) or held[1] == LINE) and names.column(*held)}


def _heads(formulas, carried, names) -> dict[str, str]:
    """The columns of a stage a formula names in brackets, by their heads: each its sheet heads (``formulas``) otherwise than
    by the store column it carries as it is (``carried``), which is named as that column is. The months of the lines before
    Bob's day were headed "month of [Day]", as if a sheet had worked the days out (2026-12-29)."""
    return {name: head for name, head in formulas.items() if head and (name not in carried or head != names.column(*carried[name]))}


def _formulas(stages, labels, names, carried, shapes=None, sections=None, wheres=None, references=None, views=()) -> dict[str, dict[str, str | None]]:
    """{stage -> {its column -> the column's formula in the request's words}}: a column a calculation or a projection
    computes from others ("amount × (1 - commission_percent / 100)"; ``_term``), or a total computes as a spreadsheet
    would ("SUM(Amount → USD)", "number of lines"), carried by the stages that pass it on; a sheet heads the column with
    it, where it showed `aggregate_operand_1` and `value`. None for a figure of a line's own column (a group's first
    line, `rank_1`), which is the store's and not shown, like a tie's order (``carried``: each stage's columns that
    carry a store column). A cross or anti-join sheet heads its inputs' figures as they do; where a cross's two inputs
    head a figure alike, each is headed by the conditions its lines were kept by that the other's were not (``wheres``:
    a filter -> its condition; a share's two totals, "SUM(amount) where City is Paris" beside "SUM(amount)"), or else
    by the part of the analysis it comes from (``sections``: a stage -> its section's label; each customer's spend
    beside each category's revenue, "Top customers: SUM(line_total)"), by the one table each is of ("members: number of
    lines" beside "bookings: number of lines", both of which stood there as "number of lines", 2026-12-27; ``views``: the
    plan's, those no sheet shows among them), or a group's own by what its groups are of: each
    name's total beside the total of all the lines, "SUM(Score) for each Name" beside "SUM(Score)", where both were headed
    "SUM(Score)" and the names above a fifth of it were kept "where [SUM(Score)] > (0.2 * [SUM(Score)])" (2026-12-25).
    A figure that alone reads some of its group's lines (plan.AggregateValue.where) says which after it, as a filter's
    label would (``references``: each stage's columns the knowledgebase names): "number of lines where Status =
    'Returned'" beside "number of lines". None too for the number of a column the sheet shows as it is written, computed
    only to order the lines by (SortedView.shown): "the top line by profit, ties Z to A" showed Name twice, blank the
    second time (2026-12-28)."""
    from engine.program.store import number_column, position_of, text_column

    out: dict[str, dict[str, str | None]] = {}
    ordered = {view.source: view.shown for view in stages if isinstance(view, SortedView) and view.shown}
    # each ordering that keeps its top lines -> what it ranks them by ("with the highest SUM(Score)"): where a cross's
    # two inputs head a figure alike and were kept by the same conditions, each is headed by what it was ranked by, as
    # by a condition (a check that one group tops two rankings read "Name = Name", the census of the program forms'
    # sheets, 2026-12-16)
    ranked: dict[str, str] = {}

    def term(value, source, source_carried):
        if isinstance(value, ViewValue) and value.name in source:
            return source[value.name]
        if isinstance(value, ViewValue) and value.name in source_carried:
            return names.column(*source_carried[value.name]) if not names.line_column(*source_carried[value.name]) else None
        if isinstance(value, ColumnValue) and names.line_column(value.table, value.column):
            return None
        formula = _term(value, labels, names)
        return formula[1:-1] if formula.startswith("(") and formula.endswith(")") else formula

    for view in stages:
        if isinstance(view, (CrossView, AntiJoinView)):
            held = _merged(view, out, shapes or {})
            if isinstance(view, CrossView):
                # each side's figures by their heads: its formulas, and the store columns it carries as it is, named as
                # the request names them (an anchored reading's Amount beside Bob's, both the orders' Amount: the
                # cross headed both "Amount", 2026-12-16)
                left = {**_named(carried.get(view.left, {}), names), **{name: formula for name, formula in out.get(view.left, {}).items() if formula}}
                right = _merged(view, {view.right: {**_named(carried.get(view.right, {}), names),
                                                    **{name: formula for name, formula in out.get(view.right, {}).items() if formula}}}, shapes or {})
                alike = set(left.values()) & set(right.values())
                conditions = {**(wheres or {}), **ranked}
                kept = {name: _kept_by(view.name, stages, conditions, name, shapes or {}) for name, formula in {**left, **right}.items() if formula in alike}
                made_of = {side: _tables_of(side, (*stages, *views), names) for side in (view.left, view.right)}
                made = {side: _groups_of(side, stages) for side in (view.left, view.right)}
                for side, other, figures, others in ((view.left, view.right, left, right), (view.right, view.left, right, left)):
                    label = (sections or {}).get(side)
                    for name, formula in figures.items():
                        if formula not in alike:
                            continue
                        beside = [kept[one] for one, head in others.items() if head == formula]
                        own = [where for where in kept[name] if not any(where in held_by for held_by in beside)]
                        if own or kept[name] not in beside:
                            held[name] = " ".join([formula, ", ".join(own)]) if own else formula
                        elif label:
                            held[name] = f"{label}: {formula}"
                        elif len(made_of[side]) == len(made_of[other]) == 1 and made_of[side] != made_of[other]:
                            held[name] = f"{made_of[side][0]}: {formula}"
                        elif made[side] is not None and made[side].group_by and made[other] is not None and not made[other].group_by:
                            heads = {**_named(carried.get(made[side].name, {}), names), **out[made[side].name]}
                            held[name] = f"{formula} for each {', '.join(str(heads.get(item.name) or item.name) for item in made[side].group_by)}"
            out[view.name] = held
            continue
        source = out.get(getattr(view, "source", None) or "", {})
        source_carried = carried.get(getattr(view, "source", None) or "", {})
        held = dict(source) if isinstance(view, (FilteredView, SortedView, EnrichedView, CalculatedView)) else {}
        if isinstance(view, SortedView) and view.limit is not None and view.order and not view.within:     # the first of each group is no one line
            # not by a line's own place: the first of the lines a reading names is the sheet's order, no ranking
            first = _operand(view.order[0].value)
            held_by = ((first.table, first.column) if isinstance(first, ColumnValue)
                       else source_carried.get(first.name) if isinstance(first, ViewValue) else None)
            by = (None if held_by is not None and names.line_column(*held_by)
                  else source.get(first.name) if isinstance(first, ViewValue) and source.get(first.name)
                  else names.column(*held_by) if held_by is not None else None)
            if by:
                end = "highest" if view.order[0].descending else "lowest"
                place = f"the {view.limit} {end}" if view.limit > 1 else f"the {end}"
                ranked[view.name] = f"with {place} {by}" if not view.offset else f"at place {view.offset + 1} by {end} {by}"
        heads = _heads(source, source_carried, names)

        def read(value):
            """``value`` in the store's columns where the stage carries them as they are, whichever stage hands them on."""
            return _resolved(_operand(value), source_carried, frozenset(), heads)
        written = {read(item.value) for item in view.values} if isinstance(view, ProjectedView) and view.name in ordered else set()
        for item in getattr(view, "values", ()) if isinstance(view, (CalculatedView, ProjectedView)) else ():
            value, stored = _operand(item.value), read(item.value)
            if written and isinstance(stored, ColumnValue) and item.name not in ordered[view.name] and (at := position_of(stored.column)) is not None \
                    and stored.column == number_column(at) and replace(stored, column=text_column(at)) in written:
                held[item.name] = None
            elif isinstance(value, ViewValue) and value.name in source:
                held[item.name] = source[value.name]
            elif "__" in item.name and names is not None and names.column(*item.name.split("__", 1)) is not None:
                continue     # a store column the calculated sheet computes is headed by its name: "SUM(Amount → USD)", not its product
            elif not isinstance(value, (ColumnValue, ViewValue)):
                # each figure it reads as its sheet heads it: one an earlier sheet computed by that head in brackets, a
                # store column it carries as it is by its name, a text compared with it spelled as that column writes
                # it ("Name = 'Cy'"); a check of one line's cell was headed "value_1 = 'cy'" (the census of the
                # program forms' sheets, 2026-12-16)
                if isinstance(stored, FunctionValue) and stored.function in DATE_KEYS:
                    # a period of a date column as a column of its own, which a count of the different ones reads
                    # ("how many different years"): headed as a grouping's key is, "year of Day"
                    held[item.name] = f"{DATE_KEYS[stored.function]} {_term(stored.operand, labels, names, heads)}"
                    continue
                spelled = _spelled(stored, names) if isinstance(stored, BinaryValue) else {}
                formula = _term(stored, {**labels, **spelled}, names, heads)
                held[item.name] = formula[1:-1] if formula.startswith("(") and formula.endswith(")") else formula
        for item in view.group_by if isinstance(view, ReducedView) else ():
            # a key the grouping computes from a column, "orders per month": its sheet heads it by what it computes, in
            # the request's words ("month of order_date", DATE_KEYS), where it showed `key_0` and the record held
            # nothing a total could be recomputed by (the dataset suite on U1a, 2026-12-15) and then the plan's
            # function, "year_month(order_date)" (the census of the program forms' sheets, 2026-12-16); a key that is
            # a column is headed by the column (``carried``). A condition keeps the function's form, "month(signed) =
            # 8", which the client reads "signed is in August" (web/public/lib/turn-renderer.js humanCondition).
            key = _operand(item.value)
            if isinstance(key, FunctionValue) and key.function in DATE_KEYS:
                held[item.name] = f"{DATE_KEYS[key.function]} {_term(read(key.operand), labels, names, heads)}"
            elif isinstance(key, FunctionValue):
                held[item.name] = _term(read(key), labels, names, heads)
            elif isinstance(key, ViewValue) and source.get(key.name):     # a figure an earlier sheet computes, as that sheet heads it: the different scores in thousands
                held[item.name] = source[key.name]
        for aggregate in view.aggregates if isinstance(view, ReducedView) else ():
            alone = ""
            if aggregate.where is not None:
                known = (references or {}).get(view.source, frozenset())
                condition = _condition(_resolved(aggregate.where, source_carried, known, heads), labels, known, names, heads)
                alone = f" where {condition}" if condition else ""
            if aggregate.operand is None:
                held[aggregate.name] = "number of lines" + alone
                continue
            inner = term(_operand(aggregate.operand), source, source_carried)
            # a figure of two arguments is headed with both, as a spreadsheet writes it: a percentile's share of the
            # way up ("PERCENTILE(Score, 0.9)"), a correlation's other column ("CORREL(Score, Bonus)")
            second = (None if aggregate.second is None
                      else canonical_decimal(aggregate.second.value) if isinstance(aggregate.second, LiteralValue)
                      else term(_operand(aggregate.second), source, source_carried))
            held[aggregate.name] = None if inner is None or (aggregate.second is not None and second is None) else (
                f"{_SHEET_FUNCTIONS[aggregate.function.upper()]}({'DISTINCT ' if aggregate.distinct else ''}{inner}"
                f"{'' if second is None else ', ' + second}){alone}")
        out[view.name] = held
    return out


def answer_heads(record: dict, planned, shown) -> list[str]:
    """The answer's columns, each one it still calls by the plan's own name (``planned``: the output stage's columns;
    ``shown``: as engine/decomposition.py shown_output names them) headed as the output sheet heads it: a decomposed
    answer showed a leaf's figure as `value` (the dataset suite, 2026-12-15)."""
    output = next((view for view in record.get("views") or () if view.get("is_output")), None)
    shown = [str(name) for name in shown]
    if output is None or len(output["columns"]) != len(shown) or len(shown) != len(planned):
        return shown
    return [str(head) if name == str(plan) else name for name, plan, head in zip(shown, planned, output["columns"])]


def overlay_result(record: dict, columns, rows, order: tuple[int, ...] | None = None) -> None:
    """The output sheet shows the Result (docs/SHEETS_AS_REASONING.md: the figure's stage is the one the Result
    overlays): its columns and rows as the answer gives them, its badges the server's (engine/provenance.py), and each
    column another sheet heads as the output did is headed as the Result names it. Where the Result names a column by
    the answer's words ("total amount → USD"), each renamed sheet keeps its own header, what the column computes
    ("SUM(Amount → USD)"), as ``sheet_columns``: each served total and ordering is recomputed from it
    (tests/test_datasets.py sheet_contract; the Accuracy review, 2026-12-15: a served total of 999 over amounts summing
    to 165 passed, its column unnamed). ``order``: the place on the output sheet of each of the Result's columns, where
    the answer gives them in another order (engine/program/execute.py answer_order). Read by place alone, "how many goals
    did the top scorer score" headed the sheet of each player's total "total Goals | Player" over "Ann Lee | 15", and
    badged the 15 it answers the upload's (2026-12-25)."""
    views = record.get("views") or []
    output = next((view for view in views if view.get("is_output")), None)
    if output is None:
        return
    if order is not None:
        output["columns"] = [output["columns"][at] for at in order]
    renamed = {}
    if len(output["columns"]) == len(columns):
        renamed = {before: str(after) for before, after in zip(output["columns"], columns) if before != after and "__" not in str(before)}
    # Preserve the names the aggregate and order steps use before replacing them with display wording.
    # An upstream group can be renamed too, and its consumer still sorts by the original column.
    if len(output["columns"]) == len(columns) and list(output["columns"]) != list(columns):
        output.setdefault("sheet_columns", list(output["columns"]))
    for view in views:
        if view is not output and renamed:
            if any(column in renamed for column in view["columns"]):
                view.setdefault("sheet_columns", list(view["columns"]))
            view["columns"] = [renamed.get(column, column) for column in view["columns"]]
            for badge in view.get("column_provenance") or ():
                if isinstance(badge, dict) and badge.get("kind") == "derived" and badge.get("column") in renamed:
                    badge["column"] = renamed[badge["column"]]
    output["columns"] = [str(column) for column in columns]
    output["rows"] = [list(row) for row in rows][:RECORD_LINES]
    output["lines"] = len(rows)
    output.pop("column_provenance", None)


def _line_condition(predicate, names) -> bool:
    """Only the implicit record guard may be left out of the explanation.

    A row label, section or position can select a strict subset even when every row is a record.
    """
    if names is None or isinstance(predicate, JunctionValue) or predicate.operator != "=":
        return False
    from engine.sheet.names import RECORD

    col, literal = _operand(predicate.left), _operand(predicate.right)
    return (isinstance(col, ColumnValue) and names.role_column(col.table, col.column)
            and isinstance(literal, LiteralValue) and literal.value == RECORD)


def _sought(pattern) -> tuple[str, bool, bool] | None:
    """(the text a LIKE pattern looks for, whether any text may stand before it, and after it), None where a wildcard
    stands inside the text."""
    parts = list(like_parts(pattern)) if isinstance(pattern, str) else [("", True)]
    opens, ends = bool(parts) and parts[0] == ("%", True), bool(parts) and parts[-1] == ("%", True)
    while parts and parts[0] == ("%", True):
        parts.pop(0)
    while parts and parts[-1] == ("%", True):
        parts.pop()
    return None if any(wild for _part, wild in parts) else ("".join(part for part, _wild in parts), opens, ends)


def _row_selection(predicate, names):
    """Describe row selection without the store's zero-based positions or LIKE wildcards."""
    if names is None:
        return None
    col, literal = _operand(predicate.left), _operand(predicate.right)
    if not isinstance(col, ColumnValue) or not isinstance(literal, LiteralValue):
        return None
    from engine.program.store import LABEL, LINE, POSITION, SECTION_PATH, is_spaced

    term = literal.value
    sought = _sought(term) if predicate.operator in ("LIKE", "NOT LIKE") else None
    if col.column == POSITION and predicate.operator in ("=", "!=") and isinstance(term, (int, Decimal)) and term == int(term):
        # a melted cell's column by its place: "column = 'Score'", never "position = 3" (2026-12-16)
        named = names.peer_column(col.table, int(term))
        if named is not None:
            return f"column {predicate.operator} {_in_quotes(named)}"
    if not names.line_column(col.table, col.column):
        if sought is None or not sought[0]:
            return None
        text, opens, ends = sought
        head = _term(col, {}, names)
        does = "does not " if predicate.operator == "NOT LIKE" else ""     # "Name does not contain 'james'"
        if is_spaced(col.column):     # a cell as its words, each between two spaces: "Title contains the word 'love'"
            words = text.strip()
            how = "contain" if opens and ends else "start" if ends else "end"
            return f"{head} {does}{how}{'' if does else 's'}{'' if how == 'contain' else ' with'} the word{'s' if ' ' in words else ''} {words!r}"
        if opens and ends:
            return f"{head} {does}contain{'' if does else 's'} {_in_quotes(text)}"
        if ends:
            return f"{head} {does}start{'' if does else 's'} with {_in_quotes(text)}"
        if opens:
            return f"{head} {does}end{'' if does else 's'} with {_in_quotes(text)}"
        return None
    if col.column == LINE and predicate.operator in {"<=", ">=", "<", ">", "="} and isinstance(term, int):
        return f"row position {predicate.operator} {term + 1}"
    if col.column in (LABEL, SECTION_PATH) and predicate.operator == "LIKE" and sought is not None:
        text, opens, ends = sought
        if col.column == SECTION_PATH and text.startswith("| ") and text.endswith(" |"):
            kind = "innermost section" if not ends else "section"
            return f"{kind} = {_in_quotes(text[2:-2])}"
        if opens and ends:
            if col.column == LABEL:
                return f"line label contains {_in_quotes(names.value(col.table, col.column, text))}"
            return f"section contains {_in_quotes(text)}"
    return None


def _condition(predicate, labels, references, names=None, heads=None):
    """A filter's predicate as its step label names it (docs/SHEETS_AS_REASONING.md, step 4 and rule 5):
    "country = 'France'" where the program compares the stored Q142. Only a value compared with a
    reference column is shown as a label; an uploaded 'Q1' stays 'Q1'. ``names`` (the own-data path's,
    engine/tables.py StoreNames): a store column is named as the request names it ("city → country", not
    c3_f), a fold it is compared with is spelled as the sheet writes it, and a condition on a line's own column
    ("_role = 'record'") is left out: it is the store's, not the person's ("" when nothing else is left)."""
    if isinstance(predicate, JunctionValue):
        # a junction of the same operator reads as its parts ("A and B and C"): left by a line's own column, an
        # anchored reading's condition read "where (Amount > [...] and (...))" (2026-12-16)
        parts = [part for part in (
            f"({_condition(child, labels, references, names, heads)})"
            if isinstance(child, JunctionValue) and child.operator.upper() != predicate.operator.upper()
            else _condition(child, labels, references, names, heads)
            for child in predicate.predicates
            if not _line_condition(child, names)
        ) if part not in ("", "()")]
        if predicate.held is not None:     # "at least 2 of Math > 80, English > 80 and Science > 80"; "at most 1 of ..."
            low, high = predicate.held
            many = "none" if high == 0 else f"exactly {low}" if low == high else f"at most {high}" if low == 0 else f"at least {low}"
            return f"{many} of {', '.join(parts[:-1])} and {parts[-1]}"
        return f" {predicate.operator.lower()} ".join(parts)
    if _line_condition(predicate, names):
        return ""
    selection = _row_selection(predicate, names)
    if selection:
        return selection
    if predicate.operator in ("IS", "IS NOT") and isinstance(_operand(predicate.right), LiteralValue) and _operand(predicate.right).value is None:
        # "where Cylinders is not empty", never SQL's "IS NOT NULL" (the outside review of U1, 2026-12-15); a column's
        # number or day reading holds no value for a cell that is no number or date, so its test reads "where Amount is
        # a number" (StoreNames.reading; "City is not empty" kept none of a filled column's lines, the Accuracy review)
        filled = predicate.operator == "IS NOT"
        left = _operand(predicate.left)
        reading = names.reading(left.table, left.column) if names is not None and isinstance(left, ColumnValue) else None
        if reading is not None:
            return f"{_term(predicate.left, labels, names, heads)} is {'' if filled else 'not '}{reading}"
        return f"{_term(predicate.left, labels, names, heads)} is {'not ' if filled else ''}empty"
    shown = labels if (_names_reference(predicate.left, references)
                       or _names_reference(predicate.right, references)) else _spelled(predicate, names)
    left, right = _sides(predicate.left, predicate.right, shown, names, heads)
    return f"{left} {predicate.operator} {right}"


def _resolved(node, carried, references, heads):
    """``node`` with each figure that carries a store column as it is (``carried``: a stage's column -> (store table,
    store column)) read as that column, so a label names it as the request does, spells the folds it is compared with
    and leaves a line's own column out (``_condition``): a filter on an anchored reading's lines read
    "where t0___role = 'record' and (t0__c2_n > anchor_1 ...)" (2026-12-16). A reference column stays as it is (its
    entities are labelled by name), and so does a figure a sheet heads otherwise (``heads``: one a cross heads by the
    conditions it was kept by)."""
    if isinstance(node, ViewValue):
        held = carried.get(node.name)
        return ColumnValue(*held) if held is not None and node.name not in references and node.name not in heads else node
    if is_dataclass(node) and not isinstance(node, type):
        changed = {}
        for item in fields(node):
            value = getattr(node, item.name)
            moved = _resolved(value, carried, references, heads)
            if moved is not value:
                changed[item.name] = moved
        return replace(node, **changed) if changed else node
    if isinstance(node, tuple):
        moved = tuple(_resolved(item, carried, references, heads) for item in node)
        return moved if any(new is not old for new, old in zip(moved, node)) else node
    return node


def _sheet_columns(columns, names, carried, formulas) -> tuple[dict[str, tuple[str, str]] | None, list[str]]:
    """(stored, shown) of a stage's columns: each the own-data path's store names (a stage over its program tables,
    `_t0__c3_f`) -> (store table, store column), None where it has none and the stage's columns are badged by the server
    as before (engine/provenance.py); and the columns its sheet shows, in order (StoreNames.shown), a column carrying a
    line's own store column (a tie's order, the place of the line a reading names) or a figure of one (``formulas``:
    None) left out, as the store's."""
    if names is None:
        return None, list(columns)
    stored = {}
    for column in columns:
        table, separator, name = str(column).partition("__")
        if separator and names.provenance(table, name) is not None:
            stored[column] = (table, name)
    from engine.program.store import LINE

    shown = names.shown(columns) if stored else list(columns)
    kept = [column for column in shown if column in stored or not (column in carried and names.line_column(*carried[column]))
            and not (column in formulas and formulas[column] is None)]
    # a sheet whose only figures are lines' places shows them, counted from 1 (StoreNames.value): a check that one line
    # tops two rankings compares the places of each one's top line, and its sheets showed no column
    return stored or None, kept or [column for column in columns if column in carried and carried[column][1] == LINE
                                    and names.line_column(*carried[column]) and formulas.get(column, "") is not None]


def _repeats(stages, shapes, output_index, counts) -> set[str]:
    """The selections and orderings that would repeat the sheet they read: no sheet (docs/SHEETS_AS_REASONING.md rule
    4's no-op filter, for the stages an anchored reading or an absence adds, engine/deterministic/lower.py rows_view):
    a stage before the output that holds every line of that sheet (``counts``: a stage -> its lines and those of the
    sheet it reads), a selection of only columns that sheet shows (``shapes``: a stage -> its columns) or its tables
    hold, each as it is ("1 value", a total's one figure selected), an ordering of at most one line. Its readers read
    the sheet it reads."""
    out = set()
    for index, view in enumerate(stages):
        if index == output_index or not isinstance(view, (ProjectedView, SortedView)):
            continue
        if isinstance(view, ProjectedView) and not all(
                isinstance(item.value, ColumnValue) or isinstance(item.value, ViewValue) and item.value.name in shapes.get(view.source, ())
                for item in view.values):
            continue     # each a column a table the sheet reads holds, or one of the sheet's own columns as it is
        own, read = counts(view)
        if own != read or isinstance(view, SortedView) and (read is None or read > 1):
            continue
        out.add(view.name)
    return out


@dataclass(frozen=True)
class DualEmission:
    sql: GeneratedSQL
    python: GeneratedPackage

    def manifest(self) -> dict[str, object]:
        return {
            "slug": self.python.manifest["slug"],
            "dataset_version": self.python.manifest["dataset_version"],
            "knowledgebase_release": self.python.manifest["knowledgebase_release"],
            "relationship_edges": self.python.manifest["relationship_edges"],
            "output": self.python.manifest["output"],
            "sections": self.python.manifest["sections"],
            "emitters": {
                "sql": {
                    "version": self.sql.manifest["emitter_version"],
                    "source_sha256": self.sql.source_sha256,
                },
                "python": {
                    "version": self.python.manifest["emitter_version"],
                    "source_sha256": self.python.source_sha256,
                    "file_sha256": self.python.record()["file_sha256"],
                },
            },
        }


@dataclass(frozen=True)
class ExecutionResult:
    mode: ExecutionMode
    rows: tuple[dict[str, object], ...]
    emission: DualEmission
    view_rows: tuple[tuple[dict[str, object], ...], ...]
    debug_path: Path | None = None
    fallback_reason: str | None = None
    reference_columns: Mapping[str, frozenset[str]] = field(default_factory=dict)
    labels: Mapping[str, str] = field(default_factory=dict)
    step_labels: Mapping[str, str] = field(default_factory=dict)
    source_lineage: Mapping[str, object] | None = None
    names: object | None = None     # the own-data path's store names (engine/tables.py StoreNames), or None
    carried: Mapping[str, Mapping[str, tuple[str, str]]] = field(default_factory=dict)     # _carried, with names
    # stages a filter on a line's own column alone ran as, which kept every line: no sheet (rule 3), its readers read
    # its input
    unshown: frozenset[str] = frozenset()
    formulas: Mapping[str, Mapping[str, str | None]] = field(default_factory=dict)     # _formulas, with names
    computes: Mapping[str, str] = field(default_factory=dict)     # _computes, with names
    orders: Mapping[str, Mapping[str, object]] = field(default_factory=dict)     # _orders, with names
    figures: Mapping[str, Mapping[str, tuple[str, str]]] = field(default_factory=dict)     # _figures, with names

    def _order(self, step: str, shown_as) -> dict[str, object]:
        """How an ordering stage orders the lines of the sheet it reads (_orders), in that sheet's headers: each term
        {"by": the header it ranks by, or None where the sheet does not show it, "descending", "line": the line's own
        order, and "timed" where it ranks by moments and not by days}, with its limit, offset, the number of leading
        terms whose ties it keeps and of those that make its groups."""
        order = self.orders[step]
        heads = shown_as.get(order["source"], {})
        return {"order": [{"by": heads.get(name), "descending": descending, "line": line, **({"timed": True} if timed else {})}
                          for name, descending, line, timed in order["terms"]],
                "limit": order["limit"], "offset": order["offset"], "ties": order["ties"], "within": order["within"]}

    def displayed(self, step: str, rows) -> tuple[dict[str, object], ...]:
        """A stage's rows as the user sees them: a knowledgebase entity in a reference column shows its
        label (docs/SHEETS_AS_REASONING.md rule 5), and a key a grouping computes as a day of the week shows the day's
        name on every sheet that holds it (SR17: the group sheet showed 6 and the Result "Saturday"). The programs and
        their parity keep the stored QID and the day's number."""
        columns = self.reference_columns.get(step, frozenset()) if self.labels else frozenset()
        days = frozenset(column for column, formula in self.formulas.get(step, {}).items() if _names_a_day(formula))
        if not columns and not days:
            return tuple(rows)
        return tuple(
            {
                column: weekday_name(value) if column in days
                else self.labels.get(value, value) if column in columns and isinstance(value, str) else value
                for column, value in row.items()
            }
            for row in rows
        )

    def _inputs(self, step: str) -> list[str]:
        """The stages and tables ``step`` reads, a stage no sheet shows read through (``unshown``), a store table
        named as the request names it, each sheet whose lines it holds; a table the engine laid out anew by its rearranged
        sheet, the last before ``step``, which alone reads the upload."""
        manifest = self.emission.python.manifest
        inputs, operations = manifest["view_inputs"], manifest["view_operations"]
        before = manifest["views"][:manifest["views"].index(step)]
        out: list[str] = []

        def read(name):
            if name in self.unshown:
                for held in inputs[name]:
                    read(held)
                return
            shown = self.names.table_names(name) if self.names is not None else (name,)
            laid = self.names.arranged(name) if self.names is not None and operations[step] != "arrange" else None
            if laid is not None:
                shown = (next(view for view in reversed(before) if operations[view] == "arrange" and laid in inputs[view]),)
            for one in shown:
                if one not in out:
                    out.append(one)

        for name in inputs[step]:
            read(name)
        return out

    def output_rows(self) -> tuple[dict[str, object], ...]:
        """The output stage's rows as displayed; the Result shows these."""
        return self.displayed(str(self.emission.python.manifest["output"]), self.rows)

    def record(self) -> dict[str, object]:
        sections = {
            section["id"]: section
            for section in self.emission.python.manifest["sections"]
        }
        views = []
        kept_whole = []     # each filter of a condition the person stated that kept every line it read: no sheet
        shown_as: dict[str, dict[str, str]] = {}     # each stage's column -> the header its sheet shows it under
        badges: dict[str, dict] = {}       # a column a stage computed -> its badge, which later stages carry
        for (step, sql), rows in zip(self.emission.sql.selects.items(), self.view_rows, strict=True):
            carried, formulas = self.carried.get(step, {}), self.formulas.get(step, {})
            stored, columns = _sheet_columns(self.emission.python.manifest["view_columns"][step], self.names, carried, formulas)
            headers = [column if column in (stored or {}) or self.names is None else
                       (formulas.get(column) or self.names.column(*carried[column]) or column) if column in carried
                       else formulas.get(column, column) for column in columns]
            shown_as[step] = dict(zip(columns, headers))
            if step in self.unshown:
                if step in self.step_labels:
                    kept_whole.append({"stage": self.emission.python.manifest["view_logical_names"][step],
                                       "reads": self._inputs(step), "label": self.step_labels[step], "lines": len(rows)})
                continue
            lines = len(rows)
            rows = self.displayed(step, rows[:RECORD_LINES])
            spelled = {**self.figures.get(step, {}), **carried, **(stored or {})}
            if spelled and self.names is not None:
                timed = self.names.timed_beside(stored or {})     # a date cell with its time of day, where the answer reads it
                rows = [{column: self.names.value(*spelled[timed[column]], row[timed[column]]) if column in timed and row.get(timed[column]) is not None
                         else self.names.value(*spelled[column], row.get(column)) if column in spelled
                         else row.get(column) for column in columns} for row in rows]
            suffix = self.emission.python.manifest["view_logical_names"][step]
            section_id = self.emission.python.manifest["view_sections"][step]
            section = sections.get(section_id, {})
            views.append(
                {
                    "name": step,
                    "is_output": step == self.emission.python.manifest["output"],
                    "logical_name": suffix,
                    "op": self.emission.python.manifest["view_operations"][step],
                    "inputs": self._inputs(step),
                    "section": section_id,
                    "section_label": section.get("label"),
                    "section_question": section.get("question"),
                    "section_inputs": section.get("inputs", []),
                    # a branch's stage is labelled by its step, not its number: a check's top line read "1 top results"
                    # (the census of the program forms' sheets, 2026-12-16); nor by its being the branch of a figure a
                    # condition compares with: the period column such a figure reads was "anchor 1 calculated" (2026-12-23), and
                    # was so again in the branch of a figure rounded or told in a size (2026-12-28)
                    "label": self.computes.get(step) or self.step_labels.get(step, re.sub(r"^(?:(?:anchor_)?\d+_)+", "", suffix).replace("_", " ")),
                    "sql": sql,
                    "python": self.emission.python.manifest["view_sources"].get(step, ""),
                    "columns": headers,
                    "rows": [[_wire_cell(row.get(column)) for column in columns] for row in rows[:RECORD_LINES]],
                    "lines": lines,
                    **({"computes": self.computes[step]} if step in self.computes else {}),
                    **(self._order(step, shown_as) if step in self.orders else {}),
                }
            )
            if self.names is not None and (stored is not None or carried or formulas):
                op = self.emission.python.manifest["view_operations"][step]
                provenance = []
                for column, header in zip(columns, headers):
                    held = (stored or {}).get(column) or carried.get(column)
                    if column not in (stored or {}) and column in carried and header != self.names.column(*carried[column]):
                        held = None      # a store column a cross heads by the conditions it was kept by: a figure computed
                    badge = self.names.provenance(*held) if held is not None else None
                    if badge is None:
                        # carried by later stages under its head: two branches' totals share the plan's name `value`,
                        # and SUM(Bonus) was badged as SUM(Score) (the census of the program forms' sheets, 2026-12-16)
                        badge = badges.setdefault((column, header), {"kind": "derived", "source": "Prereasoner", "column": header, "operation": op, "measure": True})
                    provenance.append(badge)
                views[-1]["column_provenance"] = provenance
        return {
            "mode": self.mode.value,
            "timings": {
                key: value
                for key, value in request_timing.snapshot().items()
                if key.startswith("deterministic_")
            },
            "manifest": self.emission.manifest(),
            "sql": self.emission.sql.record(),
            "python": self.emission.python.record(),
            "views": views,
            # the filters of a reading's conditions that kept every line they read (rule 4: no sheet), each with its
            # condition, which tests/test_datasets.py sheet_contract holds against those lines
            "kept_whole": kept_whole,
            "final_sql": next(
                view["sql"]
                for view in views
                if view["name"] == self.emission.python.manifest["output"]
            ),
            "debug_path": str(self.debug_path) if self.debug_path is not None else None,
            "fallback_reason": self.fallback_reason,
            "source_lineage": deepcopy(self.source_lineage) if self.source_lineage is not None else {
                "state": "unavailable", "reason": "execution did not retain Python source-row provenance"},
        }


class DeterministicAnalysis:
    """Emit once from a neutral plan, then run Python, SQL, or both."""

    def __init__(
        self,
        plan: AnalysisPlan,
        *,
        conversation_schema: str,
        dataset_version: str | None = None,
        knowledgebase_release: str | None = None,
        labels: Callable[[Iterable[str]], Mapping[str, str]] | None = None,
        names=None,
    ):
        if not conversation_schema:
            raise ValueError("conversation schema must be non-empty")
        self.plan = plan
        self.conversation_schema = conversation_schema
        self.dataset_version = dataset_version
        self.knowledgebase_release = knowledgebase_release
        # Resolves knowledgebase entities ('Q142') to their labels ('France') for display only.
        self.labels = labels
        # The own-data path's store names (engine/tables.py StoreNames): a store column as the request names it, its
        # badge (the upload's, or the knowledgebase's for a column the request's links reach), a fold as the sheet
        # spells it, each side of a table the plan reaches by two keys headed by its key. For display only: both
        # programs keep the store's names and folds.
        self.names = names.of_plan(plan) if names is not None else None

    def emit(self) -> DualEmission:
        metadata = {
            "dataset_version": self.dataset_version,
            "knowledgebase_release": self.knowledgebase_release,
        }
        return DualEmission(
            sql=SQLEmitter({"conversation": self.conversation_schema}).emit(
                self.plan, **metadata
            ),
            python=PythonEmitter().emit(self.plan, **metadata),
        )

    def _reads_melted(self, source) -> bool:
        """Whether ``source`` is a melted view of a catalog table (engine/tables.py StoreNames.melted), read whole or
        through an entry the emitters inline: the own-data path's alone."""
        if self.names is None:
            return False
        inlined = {view.name: view.tables for view in self.plan.views if view.name in self.plan.inlined_entries()}
        return any(self.names.melted(str(table)) for table in inlined.get(source, (source,)))

    def _lines(self, source, at, view_rows, bind, schema_map):
        """How many lines ``source`` holds: a stage's rows, or a request table's (read whole or through an entry the
        emitters inline), counted on the request database; None for an inlined entry of several tables."""
        if source in at:
            return len(view_rows[at[source]])
        from sqlalchemy import text

        inlined = {view.name: view.tables for view in self.plan.views if view.name in self.plan.inlined_entries()}
        tables = inlined.get(source, (source,))
        if len(tables) != 1:
            return None
        table = self.plan.table(tables[0])
        schema = schema_map.get(table.schema, table.schema)
        name = '"' + str(table.name).replace('"', '""') + '"'
        qualified = name if schema is None else '"' + str(schema).replace('"', '""') + '".' + name
        return bind.execute(text(f"SELECT COUNT(*) FROM {qualified}")).scalar_one()

    def run(
        self,
        bind: Engine | Connection,
        *,
        mode: ExecutionMode | str = ExecutionMode.AUTO,
        estimated_rows: int,
        python_row_limit: int = 10_000,
        app_env: str = "production",
        persist_generated: bool = False,
        conversation_id: str | None = None,
        revision: int = 1,
        debug_root: str | Path = DEFAULT_DEBUG_ROOT,
    ) -> ExecutionResult:
        if isinstance(bind, Engine):
            # Both programs and every SQL stage read one database in one transaction. The request's
            # database is its own copy, which nothing else writes (engine/prepared.py).
            with bind.connect() as connection:
                with connection.begin():
                    return self.run(
                        connection,
                        mode=mode,
                        estimated_rows=estimated_rows,
                        python_row_limit=python_row_limit,
                        app_env=app_env,
                        persist_generated=persist_generated,
                        conversation_id=conversation_id,
                        revision=revision,
                        debug_root=debug_root,
                    )
        if not bind.in_transaction():
            # A caller-supplied Connection gets the same transaction/cleanup
            # contract as an Engine. Without this branch begin_nested() would
            # autobegin an outer transaction and leave it open after returning.
            with bind.begin():
                return self.run(
                    bind,
                    mode=mode,
                    estimated_rows=estimated_rows,
                    python_row_limit=python_row_limit,
                    app_env=app_env,
                    persist_generated=persist_generated,
                    conversation_id=conversation_id,
                    revision=revision,
                    debug_root=debug_root,
                )
        with request_timing.span("deterministic_emit"):
            emission = self.emit()
        requested = ExecutionMode(mode)
        selected = choose_execution_mode(
            requested,
            estimated_rows=estimated_rows,
            python_row_limit=python_row_limit,
        )
        debug_path = None
        if debug_generation_enabled(app_env, explicit=persist_generated):
            if conversation_id is None:
                raise ValueError(
                    "persisting generated source requires a conversation id"
                )
            debug_path = emission.python.write_debug(
                debug_root, conversation_id, revision
            )

        schema_map: Mapping[str, str | None] = {
            "conversation": self.conversation_schema
        }
        stages = self.plan.stages()
        output_index = tuple(view.name for view in stages).index(str(self.plan.output))
        fallback_reason = None
        source_lineage = None
        if selected is ExecutionMode.PYTHON:
            try:
                # AUTO is an availability policy as well as a size policy. A
                # savepoint makes every Python failure recoverable before the
                # emitted SQL fallback uses the same outer snapshot.
                with bind.begin_nested(), request_timing.span(
                    "deterministic_python"
                ):
                    python_result = execute_python(
                        emission.python,
                        bind,
                        schema_map=schema_map,
                        row_limit=python_row_limit,
                    )
                    view_rows = materialized_python_views(
                        python_result, self.plan
                    )
                    source_lineage = python_source_trace(python_result, view_rows)
                rows = view_rows[output_index]
            except Exception as exc:
                if requested is not ExecutionMode.AUTO:
                    raise
                fallback_reason = f"{type(exc).__name__}: {exc}"
                source_lineage = None
                # Python-by-default is only trustworthy if a silent retreat to SQL is
                # visible. Count it and name the exception type on the request's one
                # [timing] line; the message itself may quote user data, so it stays in
                # the response envelope and out of the log.
                request_timing.count("deterministic_python_fallback")
                request_timing.count(
                    f"deterministic_python_fallback_{type(exc).__name__}"
                )
                selected = ExecutionMode.SQL
                with request_timing.span("deterministic_sql"):
                    view_rows = execute_sql_views(emission.sql, bind)
                rows = view_rows[output_index]
        elif selected is ExecutionMode.SQL:
            with request_timing.span("deterministic_sql"):
                view_rows = execute_sql_views(emission.sql, bind)
            rows = view_rows[output_index]
        elif selected is ExecutionMode.VERIFY:
            with request_timing.span("deterministic_python"):
                python_result = execute_python(
                    emission.python,
                    bind,
                    schema_map=schema_map,
                    row_limit=python_row_limit,
                )
                python_views = materialized_python_views(python_result, self.plan)
                source_lineage = python_source_trace(python_result, python_views)
            with request_timing.span("deterministic_sql"):
                sql_views = execute_sql_views(emission.sql, bind)
            for step, python_rows, sql_rows in zip(
                stages,
                python_views,
                sql_views,
                strict=True,
            ):
                try:
                    assert_equivalent(
                        python_rows,
                        sql_rows,
                        ordered=isinstance(step, SortedView)
                        or (isinstance(step, AntiJoinView) and bool(step.order)),
                    )
                except VerificationMismatch as exc:
                    exc.add_note(f"deterministic view: {step.name}")
                    raise
            view_rows = sql_views
            rows = sql_views[output_index]
        else:  # pragma: no cover - the enum and chooser make this unreachable
            raise AssertionError(f"unexpected execution mode: {selected}")
        reference = self.plan.reference_columns()
        filters = [view for view in stages if isinstance(view, FilteredView)]
        labels: Mapping[str, str] = {}
        if self.labels is not None:
            # Only the entities a user will see: the first rows each stage records, the output, and the
            # values a filter's label names.
            entities = {
                value
                for index, (view, stage_rows) in enumerate(zip(stages, view_rows, strict=True))
                for row in (stage_rows if index == output_index else stage_rows[:RECORD_LINES])
                for column in reference[view.name]
                if isinstance(value := row.get(column), str) and _ENTITY.fullmatch(value)
            } | {qid for view in filters for qid in _filter_entities(view.predicate, reference[view.source])}
            if entities:
                with request_timing.span("deterministic_labels"):
                    labels = dict(self.labels(entities))
        shapes = self.plan.view_columns()
        sections = {view: section.label for section in self.plan.sections for view in section.views}
        carried = _carried(stages, self.names, shapes) if self.names is not None else {}
        figures = _figures(stages, carried, shapes) if self.names is not None else {}
        at = {view.name: index for index, view in enumerate(stages)}
        unshown = {view.name for view in filters
                   if at[view.name] != output_index and not self._reads_melted(view.source)
                   and len(view_rows[at[view.name]]) == self._lines(view.source, at, view_rows, bind, schema_map)}
        # docs/SHEETS_AS_REASONING.md row 4: a filtered sheet appears when lines are dropped; one that drops none would
        # repeat the sheet before it (the outside review of U1, 2026-12-15). A filter of a melted view is shown whatever
        # it keeps: its rows are cells or columns, not the lines of the upload its sheet names, and no sheet before it
        # shows them (2026-12-24: "how many columns does the sheet have" counted a sheet no step showed). The record keeps its condition
        # (``kept_whole``): the contract holds it against every line it read. So does a selection or an ordering that
        # holds every line of the sheet it reads and only columns that sheet shows (_repeats): an anchored reading's
        # lines before Bob's amount is crossed in, its one value selected and ranked first (2026-12-16).
        if self.names is not None:      # the own-data path's sheets, as _carried and _formulas
            unshown |= _repeats(stages, shapes, output_index, lambda view: (
                len(view_rows[at[view.name]]), self._lines(view.source, at, view_rows, bind, schema_map)))

        def labelled(formulas):
            """Each filter's step label, and the condition each that drops lines keeps them by (``wheres``): its
            predicate read through the columns its input carries (a line's own column left out, a fold spelled), a
            figure an earlier sheet heads otherwise by that head in brackets (``formulas``)."""
            step_labels, wheres = {}, {}
            for view in filters:
                source = carried.get(view.source, {})
                heads = _heads(formulas.get(view.source) or {}, source, self.names)
                predicate = _resolved(view.predicate, source, reference[view.source], heads)
                condition = _condition(predicate, labels, reference[view.source], self.names, heads)
                if view.name in unshown:
                    if condition:
                        step_labels[view.name] = "where " + condition
                    continue
                if condition:
                    wheres[view.name] = "where " + condition
                lines = [_operand(side) for comparison in _comparisons(predicate) if _line_condition(comparison, self.names)
                         for side in (comparison.left, comparison.right) if isinstance(_operand(side), ColumnValue)]
                kept = all(self.names.records_only(column.table) for column in lines)
                if condition:
                    step_labels[view.name] = "where " + condition + (
                        "" if not lines or kept else " (the sheet's total and heading lines left out)")
                else:
                    # The no-op check above has already removed filters that retained every row.
                    # A filter that changed cardinality must remain in the chain, whatever its predicate.
                    step_labels[view.name] = RECORD_GUARD
            return step_labels, wheres

        step_labels, wheres = labelled({})
        formulas = _formulas(stages, labels, self.names, carried, shapes, sections, wheres, reference, self.plan.views) if self.names is not None else {}
        for _nested in stages if self.names is not None else ():      # a condition on a figure a cross heads by the conditions it was kept by, one inside another each in its turn
            step_labels, again = labelled(formulas)
            if again == wheres:
                break
            wheres = again
            formulas = _formulas(stages, labels, self.names, carried, shapes, sections, wheres, reference, self.plan.views)
        if self.names is not None:
            for view in stages:
                # a cross of one line onto each line of another sheet (an anchored reading's Bob's amount, a share's
                # whole) names what it puts beside them, as the sheet heads it: it read "candidate pairs" (2026-12-16)
                if isinstance(view, CrossView) and self._lines(view.right, at, view_rows, bind, schema_map) == 1:
                    left = set(shapes.get(view.left, ()))
                    heads = [formulas.get(view.name, {}).get(column) or self.names.column(*carried.get(view.name, {})[column])
                             if column in carried.get(view.name, {}) else formulas.get(view.name, {}).get(column)
                             for column in (view.right_prefix + name if name in left else name for name in shapes.get(view.right, ()))]
                    if heads and all(heads):
                        step_labels[view.name] = BESIDE + ", ".join(dict.fromkeys(heads))
                # sheets alike combined into one are named: "Combined Aston and Bexley into one table."
                if isinstance(view, CombinedView) and view.stacked:
                    step_labels[view.name] = "join " + " + ".join(dict.fromkeys(self.names.sheet_name(table) for table in view.tables))
                # an absence names the lines it keeps: those whose key no line the other branch keeps holds ("whose
                # Customer is on no line of orders where City = 'Paris'", the other branch's sheet where it is another);
                # it was described as removing "pairs already present in the evidence branch" (2026-12-16), and one that
                # holds its lines to no condition, "how many customers has never ordered", as "absent 1" (2026-12-25)
                if isinstance(view, AntiJoinView):
                    sides = [(carried.get(view.left, {}).get(key.left), carried.get(view.right, {}).get(key.right)) for key in view.keys]
                    keys = [self.names.column(*left) if left is not None else None for left, _right in sides]
                    kept = [where for where in _kept_by(view.right, stages, wheres) if where not in _kept_by(view.left, stages, wheres)]
                    others = {self.names.sheet_name(right[0]) for _left, right in sides if right is not None} - {self.names.sheet_name(left[0]) for left, _right in sides if left is not None}
                    on = [f"of {', '.join(sorted(others))}", *kept] if others else kept
                    if keys and all(keys) and on:
                        step_labels[view.name] = f"{WHOSE}{', '.join(keys)} {'is' if len(keys) == 1 else 'are'} on no line {' '.join(on)}"
                # a run is headed by the condition each line of it meets and named by what it counts; it showed
                # "value" under "run" (the census of the program forms' sheets, 2026-12-16)
                if isinstance(view, RunView):
                    source = carried.get(view.source, {})
                    heads = _heads(formulas.get(view.source) or {}, source, self.names)
                    condition = _condition(_resolved(view.predicate, source, reference[view.source], heads), labels,
                                           reference[view.source], self.names, heads)
                    if condition:
                        formulas.setdefault(view.name, {})[view.output] = RUN + "where " + condition
                        step_labels[view.name] = "longest run"
                if isinstance(view, CombinedView) and view.arranged:
                    step_labels[view.name] = self.names.arranged_label(view.tables[0])
                elif isinstance(view, CombinedView) and (label := self.names.items_label(view.tables[0])) is not None:
                    step_labels[view.name] = label
                if isinstance(view, EnrichedView):
                    target = view.enrichments[0].target_table
                    label = self.names.lookup_label(target, [column.name for column in self.plan.table(target).columns])
                    if label is not None:
                        step_labels[view.name] = label
            # docs/SHEETS_AS_REASONING.md rule 4: a stage that shows no column (the place of the first line a reading
            # names: "the line after Bob's" read an empty "anchor 1 total" sheet) and a cross that puts beside each line
            # only such a figure (it repeats the sheet it reads, as "candidate pairs") are no sheet; their readers read
            # their inputs (the census of the program forms' sheets, 2026-12-16). Not a filter: one no sheet shows is
            # recorded as one that kept every line it read.
            for index, view in enumerate(stages):
                if index == output_index or view.name in unshown or isinstance(view, FilteredView):
                    continue
                shown = _sheet_columns(shapes[view.name], self.names, carried.get(view.name, {}), formulas.get(view.name, {}))[1]
                if isinstance(view, CrossView) and shown:
                    left = set(shapes.get(view.left, ()))
                    added = {view.right_prefix + name if name in left else name for name in shapes.get(view.right, ())}
                    if added & set(shown) or len(view_rows[index]) != self._lines(view.left, at, view_rows, bind, schema_map):
                        continue
                elif shown:
                    continue
                unshown.add(view.name)
                step_labels.pop(view.name, None)
        return ExecutionResult(
            selected,
            rows,
            emission,
            view_rows,
            debug_path,
            fallback_reason,
            reference,
            labels,
            step_labels,
            source_lineage,
            self.names,
            carried,
            frozenset(unshown),
            formulas,
            _computes(stages, formulas, carried, self.names) if self.names is not None else {},
            _orders(stages, carried, figures, self.names) if self.names is not None else {},
            figures,
        )
