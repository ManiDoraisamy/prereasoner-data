"""A program as a typed query: the one SQL representation (engine/sql_ast.py) over the request's tables (store.py), and from there one plan for both deterministic emitters.

The fixed semantics live here as SQL shape. Data lines only, unless a condition addresses printed lines. A read takes the first line in sheet order, a printed label the shortest match. A rank keeps every tie and skips a blank. A group with no name is
not a group. In + and - a blank side counts 0, and a line blank on both sides is not a line. A LIKE pattern reads % and _ in a cell's own text as one character each (the AST has no ESCAPE): a slight superset, the same in both programs.
"""
from __future__ import annotations

import re
from dataclasses import fields, is_dataclass, replace

from engine.deterministic import AnalysisPlan, lower_calculation, lower_select_query
from engine.deterministic.lower import rows_view, shared_entries
from engine.program.catalog import Catalog
from engine.program.language import (Absent, Between, LineOrder, Words, Across, Agg, Breakdown, Calc, Check, Col, Stated, OneOf, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, Contains, DateOf, Either, Equals, Groups, InPeriod, InYears, InSection, IsBlank, IsNumber, Measure, NotEquals, OnLine, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, addresses_labels, addresses_printed, columns_of, day_spread)
from engine.program.names import AFTER, ANY, FIRST, DEVIATION, IS, MEDIAN, SAME, ANYWHERE, AVG, COUNT, COUNT_DISTINCT, LONGEST_RUN, ENDS, ENTITY_GROUP, ENTITY_LINE, EQ, EVERY, GE, GRAIN_WEEKDAY, GT, HIGHEST, LE, LT, MAX, MIN, MINUS, NE, NO, OVER, PLUS, STARTS, SUM, TIMES, TIE_DOWN, TIE_UP
from engine.program.names import CORRELATION, PERCENTILE
from engine.program.language import InHours
from engine.program.names import GRAIN_HOUR
from engine.program.store import hour_column
from engine.program.language import Both
from engine.program.language import CompareDays, DaysBetween
from engine.program.names import COLUMN_COUNT
from engine.program.store import blanks_table, columns_table
from engine.program.semantics import bands_name
from engine.program.semantics import fold as fold_text
from engine.program.store import BAND, BANDS, bands_table
from engine.program.store import (ITEM, LABEL, LABEL_LENGTH, LINE, LOOKUP, ONE_ROW, PEER_FOLD, PEER_NAME, PEER_NUMBER, POSITION, RATES, ROLE, SECTION_FOLD, SECTION_PATH,
                                  SECTION_TEXT, characters_column, day_column, fold_column, items_table, number_column, peers_table, position_of, rate_column,
                                  rate_day_column, sql_table, table_id_of, text_column, trail_table, words_column)
from engine.sheet.names import RECORD
from engine.sql_ast import (Abs, Aggregate, BinaryExpr, BlankAsZero, BooleanExpr, ColumnRef, Comparison, DatePart, DateSpan, InPredicate, Join, Literal, LongestRun, OrderTerm, Rounded, ScalarSubquery, SelectItem, SelectQuery, SQLType, Star, SubquerySource, and_predicates,
                            column_refs)

_FUNCTIONS = {SUM: "SUM", AVG: "AVG", MIN: "MIN", MAX: "MAX", MEDIAN: "MEDIAN", DEVIATION: "STDEV"}
VALUE = "value"
KEY = "key"
GROUPS = "groups"           # the derived table of a key's groups, each with its figure (Groups, a group rank's place)
NAMED = "named"             # the same groups again, where a place reads the named group's own figure
FIGURE = "figure"           # a group's figure in that table
ALSO = "key_2"             # a second key's cell beside the first, where the groups are the pairs two columns make
TIED_LINE = "tied_line"     # the line number a line rank's tied lines are ordered by (execute drops it from the answer)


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


