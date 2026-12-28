"""A program as a typed query: the one SQL representation (engine/sql_ast.py) over the request's tables (store.py), and from there one plan for both deterministic emitters.

The fixed semantics live here as SQL shape. Data lines only, unless a condition addresses printed lines. A read takes the first line in sheet order, a printed label the shortest match. A rank keeps every tie and skips a blank. A group with no name is
not a group. In + and - a blank side counts 0, and a line blank on both sides is not a line. A LIKE pattern holds the % and _ of the text sought as themselves (sql_ast.like_literal).
"""
from __future__ import annotations

import functools
import re
from dataclasses import fields, is_dataclass, replace

from engine.numeric import hundredth
from engine.deterministic import AnalysisPlan, lower_calculation, lower_select_query
from engine.deterministic.lower import rows_view, shared_entries
from engine.program.catalog import Catalog
from engine.program.index import names_its_lines
from engine.program.language import (Absent, Between, LineOrder, Words, Across, Agg, Breakdown, Calc, Check, Col, Stated, OneOf, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, Contains, DateOf, Either, Equals, Groups, InPeriod, InPeriods, InYears, InSection, IsBlank, IsNumber, Measure, NotEquals, OnLine, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, addresses_labels, addresses_printed, columns_of, day_spread, states_ranges, tables_of)
from engine.program.names import AFTER, ANY, FIRST, DEVIATION, IS, MEDIAN, SAME, ANYWHERE, AVG, COUNT, COUNT_DISTINCT, LONGEST_RUN, ENDS, ENTITY_GROUP, ENTITY_LINE, EQ, EVERY, GE, GRAIN_WEEKDAY, GT, HIGHEST, KEPT_AVERAGE, LE, LT, MAX, MIN, MINUS, NE, NO, OVER, PLUS, STARTS, SUM, TIMES, TIE_DOWN, TIE_UP
from engine.program.names import CORRELATION, PERCENTILE
from engine.program.language import InHours, one_by_one
from engine.program.names import GRAIN_HOUR, GRAIN_MONTH, RATIO, STORED_GRAINS
from engine.program.store import grain_column, hour_column, key_column, moment_column
from engine.program.language import Both
from engine.program.language import BY_MOMENT, CompareDays, DaysBetween, YearsBetween
from engine.program.language import LineAmount
from engine.program.names import AMOUNT_PLUS, AMOUNT_SHARE
from engine.program.language import CompareEach, CompareFigure, CompareTogether, figures_filled, part_of_itself
from engine.program.names import LIMIT_ANY, LIMIT_EVERY
from engine.sql_ast import COUNTED
from engine.program.names import A_NAME, A_NUMBER, COLUMN_COUNT
from engine.program.names import ITEMS, KEPT_STANDS, TIME_UNITS
from engine.program.store import blanks_table, columns_table
from engine.program.semantics import item_forms, part_sought
from engine.program.semantics import fold as fold_text
from engine.program.store import RANGES, range_column, ranges_of
from engine.program.store import FIGURES, now_column, was_column
from engine.program.store import (ITEM, LABEL, LABEL_LENGTH, LINE, LOOKUP, ONE_ROW, PEER_FOLD, PEER_NAME, PEER_NUMBER, POSITION, RATES, READ, ROLE, SECTION_FOLD, SECTION_PATH,
                                  SECTION_TEXT, characters_column, day_column, fold_column, items_table, number_column, peers_table, position_of, rate_column,
                                  rate_day_column, sql_table, table_id_of, text_column, trail_table, words_column)
from engine.sheet.names import RECORD
from engine.sql_ast import (Abs, Aggregate, BinaryExpr, BlankAsZero, BooleanExpr, ColumnRef, Comparison, DatePart, DateSpan, InPredicate, Join, Literal, LongestRun, OrderTerm, Rounded, ScalarSubquery, SelectItem, SelectQuery, SQLType, Star, SubquerySource, and_predicates,
                            column_refs, like_literal)

_FUNCTIONS = {SUM: "SUM", AVG: "AVG", MIN: "MIN", MAX: "MAX", MEDIAN: "MEDIAN", DEVIATION: "STDEV"}
VALUE = "value"
KEY = "key"
GROUPS = "groups"           # the derived table of a key's groups, each with its figure (Groups, a group rank's place, a rank of kept groups)
NAMED = "named"             # the same groups again, where a place reads the named group's own figure
FIGURE = "figure"           # a group's figure in that table
KEEPS = "keeps"             # the figure that keeps a group, where another ranks it (Rank.kept)
ALSO = "key_2"             # a second key's cell beside the first, where the groups are the pairs two columns make
TIED_LINE = "tied_line"     # the line number a line rank's tied lines are ordered by (execute drops it from the answer)
# The places a time given in a unit of its own is worked out to: a cell's hours (8:05 is 8.08333...) are no exact number,
# and 31:50 came to 1910.00000000000007 minutes (2026-12-25).
_TIME_PLACES = 6


def _number(column: Col) -> ColumnRef:
    return ColumnRef(sql_table(column.table), number_column(column.position), SQLType.REAL)


def _fold(column: Col) -> ColumnRef:
    return ColumnRef(sql_table(column.table), SECTION_FOLD if column.position == SECTION else fold_column(column.position), SQLType.TEXT)


def _shown(column: Col) -> ColumnRef:
    return ColumnRef(sql_table(column.table), SECTION_TEXT if column.position == SECTION else text_column(column.position), SQLType.TEXT)


def _day(column: Col) -> ColumnRef:
    return ColumnRef(sql_table(column.table), day_column(column.position), SQLType.DATE)


def _hour(column: Col) -> ColumnRef:
    """A time column's hour of the day, 0 to 23 (store.hour_column): NULL where the cell holds no time."""
    return ColumnRef(sql_table(column.table), hour_column(column.position), SQLType.INTEGER)


def _grouped(column: Col, grain: str | None):
    """What the lines are grouped by of a key: its fold; under a grain, the hour of the day its cells write (the stored
    hour, no part of its day), the stretch of the calendar its stored column names (store.grain_column), or a part of its
    day."""
    if grain is None:
        return _fold(column)
    if grain == GRAIN_HOUR:
        return _hour(column)
    if grain in STORED_GRAINS:
        return ColumnRef(sql_table(column.table), grain_column(column.position, grain), SQLType.TEXT)
    return DatePart(grain, _day(column))


def _grouped_type(grain: str | None) -> SQLType:
    """What _grouped holds: a year, a month of any year, a day of the week and an hour are numbers."""
    return SQLType.TEXT if grain is None or grain == GRAIN_MONTH or grain in STORED_GRAINS else SQLType.INTEGER


def _dated(column: Col, by: str) -> ColumnRef:
    """What two days are held against each other by: a cell's day, or its day and time of day (language.BY_MOMENT)."""
    return _moment(column) if by == BY_MOMENT else _day(column)


def _range(column: Col, program: "Breakdown | Rank") -> ColumnRef:
    """The range a number column's cell is in among those a program states (store.range_column): NULL where it is in none."""
    return ColumnRef(sql_table(column.table), range_column(column.position, program.bands, program.band_unit), SQLType.TEXT)


def _moment(column: Col) -> ColumnRef:
    """A time column's day and time of day (store.moment_column): NULL where the cell holds no day."""
    return ColumnRef(sql_table(column.table), moment_column(column.position), SQLType.TEXT)


def _like(text: str, anchor: str = ANYWHERE) -> Literal:
    body, anchor = part_sought(text, anchor)
    body = like_literal(body)
    return Literal(f"{body}%" if anchor == STARTS else f"%{body}" if anchor == ENDS else f"%{body}%", SQLType.TEXT)


def _is_null(column: ColumnRef, negated: bool = False) -> Comparison:
    return Comparison(column, "IS NOT" if negated else "IS", Literal(None))


def _multiple(factor: float | None, figure):
    """A bound that is a multiple of a figure ("more than twice the average": 2 x the figure); the figure itself where
    the condition states no multiple. A figure that is NULL leaves the bound NULL, which no comparison passes."""
    return figure if factor is None else BinaryExpr(Literal(float(factor)), TIMES, figure)


def _condition(condition: Condition):
    if isinstance(condition, Equals):
        if isinstance(condition.value, (int, float)):
            return Comparison(_number(condition.column), "=", Literal(float(condition.value)))
        return Comparison(_fold(condition.column), "=", Literal(fold_text(condition.value), SQLType.TEXT))
    if isinstance(condition, OneOf):
        if condition.numbers:
            return BooleanExpr("OR", tuple(Comparison(_number(condition.column), "=", Literal(float(value))) for value in condition.values))
        return BooleanExpr("OR", tuple(Comparison(_fold(condition.column), "=", Literal(fold_text(value), SQLType.TEXT)) for value in condition.values))
    if isinstance(condition, NotEquals):
        tests = tuple(Comparison(_number(condition.column), "!=", Literal(float(value))) if condition.numbers else
                      Comparison(_fold(condition.column), "!=", Literal(fold_text(value), SQLType.TEXT)) for value in condition.values)
        return tests[0] if len(tests) == 1 else BooleanExpr("AND", tests)
    if isinstance(condition, Contains) and condition.anchor in ITEMS:     # each way the cells can list it; a blank is NULL, which none passes
        anchors = {"starts": STARTS, "ends": ENDS, "holds": ANYWHERE}
        tests = tuple(Comparison(_fold(condition.column), "!=" if condition.negated else "=", Literal(piece, SQLType.TEXT)) if way == "is"
                      else Comparison(_fold(condition.column), "NOT LIKE" if condition.negated else "LIKE", _like(piece, anchors[way]))
                      for way, piece in item_forms(fold_text(condition.text), ITEMS[condition.anchor]))
        return BooleanExpr("AND" if condition.negated else "OR", tests)
    if isinstance(condition, Contains):     # a blank is NULL, which neither LIKE nor NOT LIKE passes
        return Comparison(_fold(condition.column), "NOT LIKE" if condition.negated else "LIKE", _like(condition.text, condition.anchor))
    if isinstance(condition, InPeriod):
        span, day = condition.span, _day(condition.column)
        if span.monthday is not None:     # the day of the month, read from the ISO text as the month is
            return Comparison(DatePart("day", day), "=", Literal(span.monthday))
        if span.weekdays is not None:
            on = tuple(Comparison(DatePart("weekday", day), "=", Literal(weekday)) for weekday in span.weekdays)
            return on[0] if len(on) == 1 else BooleanExpr("OR", on)
        if span.through is not None:     # a run of months of any year: from the first on and up to the last, either way over the new year
            ends = Comparison(DatePart("month", day), ">=", Literal(span.month)), Comparison(DatePart("month", day), "<=", Literal(span.through))
            return BooleanExpr("AND" if span.month < span.through else "OR", ends)
        if span.start is None:
            return Comparison(DatePart("month", day), "=", Literal(span.month))
        sides = tuple(Comparison(day, op, Literal(bound, SQLType.DATE)) for op, bound in span.bounds)
        return sides[0] if len(sides) == 1 else BooleanExpr("AND", sides)
    if isinstance(condition, InHours):     # the stored hour against the part's whole hours; a cell with no time is NULL, which no comparison passes
        hour = _hour(condition.column)
        tests = tuple(Comparison(hour, op, Literal(bound, SQLType.INTEGER)) for op, bound in ((">=", condition.start), ("<", condition.end)) if bound is not None)
        return tests[0] if len(tests) == 1 else BooleanExpr("AND", tests)
    if isinstance(condition, InYears):
        year = _number(condition.column)
        return BooleanExpr("AND", (Comparison(year, ">=", Literal(float(condition.first))), Comparison(year, "<=", Literal(float(condition.last)))))
    if isinstance(condition, Compare):
        tests = tuple(Comparison(_number(condition.column), "!=" if op == NE else op, Literal(float(number))) for op, number in condition.bounds)
        return tests[0] if len(tests) == 1 else BooleanExpr("AND", tests)
    if isinstance(condition, Between):
        number = _number(condition.column)
        return BooleanExpr("AND", (Comparison(number, condition.ops[0], Literal(float(condition.low))), Comparison(number, condition.ops[1], Literal(float(condition.high)))))
    if isinstance(condition, CompareLength):     # a blank has no length: NULL, which no comparison passes
        return Comparison(_words(condition.measure), "!=" if condition.op == NE else condition.op, Literal(float(condition.number)))
    if isinstance(condition, CompareOwn) and condition.grain is not None:     # in the latest or the earliest year or month its days hold on the data lines
        period, table = DatePart(condition.grain, _day(condition.column)), sql_table(condition.column.table)
        end = ScalarSubquery(SelectQuery((SelectItem(Aggregate(_FUNCTIONS[condition.function], period), VALUE),), table, where=_data_lines(condition.column.table)))
        return Comparison(period, "=", end)
    if isinstance(condition, CompareOwn):     # against the column's own figure over the table's data lines
        number, table = _number(condition.column), sql_table(condition.column.table)
        figure = ScalarSubquery(SelectQuery((SelectItem(Aggregate(_FUNCTIONS[condition.function], number), VALUE),), table, where=_data_lines(condition.column.table)))
        if condition.within is not None:     # between the average less and plus the percent of it, both ends kept, whichever is lower
            reach = BinaryExpr(Literal(hundredth(condition.within)), TIMES, figure)
            ends = (BinaryExpr(figure, MINUS, reach), BinaryExpr(figure, PLUS, reach))
            return BooleanExpr("OR", tuple(BooleanExpr("AND", (Comparison(number, GE, low), Comparison(number, LE, high))) for low, high in (ends, ends[::-1])))
        if condition.deviations is not None:     # the average and that many standard deviations above it, or below it
            spread = ScalarSubquery(SelectQuery((SelectItem(Aggregate(_FUNCTIONS[DEVIATION], number), VALUE),), table, where=_data_lines(condition.column.table)))
            return Comparison(number, condition.op, BinaryExpr(figure, PLUS if condition.op in (GT, GE) else MINUS, _multiple(condition.deviations, spread)))
        return Comparison(number, condition.op, _multiple(condition.factor, figure))
    if isinstance(condition, CompareColumns) and condition.dated is not None:     # a cell with no day is NULL, which no comparison passes
        return Comparison(_dated(condition.column, condition.dated), "!=" if condition.op == NE else condition.op, _dated(condition.other, condition.dated))
    if isinstance(condition, CompareColumns) and condition.texts:     # a blank is NULL, which no comparison passes
        return Comparison(_fold(condition.column), "!=" if condition.op == NE else condition.op, _fold(condition.other))
    if isinstance(condition, CompareColumns):
        return Comparison(_number(condition.column), "!=" if condition.op == NE else condition.op, _multiple(condition.factor, _number(condition.other)))
    if isinstance(condition, CompareDays):     # a line with no day in either column has no days between: NULL, which no comparison passes
        return Comparison(_measure(condition.measure) if isinstance(condition.measure, YearsBetween) else _days(condition.measure, condition.unit.removesuffix("s")),
                          "!=" if condition.op == NE else condition.op, Literal(float(condition.number)))
    if isinstance(condition, CompareTogether):     # a number in any of the columns; their average is above 75 where what each lies above it comes to more than 0
        table, there, total = condition.column.table, _present(Across(condition.columns)), _measure(Across(condition.columns))
        if condition.own is not None:     # the average of what every data line comes to
            limit = ScalarSubquery(SelectQuery((SelectItem(Aggregate(_FUNCTIONS[condition.own], total), VALUE),), sql_table(table), where=_where(_data_lines(table), there)))
        else:
            limit = Literal(float(condition.number)) if condition.other is None else _number(condition.other)
        if condition.how == AVG and condition.own is None:
            total, limit = _added(BinaryExpr(_number(column), MINUS, limit) for column in condition.columns), Literal(0.0)
        held = Comparison(total, "!=" if condition.compared == NE else condition.compared, limit)
        return BooleanExpr("AND", (there, *(() if condition.other is None else (_present(condition.other),)), held))
    if isinstance(condition, CompareFigure):     # a number in each column the figure is worked out from: a blank is no 0 here
        filled = tuple(map(_present, figures_filled(condition.measure)))
        return BooleanExpr("AND", (*filled, Comparison(_measure(condition.measure), "!=" if condition.op == NE else condition.op, Literal(float(condition.number)))))
    if isinstance(condition, CompareEach):     # every one of the cells, any, or so many of them; a blank is NULL, which meets no limit
        met = tuple(Comparison(_number(column), condition.op, Literal(float(condition.number))) for column in condition.columns)
        return BooleanExpr("AND" if condition.how == LIMIT_EVERY else "OR", met) if condition.how in (LIMIT_EVERY, LIMIT_ANY) else BooleanExpr(COUNTED, met, (condition.low, condition.high))
    if isinstance(condition, CompareLine):     # against the first data line the value names; that line's key kept out
        table, key, named = sql_table(condition.column.table), _fold(condition.key), Literal(fold_text(condition.value), SQLType.TEXT)
        # a line's place is its line as the sheet lists it; any other side is the column's number, or its day
        figure = (ColumnRef(table, LINE, SQLType.INTEGER) if isinstance(condition.column, LineOrder)
                  else _number(condition.column) if condition.dated is None else _dated(condition.column, condition.dated))
        anchor = ScalarSubquery(SelectQuery((SelectItem(figure, VALUE),), table, where=_where(None if condition.stated else _data_lines(condition.column.table), Comparison(key, "=", named), *map(_condition, condition.within)),
                                            order_by=(OrderTerm(ColumnRef(table, LINE, SQLType.INTEGER)),), limit=1))
        other = BooleanExpr("OR", (_is_null(key), Comparison(key, "!=", named)))
        return BooleanExpr("AND", (Comparison(figure, "!=" if condition.op == NE else condition.op, _multiple(condition.factor, anchor)), other))
    if isinstance(condition, Either):
        return BooleanExpr("OR", (_condition(condition.first), _condition(condition.second)))
    if isinstance(condition, InPeriods):
        return BooleanExpr("OR", tuple(map(_condition, condition.each)))
    if isinstance(condition, Both):     # the two tests its parts lower to, both passed; a blank is NULL, which passes neither
        return BooleanExpr("AND", (_condition(condition.first), _condition(condition.second)))
    if isinstance(condition, IsBlank):
        return _is_null(_fold(condition.column), negated=condition.filled)
    if isinstance(condition, IsNumber):
        return _is_null(_number(condition.column), negated=True)
    if isinstance(condition, (InSection, OnLine)):
        return _line_condition(condition, sql_table(condition.table))
    raise TypeError(f"unknown condition: {type(condition).__name__}")


def _line_condition(condition, table: str):
    """A condition on a line's bands or label, on its own SQL table or on the melted view, which holds them too."""
    if isinstance(condition, InSection):
        path = ColumnRef(table, SECTION_PATH, SQLType.TEXT)
        if condition.years is not None:
            years = tuple(Comparison(path, "LIKE", _like(f"| {year} |")) for year in condition.year_bands)
            return BooleanExpr("OR", years) if len(years) > 1 else years[0]
        if condition.direct:
            return Comparison(path, "LIKE", _like(f"| {condition.text} |", ENDS))
        return Comparison(path, "LIKE", _like(condition.text) if condition.partial else _like(f"| {condition.text} |"))
    label = ColumnRef(table, LABEL, SQLType.TEXT)
    term = Comparison(label, "LIKE", _like(condition.text)) if fold_text(condition.text) else Comparison(label, "=", Literal("", SQLType.TEXT))
    if condition.role is None:
        return term
    return BooleanExpr("AND", (term, Comparison(ColumnRef(table, ROLE, SQLType.TEXT), "=", Literal(condition.role, SQLType.TEXT))))


def _data_lines(table: str):
    """The data lines of a catalog table."""
    return Comparison(ColumnRef(sql_table(table), ROLE, SQLType.TEXT), "=", Literal(RECORD, SQLType.TEXT))


def _other_totals(table: str, where: tuple[Condition, ...], catalog: Catalog) -> tuple:
    """Under conditions that name one key column's total ("Organ: All"), the terms that leave out the lines that are the
    total of another key column, which they do not name ("State: All": CatalogTable.other_totals). A blank is no total."""
    terms = []
    for position, values in catalog.table(table).other_totals(where):
        held = _fold(Col(table, position))
        differs = tuple(Comparison(held, "!=", Literal(value, SQLType.TEXT)) for value in values)
        terms.append(BooleanExpr("OR", (_is_null(held), differs[0] if len(differs) == 1 else BooleanExpr("AND", differs))))
    return tuple(terms)


def _read(table: str, where: tuple[Condition, ...], catalog: Catalog) -> tuple:
    """The terms that keep the lines a program reads under its conditions: its data lines, or, where they name a printed
    line or a column's total, every line but the totals they do not name (CatalogTable.lines_read), and the conditions."""
    return (None if addresses_printed(where) else _data_lines(table), *_other_totals(table, where, catalog), *map(_condition, where))