def _like(text: str, anchor: str = ANYWHERE) -> Literal:
    body = fold_text(text).replace("%", "_")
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
        tests = tuple(Comparison(_fold(condition.column), "!=", Literal(fold_text(value), SQLType.TEXT)) for value in condition.values)
        return tests[0] if len(tests) == 1 else BooleanExpr("AND", tests)
    if isinstance(condition, Contains):     # a blank is NULL, which neither LIKE nor NOT LIKE passes
        return Comparison(_fold(condition.column), "NOT LIKE" if condition.negated else "LIKE", _like(condition.text, condition.anchor))
    if isinstance(condition, InPeriod):
        span, day = condition.span, _day(condition.column)
        if span.monthday is not None:     # the day of the month, read from the ISO text as the month is
            return Comparison(DatePart("day", day), "=", Literal(span.monthday))
        if span.weekdays is not None:
            on = tuple(Comparison(DatePart("weekday", day), "=", Literal(weekday)) for weekday in span.weekdays)
            return on[0] if len(on) == 1 else BooleanExpr("OR", on)
        if span.start is None:
            return Comparison(DatePart("month", day), "=", Literal(span.month))
        return BooleanExpr("AND", (Comparison(day, ">=", Literal(span.start, SQLType.DATE)), Comparison(day, "<=", Literal(span.end or span.start, SQLType.DATE))))
    if isinstance(condition, InHours):     # the stored hour against the part's whole hours; a cell with no time is NULL, which no comparison passes
        hour = _hour(condition.column)
        tests = tuple(Comparison(hour, op, Literal(bound, SQLType.INTEGER)) for op, bound in ((">=", condition.start), ("<", condition.end)) if bound is not None)
        return tests[0] if len(tests) == 1 else BooleanExpr("AND", tests)
    if isinstance(condition, InYears):
        year = _number(condition.column)
        return BooleanExpr("AND", (Comparison(year, ">=", Literal(float(condition.first))), Comparison(year, "<=", Literal(float(condition.last)))))
    if isinstance(condition, Compare):
        return Comparison(_number(condition.column), "!=" if condition.op == NE else condition.op, Literal(float(condition.number)))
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
            reach = BinaryExpr(Literal(condition.within / 100), TIMES, figure)
            ends = (BinaryExpr(figure, MINUS, reach), BinaryExpr(figure, PLUS, reach))
            return BooleanExpr("OR", tuple(BooleanExpr("AND", (Comparison(number, GE, low), Comparison(number, LE, high))) for low, high in (ends, ends[::-1])))
        if condition.deviations is not None:     # the average and that many standard deviations above it, or below it
            spread = ScalarSubquery(SelectQuery((SelectItem(Aggregate(_FUNCTIONS[DEVIATION], number), VALUE),), table, where=_data_lines(condition.column.table)))
            return Comparison(number, condition.op, BinaryExpr(figure, PLUS if condition.op in (GT, GE) else MINUS, _multiple(condition.deviations, spread)))
        return Comparison(number, condition.op, _multiple(condition.factor, figure))
    if isinstance(condition, CompareColumns):
        return Comparison(_number(condition.column), "!=" if condition.op == NE else condition.op, _multiple(condition.factor, _number(condition.other)))
    if isinstance(condition, CompareDays):     # a line with no day in either column has no days between: NULL, which no comparison passes
        return Comparison(_days(condition.measure), "!=" if condition.op == NE else condition.op, Literal(float(condition.number)))
    if isinstance(condition, CompareLine):     # against the first data line the value names; that line's key kept out
        table, key, named = sql_table(condition.column.table), _fold(condition.key), Literal(fold_text(condition.value), SQLType.TEXT)
        # a line's place is its line as the sheet lists it; any other side is the column's number
        figure = ColumnRef(table, LINE, SQLType.INTEGER) if isinstance(condition.column, LineOrder) else _number(condition.column)
        anchor = ScalarSubquery(SelectQuery((SelectItem(figure, VALUE),), table, where=_where(None if condition.stated else _data_lines(condition.column.table), Comparison(key, "=", named)),
                                            order_by=(OrderTerm(ColumnRef(table, LINE, SQLType.INTEGER)),), limit=1))
        other = BooleanExpr("OR", (_is_null(key), Comparison(key, "!=", named)))
        return BooleanExpr("AND", (Comparison(figure, "!=" if condition.op == NE else condition.op, anchor), other))
    if isinstance(condition, Either):
        return BooleanExpr("OR", (_condition(condition.first), _condition(condition.second)))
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