def _items_source(table: str, position: int, where: tuple[Condition, ...], printed: bool, catalog: Catalog) -> tuple[str, tuple[Join, ...], ColumnRef, list]:
    """A list column's items as rows (items_table), joined to their lines: the table, the join, the item, and the terms
    that keep the items of the lines the conditions keep."""
    items = items_table(table, position)
    join = Join(sql_table(table), ColumnRef(items, LINE, SQLType.INTEGER), ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
    terms = [*(() if printed else (_data_lines(table),)), *_other_totals(table, where, catalog), *map(_condition, where)]
    return items, (join,), ColumnRef(items, ITEM, SQLType.TEXT), terms


def _words(measure: Words) -> ColumnRef:
    column = measure.column
    return ColumnRef(sql_table(column.table), (characters_column if measure.characters else words_column)(column.position), SQLType.REAL)


def _days(measure: DaysBetween, unit: str = "day") -> DateSpan:
    """A line's days from one of its date columns to another: the end's day less the start's by the day number both
    programs compute alike (engine/sql_ast.py date_span_sql), until no other date, so a line with no day in either
    column has none; or as so many weeks, months or years."""
    return DateSpan(_day(measure.start), _day(measure.end), unit, None)


def _year(side: "Col | DateOf"):
    """The year a side of the years between two columns holds (language.YearsBetween): its day's, or its number."""
    return DatePart("year", _day(side.column)) if isinstance(side, DateOf) else _number(side)


def _line_amount(measure: LineAmount):
    """What a line comes to (language.LineAmount): units x (price x (1 - share) - cost), the terms it holds, a blank
    share or cost counting 0."""
    amount = _number(measure.price)
    if measure.share is not None:
        share = BlankAsZero(_number(measure.share))
        share = BinaryExpr(share, OVER, Literal(100.0)) if measure.percent else share
        kept = share if measure.amount == AMOUNT_SHARE else BinaryExpr(Literal(1), PLUS if measure.amount == AMOUNT_PLUS else MINUS, share)
        amount = BinaryExpr(amount, TIMES, kept)
    if measure.cost is not None:
        amount = BinaryExpr(amount, MINUS, BlankAsZero(_number(measure.cost)))
    return amount if measure.units is None else BinaryExpr(_number(measure.units), TIMES, amount)


def _measure(measure: Measure):
    if isinstance(measure, Col):
        return _number(measure)
    if isinstance(measure, DaysBetween):
        return _days(measure)
    if isinstance(measure, YearsBetween):
        return BinaryExpr(_year(measure.end), MINUS, _year(measure.start))
    if isinstance(measure, LineOrder):
        return ColumnRef(sql_table(measure.table), LINE, SQLType.INTEGER)
    if isinstance(measure, Words):
        return _words(measure)
    if isinstance(measure, DateOf):
        return _moment(measure.column) if measure.timed else _day(measure.column)
    if isinstance(measure, Size):
        return Abs(_measure(measure.measure))
    if isinstance(measure, PercentOf):
        return _of_a_whole(BinaryExpr(_measure(measure.measure), TIMES, _number(measure.rate)), measure)
    if isinstance(measure, LineAmount):
        return _line_amount(measure)
    if isinstance(measure, Across):
        return _added(map(_number, measure.columns))
    left, right = _measure(measure.left), _measure(measure.right)
    if measure.op in (PLUS, MINUS) and not measure.both:     # a column's blank adds and takes nothing, and so does a share at a blank rate
        left, right = (BlankAsZero(side) if isinstance(side, ColumnRef) else _share_of(held) if isinstance(held, PercentOf) else side
                       for held, side in ((measure.left, left), (measure.right, right)))
    return BinaryExpr(_times_ten(left, measure.powers[0]), measure.op, _times_ten(right, measure.powers[1]))


def _added(numbers) -> BinaryExpr:
    """Several numbers of a line added, a blank one counting 0."""
    return functools.reduce(lambda total, number: BinaryExpr(total, PLUS, number), map(BlankAsZero, numbers))


def _share_of(measure: PercentOf):
    """A share of a line's figure as it is added or taken off: a blank rate is none of it ("the price after the discount"
    of a line without one is its price)."""
    of = _measure(measure.measure)
    return _of_a_whole(BinaryExpr(BlankAsZero(of) if isinstance(of, ColumnRef) else of, TIMES, BlankAsZero(_number(measure.rate))), measure)


def _of_a_whole(product: BinaryExpr, measure: PercentOf) -> BinaryExpr:
    """An amount times its rate as the rate's share of it: over 100, unless the rate's cells are fractions."""
    return product if measure.whole == 1 else BinaryExpr(product, OVER, Literal(100.0))


def _of_the_totals(measure: RowArithmetic) -> tuple:
    """One figure over another of the kept lines together (names.RATIO): the total of the one over the total of the
    other, of the lines that hold either; of a share of itself, of those that hold both its columns."""
    one, other = (Aggregate("SUM", _times_ten(_measure(side), power)) for side, power in zip((measure.left, measure.right), measure.powers))
    return BinaryExpr(one, OVER, other), _both_there(measure) if part_of_itself(measure) else BooleanExpr("OR", (_present(measure.left), _present(measure.right)))


def _both_there(measure: RowArithmetic) -> BooleanExpr:
    """A line holds both columns of a margin or a change: a revenue whose cost no cell writes is no margin of 100%."""
    return BooleanExpr("AND", (_present(measure.left.left), _present(measure.left.right)))


def _times_ten(figure, power: int):
    """A figure times ten to ``power``: one of two units of magnitude in full (RowArithmetic.powers), one of billions in trillions (Stated.unit)."""
    return figure if not power else BinaryExpr(figure, TIMES if power > 0 else OVER, Literal(10 ** abs(power), SQLType.INTEGER))


def _present(measure: Measure):
    """The lines a measure reads: a blank is skipped, in + and - only when both sides are, and a zero denominator leaves its line out."""
    if isinstance(measure, Col):
        return _is_null(_number(measure), negated=True)
    if isinstance(measure, DaysBetween):     # a day in both columns
        return BooleanExpr("AND", (_is_null(_day(measure.start), negated=True), _is_null(_day(measure.end), negated=True)))
    if isinstance(measure, YearsBetween):     # a year in both
        return BooleanExpr("AND", tuple(_present(side) for side in (measure.start, measure.end)))
    if isinstance(measure, LineOrder):     # every line stands somewhere
        return None
    if isinstance(measure, Words):
        return _is_null(_words(measure), negated=True)
    if isinstance(measure, DateOf):
        return _is_null(_measure(measure), negated=True)
    if isinstance(measure, Size):
        return _present(measure.measure)
    if isinstance(measure, PercentOf):
        return BooleanExpr("AND", (_present(measure.measure), _is_null(_number(measure.rate), negated=True)))
    if isinstance(measure, LineAmount):     # a price, and the units and the share where the amount cannot be worked out without them
        needed = (measure.units, measure.price, measure.share if measure.amount == AMOUNT_SHARE else None)
        return and_predicates(_is_null(_number(column), negated=True) for column in needed if column is not None)
    if isinstance(measure, Across):
        return BooleanExpr("OR", tuple(_is_null(_number(column), negated=True) for column in measure.columns))
    left, right = _present(measure.left), _present(measure.right)
    if measure.op in (PLUS, MINUS) and not measure.both:
        # what another figure is worked out of must be there: hours without a rate are no pay, less deductions or not
        needed = tuple(held for side, held in ((measure.left, left), (measure.right, right)) if isinstance(side, RowArithmetic))
        return needed[0] if len(needed) == 1 else BooleanExpr("AND" if needed else "OR", (left, right))
    terms = [_both_there(measure)] if part_of_itself(measure) else [left, right]
    if measure.op == OVER and isinstance(measure.right, (Col, Across, RowArithmetic)):
        terms.append(Comparison(_measure(measure.right), "!=", Literal(0)))
    return and_predicates(terms)


def _where(*terms):
    return and_predicates(term for term in terms if term is not None)


def _order(direction: str) -> str:
    return "DESC" if direction == HIGHEST else "ASC"


def _tie_terms(program: Rank) -> tuple[OrderTerm, ...]:
    """The order terms that break a ranking's ties in the order its question states (Rank.tie): a line's first shown
    column, its number then its text (an ID column orders by its numbers, a name by its text), or a group's key."""
    if program.tie is None:
        return ()
    way = "ASC" if program.tie == TIE_UP else "DESC"
    if program.entity == ENTITY_LINE:
        return (OrderTerm(_number(program.shown[0]), way), OrderTerm(_shown(program.shown[0]), way))
    return ()


def _show_query(program: Show, catalog: Catalog, *, scalar: bool = False) -> SelectQuery:
    if program.every:     # every kept data line, its cells as the sheet wrote them, in sheet order or in a column's
        select = tuple(SelectItem(_shown(column), f"shown_{at}") for at, column in enumerate(program.shown))
        ordered = () if program.by is None else _own_order(program.by, program.order, catalog, timed=True)
        return SelectQuery(select, sql_table(program.table), where=_where(_data_lines(program.table), *map(_condition, program.where)),
                           order_by=(*ordered, OrderTerm(ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER))))
    if program.listing:
        keys = tuple(_moment(column) if program.timed and _writes_times(column, catalog) else _fold(column) for column in program.shown)
        where = _where(None if addresses_printed(program.where) else _data_lines(program.table), *_other_totals(program.table, program.where, catalog), *map(_condition, program.where),
                       *_enough_filled(program.shown, keys, catalog), *_absent(program.absent))
        select = (SelectItem(keys[0], VALUE),) if len(keys) == 1 else tuple(SelectItem(key, f"{KEY}_{at}") for at, key in enumerate(keys))
        ordered = () if program.order is None else _own_order(program.shown[0], program.order, catalog, grouped=True, timed=program.timed)
        return SelectQuery(select, sql_table(program.table), where=where, group_by=keys,
                           order_by=(*ordered, OrderTerm(Aggregate("MIN", ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER)))))
    columns = [_number(program.shown[0])] if scalar or program.magnitude else [_shown(column) for column in program.shown]
    if program.magnitude:     # the cell's number, its sign dropped
        columns = [Abs(column) for column in columns]
    select = tuple(SelectItem(column, f"shown_{at}") for at, column in enumerate(columns))
    line = ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER)
    if program.step is not None:
        # The data line nearest the first line the conditions keep, below it (after) or above it (before).
        after = program.step == AFTER
        anchor = SelectQuery((SelectItem(Aggregate("MIN", line), VALUE),), sql_table(program.table), where=_where(*map(_condition, program.where)))
        beside = Comparison(line, ">" if after else "<", ScalarSubquery(anchor))
        return SelectQuery(select, sql_table(program.table), where=_where(_data_lines(program.table), beside),
                           order_by=(OrderTerm(line, "ASC" if after else "DESC"),), limit=1)
    order = [OrderTerm(line)]
    if addresses_labels(program.where):
        order.insert(0, OrderTerm(ColumnRef(sql_table(program.table), LABEL_LENGTH, SQLType.INTEGER)))
    return SelectQuery(select, sql_table(program.table), where=_where(*map(_condition, program.where)), order_by=tuple(order), limit=1)


def _writes_times(column: Col, catalog: Catalog) -> bool:
    """Whether a column holds days whose cells write a time of day after them (CatalogTable.stamp_columns)."""
    return column.position in catalog.table(column.table).stamp_columns


def _own_order(column: Col, order: str, catalog: Catalog, *, grouped: bool = False, timed: bool = False) -> tuple[OrderTerm, ...]:
    """A column's own order: by its numbers, or its days, where every filled cell of the data lines holds one, else by
    its texts, A to Z; the lowest first, or the highest. Over the different values of a listing (``grouped``) a value's
    number is its lines' lowest, which is the one they all hold. ``timed``: of days whose cells write a time of day, by
    both: the messages of one day, the latest first, stood as the sheet lists them, 08:15 before 21:49 (made-up sheets,
    2026-12-26)."""
    kind = catalog.table(column.table).own_kind(column.position)
    if kind == A_NAME:
        return (OrderTerm(_fold(column), _order(order)),)
    value = _number(column) if kind == A_NUMBER else _moment(column) if timed and _writes_times(column, catalog) else _day(column)
    return (OrderTerm(Aggregate("MIN", value) if grouped else value, _order(order)),)


def _absent(absent: Absent | None) -> tuple:
    """A key no kept line of the table holding it holds: NOT IN over that table's filled keys, the key itself filled
    (so a blank key is in none, as SQL's NOT IN and an anti-join both read it)."""
    if absent is None:
        return ()
    key, by = _fold(absent.key), _fold(absent.by)
    held = SelectQuery((SelectItem(by, VALUE),), sql_table(absent.by.table), where=_where(_data_lines(absent.by.table), *map(_condition, absent.where), _is_null(by, negated=True)))
    return (_is_null(key, negated=True), InPredicate(key, held, negated=True))


def _reads_printed(measure: Measure, table) -> bool:
    return isinstance(measure, Col) and measure.position in table.printed_only_columns


def _number_cut(program: Agg, table):
    """The lines a figure takes by its own measure's number (language.Taken.by_number), as a condition each line is
    held to: "what is the total of the three highest age values" reads the lines whose Age is the third highest
    number or above it. Where the lines end is found on the catalog's own condition masks (CatalogTable.taken_bound:
    the order by the number, a tie as the sheet lists it, then the count), as a figure's lines taken by place are, so
    both programs run one filter and one figure and no plan operation is new. A number more lines hold than are left
    to take keeps the first of them as the sheet lists them (two lines holding the same number are two of the count),
    and where no more lines hold a number than it takes, every line that holds one is read."""
    number = _number(program.measure)
    bound = table.taken_bound(program.where, program.taken, program.measure.position)
    if bound is None:
        return _is_null(number, negated=True)
    value, last = bound
    beyond, within = (">", ">=") if program.taken.end == HIGHEST else ("<", "<=")
    if last is None:     # every line holding the last number taken is taken
        return Comparison(number, within, Literal(float(value)))
    tied = BooleanExpr("AND", (Comparison(number, "=", Literal(float(value))), Comparison(ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER), "<=", Literal(last, SQLType.INTEGER))))
    return BooleanExpr("OR", (Comparison(number, beyond, Literal(float(value))), tied))


def _order_cut(program: Agg, table):
    """The lines a figure takes by another column's values (language.Taken.by), as one condition each line is held to:
    "what is the average tmin of the 10 days with the latest fecha" reads the lines whose fecha is the tenth latest day
    or later. Where the lines end is found on the catalog (CatalogTable.taken_lines: the order by the column's numbers,
    or its days and their times of day, a tie as the sheet lists it, then the count), as _number_cut's lines are, so
    both programs run one filter and one figure and no plan operation is new: each line's number or day against the
    last one taken, and where some lines holding it are left out, those of them taken by their place (a column's times
    of day, which the store does not hold, are read on the catalog: the lines of that day taken, each by its place).
    Where no more lines hold a value than it takes, every line that holds one is read."""
    by = program.taken.by
    dated = table.is_date_column(by.position)
    value = _day(by) if dated else _number(by)
    taken = table.taken_lines(program.where, program.taken, program.measure.position)
    if taken is None:
        return _is_null(value, negated=True)
    keys = table.order_keys(by.position)
    last = keys[taken[-1]]
    literal = Literal(last[0], SQLType.DATE) if dated else Literal(float(last[0]))
    beyond, within = (">", ">=") if program.taken.end == HIGHEST else ("<", "<=")
    held = [i for i in table.order_held(program.where, program.taken, program.measure.position) if keys[i][0] == last[0]]
    chosen = [i for i in held if i in taken]
    if len(chosen) == len(held):     # every line holding the last value taken is taken
        return Comparison(value, within, literal)
    line = ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER)
    if [i for i in held if i <= chosen[-1]] == chosen:     # those of them the sheet lists first
        places = Comparison(line, "<=", Literal(chosen[-1], SQLType.INTEGER))
    else:     # those of that day taken by their times of day: each by its place
        each = tuple(Comparison(line, "=", Literal(i, SQLType.INTEGER)) for i in chosen)
        places = each[0] if len(each) == 1 else BooleanExpr("OR", each)
    return BooleanExpr("OR", (Comparison(value, beyond, literal), BooleanExpr("AND", (Comparison(value, "=", literal), places))))


def _agg_query(program: Agg, catalog: Catalog) -> SelectQuery:
    table = program.table
    if program.function == COLUMN_COUNT:     # the sheet's own columns, one row each, counted by their names
        return _columns_query(program)
    if program.function == LONGEST_RUN:     # every data line stands in line; the conditions keep the run's lines
        run = LongestRun(_where(*map(_condition, program.where)), ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
        return SelectQuery((SelectItem(run, VALUE),), sql_table(table), where=_data_lines(table))
    if program.cells:
        return _cells_query(program, addresses_printed(program.where), catalog)
    if program.items:     # a list column's items counted apart
        source, joins, item, terms = _items_source(table, program.measure.position, program.where, addresses_printed(program.where), catalog)
        return SelectQuery((SelectItem(Aggregate("COUNT", item, distinct=True), VALUE),), source, joins=joins, where=_where(*terms))
    if program.function == COUNT_DISTINCT and program.also is not None:
        # the pairs two columns make, counted: each pair a group of the kept lines, with the lines it holds, then
        # the groups counted, as a person lists the combinations and counts the list
        keys = (_fold(program.measure), _fold(program.also))
        where = _where(*_read(table, program.where, catalog), *(_is_null(key, negated=True) for key in keys))
        pairs = SelectQuery((SelectItem(keys[0], KEY), SelectItem(keys[1], ALSO), SelectItem(Aggregate("COUNT", Star()), FIGURE)), sql_table(table), where=where, group_by=keys)
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), VALUE),), SubquerySource(pairs, GROUPS))
    guard = None
    if program.function == COUNT:
        value = Aggregate("COUNT", Star())
    elif program.function == COUNT_DISTINCT and program.grain is not None:     # the different years or months of its days; a blank day is in none
        value = Aggregate("COUNT", _grouped(program.measure, program.grain), distinct=True)
    elif program.function == COUNT_DISTINCT:
        value = Aggregate("COUNT", _fold(program.measure), distinct=True)
    elif program.function == PERCENTILE:     # its percent as the share of the way up the column's numbers, a spreadsheet's PERCENTILE(numbers, 0.9)
        value = Aggregate("PERCENTILE", _number(program.measure), second=Literal(program.level / 100, SQLType.REAL))
    elif program.function == CORRELATION:    # both columns' numbers, a line holding the two a pair: a spreadsheet's CORREL(numbers, numbers)
        value = Aggregate("CORREL", _number(program.measure), second=_number(program.also))
    elif program.function == RATIO:
        value, guard = _of_the_totals(program.measure)
    else:
        value = Aggregate(_FUNCTIONS[program.function], _measure(program.measure))
        if isinstance(program.measure, (RowArithmetic, PercentOf, LineAmount, Size, Across, Words)):
            guard = _present(program.measure)
    if program.magnitude:
        value = Abs(value)
    every_line = program.summaries or addresses_printed(program.where) or (program.measure is not None and _reads_printed(program.measure, catalog.table(table)))
    cut = None
    if program.taken is not None and program.taken.by_column:     # lines taken by another column's values: each line's value against the last one taken
        cut = _order_cut(program, catalog.table(table))
    elif program.taken is not None and program.taken.by_number:     # lines taken by the measure's own number: each line's number against the last number taken
        cut = _number_cut(program, catalog.table(table))
    elif program.taken is not None:     # lines taken by place: each line's place against where the last of them stands
        end = catalog.table(table).taken_cut(program.where, program.taken, program.function == COUNT)
        if end is not None:
            cut = Comparison(ColumnRef(sql_table(table), LINE, SQLType.INTEGER), "<=" if program.taken.end == FIRST else ">=", Literal(end, SQLType.INTEGER))
    where = _where(None if every_line else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), guard, cut, *_absent(program.absent))
    return SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where)