def _items_source(table: str, position: int, where: tuple[Condition, ...], printed: bool) -> tuple[str, tuple[Join, ...], ColumnRef, list]:
    """A list column's items as rows (items_table), joined to their lines: the view, the join, the item, and the terms
    that keep the column's items on the lines the conditions keep."""
    items = items_table(table)
    join = Join(sql_table(table), ColumnRef(items, LINE, SQLType.INTEGER), ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
    terms = [Comparison(ColumnRef(items, POSITION, SQLType.INTEGER), "=", Literal(position, SQLType.INTEGER))]
    if not printed:
        terms.append(_data_lines(table))
    terms.extend(map(_condition, where))
    return items, (join,), ColumnRef(items, ITEM, SQLType.TEXT), terms


def _words(measure: Words) -> ColumnRef:
    column = measure.column
    return ColumnRef(sql_table(column.table), (characters_column if measure.characters else words_column)(column.position), SQLType.REAL)


def _days(measure: DaysBetween) -> DateSpan:
    """A line's days from one of its date columns to another: the end's day less the start's by the day number both
    programs compute alike (engine/sql_ast.py date_span_sql), until no other date, so a line with no day in either
    column has none."""
    return DateSpan(_day(measure.start), _day(measure.end), "day", None)


def _measure(measure: Measure):
    if isinstance(measure, Col):
        return _number(measure)
    if isinstance(measure, DaysBetween):
        return _days(measure)
    if isinstance(measure, LineOrder):
        return ColumnRef(sql_table(measure.table), LINE, SQLType.INTEGER)
    if isinstance(measure, Words):
        return _words(measure)
    if isinstance(measure, DateOf):
        return _day(measure.column)
    if isinstance(measure, Size):
        return Abs(_measure(measure.measure))
    if isinstance(measure, PercentOf):
        return BinaryExpr(BinaryExpr(_measure(measure.measure), TIMES, _number(measure.rate)), OVER, Literal(100.0))
    if isinstance(measure, Across):
        total = BlankAsZero(_number(measure.columns[0]))
        for column in measure.columns[1:]:
            total = BinaryExpr(total, PLUS, BlankAsZero(_number(column)))
        return total
    left, right = _measure(measure.left), _measure(measure.right)
    if measure.op in (PLUS, MINUS):
        left = BlankAsZero(left) if isinstance(left, ColumnRef) else left
        right = BlankAsZero(right) if isinstance(right, ColumnRef) else right
    return BinaryExpr(left, measure.op, right)


def _present(measure: Measure):
    """The lines a measure reads: a blank is skipped, in + and - only when both sides are, and a zero denominator leaves its line out."""
    if isinstance(measure, Col):
        return _is_null(_number(measure), negated=True)
    if isinstance(measure, DaysBetween):     # a day in both columns
        return BooleanExpr("AND", (_is_null(_day(measure.start), negated=True), _is_null(_day(measure.end), negated=True)))
    if isinstance(measure, LineOrder):     # every line stands somewhere
        return None
    if isinstance(measure, Words):
        return _is_null(_words(measure), negated=True)
    if isinstance(measure, DateOf):
        return _is_null(_day(measure.column), negated=True)
    if isinstance(measure, Size):
        return _present(measure.measure)
    if isinstance(measure, PercentOf):
        return BooleanExpr("AND", (_present(measure.measure), _is_null(_number(measure.rate), negated=True)))
    if isinstance(measure, Across):
        return BooleanExpr("OR", tuple(_is_null(_number(column), negated=True) for column in measure.columns))
    left, right = _present(measure.left), _present(measure.right)
    if measure.op in (PLUS, MINUS):
        return BooleanExpr("OR", (left, right))
    terms = [left, right]
    if measure.op == OVER and isinstance(measure.right, Col):
        terms.append(Comparison(_number(measure.right), "!=", Literal(0)))
    return BooleanExpr("AND", tuple(terms))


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


def _show_query(program: Show, *, scalar: bool = False) -> SelectQuery:
    if program.every:     # every kept data line, its cells as the sheet wrote them, in sheet order
        select = tuple(SelectItem(_shown(column), f"shown_{at}") for at, column in enumerate(program.shown))
        return SelectQuery(select, sql_table(program.table), where=_where(_data_lines(program.table), *map(_condition, program.where)),
                           order_by=(OrderTerm(ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER)),))
    if program.listing:
        keys = tuple(_fold(column) for column in program.shown)
        where = _where(None if addresses_printed(program.where) else _data_lines(program.table), *map(_condition, program.where), *(_is_null(key, negated=True) for key in keys), *_absent(program.absent))
        select = (SelectItem(keys[0], VALUE),) if len(keys) == 1 else tuple(SelectItem(key, f"{KEY}_{at}") for at, key in enumerate(keys))
        return SelectQuery(select, sql_table(program.table), where=where, group_by=keys, order_by=(OrderTerm(Aggregate("MIN", ColumnRef(sql_table(program.table), LINE, SQLType.INTEGER))),))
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
        return _cells_query(program, addresses_printed(program.where))
    if program.items:     # a list column's items counted apart
        source, joins, item, terms = _items_source(table, program.measure.position, program.where, addresses_printed(program.where))
        return SelectQuery((SelectItem(Aggregate("COUNT", item, distinct=True), VALUE),), source, joins=joins, where=_where(*terms))
    if program.function == COUNT_DISTINCT and program.also is not None:
        # the pairs two columns make, counted: each pair a group of the kept data lines, with the lines it holds, then
        # the groups counted, as a person lists the combinations and counts the list
        keys = (_fold(program.measure), _fold(program.also))
        where = _where(_data_lines(table), *map(_condition, program.where), *(_is_null(key, negated=True) for key in keys))
        pairs = SelectQuery((SelectItem(keys[0], KEY), SelectItem(keys[1], ALSO), SelectItem(Aggregate("COUNT", Star()), FIGURE)), sql_table(table), where=where, group_by=keys)
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), VALUE),), SubquerySource(pairs, GROUPS))
    guard = None
    if program.function == COUNT:
        value = Aggregate("COUNT", Star())
    elif program.function == COUNT_DISTINCT and program.grain is not None:     # the different years or months of its days; a blank day is in none
        value = Aggregate("COUNT", DatePart(program.grain, _day(program.measure)), distinct=True)
    elif program.function == COUNT_DISTINCT:
        value = Aggregate("COUNT", _fold(program.measure), distinct=True)
    elif program.function == PERCENTILE:     # its percent as the share of the way up the column's numbers, a spreadsheet's PERCENTILE(numbers, 0.9)
        value = Aggregate("PERCENTILE", _number(program.measure), second=Literal(program.level / 100, SQLType.REAL))
    elif program.function == CORRELATION:    # both columns' numbers, a line holding the two a pair: a spreadsheet's CORREL(numbers, numbers)
        value = Aggregate("CORREL", _number(program.measure), second=_number(program.also))
    else:
        value = Aggregate(_FUNCTIONS[program.function], _measure(program.measure))
        if isinstance(program.measure, (RowArithmetic, PercentOf, Size, Across, Words)):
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
    where = _where(None if every_line else _data_lines(table), *map(_condition, program.where), guard, cut)
    return SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where)


def _breakdown_query(program: Breakdown, catalog: Catalog) -> SelectQuery:
    """One row per group: its key cells (and its unit) by fold, then the figure; groups in the order they first appear,
    the days of a week from Monday to Sunday."""
    table = program.table
    if program.function == COUNT:
        value, guard = Aggregate("COUNT", Star()), None
    else:
        value, guard = Aggregate(_FUNCTIONS[program.function], _measure(program.measure)), _present(program.measure)
    groups = tuple(DatePart(program.grain, _day(column)) if program.grain is not None and at == 0 else _fold(column) for at, column in enumerate(program.groups))
    if program.grain == GRAIN_HOUR:     # the hour of the day the first key's cells write: the stored hour, no part of its day
        groups = (_hour(program.groups[0]), *groups[1:])
    printed = addresses_printed(program.where) or (program.measure is not None and _reads_printed(program.measure, catalog.table(table)))
    where = _where(None if printed else _data_lines(table), *map(_condition, program.where), *(_is_null(group, negated=True) for group in groups), guard)
    select = tuple(SelectItem(group, f"{KEY}_{at}") for at, group in enumerate(groups)) + (SelectItem(value, VALUE),)
    first = OrderTerm(Aggregate("MIN", ColumnRef(sql_table(table), LINE, SQLType.INTEGER)))
    if program.grain in (GRAIN_WEEKDAY, GRAIN_HOUR):     # the hours of a day from 0 to 23, as the days of a week from Monday
        return SelectQuery(select, sql_table(table), where=where, group_by=groups, order_by=(*(OrderTerm(group) for group in groups), first))
    return SelectQuery(select, sql_table(table), where=where, group_by=groups, order_by=(first, *(OrderTerm(group) for group in groups)))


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
        where = _where(None if printed else _data_lines(table), *map(_condition, program.where), _present(program.measure))
        if program.place is not None:
            return _line_place_query(program, value, where)
        line = OrderTerm(ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
        broken = (OrderTerm(value, order), *_tie_terms(program), line)     # a tie broken as the question states, then by sheet order
        if program.values:         # the column's own number at that place: its different numbers, each once, the number the answer
            return SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where, distinct=True, order_by=(OrderTerm(value, order),), limit=1, offset=program.nth - 1)
        if program.nth > 1:        # the one line at that place, the places before it skipped
            return SelectQuery(select, sql_table(table), where=where, order_by=broken, limit=1, offset=program.nth - 1)
        if program.count > 1:      # exactly that many lines
            return SelectQuery(select, sql_table(table), where=where, order_by=broken, limit=program.count)
        # every tied line, in sheet order: its line number leads the row, so both programs order tied lines by it; with
        # an order stated for ties, the one line first in it
        tied = SelectItem(ColumnRef(sql_table(table), LINE, SQLType.INTEGER), TIED_LINE)
        if program.tie is not None:
            return SelectQuery((tied, *select), sql_table(table), where=where, order_by=broken, limit=1)
        return SelectQuery((tied, *select), sql_table(table), where=where, order_by=(OrderTerm(value, order),), limit=1, with_ties=True)
    if program.entity == ENTITY_GROUP:     # a date key may group by its year-month, year or month of any year (grain)
        source, joins = sql_table(table), ()
        if program.items:     # each item of the key's lists a group, counted once for each time a kept line lists it
            source, joins, key, terms = _items_source(table, program.key.position, program.where, printed)
            value, where = Aggregate("COUNT", Star()), _where(*terms)
        elif program.bands:     # each stated range of the key's numbers a group, of the lines whose number it holds
            source, joins, key, terms = _bands_source(table, program.key.position, program.bands, program.where, printed)
            value, where = Aggregate("COUNT", Star()), _where(*terms)
        else:
            key = DatePart(program.grain, _day(program.key)) if program.grain is not None else _fold(program.key)
            if program.grain == GRAIN_HOUR:     # the hour of the day the key's cells write: the stored hour, no part of its day
                key = _hour(program.key)
            if program.function == COUNT:
                value, guard = Aggregate("COUNT", Star()), None
            else:
                value, guard = Aggregate(_FUNCTIONS[program.function], _measure(program.measure)), _present(program.measure)
            where = _where(None if printed else _data_lines(table), *map(_condition, program.where), _is_null(key, negated=True), guard)
        if program.place is not None:
            return _group_place_query(program, SelectQuery((SelectItem(key, KEY), SelectItem(value, FIGURE)), source, where=where, group_by=(key,)))
        ranked = OrderTerm(Abs(value) if program.by_size else value, order)
        if program.also is not None:     # the pairs the key's values make with a second key's: both cells shown, a tie broken by the key, then by the second
            also = _fold(program.also)
            keys = (key, also)
            select = (SelectItem(key, KEY), SelectItem(also, ALSO), SelectItem(value, VALUE))
            where = _where(where, _is_null(also, negated=True))
            broken = (ranked, OrderTerm(key), OrderTerm(also))
            if program.nth > 1:
                return SelectQuery(select, source, where=where, group_by=keys, order_by=broken, limit=1, offset=program.nth - 1)
            if program.count > 1:
                return SelectQuery(select, source, where=where, group_by=keys, order_by=broken, limit=program.count)
            return SelectQuery(select, source, where=where, group_by=keys, order_by=(ranked,), limit=1, with_ties=True)
        keyed = OrderTerm(key, "DESC" if program.tie == TIE_DOWN else "ASC")     # a tie broken by the key, A to Z unless the question states Z to A
        if program.nth > 1:        # the one group at that place
            return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked, keyed), limit=1, offset=program.nth - 1)
        if program.count > 1:      # exactly that many groups
            return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked, keyed), limit=program.count)
        if program.tie is not None or program.figure:     # an order stated for ties: the one group first in it; a figure asked is one figure, tied groups sharing it
            return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked, keyed), limit=1)
        return SelectQuery((SelectItem(key, KEY), SelectItem(value, VALUE)), source, joins=joins, where=where, group_by=(key,), order_by=(ranked,), limit=1, with_ties=True)
    return _peer_query(program, printed, order)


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