def _filled(columns: tuple[Col, ...], read: tuple, catalog: Catalog) -> tuple:
    """That each of the columns lines are grouped by is filled, as ``read`` (each column's expression); but for the name
    beside a key, which a line whose key the other tab does not hold has none of (Catalog.names_key)."""
    return tuple(_is_null(expression, negated=True) for column, expression in zip(columns, read)
                 if not any(catalog.names_key(key, column) for key in columns))


def _enough_filled(columns: tuple[Col, ...], read: tuple, catalog: Catalog) -> tuple:
    """That a line of a listing says what is asked (language.says_enough): each of one or two columns filled, of more any
    two of them, or one that names the table's lines. The name beside a key is free, as in _filled."""
    filled = _filled(columns, read, catalog)
    named = tuple(test for column, test in zip((column for column in columns if not any(catalog.names_key(key, column) for key in columns)), filled) if names_its_lines(column, catalog))
    if len(filled) < 2 or len(filled) == 2 and not named:
        return filled
    enough = (BooleanExpr(COUNTED, filled, (2, len(filled))),) if len(filled) > 2 else ()     # of two, both filled is one that names them filled
    return (BooleanExpr("OR", (*named, *enough)),) if len(named) + len(enough) > 1 else (*named, *enough)


def _counted_or_measured(program: Agg | Breakdown | Rank) -> tuple:
    """A group's figure, its count of lines or a figure of its measure, and the test that a line holds that measure."""
    if program.function == COUNT:
        return Aggregate("COUNT", Star()), None
    if program.function == COUNT_DISTINCT:
        return Aggregate("COUNT", _fold(program.measure), distinct=True), _is_null(_fold(program.measure), negated=True)
    if program.function == RATIO:
        return _of_the_totals(program.measure)
    return Aggregate(_FUNCTIONS[program.function], _measure(program.measure)), _present(program.measure)


def _breakdown_query(program: Breakdown, catalog: Catalog) -> SelectQuery:
    """One row per group: its key cells (and its unit) by fold, then the figure; groups in the order they first appear,
    the days of a week from Monday to Sunday."""
    table = program.table
    if program.by_column:
        return _each_column_query(program, catalog)
    figures = [_counted_or_measured(part) for part in one_by_one(program) or (program,)]
    tests = tuple(dict.fromkeys(test for _figure, test in figures))
    # a line that holds any of the figures' cells is one of the group's, and every line where lines are counted beside them
    guard = None if None in tests else tests[0] if len(tests) == 1 else BooleanExpr("OR", tests)
    groups = tuple(_grouped(column, None if at else program.grain) for at, column in enumerate(program.groups))
    if program.bands:     # each stated range of the first key's numbers a group
        groups = (_range(program.groups[0], program), *groups[1:])
    printed = addresses_printed(program.where) or any(measure is not None and _reads_printed(measure, catalog.table(table)) for _function, measure in program.figures)
    where = _where(None if printed else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), *_filled(program.groups, groups, catalog), guard)
    select = tuple(SelectItem(group, f"{KEY}_{at}") for at, group in enumerate(groups)) + _values(value for value, _test in figures)
    if not groups:     # several figures of all the lines kept: one row
        return SelectQuery(select, sql_table(table), where=where)
    # the ranges stand lowest first, every other group as the lines first name it
    first = OrderTerm(Aggregate("MIN", _number(program.keys[0]) if program.bands else ColumnRef(sql_table(table), LINE, SQLType.INTEGER)))
    if program.grain in (GRAIN_WEEKDAY, GRAIN_HOUR, *STORED_GRAINS):     # the hours of a day from 0 to 23, as the days of a week from Monday, and weeks, quarters and decades as they follow one another
        return SelectQuery(select, sql_table(table), where=where, group_by=groups, order_by=(*(OrderTerm(group) for group in groups), first))
    return SelectQuery(select, sql_table(table), where=where, group_by=groups, order_by=(first, *(OrderTerm(group) for group in groups)))


def _values(figures) -> tuple[SelectItem, ...]:
    """The figures a row shows, the first under the name one figure has."""
    return tuple(SelectItem(figure, f"{VALUE}_{at}" if at else VALUE) for at, figure in enumerate(figures))


def _each_column_query(program: Breakdown, catalog: Catalog) -> SelectQuery:
    """Each of several columns with the figures of its own cells (Breakdown.by_column), in the sheet's order: the cells of
    those columns on the kept lines, one row a cell of the table's melted view, grouped by their column. Cells counted by a
    limit are each 1 or 0 added up, so that a column with none of them counts 0."""
    table = program.table
    peers = peers_table(table)
    name, numbers = ColumnRef(peers, PEER_NAME, SQLType.TEXT), ColumnRef(peers, PEER_NUMBER, SQLType.REAL)
    printed = addresses_printed(program.where) or any(_reads_printed(column, catalog.table(table)) for column in program.measure.columns)
    terms, joins = _peer_cells(table, [column.position for column in program.measure.columns], program.where, printed, catalog)
    terms.append(_is_null(numbers, negated=True))
    counted = None if program.bounds is None else BinaryExpr(numbers, program.bounds[0], Literal(float(program.bounds[1])))
    figures = (Aggregate("SUM", counted),) if counted is not None else tuple(Aggregate(_FUNCTIONS[function], numbers) for function, _measure in program.figures)
    placed = OrderTerm(Aggregate("MIN", ColumnRef(peers, POSITION, SQLType.INTEGER)))
    return SelectQuery((SelectItem(name, KEY), *_values(figures)), peers, joins=joins, where=_where(*terms), group_by=(name,), order_by=(placed,))


def _rank_query(program: Rank, catalog: Catalog) -> SelectQuery:
    table = program.table
    printed = addresses_printed(program.where) or (program.measure is not None and _reads_printed(program.measure, catalog.table(table)))
    order = _order(program.direction)
    if program.blanks:     # the sheet's own columns by their blank cells
        return _blanks_query(program)
    if program.entity == ENTITY_LINE:
        value = _measure(program.measure)
        select = tuple(SelectItem(_shown(column), f"shown_{at}") for at, column in enumerate(program.shown))
        if not isinstance(program.measure, LineOrder):     # where a line stands decides which it is; it is no figure of the answer
            select += (SelectItem(value, VALUE),)
        where = _where(None if printed else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), _present(program.measure))
        if program.place is not None:
            return _line_place_query(program, value, where)
        if program.ends:           # every line with the highest figure, then every one with the lowest, tied ones in sheet order
            end = lambda function: Comparison(value, "=", ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, value), VALUE),), sql_table(table), where=where)))     # noqa: E731
            return SelectQuery(select, sql_table(table), where=_where(where, BooleanExpr("OR", (end("MAX"), end("MIN")))),
                               order_by=(OrderTerm(value, "DESC"), OrderTerm(ColumnRef(sql_table(table), LINE, SQLType.INTEGER))))
        line = OrderTerm(ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
        broken = (OrderTerm(value, order), *_tie_terms(program), line)     # a tie broken as the question states, then by sheet order
        if program.values:         # the column's own number at that place: its different numbers, each once, the number the answer
            return SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where, distinct=True, order_by=(OrderTerm(value, order),), limit=1, offset=program.nth - 1)
        if program.nth > 1 and program.tie is not None:        # the one line at that place, tied lines in the order the question states
            return SelectQuery(select, sql_table(table), where=where, order_by=broken, limit=1, offset=program.nth - 1)
        if program.several:        # exactly that many lines, or every one
            return SelectQuery(select, sql_table(table), where=where, order_by=broken, limit=program.most)
        # every tied line, in sheet order: its line number leads the row, so both programs order tied lines by it; with
        # an order stated for ties, the one line first in it. A place below the top is a figure, the second highest or the
        # third, and every line that has it stands there: of two departments of two people each, "the third largest" was
        # the one the sheet names first (made-up sheets, 2026-12-25)
        tied = SelectItem(ColumnRef(sql_table(table), LINE, SQLType.INTEGER), TIED_LINE)
        if program.tie is not None:
            return SelectQuery((tied, *select), sql_table(table), where=where, order_by=broken, limit=1)
        return SelectQuery((tied, *select), sql_table(table), where=where, order_by=(OrderTerm(value, order),), limit=1, with_ties=True, offset=program.nth - 1)
    if program.kept is not None:     # the groups a figure of their own keeps, ranked by another
        return _kept_rank_query(program, catalog)
    if program.entity == ENTITY_GROUP:     # a date key may group by its year-month, year or month of any year (grain)
        source, joins = sql_table(table), ()
        if program.items:     # each item of the key's lists a group, counted once for each time a kept line lists it
            source, joins, key, terms = _items_source(table, program.key.position, program.where, printed, catalog)
            value, where = Aggregate("COUNT", Star()), _where(*terms)
        else:
            key = _grouped(program.key, program.grain)
            if program.bands:     # each stated range of the key's numbers a group, of the lines whose number it holds
                key = _range(program.key, program)
            value, guard = _counted_or_measured(program)
            where = _where(None if printed else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), _is_null(key, negated=True), guard)
        if program.place is not None:
            return _group_place_query(program, SelectQuery((SelectItem(key, KEY), SelectItem(value, FIGURE)), source, where=where, group_by=(key,)))
        if program.ends:
            return _ends_query(SelectQuery((SelectItem(key, KEY), SelectItem(value, FIGURE)), source, joins=joins, where=where, group_by=(key,)), KEY, SQLType.TEXT)
        if program.function == RATIO:     # a group whose second total is nothing has no such figure, and no place
            return _top_groups(program, SubquerySource(SelectQuery((SelectItem(key, KEY), SelectItem(value, FIGURE)), source, joins=joins, where=where, group_by=(key,)), GROUPS))
        ranked = OrderTerm(Abs(value) if program.by_size else value, order)
        if program.also is not None:     # the pairs the key's values make with a second key's: both cells shown, a tie broken by the key, then by the second
            also = _fold(program.also)
            keys = (key, also)
            select = (SelectItem(key, KEY), SelectItem(also, ALSO), SelectItem(value, VALUE))
            where = _where(where, None if catalog.names_key(program.key, program.also) else _is_null(also, negated=True))
            if program.several:
                return SelectQuery(select, source, where=where, group_by=keys, order_by=(ranked, OrderTerm(key), OrderTerm(also)), limit=program.most)
            return SelectQuery(select, source, where=where, group_by=keys, order_by=(ranked,), limit=1, with_ties=True, offset=program.nth - 1)
        keyed = OrderTerm(key, "DESC" if program.tie == TIE_DOWN else "ASC")     # a tie broken by the key, A to Z unless the question states Z to A
        if program.several:        # exactly that many groups, or every one
            return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked, keyed), limit=program.most)
        if program.tie is not None or program.figure:     # an order stated for ties: the one group first in it; a figure asked is one figure, tied groups sharing it
            return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked, keyed), limit=1, offset=program.nth - 1)
        return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked,), limit=1, with_ties=True, offset=program.nth - 1)
    return _peer_query(program, printed, order, catalog)


def _ends_query(ranked: SelectQuery, then: str, kind: SQLType) -> SelectQuery:
    """What stands at both ends of a ranking of groups or of peer columns (Rank.ends): of those ranked, each with its
    figure (a derived table), every one whose figure is the highest of them, then every one whose is the lowest; tied ones
    by ``then``, the groups' key or the columns' place on the sheet."""
    rows = SubquerySource(ranked, GROUPS)
    figure = ColumnRef(GROUPS, FIGURE, SQLType.REAL)
    end = lambda function: Comparison(figure, "=", ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, figure), VALUE),), rows)))     # noqa: E731
    return SelectQuery((SelectItem(ColumnRef(GROUPS, KEY, SQLType.TEXT), KEY), SelectItem(figure, VALUE)), rows, where=BooleanExpr("OR", (end("MAX"), end("MIN"))),
                       order_by=(OrderTerm(figure, "DESC"), OrderTerm(ColumnRef(GROUPS, then, kind))))