def _groups_counted() -> Aggregate:
    """How many groups a sheet of groups holds: its different keys counted, each group holding one. Its sheet heads the
    count by the key ("COUNT(DISTINCT State)"), apart from the groups' own count of lines beside it: counted as lines,
    both were headed "number of lines", and the Result's name for the one ("rank") headed the other too."""
    return Aggregate("COUNT", ColumnRef(GROUPS, KEY, SQLType.TEXT), distinct=True)


def _groups_query(program: Groups) -> SelectQuery:
    """The groups of a key kept by a figure of their own (Groups), counted or listed: the groups and their figures as a
    derived table, the kept ones those whose figure compares with the number; a list gives their keys, the largest
    figure first and tied ones by the key."""
    table, key = program.table, _fold(program.key)
    if program.function == COUNT:
        figure, guard = Aggregate("COUNT", Star()), None
    else:
        figure, guard = Aggregate(_FUNCTIONS[program.function], _number(program.measure)), _is_null(_number(program.measure), negated=True)
    where = _where(_data_lines(table), *map(_condition, program.where), _is_null(key, negated=True), guard)
    groups = SubquerySource(SelectQuery((SelectItem(key, KEY), SelectItem(figure, FIGURE)), sql_table(table), where=where, group_by=(key,)), GROUPS)
    op, number = program.comparison
    held = ColumnRef(GROUPS, FIGURE, SQLType.REAL)
    if number is None:      # the measure's own average over the table's data lines, as a line's own figure is (CompareOwn)
        against = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", _number(program.measure)), VALUE),), sql_table(table), where=_data_lines(table)))
    else:
        against = Literal(float(number))
    kept = Comparison(held, "!=" if op == NE else op, against)
    if program.listing:
        named = ColumnRef(GROUPS, KEY, SQLType.TEXT)
        return SelectQuery((SelectItem(named, VALUE),), groups, where=kept, order_by=(OrderTerm(held, "DESC"), OrderTerm(named)))
    return SelectQuery((SelectItem(_groups_counted(), VALUE),), groups, where=kept)