def _before(direction: str) -> str:
    """How a figure that stands before another in a ranking compares with it: above it from the highest, below from the lowest."""
    return ">" if direction == HIGHEST else "<"


def _line_place_query(program: Rank, value, where) -> SelectQuery:
    """The place the named line holds among the lines ranked (Rank.place): the lines whose figure stands before its
    own, and the line the value names, counted. Its figure is read as a scalar, the first such line's in sheet order.
    With no such line among those ranked the figure is NULL, no line is kept and the count is 0, which execute reads as
    no answer. The sheets read as a person builds them: the named line's figure beside every line, then the lines
    "where Score > [Score where Name = 'Bob'] or Name = 'Bob'", counted."""
    table = sql_table(program.table)
    line = ColumnRef(table, LINE, SQLType.INTEGER)
    names = Comparison(_fold(program.place.column), "=", Literal(fold_text(program.place.value), SQLType.TEXT))
    figure = ScalarSubquery(SelectQuery((SelectItem(value, VALUE),), table, where=_where(where, names), order_by=(OrderTerm(line),), limit=1))
    kept = BooleanExpr("OR", (Comparison(value, _before(program.direction), figure), names))
    return SelectQuery((SelectItem(Aggregate("COUNT", Star()), VALUE),), table, where=_where(where, kept))


def _group_place_query(program: Rank, groups: SelectQuery) -> SelectQuery:
    """The place the named group holds among the groups ranked (Rank.place): over the groups and their figures, the
    groups whose figure stands before its own, and itself, counted. Its own figure is read from the same groups, so a
    value that names no group among them gives no figure, no group is kept, and the count is 0: no answer."""
    name = Literal(fold_text(program.place.value), SQLType.TEXT)
    own = ScalarSubquery(SelectQuery((SelectItem(ColumnRef(NAMED, FIGURE, SQLType.REAL), VALUE),), SubquerySource(groups, NAMED),
                                     where=Comparison(ColumnRef(NAMED, KEY, SQLType.TEXT), "=", name)))
    kept = BooleanExpr("OR", (Comparison(ColumnRef(GROUPS, FIGURE, SQLType.REAL), _before(program.direction), own),
                              Comparison(ColumnRef(GROUPS, KEY, SQLType.TEXT), "=", name)))
    return SelectQuery((SelectItem(_groups_counted(), VALUE),), SubquerySource(groups, GROUPS), where=kept)


def _kept_rank_query(program: Rank, catalog: Catalog) -> SelectQuery:
    """The top of the groups a figure of their own keeps (Rank.kept): every group with the figure that keeps it and the
    one that ranks it, a derived table; then the kept ones, by the second. A group's figure that keeps it reads its lines
    whether or not they hold the number it is ranked by ("cuisines with at least 100 restaurants" counts a restaurant
    without a review too), and a group with no such number has no place."""
    table, key = program.table, _fold(program.key)
    ranks, keeps = _group_figure(program.function, program.measure), _group_figure(program.kept.function, program.kept.measure)
    figures = (SelectItem(ranks, FIGURE),) if keeps == ranks else (SelectItem(keeps, KEEPS), SelectItem(ranks, FIGURE))     # one figure may do both: "of the cities with at least 3 shops, the one with the fewest"
    where = _where(*_read(table, program.where, catalog), _is_null(key, negated=True))
    groups = SubquerySource(SelectQuery((SelectItem(key, KEY), *figures), sql_table(table), where=where, group_by=(key,)), GROUPS)
    return _top_groups(program, groups, _kept_test(program.kept, ColumnRef(GROUPS, figures[0].alias, SQLType.REAL), groups, catalog))


def _top_groups(program: Rank, groups: SubquerySource, test=None) -> SelectQuery:
    """The top of a ranking's groups that stand with their figure as a derived table, of those ``test`` keeps where one
    does: a group with no figure has no place."""
    named, figure = ColumnRef(GROUPS, KEY, SQLType.TEXT), ColumnRef(GROUPS, FIGURE, SQLType.REAL)
    kept = _where(test, _is_null(figure, negated=True))
    select, ranked = (SelectItem(named, KEY), SelectItem(figure, VALUE)), OrderTerm(figure, _order(program.direction))
    if program.several or program.tie is not None or program.figure:     # exactly that many groups, every one, or the one first of those tied: a tie broken by the key, A to Z unless the question states Z to A
        keyed = OrderTerm(named, "DESC" if program.tie == TIE_DOWN else "ASC")
        return SelectQuery(select, groups, where=kept, order_by=(ranked, keyed), limit=program.most, offset=program.nth - 1)
    return SelectQuery(select, groups, where=kept, order_by=(ranked,), limit=1, with_ties=True, offset=program.nth - 1)


def _group_figure(function: str, measure: Col | None) -> Aggregate:
    """A group's own figure: its count of lines, a figure of a number column, or how many different values of a column stand with it."""
    if function == COUNT_DISTINCT:
        return Aggregate("COUNT", _fold(measure), distinct=True)
    return Aggregate("COUNT", Star()) if function == COUNT else Aggregate(_FUNCTIONS[function], _number(measure))


def _kept_test(program: Groups, figure: ColumnRef, groups: SubquerySource, catalog: Catalog) -> Comparison | BooleanExpr:
    """The test a group's own figure is kept by: against the number the question states, that share of the figure over
    every line the conditions keep, a line of no group among them (Groups.share), the average of the groups' own
    figures (KEPT_AVERAGE; ``groups`` holds them), how many different values the measure holds on the data lines the
    conditions on it keep (KEPT_STANDS), or the measure's own average over the table's data lines, as a line's own
    figure is (CompareOwn)."""
    tests = []
    for op, number in program.bounds:
        if program.share:
            whole = SelectQuery((SelectItem(_group_figure(program.function, program.measure), VALUE),), sql_table(program.table), where=_where(*_read(program.table, program.where, catalog)))
            against = _multiple(number, ScalarSubquery(whole))
        elif program.kept == KEPT_AVERAGE:
            against = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", figure), VALUE),), groups))
        elif program.kept == KEPT_STANDS:
            held = [condition for condition in program.where if columns_of(condition) == {program.measure}]
            against = ScalarSubquery(SelectQuery((SelectItem(_group_figure(program.function, program.measure), VALUE),), sql_table(program.table), where=_where(_data_lines(program.table), *map(_condition, held))))
        elif number is None:
            against = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", _number(program.measure)), VALUE),), sql_table(program.table), where=_data_lines(program.table)))
        else:
            against = Literal(float(number))
        tests.append(Comparison(figure, "!=" if op == NE else op, against))
    return tests[0] if len(tests) == 1 else BooleanExpr("AND", tuple(tests))


def _groups_counted(grain: str | None = None) -> Aggregate:
    """How many groups a sheet of groups holds: its different keys counted, each group holding one. Its sheet heads the
    count by the key ("COUNT(DISTINCT State)"), apart from the groups' own count of lines beside it: counted as lines,
    both were headed "number of lines", and the Result's name for the one ("rank") headed the other too."""
    return Aggregate("COUNT", ColumnRef(GROUPS, KEY, _grouped_type(grain)), distinct=True)


def _groups_query(program: Groups, catalog: Catalog) -> SelectQuery:
    """The groups of a key kept by a figure of their own (Groups), counted or listed: the groups and their figures as a
    derived table, the kept ones those whose figure compares with the number; a list gives their keys, the largest
    figure first and tied ones by the key, stretches of the calendar as they follow one another."""
    table, key = program.table, _grouped(program.key, program.grain)
    guard = None if program.function == COUNT else _is_null(_fold(program.measure) if program.function == COUNT_DISTINCT else _number(program.measure), negated=True)
    beside = () if program.named is None else (_fold(program.named),)      # the name each key stands for, shown with it
    where = _where(*_read(table, program.where, catalog), _is_null(key, negated=True), guard)
    figure = SelectItem(_group_figure(program.function, program.measure), FIGURE)
    groups = SubquerySource(SelectQuery((SelectItem(key, KEY), *(SelectItem(name, ALSO) for name in beside), figure), sql_table(table), where=where, group_by=(key, *beside)), GROUPS)
    held = ColumnRef(GROUPS, FIGURE, SQLType.REAL)
    kept = _kept_test(program, held, groups, catalog)
    if program.listing:
        named = ColumnRef(GROUPS, KEY, _grouped_type(program.grain))
        shown = (SelectItem(named, VALUE), *(SelectItem(ColumnRef(GROUPS, ALSO, SQLType.TEXT), ALSO) for _name in beside))
        return SelectQuery(shown, groups, where=kept, order_by=(*((OrderTerm(held, "DESC"),) if program.grain is None else ()), OrderTerm(named)))
    return SelectQuery((SelectItem(_groups_counted(program.grain), VALUE),), groups, where=kept)


def _peer_cells(table: str, positions, where: tuple[Condition, ...], printed: bool, catalog: Catalog) -> tuple[list, tuple]:
    """The cells of peer columns on the lines the conditions keep, one row a cell of the table's melted view: its
    terms, and the join to the table's own lines where a condition reads another column."""
    peers = peers_table(table)
    which = [Comparison(ColumnRef(peers, POSITION, SQLType.INTEGER), "=", Literal(at)) for at in positions]
    terms = [BooleanExpr("OR", tuple(which)) if len(which) > 1 else which[0]]
    if not printed:
        terms.append(Comparison(ColumnRef(peers, ROLE, SQLType.TEXT), "=", Literal(RECORD, SQLType.TEXT)))
    terms.extend(_other_totals(table, where, catalog))     # under a condition that names a column's total, so with its join
    joins = ()
    for condition in where:
        if isinstance(condition, (OnLine, InSection)):
            terms.append(_line_condition(condition, peers))
        else:
            terms.append(_condition(condition))
            joins = (Join(sql_table(table), ColumnRef(peers, LINE, SQLType.INTEGER), ColumnRef(sql_table(table), LINE, SQLType.INTEGER)),)
    return terms, joins


def _cells_query(program: Agg, printed: bool, catalog: Catalog) -> SelectQuery:
    """An average, a lowest or a highest of peer columns cell by cell (Agg.cells): each filled cell one number."""
    peers = peers_table(program.table)
    numbers = ColumnRef(peers, PEER_NUMBER, SQLType.REAL)
    terms, joins = _peer_cells(program.table, [column.position for column in program.measure.columns], program.where, printed, catalog)
    terms.append(_is_null(numbers, negated=True))
    return SelectQuery((SelectItem(Aggregate(_FUNCTIONS[program.function], numbers), VALUE),), peers, joins=joins, where=_where(*terms))


def _peer_query(program: Rank, printed: bool, order: str, catalog: Catalog) -> SelectQuery:
    peers = peers_table(program.table)
    name = ColumnRef(peers, PEER_NAME, SQLType.TEXT)
    numbers = ColumnRef(peers, PEER_NUMBER, SQLType.REAL)
    terms, joins = _peer_cells(program.table, program.peers, program.where, printed, catalog)
    if program.mark is not None:
        terms.append(Comparison(ColumnRef(peers, PEER_FOLD, SQLType.TEXT), "=", Literal(fold_text(program.mark), SQLType.TEXT)))
        value = Aggregate("COUNT", Star())
    else:
        terms.append(_is_null(numbers, negated=True))
        value = Aggregate("SUM", numbers)
    if program.ends:
        placed = SelectItem(Aggregate("MIN", ColumnRef(peers, POSITION, SQLType.INTEGER)), POSITION)
        return _ends_query(SelectQuery((SelectItem(name, KEY), SelectItem(value, FIGURE), placed), peers, joins=joins, where=_where(*terms), group_by=(name,)), POSITION, SQLType.INTEGER)
    ranked = OrderTerm(Abs(value) if program.by_size else value, order)
    if program.several:        # exactly that many peer columns, or every one, a tie broken by sheet order
        placed = OrderTerm(Aggregate("MIN", ColumnRef(peers, POSITION, SQLType.INTEGER)))
        return SelectQuery((SelectItem(name, KEY), SelectItem(value, VALUE)), peers, joins=joins, where=_where(*terms), group_by=(name,), order_by=(ranked, placed), limit=program.most)
    return SelectQuery((SelectItem(name, KEY), SelectItem(value, VALUE)), peers, joins=joins, where=_where(*terms), group_by=(name,), order_by=(ranked,), limit=1, with_ties=True)


def _columns_query(program: Agg) -> SelectQuery:
    """The number of a table's own columns (COLUMN_COUNT): the rows of its columns view (store.columns_table), one a
    column, counted by the column's name, as a person counts the headers of the sheet."""
    columns = columns_table(program.table)
    name = ColumnRef(columns, PEER_NAME, SQLType.TEXT)
    # the columns listed before they are counted: the sheet of the table's own columns, each by its name, is the
    # trail's first step ("where column is not empty"; the census of the program forms found the count reading the
    # upload with no sheet of what it counted, 2026-12-24)
    return SelectQuery((SelectItem(Aggregate("COUNT", name), VALUE),), columns, where=_is_null(name, negated=True))


def _blanks_query(program: Rank) -> SelectQuery:
    """Which of a table's own columns holds the most blank cells over its data lines (Rank.blanks): the blank cells of
    its blanks view (store.blanks_table) on the data lines, counted column by column, the most first and every tied
    column kept, as a peer rank counts a mark. A column with no blank cell is no row of the view and stands in no
    ranking; where no column holds one, there is no row and no answer."""
    blanks = blanks_table(program.table)
    name = ColumnRef(blanks, PEER_NAME, SQLType.TEXT)
    value = Aggregate("COUNT", Star())
    data = Comparison(ColumnRef(blanks, ROLE, SQLType.TEXT), "=", Literal(RECORD, SQLType.TEXT))
    # the blank cells listed before they are counted: the sheet of each data line's empty cell, by its column, is the
    # trail's first step ("where cell is empty"), as a peer rank's cells are (2026-12-24)
    empty = _is_null(ColumnRef(blanks, PEER_FOLD, SQLType.TEXT))
    return SelectQuery((SelectItem(name, KEY), SelectItem(value, VALUE)), blanks, where=_where(data, empty), group_by=(name,), order_by=(OrderTerm(value, "DESC"),), limit=1, with_ties=True)


def _scalar(side: Program, catalog: Catalog):
    if isinstance(side, Calc) and day_spread(side):     # day less day, at any depth: the days from the right side's day to the left's
        # a rounded span lowered as a plain minus subtracted two ISO texts: SQLite's floats answered 2 for 1,091 days
        # and the exact run raised a TypeError (outside review, 2026-12-24)
        return DateSpan(_scalar(side.right, catalog), _scalar(side.left, catalog), "day", None)
    if isinstance(side, Calc):
        return BinaryExpr(_times_ten(_scalar(side.left, catalog), side.powers[0]), side.op, _times_ten(_scalar(side.right, catalog), side.powers[1]))
    if isinstance(side, Show):
        return ScalarSubquery(_show_query(side, catalog, scalar=True))
    if isinstance(side, Agg):
        return ScalarSubquery(_agg_query(side, catalog))
    if isinstance(side, Groups) and not side.listing:     # how many groups are kept: what a yes or no of any or none reads
        return ScalarSubquery(_groups_query(side, catalog))
    if isinstance(side, Rank) and side.entity == ENTITY_GROUP and side.figure:     # the top group's figure (language.group_gap): the highest or the lowest of the groups' figures, the groups as the rank reads them
        groups = replace(_rank_query(side, catalog), order_by=(), limit=None)
        top = Aggregate("MAX" if side.direction == HIGHEST else "MIN", ColumnRef(GROUPS, VALUE, SQLType.REAL))
        return ScalarSubquery(SelectQuery((SelectItem(top, VALUE),), SubquerySource(groups, GROUPS)))
    raise TypeError("a calc reads two programs of one number each")


_VERDICT_SQL = {GT: ">", GE: ">=", LT: "<", LE: "<=", EQ: "=", NE: "<>"}


def _kept_cell(program: Show, numeric: bool) -> ScalarSubquery:
    """The one cell an is-check reads of the line the conditions keep: the first such line, as a read takes it (its
    number, or its folded text)."""
    column = program.shown[0]
    value = _number(column) if numeric and column.position != SECTION else _fold(column)
    order = [OrderTerm(ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER))]
    if addresses_labels(program.where):
        order.insert(0, OrderTerm(ColumnRef(sql_table(program.table), LABEL_LENGTH, SQLType.INTEGER)))
    return ScalarSubquery(SelectQuery((SelectItem(value, VALUE),), sql_table(program.table), where=_where(*map(_condition, program.where)), order_by=tuple(order), limit=1))


def _top_value(program: Rank, catalog: Catalog, numeric: bool, line: bool = False) -> ScalarSubquery:
    """The one value a rank of one gives a check: the top line's shown cell (its number, or its folded text; with line,
    its line number) or the top group's folded key; a tie goes to the first line in sheet order, or the first key."""
    table = program.table
    printed = addresses_printed(program.where) or (program.measure is not None and _reads_printed(program.measure, catalog.table(table)))
    order = _order(program.direction)
    if program.entity == ENTITY_LINE:
        column = program.shown[0]
        value = ColumnRef(sql_table(table), number_column(column.position), SQLType.REAL) if numeric and column.position != SECTION else _fold(column)
        if line:
            value = ColumnRef(sql_table(table), LINE, SQLType.INTEGER)
        measure = _measure(program.measure)
        where = _where(None if printed else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), _present(program.measure))
        return ScalarSubquery(SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where, order_by=(OrderTerm(measure, order), OrderTerm(ColumnRef(sql_table(table), LINE, SQLType.INTEGER))), limit=1))
    if program.items:     # the top item of a list column: the first by its text among tied ones
        source, joins, item, terms = _items_source(table, program.key.position, program.where, printed, catalog)
        ranked, guard = _counted_or_measured(program)
        return ScalarSubquery(SelectQuery((SelectItem(item, VALUE),), source, joins=joins, where=_where(*terms, guard), group_by=(item,),
                                          order_by=(OrderTerm(ranked, order), OrderTerm(item)), limit=1))
    key = _range(program.key, program) if program.bands else _fold(program.key)
    ranked, guard = _counted_or_measured(program)
    where = _where(None if printed else _data_lines(table), *_other_totals(table, program.where, catalog), *map(_condition, program.where), _is_null(key, negated=True), guard)
    return ScalarSubquery(SelectQuery((SelectItem(key, VALUE),), sql_table(table), where=where, group_by=(key,), order_by=(OrderTerm(Abs(ranked) if program.by_size else ranked, order), OrderTerm(key)), limit=1))


def _check_query(program: Check, catalog: Catalog) -> SelectQuery:
    """A check is one verdict over one-number programs on the one-row table: any is count > 0, no is count = 0,
    every is (count with the one more condition) = (count of the base lines), or a count of the lines absent from
    another table = 0, versus is left op (number or right), and a versus said in the question's words is
    (left > right) - (left < right)."""
    if program.quantifier == SAME:          # the same line (its number) or the same key, the top of each side
        same = BinaryExpr(_top_value(program.left, catalog, numeric=False, line=True), "=", _top_value(program.right, catalog, numeric=False, line=True))
        return SelectQuery((SelectItem(same, VALUE),), ONE_ROW)
    if program.quantifier == IS:
        left = _kept_cell(program.left, numeric=program.number is not None) if isinstance(program.left, Show) else _top_value(program.left, catalog, numeric=program.number is not None)
        right = Literal(program.number) if program.number is not None else Literal(fold_text(program.text), SQLType.TEXT)
        return SelectQuery((SelectItem(BinaryExpr(left, _VERDICT_SQL[program.op], right), VALUE),), ONE_ROW)
    left = _scalar(program.left, catalog)
    if program.quantifier == ANY:
        verdict = BinaryExpr(left, ">", Literal(0))
    elif program.quantifier == NO or (program.quantifier == EVERY and program.right is None):     # none, or none absent
        verdict = BinaryExpr(left, "=", Literal(0))
    elif program.quantifier == EVERY:
        verdict = BinaryExpr(left, "=", _scalar(program.right, catalog))
    else:
        right = Literal(program.number) if program.number is not None else _scalar(program.right, catalog)
        if program.said is not None:        # which of the question's two words holds: +1 above, -1 below, 0 equal
            verdict = BinaryExpr(BinaryExpr(left, ">", right), "-", BinaryExpr(left, "<", right))
        else:
            verdict = BinaryExpr(left, _VERDICT_SQL[program.op], right)
    return SelectQuery((SelectItem(verdict, VALUE),), ONE_ROW)


def to_query(program: Program, catalog: Catalog) -> SelectQuery:
    """The typed query a program means."""
    if isinstance(program, Stated):     # the figure as a scalar, for so many of what it is over, over its unit or in its unit of time, rounded: a calculation of one branch
        expression = _scalar(program.figure, catalog)
        if program.per is not None:
            expression = BinaryExpr(expression, "*", Literal(program.per, SQLType.INTEGER))
        if program.power:
            expression = _times_ten(expression, program.unit - program.power)
        if program.time is not None and isinstance(expression, DateSpan):     # from one day to another, so many weeks, months or years
            expression = replace(expression, unit=program.time.removesuffix("s"))
        elif program.time is not None:
            times, over = catalog.time_scale(program.figure, program.time)
            expression = expression if times == 1 else BinaryExpr(expression, "*", Literal(times, SQLType.INTEGER))
            expression = expression if over == 1 else BinaryExpr(expression, "/", Literal(over, SQLType.INTEGER))
        places = program.places if program.places is not None or program.time not in TIME_UNITS else _TIME_PLACES
        if places is not None:
            expression = Rounded(expression, places)
        return SelectQuery((SelectItem(expression, VALUE),), ONE_ROW)
    if isinstance(program, Check):
        return _check_query(program, catalog)
    if isinstance(program, Show):
        return _show_query(program, catalog)
    if isinstance(program, Agg):
        return _agg_query(program, catalog)
    if isinstance(program, Rank):
        return _rank_query(program, catalog)
    if isinstance(program, Breakdown):
        return _breakdown_query(program, catalog)
    if isinstance(program, Groups):
        return _groups_query(program, catalog)
    expression = _scalar(program, catalog)     # a calc: day less day is the days between (day_spread), each day its own branch
    return SelectQuery((SelectItem(Abs(expression) if program.magnitude else expression, VALUE),), ONE_ROW)


def _affinity(column: ColumnRef) -> str:
    return {SQLType.REAL: "REAL", SQLType.INTEGER: "INTEGER"}.get(column.type, "TEXT")


def plan_schema(query: SelectQuery, catalog: Catalog) -> list[dict]:
    """The columns a query reads, as the deterministic lowering wants them: only those, a plan's generated classes need no
    more, and the store holds those (engine/program/store.py stores a position once read). A decomposition fuses its
    leaves' plans over one table by the columns each declares (engine/decomposition.py _merge_table). A join's target
    lists its line numbers, which prove it one line per value."""
    seen: dict[tuple[str, str], dict] = {}
    derived = {source.alias for source in _derived(query)}     # a derived table's outputs are no stored columns
    for column in column_refs(query):
        if column.table in derived:
            continue
        seen.setdefault((column.table, column.name), {"table": column.table, "name": column.name, "affinity": _affinity(column), "is_date": column.type == SQLType.DATE})
    for join in _joins(query):     # a calculation's sides too: one may read a table's melted view beside its lines
        seen[(join.table, LINE)]["values"] = list(range(len(catalog.table(table_id_of(join.table)).lines)))
    return [seen[key] for key in sorted(seen)]