def _bands_source(table: str, position: int, bands: tuple[float, ...], where: tuple[Condition, ...], printed: bool) -> tuple[str, tuple[Join, ...], ColumnRef, list]:
    """A number column's lines by the ranges the question states (bands_table), joined to their lines: the view, the
    join, the range, and the terms that keep the column's ranges on the lines the conditions keep."""
    held = bands_table(table)
    join = Join(sql_table(table), ColumnRef(held, LINE, SQLType.INTEGER), ColumnRef(sql_table(table), LINE, SQLType.INTEGER))
    terms = [Comparison(ColumnRef(held, POSITION, SQLType.INTEGER), "=", Literal(position, SQLType.INTEGER)),
             Comparison(ColumnRef(held, BANDS, SQLType.TEXT), "=", Literal(bands_name(bands), SQLType.TEXT))]
    if not printed:
        terms.append(_data_lines(table))
    terms.extend(map(_condition, where))
    return held, (join,), ColumnRef(held, BAND, SQLType.TEXT), terms


def _peer_cells(table: str, positions, where: tuple[Condition, ...], printed: bool) -> tuple[list, tuple]:
    """The cells of peer columns on the lines the conditions keep, one row a cell of the table's melted view: its
    terms, and the join to the table's own lines where a condition reads another column."""
    peers = peers_table(table)
    which = [Comparison(ColumnRef(peers, POSITION, SQLType.INTEGER), "=", Literal(at)) for at in positions]
    terms = [BooleanExpr("OR", tuple(which)) if len(which) > 1 else which[0]]
    if not printed:
        terms.append(Comparison(ColumnRef(peers, ROLE, SQLType.TEXT), "=", Literal(RECORD, SQLType.TEXT)))
    joins = ()
    for condition in where:
        if isinstance(condition, (OnLine, InSection)):
            terms.append(_line_condition(condition, peers))
        else:
            terms.append(_condition(condition))
            joins = (Join(sql_table(table), ColumnRef(peers, LINE, SQLType.INTEGER), ColumnRef(sql_table(table), LINE, SQLType.INTEGER)),)
    return terms, joins


def _cells_query(program: Agg, printed: bool) -> SelectQuery:
    """An average, a lowest or a highest of peer columns cell by cell (Agg.cells): each filled cell one number."""
    peers = peers_table(program.table)
    numbers = ColumnRef(peers, PEER_NUMBER, SQLType.REAL)
    terms, joins = _peer_cells(program.table, [column.position for column in program.measure.columns], program.where, printed)
    terms.append(_is_null(numbers, negated=True))
    return SelectQuery((SelectItem(Aggregate(_FUNCTIONS[program.function], numbers), VALUE),), peers, joins=joins, where=_where(*terms))


def _peer_query(program: Rank, printed: bool, order: str) -> SelectQuery:
    peers = peers_table(program.table)
    name = ColumnRef(peers, PEER_NAME, SQLType.TEXT)
    numbers = ColumnRef(peers, PEER_NUMBER, SQLType.REAL)
    terms, joins = _peer_cells(program.table, program.peers, program.where, printed)
    if program.mark is not None:
        terms.append(Comparison(ColumnRef(peers, PEER_FOLD, SQLType.TEXT), "=", Literal(fold_text(program.mark), SQLType.TEXT)))
        value = Aggregate("COUNT", Star())
    else:
        terms.append(_is_null(numbers, negated=True))
        value = Aggregate("SUM", numbers)
    ranked = OrderTerm(Abs(value) if program.by_size else value, order)
    if program.count > 1:      # exactly that many peer columns, a tie broken by sheet order
        placed = OrderTerm(Aggregate("MIN", ColumnRef(peers, POSITION, SQLType.INTEGER)))
        return SelectQuery((SelectItem(name, KEY), SelectItem(value, VALUE)), peers, joins=joins, where=_where(*terms), group_by=(name,), order_by=(ranked, placed), limit=program.count)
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
        return BinaryExpr(_scalar(side.left, catalog), side.op, _scalar(side.right, catalog))
    if isinstance(side, Show):
        return ScalarSubquery(_show_query(side, scalar=True))
    if isinstance(side, Agg):
        return ScalarSubquery(_agg_query(side, catalog))
    if isinstance(side, Groups) and not side.listing:     # how many groups are kept: what a yes or no of any or none reads
        return ScalarSubquery(_groups_query(side))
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
        where = _where(None if printed else _data_lines(table), *map(_condition, program.where), _present(program.measure))
        return ScalarSubquery(SelectQuery((SelectItem(value, VALUE),), sql_table(table), where=where, order_by=(OrderTerm(measure, order), OrderTerm(ColumnRef(sql_table(table), LINE, SQLType.INTEGER))), limit=1))
    if program.items or program.bands:     # the top item of a list column, the top stated range of a number column: the first by its text among tied ones
        source, joins, item, terms = (_items_source(table, program.key.position, program.where, printed) if program.items
                                      else _bands_source(table, program.key.position, program.bands, program.where, printed))
        return ScalarSubquery(SelectQuery((SelectItem(item, VALUE),), source, joins=joins, where=_where(*terms), group_by=(item,),
                                          order_by=(OrderTerm(Aggregate("COUNT", Star()), order), OrderTerm(item)), limit=1))
    key = _fold(program.key)
    if program.function == COUNT:
        ranked, guard = Aggregate("COUNT", Star()), None
    else:
        ranked, guard = Aggregate(_FUNCTIONS[program.function], _measure(program.measure)), _present(program.measure)
    where = _where(None if printed else _data_lines(table), *map(_condition, program.where), _is_null(key, negated=True), guard)
    return ScalarSubquery(SelectQuery((SelectItem(key, VALUE),), sql_table(table), where=where, group_by=(key,), order_by=(OrderTerm(Abs(ranked) if program.by_size else ranked, order), OrderTerm(key)), limit=1))


def _check_query(program: Check, catalog: Catalog) -> SelectQuery:
    """A check is one verdict over one-number programs on the one-row table: any is count > 0, no is count = 0,
    every is (count with the one more condition) = (count of the base lines), versus is left op (number or right), and
    a versus said in the question's words is (left > right) - (left < right)."""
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
    elif program.quantifier == NO:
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
    if isinstance(program, Stated):     # the figure as a scalar, over its unit, rounded: a calculation of one branch
        expression = _scalar(program.figure, catalog)
        if program.power:
            expression = BinaryExpr(expression, "/", Literal(10 ** program.power, SQLType.INTEGER))
        if program.places is not None:
            expression = Rounded(expression, program.places)
        return SelectQuery((SelectItem(expression, VALUE),), ONE_ROW)
    if isinstance(program, Check):
        return _check_query(program, catalog)
    if isinstance(program, Show):
        return _show_query(program)
    if isinstance(program, Agg):
        return _agg_query(program, catalog)
    if isinstance(program, Rank):
        return _rank_query(program, catalog)
    if isinstance(program, Breakdown):
        return _breakdown_query(program, catalog)
    if isinstance(program, Groups):
        return _groups_query(program)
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
CALCULATED = "calculated"
# the trail's own stages (trail), each numbered beside a sheet of the plan of its step, "calculated" then "calculated_2"
# (named, _in_tab_order); no other stage of a plan is numbered so
NUMBERED_STEPS = (LOOKUP, RATES, CALCULATED)


def trail(program: Program, catalog: Catalog, tables, slug: str = "program") -> AnalysisPlan:
    """The plan serving runs for a decided reading (engine/tables.py TableQuery._run_member): to_plan's, with each store
    table it reads entered as the sheets a careful person builds by hand (docs/SHEETS_AS_REASONING.md). Every sheet of
    the table's lines carries the upload's own columns in the upload's order, each cell as the sheet writes it; the
    columns a key holds from another request table join as one ``combined`` sheet of both tables' columns; the columns
    the request's links reach in the knowledgebase are a lookup sheet (``city → country`` beside ``city``); a converted
    amount is its amount times its rate, each line's rate and the rate's day looked up on a rates sheet and multiplied
    on a ``calculated`` sheet, whose column every later stage reads. The sides are views of the store table and the
    rates its conversion read (store.py RequestTables.ensure_trail): the trail shows the very values the closed
    questions read, never a second lookup. The release of 2026-12-15 showed one filtered sheet of `_t0___role`, a fold
    and a row id for "total amount in France in US dollars", no lookup and no rate (owner, 2026-12-15)."""
    from engine.deterministic.plan import CombinedView

    plan = to_plan(program, catalog, slug)
    stores: list[str] = []
    for view in plan.views:
        if isinstance(view, CombinedView):
            stores.extend(name for name in view.tables if name not in stores and name.startswith("_") and table_id_of(name) in catalog.by_id)
    for store in stores:
        plan = _entered(plan, store, catalog, tables)
    return plan