def _derived(node):
    """Every derived table of a query (SubquerySource), its subqueries' included, in tree order."""
    if isinstance(node, SubquerySource):
        yield node
    if is_dataclass(node):
        for field in fields(node):
            yield from _derived(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _derived(item)


def _joins(node):
    """Every join of a query, its subqueries' included, in tree order."""
    if isinstance(node, Join):
        yield node
    elif is_dataclass(node):
        for field in fields(node):
            yield from _joins(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _joins(item)


def to_plan(program: Program, catalog: Catalog, slug: str = "program") -> AnalysisPlan:
    """The one plan both deterministic emitters read."""
    query = to_query(program, catalog)
    schema = plan_schema(query, catalog)
    plan = lower_calculation(slug, query, schema, ()) if isinstance(program, (Calc, Check, Stated)) else lower_select_query(slug, query, schema, ())
    # The store holds a number as the sheet's float: both programs read it as its shortest decimal, one exact reading.
    tables = tuple(replace(table, columns=tuple(replace(column, binary_float=column.type == SQLType.REAL) for column in table.columns)) for table in plan.tables)
    return replace(plan, tables=tables)


def shown_plan(plan: AnalysisPlan) -> AnalysisPlan:
    """``plan`` ending in the columns its answer shows: a line rank's tied lines leave out the line number that put them
    in sheet order (TIED_LINE; engine/program/execute.py drops it from a single answer), so a decomposition's fused plan,
    which orders its own rows, never shows or binds on it (engine/decomposition.py)."""
    from engine.deterministic.plan import ProjectedView, SelectedValue, ViewValue

    columns = plan.view_columns()[plan.output]
    if TIED_LINE not in columns:
        return plan
    shown = ProjectedView(f"{plan.output}_shown", plan.output,
                          tuple(SelectedValue(column, ViewValue(column)) for column in columns if column != TIED_LINE))
    return replace(plan, views=(*plan.views, shown), output=shown.name)


# The most of a store table's own columns a decided reading's trail shows on its sheets: each position is four stored
# columns (store.py position_layout), so 400 stay under SQLite's 2,000 columns a table beside the columns the question
# reads. A sheet wider than that shows its first 400 columns and every column the question reads.
TRAIL_SHOWN_MOST = 400
CALCULATED, REARRANGED = "calculated", "rearranged"
# the trail's own stages (trail), each numbered beside a sheet of the plan of its step, "calculated" then "calculated_2"
# (named, _in_tab_order); no other stage of a plan is numbered so
NUMBERED_STEPS = (LOOKUP, RATES, CALCULATED, REARRANGED)


def trail(program: Program, catalog: Catalog, tables, slug: str = "program") -> AnalysisPlan:
    """The plan serving runs for a decided reading (engine/tables.py TableQuery._run_member): to_plan's, with each store
    table it reads entered as the sheets a careful person builds by hand (docs/SHEETS_AS_REASONING.md). Every sheet of
    the table's lines carries the upload's own columns in the upload's order, each cell as the sheet writes it; the
    columns a key holds from another request table join as one ``combined`` sheet of both tables' columns; the range the
    question states that each line's number is in ("18-30" of "under 18, 18-30 or over 30") stands beside the number on a
    ``calculated`` sheet, and each item of a list on a line of its own of a ``combined`` one; the columns
    the request's links reach in the knowledgebase are a lookup sheet (``city → country`` beside ``city``); a converted
    amount is its amount times its rate, each line's rate and the rate's day looked up on a rates sheet and multiplied
    on a ``calculated`` sheet, whose column every later stage reads; a column the engine reads out of the upload's cells
    (Catalog.read_out) stands beside them on a ``calculated`` sheet of its own, before any lookup. The sides are views of the store table and the
    rates its conversion read (store.py RequestTables.ensure_trail): the trail shows the very values the closed
    questions read, never a second lookup. The release of 2026-12-15 showed one filtered sheet of `_t0___role`, a fold
    and a row id for "total amount in France in US dollars", no lookup and no rate (owner, 2026-12-15).

    A table the engine laid out anew before it computed (CatalogTable.layout) is entered as the sheet it was laid out as,
    ``rearranged``, before every other (_rearranged): the uploaded sheet needs none, and "in which fiscal year did
    clinical trials R&D first exceed 3 billion" was derived on sheets of a "Year" column no sheet had shown, the upload
    having its years across (2026-12-25)."""
    from engine.deterministic.plan import CombinedView

    plan = to_plan(program, catalog, slug)
    laid = [table_id for table_id in tables_of(program) if catalog.table(table_id).layout is not None]
    stores: list[str] = [sql_table(table_id) for table_id in laid]
    for store in stores:
        plan = _with_lines(plan, store, catalog)
    for view in plan.views:
        if isinstance(view, CombinedView):
            stores.extend(name for name in view.tables if name not in stores and name.startswith("_") and table_id_of(name) in catalog.by_id)
    for store in stores:
        plan = _entered(plan, store, catalog, tables)
    for at, table_id in enumerate(laid):
        plan = _rearranged(plan, table_id, catalog, tables, at)
    return plan


def owed(program: Program, catalog: Catalog) -> dict:
    """The sheets a decided reading's trail owes the person, read from the program and the request's links alone, never
    from the views the trail emits: a column the links reach in the knowledgebase owes a lookup sheet, a converted amount
    a rates sheet and a calculated one, a column read out of the upload's cells a calculated one beside those cells, the
    ranges the question states a calculated one beside the numbers they hold, a
    column a key holds from another request table a combined sheet that reads that table (docs/SHEETS_AS_REASONING.md). The record of the run carries it (engine/tables.py TableQuery._run_member), and
    tests/test_datasets.py sheet_contract fails a trail that leaves one out: a contract that read the emitted views alone
    passed a trail of the total alone, its input re-pointed at the upload (the fourth outside review, 2026-12-15).

    ``filters`` counts the parts of the program that keep lines by a condition the person stated or by their place
    (_selections): each runs as a filtered sheet, or, where it keeps every line, is recorded by the run as kept whole
    with its condition (engine/deterministic/service.py ExecutionResult.record, ``kept_whole``), which the contract
    holds against every line it read. A trail that left the filter out and re-pointed the total at the upload, its
    total and Result changed together to the upload's 5,160 for Ann's 100, passed every rule on the views (the fifth
    outside review, 2026-12-15).

    ``arranged``: what each rearranged sheet is labelled, one for each table laid out anew the program reads ("each column
    of Table 20 a line", engine/sheet/arranged.py Layout.said)."""
    stages: set[str] = set()
    combined: set[str] = set()
    for column in columns_of(program):
        if column.position == SECTION or column.table not in catalog.by_id:
            continue
        table = catalog.table(column.table)
        if column.position >= len(table.columns) or table.columns[column.position].col != -1:
            continue                                    # the upload's own column
        root = catalog.identities.get((column.table, column.position), (column.table,))[0]
        hops = catalog.hops(column.table, column.position)
        for other in [catalog.parents[hop][0] for hop in hops] if hops else [root] if root != column.table else []:
            combined.add(catalog.table(other).tab)
        if (column.table, column.position) in catalog.conversions:
            stages.update(("rates", "calculated"))
        elif catalog.reached(column):
            stages.add("lookup")
        elif catalog.read_out(column) is not None:
            stages.add("calculated")
    if states_ranges(program):
        stages.add("calculated")                        # the range each line's number is in, beside the number
    arranged = [layout.said for layout in (catalog.table(table_id).layout for table_id in tables_of(program)) if layout is not None]
    return {"stages": [stage for stage in ("lookup", "rates", "calculated") if stage in stages], "combined": sorted(combined),
            "arranged": arranged, "filters": _selections(program)}


def _selections(node) -> int:
    """How many parts of ``node`` keep lines by a condition (``where``) or by their place (``taken``): a figure, a
    breakdown, a rank or a listing that reads only some lines, each side of a comparison or calculation counted apart.
    The lines an anti-join leaves out (``absent``) are its own sheet. A longest run keeps no line: its conditions mark
    the lines of a run among every line, and its sheet heads its figure by them (engine/deterministic/service.py RUN).
    A rank of kept groups (Rank.kept) keeps its lines once, and then the groups.
    A figure a calculation states twice (a change over where it started) is derived once, and counted once."""
    from engine.program.language import Agg, Breakdown, Calc, Rank, Show

    if isinstance(node, Calc):
        def figures(calc):
            for side in (calc.left, calc.right):
                yield from (figures(side) if isinstance(side, Calc) else (side,))

        return sum(_selections(figure) for figure in dict.fromkeys(figures(node)))
    count = int(isinstance(node, (Agg, Breakdown, Rank, Show, Groups)) and (bool(node.where) or getattr(node, "taken", None) is not None)
                and not (isinstance(node, Agg) and node.function == LONGEST_RUN))
    count += int(isinstance(node, Groups) or (isinstance(node, Rank) and (node.place is not None or node.kept is not None)))     # the groups kept, the lines or groups standing before the named one
    if is_dataclass(node):
        for field in fields(node):
            if field.name not in ("where", "absent", "taken", "kept"):
                count += _selections(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        count += sum(_selections(item) for item in node)
    return count


def _column_values(node):
    """Every ColumnValue under a plan's views, in tree order."""
    from engine.deterministic.plan import ColumnValue

    if isinstance(node, ColumnValue):
        yield node
    elif is_dataclass(node):
        for field in fields(node):
            yield from _column_values(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _column_values(item)


def _rewritten(node, rewrite):
    """``node`` with each ColumnValue under it replaced by ``rewrite``'s value for it."""
    from engine.deterministic.plan import ColumnValue

    if isinstance(node, ColumnValue):
        return rewrite(node)
    if is_dataclass(node):
        changed = {field.name: _rewritten(getattr(node, field.name), rewrite) for field in fields(node)}
        return replace(node, **changed) if any(changed[name] is not getattr(node, name) for name in changed) else node
    if isinstance(node, tuple):
        items = tuple(_rewritten(item, rewrite) for item in node)
        return items if any(a is not b for a, b in zip(items, node)) else node
    return node


def _attribute(name: str, used: set[str]) -> str:
    """A Python attribute for store column ``name`` that no other column of its class has."""
    base = "".join(character if character.isalnum() else "_" for character in name).strip("_").lower() or "value"
    attribute, count = base, 1
    while attribute in used or attribute in {"base", "metadata", "registry", "session"}:
        count += 1
        attribute = f"{base}_{count}"
    used.add(attribute)
    return attribute


def _entered(plan: AnalysisPlan, store: str, catalog: Catalog, tables) -> AnalysisPlan:
    """``plan`` with store table ``store`` entered as trail describes, every stage that read a column the request's links
    reach reading it from its side, and a converted amount from the calculated sheet."""
    from engine.deterministic.plan import (BinaryValue, CalculatedView, ColumnSpec, ColumnValue, CombinedView, EnrichedView, Enrichment, FilteredView,
                                           PredicateValue, ProjectedView, RelationshipSpec, SelectedValue, TableSpec, ViewValue)

    table_id = table_id_of(store)
    table = catalog.table(table_id)
    read: dict[int, set[str]] = {}
    ranged: set[str] = set()              # the range columns read, which stand on a side of their own
    for value in _column_values(plan.views):
        position = position_of(value.column) if value.table == store else None
        if position is not None and position < len(table.columns):
            read.setdefault(position, set())
            if ranges_of(value.column) is not None:
                ranged.add(value.column)
            else:
                read[position].add(value.column)
    parts: dict[str, list[int]] = {}      # a side -> the positions read from it, which move there
    converted: list[int] = []
    keyed: dict[str, int] = {}            # the request tables a key holds a read column from or through -> how many keys away
    paths: set[tuple] = set()             # the chains of keys the reading reads through, each one's every prefix too
    through: set[str] = set()             # the request tables those chains reach
    for position in sorted(read):
        if table.columns[position].col != -1:
            continue                                    # the upload's own column
        # a column a key holds is the table's whose own column it is (Catalog.owner), and each table its chain of keys
        # passes is on the combined sheet: the customers' Tier, a key into the tiers, is the customers' (production's
        # demo, 2026-12-16: the customers' "name", a key into the owner's reference table "name", was on no sheet)
        hops = catalog.hops(table_id, position)
        paths.update(hops[:depth] for depth in range(1, len(hops) + 1))
        through.update(catalog.parents[hop][0] for hop in hops)
        root = catalog.identities.get((table_id, position), (table_id,))[0]
        for depth, other in enumerate([catalog.parents[hop][0] for hop in hops] if hops else [root] if root != table_id else []):
            keyed[other] = min(keyed.get(other, depth), depth)
        if (table_id, position) in catalog.conversions:
            converted.append(position)
        elif catalog.reached(Col(table_id, position)):
            parts.setdefault(LOOKUP, []).append(position)
        elif catalog.read_out(Col(table_id, position)) is not None:
            parts.setdefault(READ, []).append(position)
        elif hops:
            parts.setdefault(catalog.owner(table_id, position)[0], []).append(position)
    shown = {part: list(positions) for part, positions in parts.items()}      # a side -> the positions it shows

    def read_through(position: int, other: str) -> bool:
        """Whether a column stands on ``other``'s side by a chain of keys the reading reads: as ``other``'s key, its own
        hops and itself; as a column ``other`` holds, its hops. A table reached by two keys is reached twice: the tiers
        through the orders' Plan and through the customers' Tier are two chains, and a reading of the Plan's Discount
        reads the first alone (the Accuracy review's D1, 2026-12-16: the customers' tiers stood first on its combined
        sheet, the customers on none). The customers' Tier, a key into the tiers, is the customers' own column too."""
        hops = catalog.hops(table_id, position)
        if (parent := catalog.parent(table_id, position)) is not None and parent[0] == other and (*hops, catalog.owner(table_id, position)) in paths:
            return True
        return bool(hops) and catalog.owner(table_id, position)[0] == other and hops in paths

    for other in sorted(keyed, key=lambda other: (keyed[other], other)):      # each table the chains pass, nearest first
        # the combined sheet shows the other table whole, as the chains the reading reads reach it: its key (through
        # the chain: Catalog.parent) and each column it holds of its own
        held = [position for position in range(len(table.columns))
                if (((parent := catalog.parent(table_id, position)) is not None and parent[0] == other)
                    or (catalog.hops(table_id, position) and catalog.owner(table_id, position)[0] == other
                        and not catalog.reached(Col(table_id, position)) and catalog.read_out(Col(table_id, position)) is None))
                and (other not in through or read_through(position, other))]
        # and its own columns that restate one of this table's, which the catalog holds no copy of (Catalog.restated):
        # a customers table's Currency beside the orders' own was left off the combined sheet (F4 of the Accuracy
        # review of U1a.1, on production's link builder)
        restated = [position for (held_id, position, part) in sorted(catalog.restated) if held_id == table_id and part == other]
        shown[other] = sorted(set(shown.get(other, ())) | set(held[:TRAIL_SHOWN_MOST]) | set(restated))
        parts.setdefault(other, [])
    own = [position for position, column in enumerate(table.columns) if column.col != -1][:TRAIL_SHOWN_MOST]
    amounts = [catalog.conversions[(table_id, position)].amount for position in converted]
    tables.ensure(table_id, sorted(set(own) | set(amounts)))
    tables.ensure_times(table_id, [name for names in read.values() for name in names])     # before a side takes its columns
    tables.ensure_trail(table_id, {part: tuple(positions) for part, positions in shown.items()}, tuple(converted))
    if ranged:
        tables.ensure_range_side(table_id, ranged)

    spec = plan.table(store)
    moved = set(converted).union(*parts.values())
    columns = [column for column in spec.columns if position_of(column.name) not in moved and column.name not in ranged]
    used = {column.attribute for column in columns}

    def add(held: list, name: str, kind, attributes: set[str], *, binary: bool = False, key: bool = False) -> None:
        if not any(column.name == name for column in held):
            held.append(ColumnSpec(name, _attribute(name, attributes), kind, primary_key=key, nullable=not key, binary_float=binary))

    add(columns, LINE, SQLType.INTEGER, used)
    for position in own:
        add(columns, text_column(position), SQLType.TEXT, used)
    for amount in amounts:
        add(columns, number_column(amount), SQLType.REAL, used, binary=True)
    relationships = list(spec.relationships)
    sides = []
    keyed_again: list[tuple[str, str]] = []
    known = {column.name: column for column in spec.columns}
    for part, positions in [*shown.items(), *([(RATES, converted)] if converted else [])]:
        side = trail_table(table_id, part)
        side_columns: list = []
        side_used: set[str] = set()
        add(side_columns, LINE, SQLType.INTEGER, side_used, key=True)
        for position in positions:
            if part == RATES:
                add(side_columns, rate_column(position), SQLType.REAL, side_used)
                add(side_columns, rate_day_column(position), SQLType.TEXT, side_used)
                continue
            if catalog.keys_again(table_id, position, part):
                if (*catalog.hops(table_id, position), catalog.owner(table_id, position)) in paths:     # and the key it is into the same table, read through
                    add(side_columns, key_column(position), SQLType.TEXT, side_used)
                    keyed_again.append((side, key_column(position)))
            elif (catalog.parent(table_id, position) or (None,))[0] == part or catalog.restates(table_id, position, part):
                add(side_columns, text_column(position), SQLType.TEXT, side_used)     # the other table's own key, or its own column
                continue
            for name in sorted(read.get(position, set()) | {text_column(position)}):
                if name in known:
                    side_columns.append(replace(known[name], attribute=_attribute(name, side_used)))
                else:
                    add(side_columns, name, SQLType.TEXT, side_used)
        label = "".join(word.title() for word in ("trail", part, table_id))
        sides.append(TableSpec(side, label, f"trail_{part}_{table_id}", spec.schema, tuple(side_columns)))
        relationships.append(RelationshipSpec(f"trail_{part}", side, (LINE,), (LINE,),
                                              condition=PredicateValue(ColumnValue(store, LINE), "=", ColumnValue(side, LINE))))
    if ranged:
        side, side_columns, side_used = trail_table(table_id, RANGES), [], set()
        add(side_columns, LINE, SQLType.INTEGER, side_used, key=True)
        for name in sorted(ranged):
            add(side_columns, name, SQLType.TEXT, side_used)
        sides.append(TableSpec(side, f"TrailRanges{table_id.title()}", f"trail_ranges_{table_id}", spec.schema, tuple(side_columns)))
        relationships.append(RelationshipSpec("trail_ranges", side, (LINE,), (LINE,), condition=PredicateValue(ColumnValue(store, LINE), "=", ColumnValue(side, LINE))))
    specs = tuple(replace(spec, columns=tuple(columns), relationships=tuple(relationships)) if held.name == store else held for held in plan.tables)

    def moved_to(value):
        if value.table == store and value.column in ranged:
            return ColumnValue(trail_table(table_id, RANGES), value.column)
        position = position_of(value.column) if value.table == store else None
        if position is None or position not in moved:
            return value
        if position in converted:
            return ViewValue(f"{store}__{number_column(position)}")
        part = next(part for part, positions in parts.items() if position in positions)
        return ColumnValue(trail_table(table_id, part), value.column)

    views = [_rewritten(view, moved_to) for view in plan.views]
    held_parts = tuple(trail_table(table_id, part) for part in parts if part not in (LOOKUP, READ))
    taken = {view.name for view in views}

    shared: set[str] = set()     # the names a stage of the trail shares with a sheet of the plan: _in_tab_order numbers them

    def named(base: str, step: str) -> str:
        """A stage's name: ``{base}_{step}``, or, where a sheet of the plan already has that name, numbered
        (``{base}_{step}_2``), the numbers then following the tabs (_in_tab_order). Never the store's table id: a
        sheet's name is its tab, and "t0 calculated" showed the engine's name for the orders table beside the
        question's own calculated sheet (orders-tiers on production, the Chrome gate on U1a, 2026-12-16)."""
        stem = f"{base}_{step}"
        name, number = stem, 2
        while name in taken:
            name, number = f"{stem}_{number}", number + 1
        if name != stem:
            shared.add(stem)
        taken.add(name)
        return name

    if held_parts:
        views = shared_entries([replace(view, tables=(*view.tables, *held_parts)) if isinstance(view, CombinedView) and store in view.tables
                                else view for view in views])
    for entry in [view for view in views if isinstance(view, CombinedView) and store in view.tables]:
        base = entry.name.removesuffix("_combined")
        stages, last = [], entry.name
        if READ in parts:
            stages.append(EnrichedView(named(base, CALCULATED), last, (Enrichment(trail_table(table_id, READ), store, ("trail_read",)),), computed=True))
            last = stages[-1].name
        if LOOKUP in parts:
            stages.append(EnrichedView(named(base, LOOKUP), last, (Enrichment(trail_table(table_id, LOOKUP), store, ("trail_lookup",)),)))
            last = stages[-1].name
        if converted:
            stages.append(EnrichedView(named(base, RATES), last, (Enrichment(trail_table(table_id, RATES), store, ("trail_rates",)),)))
            last = stages[-1].name
        consumers = [view for view in views if entry.name in AnalysisPlan.inputs(view)]
        after = None      # the filter a conversion's calculated sheet follows: one that reads no converted amount, and no range beside it
        if converted and not ranged and len(consumers) == 1 and isinstance(consumers[0], FilteredView):
            reads = {value.name for value in _view_values(consumers[0])}
            if not any(f"{store}__{number_column(position)}" in reads for position in converted):
                after = consumers[0]
        calculated = None
        if converted:
            rates = trail_table(table_id, RATES)
            calculated = CalculatedView(named(base, CALCULATED), after.name if after is not None else last, tuple(
                SelectedValue(f"{store}__{number_column(position)}",
                              BinaryValue(ColumnValue(store, number_column(amount)), "*", ColumnValue(rates, rate_column(position))))
                for position, amount in zip(converted, amounts)))
            if after is None:
                stages.append(calculated)
                last = calculated.name
        if ranged:      # each line's range beside the number it is of, a looked-up or a converted one too
            stages.append(EnrichedView(named(base, CALCULATED), last, (Enrichment(trail_table(table_id, RANGES), store, ("trail_ranges",)),), computed=True))
            last = stages[-1].name

        def fed(view, old, new):
            changed = {name: new for name in ("source", "left", "right") if getattr(view, name, None) == old}
            return replace(view, **changed) if changed else view

        views = [fed(view, entry.name, last) if view in consumers else view for view in views]
        # the lines a filter on another line's value or an absence reads hold every column this sheet shows, not only
        # those the question reads: the anchored reading's sheets dropped the upload's City and Currency (2026-12-16)
        shown_columns = [*((store, text_column(position)) for position in own),
                         *((trail_table(table_id, part), text_column(position)) for part, positions in shown.items() for position in positions), *keyed_again,
                         *((trail_table(table_id, RANGES), name) for name in sorted(ranged)),
                         *((trail_table(table_id, RATES), name) for position in converted for name in (rate_column(position), rate_day_column(position)))]
        views = [_holding(view, shown_columns, [f"{store}__{number_column(position)}" for position in converted])
                 if view.name == rows_view(base) and isinstance(view, ProjectedView) else view for view in views]
        at = views.index(entry) + 1
        views[at:at] = stages
        if after is not None:
            fed_after = next(view for view in views if view.name == after.name)
            later = [view for view in views if fed_after.name in AnalysisPlan.inputs(view)]
            views = [fed(view, fed_after.name, calculated.name) if view in later else view for view in views]
            views.insert(views.index(fed_after) + 1, calculated)
    return replace(plan, tables=(*specs, *sides), views=tuple(_in_tab_order(views, shared)))


def _with_lines(plan: AnalysisPlan, store: str, catalog: Catalog) -> AnalysisPlan:
    """``plan`` holding store table ``store``'s own lines too, where it reads one of its melted views alone (its cells by
    column, its blank cells): named as a plan that reads the lines names them."""
    if any(held.name == store for held in plan.tables):
        return plan
    lines = SelectQuery((SelectItem(ColumnRef(store, LINE, SQLType.INTEGER)),), store)
    return replace(plan, tables=(*plan.tables, *lower_select_query(plan.slug, lines, plan_schema(lines, catalog), ()).tables))


def _rearranged(plan: AnalysisPlan, table_id: str, catalog: Catalog, tables, at: int) -> AnalysisPlan:
    """``plan``, its tables entered (_entered), with table ``table_id``, which the engine laid out anew
    (CatalogTable.layout), as one sheet, the ``at``th of the plan: its lines, and, by change, each line's two figures
    beside the change computed from them (RequestTables.ensure_figures). Each stage that entered the table's lines reads
    that sheet. One that reads a melted view of it (its cells by column, a list's items) reads a view of the same lines in
    the request's database, and its sheet names this one (engine/tables.py StoreNames.arranged)."""
    from engine.deterministic.plan import ColumnSpec, ColumnValue, CombinedView, PredicateValue, ProjectedView, RelationshipSpec, TableSpec

    table, spec, figures = catalog.table(table_id), plan.table(sql_table(table_id)), trail_table(table_id, FIGURES)
    specs = {held.name: held for held in plan.tables}
    beside = [column for position in sorted(table.steps) for column in (now_column(position), was_column(position))]
    if beside:
        tables.ensure_figures(table_id)
        specs[spec.name] = replace(spec, relationships=(*spec.relationships, RelationshipSpec(
            "trail_figures", figures, (LINE,), (LINE,), condition=PredicateValue(ColumnValue(spec.name, LINE), "=", ColumnValue(figures, LINE)))))
        specs[figures] = TableSpec(figures, f"TrailFigures{table_id.title()}", f"trail_figures_{table_id}", spec.schema, (
            ColumnSpec(LINE, "line", SQLType.INTEGER, primary_key=True, nullable=False), *(ColumnSpec(column, column, SQLType.TEXT) for column in beside)))
    name = f"{plan.slug}_{REARRANGED}" + (f"_{at + 1}" if at else "")
    entries = {view.name for view in plan.views if isinstance(view, CombinedView) and view.tables == (spec.name,)}
    rows = {rows_view(entry.removesuffix("_combined")) for entry in entries}
    views = []
    for view in plan.views:
        if view.name in entries:
            continue
        read = {field: name for field in ("source", "left", "right") if getattr(view, field, None) in entries}
        view = replace(view, **read) if read else view
        # the lines a filter on another line's value or an absence reads hold every column the sheet shows, as _entered's
        views.append(_holding(view, [(figures, column) for column in beside], []) if view.name in rows and isinstance(view, ProjectedView) else view)
    views.insert(at, CombinedView(name, (spec.name, figures) if beside else (spec.name,), arranged=True))
    return replace(plan, tables=tuple(specs.values()), views=tuple(views))


def _holding(view, columns, computed):
    """``view``, the stage of an anchored reading or an absence that holds the lines it reads (lower.py rows_view), with
    every store ``columns`` (table, column) and ``computed`` value (a converted amount the calculated sheet holds) it
    lacks, each under its combined-sheet name."""
    from engine.deterministic.plan import ColumnValue, SelectedValue, ViewValue

    held = {value.name for value in view.values}
    added = [SelectedValue(f"{table}__{column}", ColumnValue(table, column)) for table, column in columns if f"{table}__{column}" not in held]
    added += [SelectedValue(name, ViewValue(name)) for name in computed if name not in held]
    return replace(view, values=(*view.values, *added)) if added else view


def _in_tab_order(views: list, stems: set[str]) -> list:
    """The sheets of one step numbered in the order their tabs show: the first ``{stem}``, the next ``{stem}_2``, and on
    (docs/SHEETS_AS_REASONING.md SR18). A trail's conversion sheet comes before the question's own calculated sheet,
    and was named "calculated 2" beside the later "calculated" (the Accuracy review of U1a.1, 2026-12-16). Each view's
    name and the names of the views it reads are renamed together; no other field of a view names a view."""
    renamed: dict[str, str] = {}
    for stem in sorted(stems):
        held = [view.name for view in views if re.fullmatch(re.escape(stem) + r"(?:_\d+)?", view.name)]
        renamed.update({name: stem if at == 0 else f"{stem}_{at + 1}" for at, name in enumerate(held)})
    renamed = {old: new for old, new in renamed.items() if old != new}
    if not renamed:
        return views

    def moved(view):
        changed = {name: renamed[getattr(view, name)] for name in ("name", "source", "left", "right")
                   if isinstance(getattr(view, name, None), str) and getattr(view, name) in renamed}
        return replace(view, **changed) if changed else view

    return [moved(view) for view in views]


def _view_values(node):
    """Every ViewValue under a plan node."""
    from engine.deterministic.plan import ViewValue

    if isinstance(node, ViewValue):
        yield node
    elif is_dataclass(node):
        for field in fields(node):
            yield from _view_values(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _view_values(item)


__all__ = ["KEY", "TIED_LINE", "TRAIL_SHOWN_MOST", "VALUE", "plan_schema", "shown_plan", "to_plan", "to_query", "trail"]