def owed(program: Program, catalog: Catalog) -> dict:
    """The sheets a decided reading's trail owes the person, read from the program and the request's links alone, never
    from the views the trail emits: a column the links reach in the knowledgebase owes a lookup sheet, a converted amount
    a rates sheet and a calculated one, a column a key holds from another request table a combined sheet that reads that
    table (docs/SHEETS_AS_REASONING.md). The record of the run carries it (engine/tables.py TableQuery._run_member), and
    tests/test_datasets.py sheet_contract fails a trail that leaves one out: a contract that read the emitted views alone
    passed a trail of the total alone, its input re-pointed at the upload (the fourth outside review, 2026-12-15).

    ``filters`` counts the parts of the program that keep lines by a condition the person stated or by their place
    (_selections): each runs as a filtered sheet, or, where it keeps every line, is recorded by the run as kept whole
    with its condition (engine/deterministic/service.py ExecutionResult.record, ``kept_whole``), which the contract
    holds against every line it read. A trail that left the filter out and re-pointed the total at the upload, its
    total and Result changed together to the upload's 5,160 for Ann's 100, passed every rule on the views (the fifth
    outside review, 2026-12-15)."""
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
    return {"stages": [stage for stage in ("lookup", "rates", "calculated") if stage in stages], "combined": sorted(combined),
            "filters": _selections(program)}


def _selections(node) -> int:
    """How many parts of ``node`` keep lines by a condition (``where``) or by their place (``taken``): a figure, a
    breakdown, a rank or a listing that reads only some lines, each side of a comparison or calculation counted apart.
    The lines an anti-join leaves out (``absent``) are its own sheet. A longest run keeps no line: its conditions mark
    the lines of a run among every line, and its sheet heads its figure by them (engine/deterministic/service.py RUN).
    A figure a calculation states twice (a change over where it started) is derived once, and counted once."""
    from engine.program.language import Agg, Breakdown, Calc, Rank, Show

    if isinstance(node, Calc):
        def figures(calc):
            for side in (calc.left, calc.right):
                yield from (figures(side) if isinstance(side, Calc) else (side,))

        return sum(_selections(figure) for figure in dict.fromkeys(figures(node)))
    count = int(isinstance(node, (Agg, Breakdown, Rank, Show, Groups)) and (bool(node.where) or getattr(node, "taken", None) is not None)
                and not (isinstance(node, Agg) and node.function == LONGEST_RUN))
    count += int(isinstance(node, Groups) or (isinstance(node, Rank) and node.place is not None))     # the groups kept, the lines or groups standing before the named one
    if is_dataclass(node):
        for field in fields(node):
            if field.name not in ("where", "absent", "taken"):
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
    for value in _column_values(plan.views):
        position = position_of(value.column) if value.table == store else None
        if position is not None and position < len(table.columns):
            read.setdefault(position, set()).add(value.column)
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
                    or (catalog.hops(table_id, position) and catalog.owner(table_id, position)[0] == other and not catalog.reached(Col(table_id, position))))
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
    tables.ensure_hours(table_id, [position for position, names in read.items() if hour_column(position) in names])     # before a side takes its columns
    tables.ensure_trail(table_id, {part: tuple(positions) for part, positions in shown.items()}, tuple(converted))

    spec = plan.table(store)
    moved = set(converted).union(*parts.values())
    columns = [column for column in spec.columns if position_of(column.name) not in moved]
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
            if (catalog.parent(table_id, position) or (None,))[0] == part or catalog.restates(table_id, position, part):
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
    specs = tuple(replace(spec, columns=tuple(columns), relationships=tuple(relationships)) if held.name == store else held for held in plan.tables)

    def moved_to(value):
        position = position_of(value.column) if value.table == store else None
        if position is None or position not in moved:
            return value
        if position in converted:
            return ViewValue(f"{store}__{number_column(position)}")
        part = next(part for part, positions in parts.items() if position in positions)
        return ColumnValue(trail_table(table_id, part), value.column)

    views = [_rewritten(view, moved_to) for view in plan.views]
    held_parts = tuple(trail_table(table_id, part) for part in parts if part != LOOKUP)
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
        if LOOKUP in parts:
            stages.append(EnrichedView(named(base, LOOKUP), last, (Enrichment(trail_table(table_id, LOOKUP), store, ("trail_lookup",)),)))
            last = stages[-1].name
        if converted:
            stages.append(EnrichedView(named(base, RATES), last, (Enrichment(trail_table(table_id, RATES), store, ("trail_rates",)),)))
            last = stages[-1].name
        consumers = [view for view in views if entry.name in AnalysisPlan.inputs(view)]
        after = None      # the filter a conversion's calculated sheet follows: one that reads no converted amount
        if converted and len(consumers) == 1 and isinstance(consumers[0], FilteredView):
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

        def fed(view, old, new):
            changed = {name: new for name in ("source", "left", "right") if getattr(view, name, None) == old}
            return replace(view, **changed) if changed else view

        views = [fed(view, entry.name, last) if view in consumers else view for view in views]
        # the lines a filter on another line's value or an absence reads hold every column this sheet shows, not only
        # those the question reads: the anchored reading's sheets dropped the upload's City and Currency (2026-12-16)
        shown_columns = [*((store, text_column(position)) for position in own),
                         *((trail_table(table_id, part), text_column(position)) for part, positions in shown.items() for position in positions),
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
