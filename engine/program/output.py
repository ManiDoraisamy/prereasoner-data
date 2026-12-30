"""What a chosen program shows a person: the read-as sentence in the sheet's own words, the exact cells used, an equivalent spreadsheet formula, and the named contributions behind it.

The cells and the formula come from the same lines the query keeps, so a person can check the answer by eye or by pasting the formula. A section or a printed line has no plain criterion in a sheet, so a formula over such lines lists the kept cells; a printed line is cited by its own cell.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from engine.numeric import hundredth
from engine.program.catalog import FAMILY_TABS_NAMED, Catalog, CatalogTable, KIND_FAMILY, KIND_SAID, KIND_TABLE, SAID, SAID_OF, STATES
from engine.program.execute import answer_order, day_words, figure_written, month_names, sheet_columns
from engine.program.index import index_of, names_its_lines
from engine.program.language import (AverageAcross, Between, LineOrder, Words, Across, Agg, Breakdown, Calc, Check, Col, Stated, OneOf, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, Contains, DateOf, Either, Equals, Groups, InPeriod, InPeriods, InYears, InSection, IsBlank, IsNumber, Measure, NotEquals, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, addresses_labels, answer_type_of, change_sides, columns_of, group_average, measure_columns, day_spread)
from engine.program.language import IN_PERCENT, weighted_average
from engine.program.language import LineAmount
from engine.program.names import (CELL_AGGREGATES, A_PERCENT, AFTER, ANY, FIRST, DEVIATION, MEDIAN, SAME, ANYWHERE, EQ, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_WEEKDAY, GRAIN_YEAR, KEPT_AVERAGE, KEPT_REPEATED, KEPT_SINGLE, EVERY, IS, NO, AVG, COUNT, COUNT_DISTINCT, LONGEST_RUN, ENDS, ENTITY_GROUP, ENTITY_LINE, GE, GT, HIGHEST, LE, LT, MAX, MIN, MINUS, NE, OVER, PLUS, STARTS, SUM, TIMES, TIE_DOWN, TIE_UP)
from engine.program.names import CELL_DAYS, CELL_TEXTS, CORRELATION, PERCENTILE
from engine.program.language import InHours, both_ends, end_of_days, one_by_one, shown_as
from engine.program.names import GRAIN_HOUR, RATIO
from engine.program.language import Both, FigureBetween
from engine.program.language import CompareDays, DaysBetween, YearsBetween, rows_apart
from engine.program.language import PERIOD_FIRST, PERIOD_LAST, PeriodSpan, days_of, own_day
from engine.program.names import OWN_FIRST, OWN_LAST
from engine.program.language import CompareEach, CompareFigure, figures_apart, held_by, InUnit, is_a_share, needed_sides, one_over_another, part_of_itself, Quantity, worked_figures, worked_out, says_enough
from engine.program.names import LIMIT_ANY, LIMIT_EVERY, LIMIT_FEWER, LIMIT_HALF, LIMIT_JUST, LIMIT_LEAST, LIMIT_MORE, LIMIT_MOST, LIMIT_NONE
from engine.program.language import figures_once, group_gap, read_again
from engine.program.names import A_CODE, A_COMPANY, A_DATE, A_NAME, A_NUMBER, A_PERSON, A_PLACE, COLUMN_COUNT, ENTITY_PEER, LOWEST
from engine.program.names import ITEMS, KEPT_STANDS, OPENS
from engine.program.names import AMOUNT_PLUS, AMOUNT_SHARE, WORDS_AT
from engine.program.names import GRAIN_HALF, GRAIN_QUARTER, GRAIN_RANGES, GRAIN_WEEK, GRAIN_WEEKEND, GRAIN_YEARS, worked_group
from engine.program.language import GroupCalc
from engine.program.names import GROUP_CALC
from engine.program.scoring import ScoredProgram
from engine.sql_ast import MONTH_NAMES, SECONDS_PER_DAY, WEEKDAY_NAMES
from engine.program.semantics import band_labels, bands_named, fold, number_text, number_words, share_forms
from engine.program.semantics import is_filled, item_forms, part_sought
from engine.program.store import RequestTables
from engine.program.quantities import DAYS, said, span_seconds, steps
from engine.sheet.formulas import column_letter
from engine.sheet.lists import QUOTES, split_items
from engine.program.names import DAY_UNITS, TIME_UNITS
from engine.program.language import STATED_SIZES
from engine.program.units import power_of, read_in_percent, sized_figures
from engine.sheet.names import OF_DAY, P_MONTH
from engine.sheet.values import DAY_SECONDS, HOUR_SECONDS, ordinal_suffix, time_written, twelve_hours

_GRAIN_WORDS = {GRAIN_MONTH: "month", GRAIN_YEAR: "year", GRAIN_CALENDAR_MONTH: "calendar month", GRAIN_WEEKDAY: "day of the week"}
_GRAIN_WORDS[GRAIN_HOUR] = "hour of the day"
_GRAINS_WORDS = {grain: f"{word}s" for grain, word in _GRAIN_WORDS.items()} | {GRAIN_WEEKDAY: "days of the week", GRAIN_HOUR: "hours of the day"}     # more of them than one
_GROUP_WORDS = {GRAIN_QUARTER: ("quarter", "quarters"), GRAIN_HALF: ("half-year", "half-years"), GRAIN_WEEK: (f"week (from {WEEKDAY_NAMES[0]})", f"weeks (from {WEEKDAY_NAMES[0]})"),
                GRAIN_WEEKEND: ("weekday or weekend", "weekdays and weekends")}     # one, several of the groups no column lists (names.GROUP_GRAINS)
_YEAR_RUNS = {"10": ("decade", "decades"), "100": ("century", "centuries")}     # runs of years that have a name, by how many years
_AGG_WORDS = {SUM: "total", AVG: "average", MIN: "lowest", MAX: "highest", COUNT_DISTINCT: "number of different", MEDIAN: "median", DEVIATION: "standard deviation", PERCENTILE: "percentile", CORRELATION: "correlation"}
_AGG_WORDS[COLUMN_COUNT] = "number of columns"
BLANK_CELLS = "blank cells"     # the Result's head of the figure a rank of the sheet's columns by their blank cells counts (Rank.blanks)
_COMPARE_WORDS = {EQ: "equal to", GE: "at least", GT: "above", LE: "at most", LT: "below", NE: "other than"}
# two days of a line held against each other by the day alone, where both columns write a time beside it
_APART_WORDS = {LT: "is on an earlier day than", LE: "is on the same day as or on an earlier day than", GT: "is on a later day than", GE: "is on the same day as or on a later day than"}
RANK_WORD = "rank"     # the Result's head of a place (Rank.place): the lines or groups that stand before the named one, and itself, counted
_LINES_WORDS = {EQ: "exactly", GE: "at least", GT: "more than", LE: "at most", LT: "fewer than", NE: "other than"}     # how many lines a kept group has (Groups)
# two cells of a line that are no numbers, against each other (CompareColumns.of): "pickup zone is the same as dropoff zone", "closed falls on the same day as opened", "closed is on or before due"
_TEXTS_WORDS = {EQ: "is the same as", NE: "is not the same as"}
_DAYS_WORDS = {EQ: "falls on the same day as", NE: "falls on another day than", LT: "is before", LE: "is on or before", GT: "is after", GE: "is on or after"}
_MOMENTS_WORDS = {LT: "is before", LE: "is at or before", GT: "is after", GE: "is at or after"}
_OP_WORDS = {PLUS: "plus", MINUS: "minus", TIMES: "times", OVER: "over"}
_HOLDING_BOTH = " (where both are filled)"     # a difference of the lines holding both its cells (RowArithmetic.both)
_VERDICT_WORDS = {GT: "above", GE: "at least", LT: "below", LE: "at most", EQ: "equal to", NE: "different from"}
_VERDICT_FORMULA = {GT: ">", GE: ">=", LT: "<", LE: "<=", EQ: "=", NE: "<>"}
_DAY_WORDS = {MIN: "earliest", MAX: "latest"}     # a date column's lowest and highest day (Agg of a DateOf)
_SHEET_DIFFERENT = 'LAMBDA(v,SUM(--(UNIQUE(v)<>"")))'     # a group's different cells that are not blank, for GROUPBY
_SHEET_FUNCTION = {SUM: "SUM", AVG: "AVERAGE", MIN: "MIN", MAX: "MAX", MEDIAN: "MEDIAN", DEVIATION: "STDEV", PERCENTILE: "PERCENTILE", CORRELATION: "CORREL"}
_IFS = {SUM: "SUMIFS", AVG: "AVERAGEIFS", MIN: "MINIFS", MAX: "MAXIFS"}
_MAX_CELLS = 2000
_MAX_LINES_ADDED = 30


def ordinal(number: int) -> str:
    """A whole number as the place it names: a rank's place below its top (Rank.nth, "the 2nd highest") and a
    percentile's percent (Agg.level, "the 90th percentile"). 1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st, 22nd, 23rd."""
    return f"{number}{ordinal_suffix(number)}"


@dataclass(frozen=True, slots=True)
class Explanation:
    """The proof beside an answer."""
    read_as: str
    cells: tuple[str, ...]
    formula: str
    contributions: tuple[dict, ...]
    also_stated: tuple[str, ...] = ()      # a share may be stated either way: the fraction is the answer, this is its percent

    def record(self) -> dict:
        return {"read_as": self.read_as, "cells": list(self.cells), "formula": self.formula, "contributions": list(self.contributions), "also_stated": list(self.also_stated)}


# ----------------------------------------------------------------------------------------------------------- words
def _name(catalog: Catalog, column: Col) -> str:
    return catalog.table(column.table).column_name(column.position)


def header(catalog: Catalog, column: Col) -> str:
    """A column's header as an answer shows it: a column the request's key links reach, which no sheet column holds
    ("order_id → customer_id → customer_name", engine/program/connected.py), by the header of the sheet column whose
    values it holds (Catalog.identities); every other column, a sheet's own or one reached in the knowledgebase ("city →
    country"), by its name."""
    table = catalog.table(column.table)
    root = catalog.identities.get((column.table, column.position))
    if root is None or column.position == SECTION or table.table.columns[column.position].col >= 0:
        return table.column_name(column.position)
    return catalog.table(root[0]).column_name(root[1])


def _names_any(catalog: Catalog, columns, named: Col) -> bool:
    """Whether one of ``columns`` is a key ``named`` is the name of (Catalog.names_key): a line may have none."""
    return any(catalog.names_key(key, named) for key in columns)


def _its_name(catalog: Catalog, named: Col) -> str:
    return f"its {header(catalog, named)}"


def _with_its_name(catalog: Catalog, key: Col, named: Col | None) -> str:
    """A key as a read-as line says it, with the name shown beside it: "Customer ID, with its Customer Name,"."""
    return f"{_name(catalog, key)}, with {_its_name(catalog, named)}," if named is not None else _name(catalog, key)


def grouped_name(name: str, grain: str | None, many: bool = False) -> str:
    """A key by the groups its grain makes of it, as the read-as line, the answer's column and every sheet name it: "year
    of Date", "quarter of Date", "decade of Released", "range of Age (10 wide)", "range of Age (18-34, 35-54, 55+)".
    ``many``: several of them."""
    if grain is None:
        return name
    if not worked_group(grain):
        return f"{(_GRAINS_WORDS if many else _GRAIN_WORDS)[grain]} of {name}"
    kind, _, spelled = grain.partition(":")
    if kind == GRAIN_YEARS:
        return f"{_YEAR_RUNS.get(spelled, (f'{spelled}-year period', f'{spelled}-year periods'))[many]} of {name}"
    if kind in _GROUP_WORDS:
        return f"{_GROUP_WORDS[kind][many]} of {name}"
    said = ", ".join(band_labels(bands_named(spelled))) if kind == GRAIN_RANGES else f"{spelled} wide"
    return f"range{'s' if many else ''} of {name} ({said})"


def _keyed(catalog: Catalog, column: Col, grain: str | None, many: bool = False) -> str:
    """A key by the groups its grain makes of it (grouped_name), as the read-as line says it."""
    return grouped_name(_name(catalog, column), grain, many)


def _headers(catalog: Catalog, columns) -> tuple[str, ...]:
    """header() of each column, a header another column already shows replaced by the column's own name."""
    names: list[str] = []
    for column in columns:
        name = header(catalog, column)
        names.append(_name(catalog, column) if name in names else name)
    return tuple(names)


def _number_words(catalog: Catalog, column: Col, number: float) -> str:
    """A number a condition compares with, as its column writes it: a column of times as a time ("5:00", "8:15 PM":
    CatalogTable.time_text); any other as the number's one exact decimal (number_text), never rounded or in exponent
    form: "{:g}" wrote 30,308,047 as 3.0308e+07 and 1,234,567.5 as 1.23457e+06, in the read-as line and the options
    the choice reads (2026-12-20)."""
    table = catalog.table(column.table)
    return table.time_text(column.position, number) if column.position in table.durations and number >= 0 else _in_its_unit(catalog, column, number, number_words(number))


_POWER_WORDS = {1: "ten", 2: "hundred", 3: "thousand", 4: "ten thousand", 5: "hundred thousand", 6: "million", 7: "ten million", 8: "hundred million", 9: "billion", 12: "trillion"}


def _in_its_unit(catalog: Catalog, figure, number: float, words: str) -> str:
    """The ``words`` of a number a figure is held against, in the unit of magnitude the sheet writes the figure in: "2020
    minus 2010 is above 120 thousand" of towns counted in thousands. Over them "which towns grew by over 120,000 people"
    lists both "above 120" and "above 120000", and which of the two it asks only the sheet's unit tells: the choice was
    told of none, and held neither likely (made-up sheets, 2026-12-27)."""
    unit = _POWER_WORDS.get(_magnitude_of(catalog, figure)) if number else None
    return words if unit is None else f"{words} (in {unit}s)" if " " in unit else f"{words} {unit}"


def _magnitude_of(catalog: Catalog, figure) -> int:
    """The power of ten a sheet writes a figure in, 0 in full (units.power_of). A column of years, of codes or of the lines'
    own numbers (TableIndex.says_which), or of percents counts nothing in the unit its table's title names."""
    power = power_of(figure, catalog)
    if not power:
        return 0
    if isinstance(figure, Calc):
        return power if all(_magnitude_of(catalog, side) for side in (figure.left, figure.right)) else 0
    for column in measure_columns(figure.measure if isinstance(figure, Agg) else figure.shown[0] if isinstance(figure, Show) else figure):
        table, position = catalog.table(column.table), column.position
        if table.in_percent(position) or index_of(table).says_which(position):
            return 0
    return power


def _figure_words(catalog: Catalog, times: tuple[Col, bool] | None, number: float) -> str:
    """A number a figure is held against, a figure of times (Catalog.figure_times) against a time: "above 100:00"."""
    return number_words(number) if times is None else _number_words(catalog, times[0], number)


def _held_words(catalog: Catalog, column: Col, number: float, stated: Quantity | None, at: int = 0) -> str:
    """The number a condition holds a column's figure against: as its column writes it (_number_words), or, where the
    question states it in a unit, that quantity and what it is in the unit the column holds, to six figures: "duration
    is above 3 hours (180 minutes)", "trip_distance is above 10 kilometres (6.21371 miles)"."""
    if stated is None:
        return _number_words(catalog, column, number)
    written = said(stated.numbers[at], stated.units[at])
    return written if stated.units[at] == stated.held else f"{written} ({said(float(f'{number:.6g}'), stated.held)})"


def _value_words(catalog: Catalog, column: Col, value: str | float) -> str:
    """A value a condition names: a number as a column of percents writes it where that writing reads back as the
    value (CatalogTable.percent_written), else its one exact decimal; a text as the sheet spells it."""
    if isinstance(value, (int, float)):
        return catalog.table(column.table).percent_written(column.position, value) or number_text(value)
    words = catalog.table(column.table).spelling.get(column.position, {})
    return words.get(fold(value), str(value))


def _times_words(factor: float | None) -> str:
    """A bound's multiple, before the figure it multiplies: "2 times " ("above 2 times the average of Age", "at least
    0.5 times the highest of Age"); nothing where the bound is the figure itself."""
    return "" if factor is None else f"{number_text(factor)} times "


def _times_formula(factor: float | None) -> str:
    """The same multiple in a sheet formula, before the figure: "2*" (">"&2*AVERAGE(range)); nothing with none."""
    return "" if factor is None else f"{number_text(factor)}*"


def _own_words(catalog: Catalog, condition: CompareOwn) -> str:
    """The figure a CompareOwn holds a cell, or what a line comes to, against, in words: "the average of Age", "the average
    of (Revenue minus Costs)", a multiple of it "2 times the average of Age", or standard deviations from it "the average
    of Age plus 2 standard deviations"."""
    own = "that over all the lines" if isinstance(condition.measure, AverageAcross) else _side_words(catalog, condition.measure)     # "the average across Test 1 to Test 4 is above the average of that over all the lines"
    figure = f"{_times_words(condition.factor)}the {_AGG_WORDS[condition.function]} of {own}"
    if condition.deviations is None:
        return figure
    side = "plus" if condition.op in (GT, GE) else "minus"
    return f"{figure} {side} {condition.deviations} standard deviation{'' if condition.deviations == 1 else 's'}"


def _own_formula(condition: CompareOwn, range_: str) -> str:
    """The same figure in a sheet formula: AVERAGE(range), 2*AVERAGE(range), or AVERAGE(range)+2*STDEV(range) (a
    sample's, as the engine's)."""
    figure = f"{_times_formula(condition.factor)}{_SHEET_FUNCTION[condition.function]}({range_})"
    if condition.deviations is None:
        return figure
    return f"{figure}{'+' if condition.op in (GT, GE) else '-'}{condition.deviations}*{_SHEET_FUNCTION[DEVIATION]}({range_})"


def _within_formula(condition: CompareOwn, range_: str) -> tuple[str, str]:
    """The two ends of a band about the average (CompareOwn.within), in a sheet formula: AVERAGE(range)-0.1*ABS(AVERAGE(range))
    and AVERAGE(range)+0.1*ABS(AVERAGE(range))."""
    figure = f"{_SHEET_FUNCTION[condition.function]}({range_})"
    reach = f"{number_text(hundredth(condition.within))}*ABS({figure})"
    return f"{figure}-{reach}", f"{figure}+{reach}"


def _yearless_words(table: CatalogTable, position: int, span: PeriodSpan) -> str:
    """A period of a column of days written without a year (Column.no_year), its year left out: "is from July 1 on", "is up
    to June 30", "falls in July", "is on May 9"."""
    first, last = (day_words(table, position, day) for day in (span.start, span.end or span.start))
    if span.kind == P_MONTH:
        return f"falls in {month_names(table, position, int(span.start[5:7]))[0]}"
    return f"is on {first}" if span.start == (span.end or span.start) else f"is up to {last}" if span.start == PERIOD_FIRST else f"is from {first} on" if span.end == PERIOD_LAST else f"is from {first} to {last}"


def _months_words(months: tuple[int, ...]) -> str:
    """Several months of any year as a person says them, a run from its first month on, over the year's end too: "March,
    April or May", "December, January or February", "July to December"."""
    starts = [at for at, month in enumerate(months) if (month - 2) % 12 + 1 not in months]
    if len(starts) == 1:
        months = months[starts[0]:] + months[:starts[0]]
        if len(months) > 4:
            return f"{MONTH_NAMES[months[0] - 1]} to {MONTH_NAMES[months[-1] - 1]}"
    names = [MONTH_NAMES[month - 1] for month in months]
    return f"{', '.join(names[:-1])} or {names[-1]}"


def _condition_words(catalog: Catalog, condition: Condition) -> str:
    if isinstance(condition, Either) and condition.unnamed:     # 'Email is blank or "N/A"': the column named once
        return f"{_condition_words(catalog, condition.first)} or {_condition_words(catalog, condition.second).removeprefix(_name(catalog, condition.first.column) + ' is ')}"
    if isinstance(condition, Either):
        return f"either {_condition_words(catalog, condition.first)} or {_condition_words(catalog, condition.second)}"
    if isinstance(condition, Both):     # 'Title holds "analyst" and holds "associate"', '... and does not hold "es"': the column named once
        return f"{_condition_words(catalog, condition.first)} and {_condition_words(catalog, condition.second).removeprefix(_name(catalog, condition.column) + ' ')}"
    if isinstance(condition, Equals):
        return f'{_name(catalog, condition.column)} is "{_value_words(catalog, condition.column, condition.value)}"'
    if isinstance(condition, OneOf):
        named = " or ".join(f'"{_value_words(catalog, condition.column, value)}"' for value in condition.values)
        return f"{_name(catalog, condition.column)} is {named}"
    if isinstance(condition, NotEquals):
        return f'{_name(catalog, condition.column)} is other than ' + " or ".join(f'"{_value_words(catalog, condition.column, value)}"' for value in condition.values)
    if isinstance(condition, Contains):
        where = ({ANYWHERE: "does not hold", STARTS: "does not start with", OPENS: "does not open with", ENDS: "does not end with"} if condition.negated
                 else {ANYWHERE: "holds", STARTS: "starts with", OPENS: "opens with", ENDS: "ends with"}).get(WORDS_AT.get(condition.anchor, condition.anchor), "does not list" if condition.negated else "lists")
        whole = "" if condition.anchor not in WORDS_AT else " the word" if len(condition.text.split()) == 1 else " the words"     # of its own, never inside a longer word
        return f'{_name(catalog, condition.column)} {where}{whole} "{condition.text}"'
    if isinstance(condition, InPeriods):     # "Date falls in March, June or October"
        head, table = f"{_name(catalog, condition.column)} falls in ", catalog.table(condition.column.table)
        named = ([month_names(table, condition.column.position, span.month)[0] for span in condition.spans] if all(span.start is None and span.through is None for span in condition.spans)
                 else [_condition_words(catalog, each).removeprefix(head) for each in condition.each])
        return f"{head}{', '.join(named[:-1])} or {named[-1]}"
    if isinstance(condition, InPeriod):
        if condition.span.monthday is not None:     # "where recorded_date falls on day 15 of a month"
            return f"{_name(catalog, condition.column)} falls on day {condition.span.monthday} of a month"
        if condition.span.weekdays is not None:
            days = [WEEKDAY_NAMES[day - 1] for day in condition.span.weekdays]
            return f"{_name(catalog, condition.column)} falls on a {' or '.join(days) if len(days) < 5 else days[0] + ' to ' + days[-1]}"
        if condition.span.through is not None:     # "where Order Date falls in July to December"
            first, last = month_names(catalog.table(condition.column.table), condition.column.position, condition.span.month, condition.span.through)
            return f"{_name(catalog, condition.column)} falls in {first} to {last}"
        if condition.span.several is not None:     # "where Date falls in March, April or May"
            return f"{_name(catalog, condition.column)} falls in {_months_words(condition.span.several)}"
        if condition.span.start is None:     # "where Datum falls in March", of any year
            return f"{_name(catalog, condition.column)} falls in {month_names(catalog.table(condition.column.table), condition.column.position, condition.span.month)[0]}"
        if catalog.table(condition.column.table).columns[condition.column.position].no_year:
            return f"{_name(catalog, condition.column)} {_yearless_words(catalog.table(condition.column.table), condition.column.position, condition.span)}"
        if condition.span.start == PERIOD_FIRST or condition.span.end == PERIOD_LAST:     # one side open: "is up to 2025-02-28", "is from 2025-03-01 on"
            return f"{_name(catalog, condition.column)} is {f'up to {condition.span.end}' if condition.span.start == PERIOD_FIRST else f'from {condition.span.start} on'}"
        return f"{_name(catalog, condition.column)} falls in {condition.span.name}"
    if isinstance(condition, InHours):     # "the time of Seen is before 6:00", "... is from 20:00 on", "... is from 9:00 up to 17:00"
        part = (f"before {condition.end}:00" if condition.start is None else f"from {condition.start}:00 on" if condition.end is None
                else f"from {condition.start}:00 up to {condition.end}:00{', over midnight' if condition.over_midnight else ''}")
        return f"the time of {_name(catalog, condition.column)} is {part}"
    if isinstance(condition, Between) and (condition.open_low or condition.open_high):
        ends = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}
        return (f"{_name(catalog, condition.column)} is {ends[condition.ops[0]]} {_held_words(catalog, condition.column, condition.low, condition.stated)} and "
                f"{ends[condition.ops[1]]} {_held_words(catalog, condition.column, condition.high, condition.stated, 1)}")
    if isinstance(condition, Between):
        return (f"{_name(catalog, condition.column)} is between {_held_words(catalog, condition.column, condition.low, condition.stated)} and "
                f"{_held_words(catalog, condition.column, condition.high, condition.stated, 1)}")
    if isinstance(condition, InYears):
        years = (f"{condition.first}" if condition.first == condition.last else f"at most {condition.last}" if condition.first <= 1
                 else f"at least {condition.first}" if condition.last >= 9999 else f"from {condition.first} to {condition.last}")
        return f"{_name(catalog, condition.column)} is {years}"
    if isinstance(condition, Compare):
        return f"{_name(catalog, condition.column)} is " + " and ".join(f"{_COMPARE_WORDS[op]} {_held_words(catalog, condition.column, number, condition.stated)}" for op, number in condition.bounds)
    if isinstance(condition, CompareLength):
        return f"{_measure_words(catalog, condition.measure)} is {_COMPARE_WORDS[condition.op]} {number_text(condition.number)}"
    if isinstance(condition, CompareOwn) and condition.grain is not None:     # "Published is in the latest year of Published"
        name = _name(catalog, condition.column)
        return f"{name} is in the {_DAY_WORDS[condition.function]} {_GRAIN_WORDS[condition.grain]} of {name}"
    if isinstance(condition, CompareOwn):     # "Age is above the average of Age", "Fare is equal to the highest of Fare", "Age is within 10% of the average of Age"
        how = f"within {number_text(condition.within)}% of" if condition.within is not None else _COMPARE_WORDS[condition.op]
        return f"{_measure_words(catalog, condition.measure)} is {how} {_own_words(catalog, condition)}"
    if isinstance(condition, CompareColumns) and condition.of is not None:
        by_day = condition.of == CELL_DAYS and condition.op in _APART_WORDS and catalog.table(condition.column.table).time_columns.issuperset((condition.column.position, condition.other.position))
        words = _TEXTS_WORDS if condition.of == CELL_TEXTS else _APART_WORDS if by_day else _DAYS_WORDS if condition.of == CELL_DAYS else _MOMENTS_WORDS
        return f"{_name(catalog, condition.column)} {words[condition.op]} {_name(catalog, condition.other)}"
    if isinstance(condition, CompareColumns):     # "Age is above Fare", a multiple of it: "Age is at least 2 times Fare"
        return f"{_name(catalog, condition.column)} is {_COMPARE_WORDS[condition.op]} {_times_words(condition.factor)}{_name(catalog, condition.other)}"
    if isinstance(condition, (CompareDays, CompareFigure, FigureBetween)):
        return _worked_words(catalog, *(condition.sides if isinstance(condition, FigureBetween) else (condition,)))
    if isinstance(condition, CompareEach):     # "each of Math, English and Science is above 80", "at least 2 of Jan to Dec are below 100"
        several = _several_words(catalog, condition.columns)
        many = {LIMIT_EVERY: "each", LIMIT_ANY: "any", LIMIT_NONE: "none", LIMIT_JUST: f"exactly {condition.counted}", LIMIT_LEAST: f"at least {condition.counted}", LIMIT_MORE: f"more than {condition.counted}",
                LIMIT_MOST: f"at most {condition.counted}", LIMIT_FEWER: f"fewer than {condition.counted}", LIMIT_HALF: "more than half"}[condition.how]
        verb = "are" if condition.how == LIMIT_HALF or condition.counted is not None and condition.counted > 1 else "is"
        return f"{many} of {several} {verb} {_COMPARE_WORDS[condition.op]} {_number_words(catalog, condition.column, condition.number)}"
    if isinstance(condition, CompareLine):
        value = _value_words(catalog, condition.key, condition.value)
        named = f'the line "{value}"' if condition.labelled or condition.within else f'the line where {_name(catalog, condition.key)} is "{value}"'
        if isinstance(condition.column, LineOrder):
            return f"listed {'before' if condition.op == LT else 'after'} {named}"
        name = _name(catalog, condition.column)
        if condition.of is not None:     # "Start is after the Start of the line where ..."
            return f"{name} {(_DAYS_WORDS if condition.of == CELL_DAYS else _MOMENTS_WORDS)[condition.op]} the {name} of {named}"
        return f'{name} is {_COMPARE_WORDS[condition.op]} {_times_words(condition.factor)}the {name} of {named}'
    if isinstance(condition, IsBlank):
        return f"{_name(catalog, condition.column)} is {'filled' if condition.filled else 'blank'}"
    if isinstance(condition, IsNumber):
        return f"{_name(catalog, condition.column)} is a number"
    if isinstance(condition, InSection):
        if condition.years is not None:
            first, last = condition.year_bands[0], condition.year_bands[-1]
            return f"under a year from {first} to {last}" if first != last else f'under "{first}"'
        return f'directly under "{condition.text}"' if condition.direct else f'under "{condition.text}"'
    if condition.text:
        return f'on the line "{condition.text}"'
    return f"on the unlabelled {condition.role or 'printed'} line"


def _worked_words(catalog: Catalog, held: CompareDays | CompareFigure, *more: CompareDays | CompareFigure) -> str:
    """A figure worked out on a line, or the time between two of its dates, against a number: "Sales minus Target is above
    100", "Result #1 and Result #2 are at most 3 apart", "dropoff is more than 1 hour after pickup"; between two (``more``: the
    higher end): "dropoff is between 10 and 20 minutes after pickup", "Sales minus Target is above 50 and below 100". A time
    held below a number alone keeps the lines whose second date stands before the first too, and the one less the other
    those below zero: it says so where the table has such a line, "Delivered is fewer than 3 days after Promised (or before
    it)", "Gross minus Budget is below 20 (or negative)" (of a profit of less than 20 million, 2026-12-27). Two figures of a
    line held against each other, one of them worked out, say how they stand: "Revenue minus Costs is above Target"."""
    if not more and isinstance(held, CompareFigure) and held.stands is not None:
        one, other = held.measure.left, held.measure.right
        if one_over_another(one) and any(held.measure.powers):     # a share against a column written in percent
            return f"{_side_words(catalog, one.left)} as a percentage of {_side_words(catalog, one.right)} is {_COMPARE_WORDS[held.op]} {_measure_words(catalog, other)}"
        return f"{_measure_words(catalog, one)} is {_COMPARE_WORDS[held.op]} {_measure_words(catalog, other)}{IN_FULL if any(held.measure.powers) else ''}"
    ends, days = (held, *more), isinstance(held, CompareDays)
    under = held.apart if days else held.measure
    signed = (not more and held.op in (LT, LE) and held.number > 0 and (days or isinstance(under, RowArithmetic) and under.op == MINUS)
              and index_of(catalog.table(held.column.table)).reach(under)[0] < 0)     # it keeps lines on the other side of nothing too
    if days:
        unit = held.apart.unit if isinstance(held.apart, DaysBetween) else None
        numbers = [*(number_words(end.number) for end in ends[:-1]), said(ends[-1].number, unit or held.unit)]     # the unit once, after the last
    else:
        numbers = [_in_its_unit(catalog, held.measure, end.number, _figure_words(catalog, catalog.measure_times(held.measure), end.number)) for end in ends]
    either = isinstance(held.measure, Size)
    lines = days or either
    words = {**_LINES_WORDS, LT: "less than"} if days and unit is not None else _LINES_WORDS if lines else _COMPARE_WORDS
    amount = f"between {' and '.join(numbers)}" if [end.op for end in ends] == [GE, LE] else " and ".join(f"{words[end.op]} {number}" for end, number in zip(ends, numbers))
    if days and either:
        return f"{_name(catalog, held.other)} and {_name(catalog, held.column)} are {amount} apart"
    if days:
        return f"{_name(catalog, held.column)} is {amount} after {_name(catalog, held.other)}{' (or before it)' if signed else ''}"
    if lines:
        return f"{_name(catalog, held.column)} and {_name(catalog, held.other)}{_HOLDING_BOTH if getattr(held.worked, 'both', False) else ''} are {amount} apart"
    return f"{_measure_words(catalog, held.measure)} is {amount}{' (or negative)' if signed else ''}"


def _where_words(catalog: Catalog, where: tuple[Condition, ...]) -> str:
    """The conditions, all of which hold: an either among others in brackets, so its "or" reads inside it."""
    words = [f"({_condition_words(catalog, condition)})" if isinstance(condition, Either) and len(where) > 1 else _condition_words(catalog, condition) for condition in where]
    return " and ".join(words + _other_totals_words(catalog, where))


def rolled_words(catalog: Catalog, table_id: str, key: int, measure: Measure | None, where: tuple[Condition, ...], falls: bool = False) -> tuple[str, str]:
    """A column that holds what a tab's rows come to for each row of another they name under ``key``
    (engine/program/rolled.py): its name, "total of Amount in Expenses where Status is "Approved"", and what it is, as
    its sheet says it (Column.rolled). ``falls``: the other's rows are periods, in which the days of ``key`` fall."""
    child, kept = catalog.table(table_id), _where_words(catalog, where) if where else ""
    figure = "number" if measure is None else f"total of {_measure_words(catalog, measure)}"
    return (f"{'number of rows' if measure is None else figure} in {child.tab}" + (f" where {kept}" if kept else ""),
            f'the {figure} {"of" if measure is None else "over"} the rows of "{child.tab}" whose {child.column_name(key)} {"falls in it" if falls else "is its own"}' + (f", of those where {kept}" if kept else ""))


def _other_totals_words(catalog: Catalog, where: tuple[Condition, ...]) -> list[str]:
    """Under conditions that name one key column's total, the totals of the others that the lines leave out
    (CatalogTable.other_totals), as a condition says it, where such a line passes every condition named: "Organ is "All"
    and State is other than "All"". The line of all states is no state, and the reading says it is not counted."""
    stated = next((condition for condition in where if isinstance(condition, (Equals, OneOf)) and condition.stated), None)
    if stated is None:
        return []
    table = catalog.table(stated.column.table)
    left_out, index = table.all_mask & ~table.lines_read(where), index_of(table)
    for condition in where:
        left_out &= index.mask(condition)
    words = []
    for position, values in table.other_totals(where):     # a state's name and its code say one total: the first says it
        held = [value for value in values if left_out & table.condition_mask(Equals(Col(table.id, position), value))]
        if held:
            left_out &= ~table.total_masks[position]
            words.append(_condition_words(catalog, NotEquals(Col(table.id, position), held[0], tuple(held[1:]))))
    return words


def _joined(words: "list[str]") -> str:
    """Several things named one after another: "Math, Science and Art"."""
    return f"{', '.join(words[:-1])} and {words[-1]}" if len(words) > 1 else words[0]


def _span_words(table: CatalogTable, positions: tuple[int, ...], names: list[str]) -> str:
    """A set of more than three columns, told by its two ends: "Alabama to Texas" where it holds every column of its kind
    between them, and how many of those it holds where it leaves some out ("4 of the 7 columns ..."). Told by its ends
    alone, the five columns with "year" in their headers read as the nineteen they stand among, word for word as those
    nineteen added across do, and a right answer was warned as one whose words the question could not tell from another
    reading's ("did they lose members every single year from 2015 to 2024", 0.997; the generated sweep, 2026-12-25: 146
    of the 512 longer sets of its sheets leave columns out)."""
    numbers = index_of(table).number_columns
    counted = positions[0] in numbers
    between = sum((position in numbers) == counted for position in range(min(positions), max(positions) + 1))
    span = f"{names[0]} to {names[-1]}"
    return span if between <= len(positions) else f"{len(positions)} of the {between} columns {span}"


def _several_words(catalog: Catalog, columns: Sequence[Col]) -> str:
    """Several of a line's columns held to a limit, by their names, more than LIMITED_NAMED of them by their two ends."""
    names = [_name(catalog, column) for column in columns]
    return (f"{', '.join(names[:-1])} and {names[-1]}" if len(names) <= LIMITED_NAMED
            else _span_words(catalog.table(columns[0].table), tuple(column.position for column in columns), names))


def _measure_words(catalog: Catalog, measure: Measure) -> str:
    if isinstance(measure, Col):
        return _name(catalog, measure)
    if isinstance(measure, LineOrder):
        return "where the line stands"
    if isinstance(measure, Words):
        counted = "characters" if measure.characters else "items" if measure.column.position in catalog.table(measure.column.table).list_columns else "words"
        return f"the number of {counted} of {_name(catalog, measure.column)}"
    if isinstance(measure, DateOf):
        return _name(catalog, measure.column)
    if isinstance(measure, DaysBetween):     # "the average of the days from recorded_date to published_date", "of the minutes from pickup to dropoff"
        return f"the {measure.unit or DAYS} from {_name(catalog, measure.start)} to {_name(catalog, measure.end)}"
    if isinstance(measure, YearsBetween):     # "the average of the years from Built to Listed"
        start, end = measure_columns(measure)
        return f"the years from {_name(catalog, start)} to {_name(catalog, end)}"
    if isinstance(measure, InUnit):     # "the average of trip_distance in kilometres"
        return f"{_name(catalog, measure.column)} in {measure.unit}"
    if isinstance(measure, Size):
        if figures_apart(measure) is not None:     # one less the other, whichever is the higher: "the average of the gap between Result #1 and Result #2"
            return "the gap between " + " and ".join(_measure_words(catalog, figure) for figure in figures_apart(measure)) + (_HOLDING_BOTH if measure.measure.both else "")
        return f"the size of {_measure_words(catalog, measure.measure)}"
    if isinstance(measure, PercentOf):
        rate = _name(catalog, measure.rate)
        return f"{rate if rate.rstrip(' )').endswith('%') else f'{rate} %'} of {_side_words(catalog, measure.measure)}"
    if isinstance(measure, LineAmount):
        return _amount_words(catalog, measure)
    if isinstance(measure, Across):
        return " plus ".join(_name(catalog, column) for column in measure.columns) if len(measure.columns) <= 3 else f"{_columns_together(catalog, measure.columns)} added across"
    if isinstance(measure, AverageAcross):
        return f"the average {'of' if len(measure.columns) <= 3 else 'across'} {_columns_together(catalog, measure.columns)}"
    if is_a_share(measure) and not part_of_itself(measure):     # "Record #1 as a share of Record #1 plus Record #2"
        return f"{_measure_words(catalog, measure.left)} as a share of {_measure_words(catalog, measure.right)}"
    return f"{_side_words(catalog, measure.left)} {_OP_WORDS[measure.op]} {_side_words(catalog, measure.right)}{IN_FULL if any(measure.powers) else ''}{_HOLDING_BOTH if measure.both else ''}"


def _columns_together(catalog: Catalog, columns: tuple[Col, ...]) -> str:
    """Several columns of one table as the words of a figure of them all name them: each one of two or three, more by the
    first and the last of them (_span_words)."""
    names = [_name(catalog, column) for column in columns]
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) <= 3 else _span_words(catalog.table(columns[0].table), tuple(column.position for column in columns), names)


def _side_words(catalog: Catalog, side: Measure) -> str:
    """One side of a figure worked out on a line, in brackets where it is itself worked out in a step of its own: "(Hours
    times Rate) minus Deductions", "(Revenue minus Costs) over Revenue"; a rate's share says its two columns without."""
    return _in_brackets(side, _measure_words(catalog, side))


# two columns in two units of magnitude: "GDP (billion USD) over Population (millions) with both written out in full". Said as
# "in full" alone, the choice doubted three right percentages of eleven such answers ("What is Quill's net margin?"), and none so
IN_FULL = " with both written out in full"


def _own_figure(catalog: Catalog, program: Agg | Breakdown | Rank) -> str:
    """A figure in words, each group's own or one of several of the same lines, after its "the": the lines counted, the
    different values of a column they hold, an aggregate of a measure, or one total over another (names.RATIO): "total of
    (Revenue minus Costs) over the total of Revenue". On a table gathered from several tabs a thing or a month is one line,
    and its figure is that line's, no total of it."""
    if isinstance(program, (Breakdown, Rank)) and program.function in _OF_ONE_LINE and _groups_are_lines(catalog, program):
        return _measure_words(catalog, program.measure)
    if program.function == COUNT:
        return _count_words(program, catalog.table(program.table))
    if program.function == COUNT_DISTINCT:
        return f"{_AGG_WORDS[COUNT_DISTINCT]} {_name(catalog, program.measure)}"
    if program.function == RATIO:
        one, other = (_side_words(catalog, side) for side in (program.measure.left, program.measure.right))
        full = IN_FULL if any(program.measure.powers) else ""
        if held_by(program.measure) is not None:     # behind the name of the column that holds it: "Margin (total of Profit over total of Revenue)"
            return f"{header(catalog, held_by(program.measure))} (total of {one} over total of {other}{full})"
        return f"total of {one} over the total of {other}{full}"
    if isinstance(program.measure, AverageAcross) and program.function in CELL_AGGREGATES:     # "the highest average across Jan to Dec", and of a group's lines "the average across Jan to Dec"
        return f"{'' if program.function == AVG else f'{_AGG_WORDS[program.function]} '}{_measure_head(catalog, program.measure)}"
    return f"{_function_words(program)} of {_measure_words(catalog, program.measure)}"


_OF_ONE_LINE = frozenset({SUM, AVG, MIN, MAX, MEDIAN})     # what is the figure itself where it is of one line alone


def _groups_are_lines(catalog: Catalog, program: Breakdown | Rank) -> bool:
    """Whether each group a figure is of is one line of a table gathered from several tabs (Layout.tabs), what names the line."""
    layout = catalog.table(program.table).layout
    keys = program.groups if isinstance(program, Breakdown) else (program.key,) if program.entity == ENTITY_GROUP else ()
    return layout is not None and bool(layout.tabs) and [key.position for key in keys] == [0]


def _function_words(program: Agg | Breakdown | Rank) -> str:
    """An aggregate as it reads of its measure: a date column's lowest day is its earliest, its highest the latest."""
    return (_DAY_WORDS if isinstance(program.measure, DateOf) else _AGG_WORDS)[program.function]


def _aggregate_words(catalog: Catalog, figure: Agg, together: bool = False) -> str:
    """One figure of a group in words, the conditions it alone reads in brackets: "total of Amount (where Status is
    "Returned")"; ``together``, those of a share, which stand in it as they are."""
    words = _count_words(figure, catalog.table(figure.table)) if figure.function == COUNT else f"{_AGG_WORDS[figure.function]} of {_in_brackets(figure.measure, _measure_words(catalog, figure.measure))}"
    where = _where_words(catalog, figure.where)
    return words + ((f" where {where}" if together else f" (where {where})") if where else "")


def _in_brackets(measure: Measure, words: str) -> str:
    """A measure among other figures: one worked out of two in brackets ("the total of (Revenue minus Cost) over the total of Revenue")."""
    return f"({words})" if isinstance(measure, (RowArithmetic, Across, AverageAcross, LineAmount)) else words


def _group_calc_words(catalog: Catalog, held: GroupCalc, ranked: bool = False) -> str:
    """A figure worked out for each group in words, with no article before it, as "total of Revenue" is one aggregate
    ("the highest total of Revenue"): a group's share of the whole, or of its own lines or total that a condition keeps,
    its figure less or over another, the change between two as a share of the first. ``ranked``: groups stand by it, and
    a difference or a ratio is one figure ("the highest result of the highest of Age minus the lowest of Age")."""
    first, second = held.figures
    if change_sides(held.calc) is not None:
        return f"change from the {_aggregate_words(catalog, second)} to the {_aggregate_words(catalog, first)}, as a share of the first"
    alone = replace(first, where=())
    if held.whole and held.divides and alone == second:     # "share of the total of Revenue", "share of all lines that a condition keeps": the whole a figure of every kept line
        if first.where:
            return f"{_aggregate_words(catalog, first)} as a share of {'all lines' if first.function == COUNT else f'the {_aggregate_words(catalog, second)} on all lines'}"
        return f"share of {'all lines' if first.function == COUNT else f'the {_aggregate_words(catalog, second)} on all lines'}"
    if held.divides and not held.whole and alone == second and first.function in (COUNT, SUM):     # "share of its lines where Status is "Returned"", "share of its total of Amount where Status is "Returned""
        words = f"lines where {_where_words(catalog, first.where)}" if first.function == COUNT else _aggregate_words(catalog, first, together=True)
        return f"share of its {words}"
    return f"{'result of the ' if ranked else ''}{_aggregate_words(catalog, first)} {_OP_WORDS[held.calc.op]} the {_aggregate_words(catalog, second)}{' on all lines' if held.whole else ''}"


def _group_calc_head(catalog: Catalog, held: GroupCalc) -> str:
    """A figure worked out for each group as the Result heads its column: each figure as a column of its own is headed
    ("total Amount", "number of lines"), the lines it alone reads after it."""
    def head(figure: Agg) -> str:
        where = _where_words(catalog, figure.where)
        return (_count_words(figure, catalog.table(figure.table)) if figure.function == COUNT else f"{_AGG_WORDS[figure.function]} {_in_brackets(figure.measure, _measure_head(catalog, figure.measure))}") + (f" where {where}" if where else "")

    first, second = held.figures
    if change_sides(held.calc) is not None:
        return f"change from {head(second)} to {head(first)}"
    if held.divides and replace(first, where=()) == second:
        return f"share of {'lines' if first.function == COUNT else head(second)}" + (f" where {_where_words(catalog, first.where)}" if first.where else "")
    return f"{head(first)} {_OP_WORDS[held.calc.op]} {head(second)}{' on all lines' if held.whole else ''}"


def _amount_words(catalog: Catalog, measure: LineAmount) -> str:
    """What a line comes to, in its columns' names, as the formula it is: "Order Quantity times (Unit Price times (1 minus
    Discount Applied) minus Unit Cost)", a share in percent over 100."""
    amount = _name(catalog, measure.price)
    if measure.share is not None:
        share = _name(catalog, measure.share) + (" / 100" if measure.percent else "")
        amount = f"{amount} times {share}" if measure.amount == AMOUNT_SHARE else f"{amount} times (1 {_OP_WORDS[PLUS if measure.amount == AMOUNT_PLUS else MINUS]} {share})"
    if measure.cost is not None:
        amount = f"{amount} minus {_name(catalog, measure.cost)}"
        return amount if measure.units is None else f"{_name(catalog, measure.units)} times ({amount})"
    return amount if measure.units is None else f"{_name(catalog, measure.units)} times {amount}"


LIMITED_NAMED = 4         # the columns held to one limit that are each named, more being told by their two ends


def _apart(table: CatalogTable, catalog: Catalog, program: Program | tuple[Condition, ...]) -> str:
    """Which of its tab's tables a program reads, where neither the tab nor the columns it names say so: another table
    of the tab holds every one of them under the same name, as it does the none a count of lines names. Told by the
    table's title, else by its first and last header, else by its cells, the first no other of them has. "The number of
    lines on "Sheet1"" was said of 1,102 words and of the 3,707 beside them, and two answers that read alike are never
    decided (closed.choose_answer, 2026-12-25)."""
    tables = [other for other in catalog.tables if other.kind == KIND_TABLE and other.tab == table.tab]
    if len(tables) < 2 or table not in tables:
        return ""
    named = {fold(_name(catalog, column)) for column in columns_of(program) if column.table == table.id}
    others = [other for other in tables if other is not table and named <= {fold(column.name) for column in other.columns}]
    if not others:
        return ""

    def ways(told: CatalogTable) -> tuple[str, str, str]:
        columns = [column for column in told.columns if column.col > 0] or told.columns
        first, last = columns[0], columns[-1]
        return ("" if told.table.name == told.tab else told.table.name, first.name if first is last else f"{first.name} to {last.name}",
                f"{first.letter}{told.table.first_row}:{last.letter}{told.table.last_row}")
    return next((f" ({words})" for words, *theirs in zip(ways(table), *map(ways, others)) if words and words not in theirs), "")


def _in_tab(table: CatalogTable, catalog: Catalog, program: Program) -> str:
    """Where a program reads. A family merging several tabs reads all of them, and says so: named by its first tab
    alone it read as that one tab ("SI" for SI and FF together)."""
    tabs = table.sheets
    if not table.merges_tabs:
        return f'on "{table.tab}"{_apart(table, catalog, program)}'
    if len(tabs) <= FAMILY_TABS_NAMED:
        return "on " + " and ".join(f'"{tab}"' for tab in tabs) + " together"
    return f'on the {len(tabs)} tabs "{tabs[0]}" to "{tabs[-1]}" together'


def _line_word(table: CatalogTable) -> str:
    """What a line of a table is: a cell, of a sheet laid out by its cells (engine/sheet/arranged.py by_cell), where a line
    of the sheet stands on one for each. A count says which it counts: the cells of the French wines are their medals, not
    the wines (2026-12-25)."""
    return "cell" if table.first else "line"


def _count_words(program: Agg | Breakdown | Rank, table: CatalogTable) -> str:
    """What a figure of the lines themselves counts: how many, or the most in a row."""
    word = _line_word(table)
    return f"most {word}s in a row" if program.function == LONGEST_RUN else f"number of {word}s"


def _kept_words(program: Groups, catalog: Catalog) -> tuple[bool, str]:
    """How a group is kept, in words: (by its lines, "more than one line") or (by a figure, "a total of Amount above
    500", "a share of the total of Amount above 0.25"); a group is "on" the first and "with" the second."""
    op, number = program.bounds[0]
    word = _line_word(catalog.table(program.table))
    if program.kept == KEPT_STANDS:         # with every value of another column, or each of those the question names
        name = _name(catalog, program.measure)
        held = [f'"{_value_words(catalog, program.measure, value)}"' for value in program.stood_with.values] if program.stood_with else []
        return False, f"{'both ' if len(held) == 2 else 'each of '}{', '.join(held[:-1])} and {held[-1]} as {name}" if held else f"every different {name}"
    if program.kept == KEPT_AVERAGE:        # against the average group's, as an average over groups reads (group_average)
        figure = f"number of {word}s" if program.measure is None else f"total of {_name(catalog, program.measure)}"
        groups = f"different {_name(catalog, program.key)}" if program.grain is None else _keyed(catalog, program.key, program.grain)
        return False, f"a {figure} {_COMPARE_WORDS[op]} the average {figure} per {groups}"
    if number is None:      # against the measure's own average (KEPT_OVERALL), as "Age is above the average of Age" reads
        name = _name(catalog, program.measure)
        return False, f"an average of {name} {_COMPARE_WORDS[op]} the average of {name}"
    if program.share:
        return False, f"a share of the {f'number of {word}s' if program.function == COUNT else 'total of ' + _name(catalog, program.measure)} {_COMPARE_WORDS[op]} {number_text(number)}"
    if program.function == COUNT_DISTINCT:     # "more than one different Region", "at least 3 different Category"
        many = "more than one" if program.kept == KEPT_REPEATED else "only one" if program.kept == KEPT_SINGLE else f"{_LINES_WORDS[op]} {number_text(number)}"
        return False, f"{many} different {_name(catalog, program.measure)}"
    if program.function == COUNT:
        return True, f"more than one {word}" if program.kept == KEPT_REPEATED else f"exactly one {word}" if program.kept == KEPT_SINGLE else f"{_LINES_WORDS[op]} {number_text(number)} {word}{'' if number == 1 else 's'}"
    if not isinstance(program.measure, Col):     # the time between two dates, or a figure worked out from two columns
        name, held = _measure_words(catalog, program.measure), [_in_its_unit(catalog, program.measure, number, number_text(number)) for _op, number in program.bounds]
    else:
        name, held = _name(catalog, program.measure), [_held_words(catalog, program.measure, number, program.stated) for _op, number in program.bounds]
    kept = " and ".join(f"{_COMPARE_WORDS[op]} {number}" for (op, _number), number in zip(program.bounds, held))
    if program.function == AVG and isinstance(program.measure, AverageAcross):     # "an average across Test 1 to Test 4 above 60"
        return False, f"an {_measure_head(catalog, program.measure)} {kept}"
    return False, f"{'a total' if program.function == SUM else 'an average'} of {name} {kept}"


def _check_words(program: Check, catalog: Catalog) -> str:
    if program.quantifier in (ANY, NO) and isinstance(program.left, Groups):     # some group, or none, kept by its own figure
        groups = program.left
        lines, kept = _kept_words(groups, catalog)
        one = next((condition for condition in groups.where if isinstance(condition, Equals) and condition.column == groups.key), None)     # the one group asked of
        table = catalog.table(groups.table)
        if one is not None and groups.stood_with is None:     # it stands with every value of another: said of those, "Ann has every different Day" was read as no answer to "does Ann work every day" (made-up rota, 2026-12-25)
            among = tuple(condition for condition in groups.where if columns_of(condition) == {groups.measure})
            held = _where_words(catalog, (one, *(condition for condition in groups.where if condition not in (one, *among))))
            return f"whether every different {_name(catalog, groups.measure)} {_in_tab(table, catalog, program)}" + (f" where {_where_words(catalog, among)}" if among else "") + f" has a {_line_word(table)} where {held}"
        where = _where_words(catalog, tuple(condition for condition in groups.where if condition not in (groups.stood_with, one)))
        which = f"{'any' if program.quantifier == ANY else 'no'} {_keyed(catalog, groups.key, groups.grain)}" if one is None else f'{_name(catalog, groups.key)} "{_value_words(catalog, groups.key, one.value)}"'
        return (f"whether {which} {_in_tab(table, catalog, program)} {'is on' if lines else 'has'} {kept}"
                + (f", among the lines where {where}" if where else ""))
    if program.quantifier in (ANY, NO, EVERY):
        table = catalog.table(program.left.table)
        place, word = _in_tab(table, catalog, program), _line_word(table)
        if program.quantifier == EVERY and program.right is None:     # none of them absent from the table that holds their key
            absent = program.left.absent
            base, extra = _where_words(catalog, program.left.where), _where_words(catalog, absent.where)
            other = "" if absent.by.table == program.left.table else f" {_in_tab(catalog.table(absent.by.table), catalog, program)}"
            held = "" if absent.by == absent.key else f" in {_name(catalog, absent.by)}"
            return (f"whether every {word} {place}" + (f" where {base}" if base else "") + f" has a line{other} that holds its {_name(catalog, absent.key)}{held}"
                    + (f" where {extra}" if extra else ""))
        if program.quantifier == EVERY:
            base = _where_words(catalog, program.right.where)
            extra = _where_words(catalog, tuple(c for c in program.left.where if c not in program.right.where))
            return f"whether every {word} {place}" + (f" where {base}" if base else "") + f" also has {extra}"
        if program.left.function != COUNT:     # some, or none, of a figure: its total over the kept lines against zero
            return f"whether {read_as(program.left, catalog)} is {'above 0' if program.quantifier == ANY else '0'}"
        return f"whether there is {'any' if program.quantifier == ANY else 'no'} {word} {place}{_lines_words(program.left, catalog, whose=True)}"
    if program.quantifier == SAME:
        return f"whether {read_as(program.left, catalog)} is also {read_as(program.right, catalog)}"
    if program.quantifier == IS and program.text is not None:
        return f'whether {read_as(program.left, catalog)} is {"not " if program.op == NE else ""}"{program.text}"'
    other = (read_as(program.right, catalog) if program.number is None
             else _in_its_unit(catalog, program.left, program.number, _figure_words(catalog, catalog.figure_times(program.left), program.number)) if program.stated is None
             else _held_words(catalog, program.left.measure, program.number, program.stated))
    if program.said is not None:
        return f"'{program.said[0]}' if {read_as(program.left, catalog)} is {_VERDICT_WORDS[GT]} {other}, '{program.said[1]}' if {_VERDICT_WORDS[LT]}"
    return f"whether {read_as(program.left, catalog)} is {_VERDICT_WORDS[program.op]} {other}"


def _shown_words(program: Show | Rank, catalog: Catalog) -> tuple[str, ...]:
    """Each column a program shows, by its name, one said as a part of its day by that part of it: "year of Released", and
    of a list of them "years of Released"."""
    alone = isinstance(program, Show) and program.listing and len(program.shown) == 1
    return tuple(_keyed(catalog, column, part, many=alone) for column, part in shown_as(program))


def _times_said(program: Show) -> str:
    """What sets a list of a column's moments apart from the list of its days, which its columns' names do not."""
    return ", each with its time of day," if program.timed else ""


_OWN_DAY = {OWN_FIRST: "first", OWN_LAST: "last"}


def _lines_words(program: Show | Agg, catalog: Catalog, *, whose: bool = False) -> str:
    """The lines a listing or a figure reads: the conditions they are kept by, then whose key no line holds; of a thing kept
    by its own first or last day (language.own_day), which period that day falls in: "where Region is "North", and whose
    first Ordered on falls in 2025". ``whose``: the words before name no thing, so that day is said to be a thing's:
    whether any line's "Customer's first Ordered on" falls there and whether its Region's does are two questions, which
    read alike."""
    held = own_day(program)
    if held is None:
        where = _where_words(catalog, program.where)
        return (f" where {where}" if where else "") + _absent_words(program, catalog)
    end, days = held
    where, name = _where_words(catalog, tuple(condition for condition in program.where if condition != days)), _name(catalog, days.column)
    thing = f"{_name(catalog, program.absent.key)}'s " if whose else ""
    return (f" where {where}, and" if where else "") + f" whose {thing}{_OWN_DAY[end]} {name}{_condition_words(catalog, days).removeprefix(name)}"


def _absent_words(program: Show | Agg, catalog: Catalog) -> str:
    """A listing's or a figure's absence: whose key no line holds, on its own table or in the column of another that
    holds it; after the conditions the program keeps its own lines by, apart from them."""
    absent = program.absent
    if absent is None:
        return ""
    other = "" if absent.by.table == program.table else f" {_in_tab(catalog.table(absent.by.table), catalog, program)}"
    held = "" if absent.by == absent.key else f" in {_name(catalog, absent.by)}"
    where = _where_words(catalog, absent.where)
    return f"{', and' if program.where else ''} whose {_name(catalog, absent.key)} no line{other} holds{held}" + (f" where {where}" if where else "")


def absent_lines(program: Show | Agg, catalog: Catalog, kept: list[int]) -> list[int]:
    """The kept lines a listing's or a figure's absence keeps: a filled key no data line of its table holding the
    conditions holds, as the query reads it (NOT IN over the folded keys)."""
    absent = program.absent
    if absent is None:
        return kept
    other = catalog.table(absent.by.table)
    index = index_of(other)
    mask = other.data_mask
    for condition in absent.where:
        mask &= index.mask(condition)
    held = {other.folds[absent.by.position][i] for i in range(len(other.lines)) if mask >> i & 1} - {None}
    keys = catalog.table(program.table).folds[absent.key.position]
    return [i for i in kept if keys[i] is not None and keys[i] not in held]


def in_header_words(program: Program, catalog: Catalog) -> str:
    """The program's read-as line in the sheet's own header words: a column the compiler named apart from an earlier
    one of the same header by its sheet letter ("Amount [C]", engine/sheet/compiler.py) by that header alone. Two
    readings that differ only in which of two same-headed columns they read then read alike, as a question naming the
    header reads them (closed.choose_answer asks it back)."""
    from engine.program.language import tables_of
    line = read_as(program, catalog)
    for table_id in tables_of(program):
        for column in catalog.table(table_id).table.columns:
            words = " ".join(column.path)
            if words and column.letter and column.name == f"{words} [{column.letter}]":
                line = line.replace(column.name, words)
    return line


def _size_told(program: Breakdown | Rank, catalog: Catalog) -> str:
    """The size a list's figures are told in (Rank.power), and which of them where it is not said of all (units.sized_figures):
    ", in thousands"; ", the total of Revenue in thousands"."""
    said, size = sized_figures(program, catalog), STATED_SIZES[program.power]
    if all(said):
        return f", in {size}"
    words = [_AGG_WORDS[function] for function, _measure in program.figures] if program.by_column else [_own_figure(catalog, part) for part in one_by_one(program)]
    return f", {_joined([f'the {word}' for word, one in zip(words, said) if one])} in {size}"


def read_as(program: Program, catalog: Catalog) -> str:
    """The program in the sheet's own words."""
    if things := dict.fromkeys(_name(catalog, figure.once) for figure in figures_once(program)):     # "the average of Name → Pay on "Leave" where Days is above 5, each Name counted once"
        return f"{read_as(read_again(program), catalog)}, {' and '.join(f'each {name}' for name in things)} counted once"
    if isinstance(program, Check):
        return _check_words(program, catalog)
    if isinstance(program, Stated):
        unit = f", in {STATED_SIZES[program.power]}" if program.power else ", in percent" if program.per == IN_PERCENT else f", per {program.per:,}" if program.per is not None else f", in {program.time}" if program.time is not None else ""
        rounded = "" if program.places is None else ", rounded to a whole number" if program.places == 0 else f", rounded to the nearest {_POWER_WORDS[-program.places]}" if program.places < 0 else f", rounded to {program.places} decimal place{'s' if program.places != 1 else ''}"
        return f"{read_as(program.figure, catalog)}{unit}{rounded}"
    if isinstance(program, (Breakdown, Rank)) and program.power:
        return f"{read_as(replace(program, power=0, written=0), catalog)}{_size_told(program, catalog)}"
    if (day := end_of_days(program)) is not None:     # "the year of the earliest of Released on "Albums""
        return f"the {grouped_name(read_as(day, catalog), program.parts[0])}"
    if isinstance(program, Calc):
        change, key = change_sides(program), group_average(program)
        if change is not None:     # new less old, over old: "the change from A to B, as a share of the first"
            return f"the change from {read_as(change[1], catalog)} to {read_as(change[0], catalog)}, as a share of the first"
        if key is not None and program.right.grain is not None:      # a date key's years, months or weeks: only where the lines counted are all that hold a day
            filled = program.left.where[-1]
            key = key if isinstance(filled, IsBlank) or catalog.table(program.left.table).own_days(key.position) == (filled.span.start, filled.span.end) else None
        if key is not None:        # each group's lines or total, over the number of groups
            table = catalog.table(program.left.table)
            where = _where_words(catalog, program.right.where)
            figure = (_count_words(program.left, table) if program.left.function == COUNT else f"{_AGG_WORDS[COUNT_DISTINCT]} {_name(catalog, program.left.also)}" if program.left.function == COUNT_DISTINCT
                      else f"total of {_measure_words(catalog, program.left.measure)}")
            groups = f"different {_name(catalog, key)}" if program.right.grain is None else _keyed(catalog, key, program.right.grain)
            return f"the average {figure} per {groups} {_in_tab(table, catalog, program)}" + (f" where {where}" if where else "")
        weighted = weighted_average(program)
        if weighted is not None:   # "the average of Age weighted by RestingBP": the kept lines are the product's
            where = _where_words(catalog, program.left.where)
            return (f"the average of {_measure_words(catalog, weighted[0])} weighted by {_measure_words(catalog, weighted[1])} {_in_tab(catalog.table(program.left.table), catalog, program)}"
                    + (f" where {where}" if where else ""))
        gap = group_gap(program)
        if gap is not None:        # "the highest average of Tmin for each Season on "Climate", minus the lowest": one ranking's two ends
            where = _where_words(catalog, gap.where)
            figure = _own_figure(catalog, gap)
            return f"the highest {figure} for each {_keyed(catalog, gap.key, gap.grain)} {_in_tab(catalog.table(gap.table), catalog, program)}" + (f" where {where}" if where else "") + f", {_OP_WORDS[program.op]} the lowest"
        if rows_apart(program):     # "the number of days from Date where Race is "Elm Vale" to Date where Race is "Stow Bank" on "Races""
            name, table = _name(catalog, program.left.measure.column), catalog.table(program.left.table)
            first, last = (f"{name} where {_where_words(catalog, side.where)}" for side in (program.right, program.left))
            sentence = f"the number of {program.unit or DAYS} from {first} to {last} {_in_tab(table, catalog, program.left)}"
        elif day_spread(program):     # day less day: "the number of days from the earliest of Day ... to the latest of Day ...", "the number of hours from ..."
            sentence = f"the number of {program.unit or DAYS} from {read_as(program.right, catalog)} to {read_as(program.left, catalog)}"
        else:
            sentence = f"{read_as(program.left, catalog)}, {_OP_WORDS[program.op]} {read_as(program.right, catalog)}{',' + IN_FULL if any(program.powers) else ''}"
        return f"the size of ({sentence})" if program.magnitude else sentence
    table = catalog.table(program.table)
    place, word = _in_tab(table, catalog, program), _line_word(table)
    if isinstance(program, Groups):
        where = _where_words(catalog, tuple(condition for condition in program.where if condition != program.stood_with))
        lines, kept = _kept_words(program, catalog)
        key = _keyed(catalog, program.key, program.grain, many=True)
        head = f"the different {key if program.named is None else _with_its_name(catalog, program.key, program.named)}" if program.listing else f"the number of different {key}"
        return f"{head} {place}, each {'on' if lines else 'with'} {kept}" + (f", among the lines where {where}" if where else "")
    if isinstance(program, Rank) and program.place is not None:
        where = _where_words(catalog, program.where)
        first = "highest" if program.direction == HIGHEST else "lowest"
        named = f'"{_value_words(catalog, program.place.column, program.place.value)}"'
        among = _ranked_among(program, table)
        if program.entity == ENTITY_GROUP:
            by = _own_figure(catalog, program)
            return f"the rank of {named} among the {among} different {_keyed(catalog, program.key, program.grain, many=True)} {place} by {by}, the {first} first" + (f", among the lines where {where}" if where else "")
        return (f"the rank of the line where {_name(catalog, program.place.column)} is {named} among the {among} line{'s' if among != 1 else ''} {place} by {_measure_words(catalog, program.measure)}, the {first} first"
                + (f", among the lines where {where}" if where else ""))
    if table.kind == KIND_SAID:
        return _said_words(program, table)
    if isinstance(program, Show):
        shown = ", ".join(_shown_words(program, catalog))
        where = _where_words(catalog, program.where)
        if program.every:     # the wording the readers' ask-back used ("every column of subscriptions")
            return f"every column of {table.tab or table.id}{_apart(table, catalog, program.where)}, line by line" + (f" where {where}" if where else "") + _listing_order(program, catalog)
        if program.listing and len(program.shown) > 1:
            pairs = " and ".join(_shown_words(program, catalog))
            return f"the different combinations of {pairs}{_times_said(program)} {place}" + _lines_words(program, catalog) + _listing_order(program, catalog)
        if program.listing:
            return f"the different {shown}{_times_said(program)} {place}" + _lines_words(program, catalog) + _listing_order(program, catalog)
        if program.magnitude:
            shown = f"the size of {shown}"
        if program.step is not None:
            return f"{shown} {place} on the line {program.step} the line where {where}"
        return f"{shown} {place} where {where}"
    if isinstance(program, Breakdown):
        where = _where_words(catalog, program.where)
        if program.by_column:     # "the average of each of Math, Science and Art": one row a column
            columns = [_name(catalog, column) for column in program.measure.columns]
            span = _span_words(table, tuple(column.position for column in program.measure.columns), columns) if len(columns) > 6 else _joined(columns)
            head = _joined([f"the {_AGG_WORDS[function]}" for function, _measure in program.figures]) if program.bounds is None else (
                f"the {_count_words(program, table)} with a number {_COMPARE_WORDS[program.bounds[0]]} {_number_words(catalog, program.measure.columns[0], program.bounds[1])}")
            return f"{head} {'of' if program.bounds is None else 'in'} each of {span} {place}" + (f" where {where}" if where else "")
        each = " and ".join(_keyed(catalog, column, grain) for column, grain in zip(program.groups, program.grains))
        if program.function == GROUP_CALC:     # "for each Region on "Orders", the share of its lines where Status is "Returned""
            return f"for each {each} {place}, the {_group_calc_words(catalog, program.measure)}" + (f", among the lines where {where}" if where else "")
        head = _joined([f"the {_own_figure(catalog, part)}" for part in one_by_one(program) or (program,)])
        if not program.groups:     # several figures of the same lines, on one row
            return f"{head} {place}" + (f" where {where}" if where else "")
        if len(program.groups) == 2 and catalog.names_key(*program.groups):
            each = _with_its_name(catalog, *program.groups)
        return f"{head} for each {each} {place}" + (f" where {where}" if where else "")
    if isinstance(program, Agg) and program.function == COLUMN_COUNT:     # "the number of columns of "Heart"": the sheet itself, no line
        return f'the {_AGG_WORDS[COLUMN_COUNT]} of "{table.tab}"{_apart(table, catalog, program)}'
    if isinstance(program, Agg):
        where = _where_words(catalog, program.where)
        if program.taken is not None and program.taken.by_column:     # the lines holding another column's highest or lowest values, of those the conditions keep
            return (f"the {_own_figure(catalog, program)} of the {program.taken.count} lines with the "
                    f"{_order_words(table, program.taken)} {_name(catalog, program.taken.by)} {place}" + (f" where {where}" if where else "")
                    + _lone_figure(program, table) + _units_added(program, table, catalog))
        if program.taken is not None and program.taken.by_number:     # the lines holding the measure's highest or lowest numbers, of those the conditions keep
            return (f"the {_AGG_WORDS[program.function]} of the {program.taken.count} {program.taken.end} {_measure_words(catalog, program.measure)} {place}" + (f" where {where}" if where else "")
                    + _lone_figure(program, table) + _units_added(program, table, catalog))
        if program.taken is not None:     # lines taken by place: the first or last of those the conditions keep; a count's, of the table's
            lines = f"the {program.taken.end} {program.taken.count} {word}s"
            if program.function == COUNT:
                return f"the number of {lines} {place} where {where}"
            return f"the {_own_figure(catalog, program)} of {lines} {place}" + (f" where {where}" if where else "") + _lone_figure(program, table) + _units_added(program, table, catalog)
        if program.function in (COUNT, LONGEST_RUN):
            head = f"the {_count_words(program, table)} {place}"
        elif program.function == COUNT_DISTINCT:
            head = f"the number of different {_counted_different(program, catalog)} {place}"
        elif program.cells:     # cell by cell: said apart from the same columns added across each line
            head = f"the {_AGG_WORDS[program.function]} of the cells in {_columns_together(catalog, program.measure.columns)} {place}"
        elif program.function in CELL_AGGREGATES and isinstance(program.measure, Across):     # each line's sum one number: said so, as cell by cell it is another figure
            head = f"the {_AGG_WORDS[program.function]} per line of {_measure_words(catalog, program.measure)} {place}"
        elif program.function == PERCENTILE:      # "the 90th percentile of Age"
            head = f"the {ordinal(program.level)} {_AGG_WORDS[PERCENTILE]} of {_measure_words(catalog, program.measure)} {place}"
        elif program.function == CORRELATION:     # "the correlation of Age and Fare"
            head = f"the {_AGG_WORDS[CORRELATION]} of {_counted_columns(program, catalog)} {place}"
        else:
            head = f"the {_own_figure(catalog, program)} {place}"
        if program.magnitude:
            head = f"the size of {head}"
        return head + _lines_words(program, catalog) + _summary_clause(program, table) + _lone_figure(program, table) + _units_added(program, table, catalog)
    way = "highest" if program.direction == HIGHEST else "lowest"
    if program.nth > 1:     # the place asked: "the 2nd highest", "the 3rd most lines"
        way = f"{ordinal(program.nth)} {way}"
    where = _where_words(catalog, program.where)
    tail = f" where {where}" if where else ""
    if program.each is not None:     # the ranking of each group: "for each Department on "Staff", Employee of the line with the highest Salary, among the lines where ..."
        ranking = read_as(replace(program, each=None, each_grain=None, apart=False, where=()), catalog).replace(f" {place}", "", 1)
        return f"for each {_keyed(catalog, program.each, program.each_grain)} {place}, {ranking}" + (f", among the lines where {where}" if where else "")
    if program.entity == ENTITY_LINE and not program.shown:
        return f"the {program.count} {way} of {_measure_words(catalog, program.measure)} {place}{tail}"
    if program.values:     # the column's own number at a place below the top: "the 2nd highest of the different Age"
        return f"the {way} of the different {_measure_words(catalog, program.measure)} {place}{tail}"
    if program.entity == ENTITY_LINE and isinstance(program.measure, LineOrder):     # the first or the last lines as the sheet lists them
        end = "first" if program.direction != HIGHEST else "last"
        shown = ", ".join(_shown_words(program, catalog))
        lines = f"the {end} {program.count} lines" if program.count > 1 else f"the {end} line"
        if program.nth > 1:     # "the 2nd line", "the 2nd line from the end"
            lines = f"the {ordinal(program.nth)} line" + (" from the end" if program.direction == HIGHEST else "")
        return f"{shown} of {lines} {place}{tail}"
    if program.every:     # the whole ranking: what stands in order, by what, and which end stands first
        first = f"the {(_FIRST_DAY if isinstance(program.measure, DateOf) else _FIRST)[program.direction]} first"
        if program.entity == ENTITY_LINE:
            shown = ", ".join(_shown_words(program, catalog))
            return f"{shown} of every line {place}{tail}, by {_measure_words(catalog, program.measure).removeprefix('the ')}, {first}{_tie_words(program, catalog)}"
        if program.entity == ENTITY_PEER:
            names = [table.columns[position].name for position in program.peers]
            span = _span_words(table, program.peers, names) if len(names) > 3 else ", ".join(names)
            return f"each of {span} {place}{tail}, {first}{' by size' if program.by_size else ''}"
        keyed = _keyed(catalog, program.key, program.grain)
        keyed = f"item of {keyed}" if program.items else f"pair of {keyed} and {_keyed(catalog, program.also, program.second)}" if program.also is not None else keyed
        if program.kept is not None:
            lines, kept = _kept_words(program.kept, catalog)
            tail = f" {'on' if lines else 'with'} {kept}" + (f", among the lines where {where}" if where else "")
        by = "how often it is listed, the most first" if program.items and program.direction == HIGHEST else "how often it is listed, the fewest first" if program.items \
            else f"its {_count_words(program, table)}, the {'most' if program.direction == HIGHEST else 'fewest'} first" if program.function == COUNT \
            else f"its {_group_calc_words(catalog, program.measure, ranked=True) if program.function == GROUP_CALC else _own_figure(catalog, program)}, {first}"
        return f"every {keyed} {place}{tail}, by {by}{' by size' if program.by_size else ''}{_tie_words(program, catalog)}"
    if program.entity == ENTITY_LINE:
        shown = ", ".join(_shown_words(program, catalog))
        lines = f"the {program.count} lines" if program.count > 1 else "the lines" if program.ends else "the line"
        measure = _measure_words(catalog, program.measure)
        if isinstance(program.measure, (Words, Size)) or worked_out(program.measure):     # "with the highest number of characters of Name", "size of Amount", "gap between Result #1 and Result #2"
            measure = measure.removeprefix("the ")
        elif isinstance(program.measure, (DaysBetween, YearsBetween)):     # "with the highest number of years from Built to Listed", "with the highest number of hours from pickup to dropoff"
            measure = f"number of {measure.removeprefix('the ')}"
        return f"{shown} of {lines} with the {way}{_AND_LOWEST if program.ends else ''} {measure} {place}{tail}{_tie_words(program, catalog)}"
    if program.entity == ENTITY_GROUP and program.items:     # each item of the lists a group, counted as often as listed
        nth = f"{ordinal(program.nth)} " if program.nth > 1 else ""
        often = f"{nth}most often" if program.direction == HIGHEST else f"{nth}least often"
        which = f"the {program.count} items of {_name(catalog, program.key)}" if program.count > 1 else f"the item of {_name(catalog, program.key)}"
        if program.figure:     # the top item's count the answer
            return f"how often {which} listed {often} is listed {place}{tail}{_tie_words(program, catalog)}"
        return f"{which} listed {often} {place}{tail}{_tie_words(program, catalog)}"
    if program.entity == ENTITY_GROUP:
        nth = f"{ordinal(program.nth)} " if program.nth > 1 else ""
        what = ("" if program.function == GROUP_CALC else f"the most and with the fewest {word}s" if program.function == COUNT and program.ends else f"the {nth}most {word}s" if program.function == COUNT and program.direction == HIGHEST
                else f"the {nth}fewest {word}s" if program.function == COUNT else f"the {way}{_AND_LOWEST if program.ends else ''} {_own_figure(catalog, program)}")
        own = (_DAY_WORDS if isinstance(program.measure, DateOf) else _AGG_WORDS).get(program.function) if program.function in (MIN, MAX) and not (program.ends or program.by_size or program.figure) else None
        said = "with"
        if own is not None:     # by its own highest or lowest: "the Rep with the highest Amount", "the Rep whose lowest Amount is the highest"; "the highest highest of Amount" was said
            end = (_FIRST_DAY if isinstance(program.measure, DateOf) else _FIRST)[program.direction]
            if (program.function == MAX) == (program.direction == HIGHEST):
                what = f"the {nth}{end} {_measure_words(catalog, program.measure)}"
            else:
                said, what = "whose", f"{own} {_measure_words(catalog, program.measure)} is the {nth}{end}"
        if program.by_size:
            what += " by size"
        keyed = _keyed(catalog, program.key, program.grain)
        which = f"the {program.count} values of the {keyed}" if program.count > 1 and program.grain is not None else f"the {program.count} values of {keyed}" if program.count > 1 else f"the values of {'the ' if program.grain is not None else ''}{keyed}" if program.ends else f"the {keyed}"
        if program.also is not None:     # "the pair of Sex and ChestPainType with the most lines"
            pair = f"{keyed} and {_keyed(catalog, program.also, program.second)}"
            which = f"the {program.count} pairs of {pair}" if program.count > 1 else f"the pair of {pair}"
            if catalog.names_key(program.key, program.also):
                which = f"the {program.count} values of {keyed}, with {_its_name(catalog, program.also)}," if program.count > 1 else f"the {_with_its_name(catalog, program.key, program.also)}"
        if program.count > 1 and worked_group(program.grain) and program.also is None:     # "the 2 quarters of Date with the most lines", "the 4 ranges of Age (0-18, 18-30, 30-50, 50+)"
            which = f"the {program.count} {_keyed(catalog, program.key, program.grain, many=True)}"
        if program.function == GROUP_CALC:     # "the Region on "Orders" with the highest share of its lines where Status is "Returned""
            among = f", among the lines where {where}" if where else ""
            figure = f"the {way} {_group_calc_words(catalog, program.measure, ranked=True)}{' by size' if program.by_size else ''}"
            if program.figure:
                return f"{figure}, of the different {_keyed(catalog, program.key, program.grain, many=True)} {place}{among}{_tie_words(program, catalog)}"
            return f"{which} {place} with {figure}{among}{_tie_words(program, catalog)}"
        if program.kept is not None:      # of the groups a figure of their own keeps: "the Cuisine with the highest average of Review on "Sheet1", of those on at least 100 lines"
            lines, kept = _kept_words(program.kept, catalog)
            tail = f", of those {'on' if lines else 'with'} {kept}" + (f", among the lines where {where}" if where else "")
        if program.figure:     # the top group's figure the answer: "the number of lines of the release_year with the most lines"
            return f"the {_own_figure(catalog, program)} of {which} with {what} {place}{tail}{_tie_words(program, catalog)}"
        return f"{which} {said} {what} {place}{tail}{_tie_words(program, catalog)}"
    if program.blanks:     # each of the sheet's own columns, by its blank cells over the data lines
        return f'which of the columns of "{table.tab}" holds the most {BLANK_CELLS}'
    names = [table.columns[position].name for position in program.peers]
    span = _span_words(table, program.peers, names) if len(names) > 3 else ", ".join(names)
    if program.mark is not None:     # the fewest named as such: called "the most" too, it read like the most and neither was decided (made-up skills matrix, 2026-12-25)
        return f'which of {span} holds the {"most" if program.direction == HIGHEST else "fewest"} "{program.mark}" {place}{tail}'
    if program.ends:
        return f"which of {span} are {way} and which lowest {place}{tail}"
    if program.count > 1:
        return f"which {program.count} of {span} are {way}{' by size' if program.by_size else ''} {place}{tail}"
    return f"which of {span} is {way}{' by size' if program.by_size else ''} {place}{tail}"


_AND_LOWEST = " and with the lowest"     # both ends of a ranking (Rank.ends): "the values of Region with the highest and with the lowest total of Revenue"
_FIRST = {HIGHEST: "highest", LOWEST: "lowest"}
_FIRST_DAY = {HIGHEST: "latest", LOWEST: "earliest"}


def _listing_order(program: Show, catalog: Catalog) -> str:
    """The order a listing stands in where the question asks for one (Show.order), else nothing."""
    if program.order is None:
        return ""
    column = program.by or program.shown[0]
    kind = catalog.table(column.table).own_kind(column.position)
    words = {A_NUMBER: f"the {_FIRST[program.order]} first", A_DATE: f"the {_FIRST_DAY[program.order]} first", A_NAME: "A to Z" if program.order == LOWEST else "Z to A"}[kind]
    return f", by {_name(catalog, column)}, {words}" if program.by is not None or len(program.shown) > 1 else f", {words}"


def _said_words(program: Show, table: CatalogTable) -> str:
    """What a title or a note states, where it stands and what carries its sign: 'what the note at A18 on "2006" states of
    "Growing stock \\3": 5.0, in "Includes only trees 5.0-inches in diameter or larger at 4 1/2 feet above the ground."';
    or what it is said of: 'what the note at A17 on "2006" speaks of: Fuelwood \\2, in "Downed and dead wood ..."'."""
    line = _read_line(program, table, kept_lines(program, table, index_of(table)))
    words, thing, of = (table.texts[position][line] for position in (SAID, STATES, SAID_OF))
    says = "speaks of" if thing and thing == of else f'states of "{of}"' if of else "states"
    return f'what the {table.lines[line].role} at {_cell_address(table, line, SAID)} on "{table.tab}" {says}: ' + (f'{thing}, in "{words}"' if thing else f'"{words}"')


def _tie_words(program: Rank, catalog: Catalog) -> str:
    """How a ranking breaks its ties where the question states an order for them (Rank.tie), else nothing."""
    if program.tie is None:
        return ""
    column = program.shown[0] if program.entity == ENTITY_LINE else program.key
    return f", ties broken by {_name(catalog, column)} in {'ascending' if program.tie == TIE_UP else 'descending'} order"


def _measure_head(catalog: Catalog, measure: Measure) -> str:
    """A measure as the Result heads its column: its words with no article before them ("average minutes from Start to
    End", never "average the minutes ..."), a column by its own name."""
    words = _measure_words(catalog, measure)
    return words if isinstance(measure, (Col, DateOf)) else words.removeprefix("the ")


def _figure_name(program: Agg | Breakdown | Rank, catalog: Catalog) -> str:
    if isinstance(program, Rank) and program.items:     # an item's count is how often the lists hold it, not its lines
        return "times listed"
    if program.function == COLUMN_COUNT:     # the sheet's own columns, counted: no measure
        return _AGG_WORDS[COLUMN_COUNT]
    if program.function == GROUP_CALC:
        return _group_calc_head(catalog, program.measure)
    if program.function in (COUNT, LONGEST_RUN):
        return _count_words(program, catalog.table(program.table))
    if program.function == COUNT_DISTINCT:
        return f"{_AGG_WORDS[COUNT_DISTINCT]} {_counted_different(program, catalog) if isinstance(program, Agg) else _name(catalog, program.measure)}"
    if program.function == PERCENTILE:      # "90th percentile Age"
        return f"{ordinal(program.level)} {_AGG_WORDS[PERCENTILE]} {_measure_head(catalog, program.measure)}"
    if program.function == CORRELATION:     # "correlation Age and Fare"
        return f"{_AGG_WORDS[CORRELATION]} {_counted_columns(program, catalog)}"
    if program.function == RATIO or program.function == AVG and isinstance(program.measure, AverageAcross):     # "(Revenue minus Costs) over Revenue", of each group or of all the lines together; "average across Jan to Dec"
        return header(catalog, held_by(program.measure)) if held_by(program.measure) is not None else _measure_head(catalog, program.measure)     # the sheet's own name for it where a column holds it
    if isinstance(program, Agg) and program.cells:     # "average cell in Jan to Dec": not those columns added across
        return f"{_AGG_WORDS[program.function]} cell in {_columns_together(catalog, program.measure.columns)}"
    return f"{_function_words(program)} {_measure_head(catalog, program.measure)}"


def _counted_different(program: Agg, catalog: Catalog) -> str:
    """What a distinct count counts of its column: its cells, or a list's items, the pairs it makes with another column,
    a date's years or months, the groups of it no column lists ("quarters of Date")."""
    if program.grain is not None:
        return _keyed(catalog, program.measure, program.grain, many=True)
    return f"{'items of ' if program.items else 'pairs of ' if program.also is not None else ''}{_counted_columns(program, catalog)}"


def _counted_columns(program: Agg | Breakdown, catalog: Catalog) -> str:
    """The column a distinct count reads, or the two whose pairs it counts ("Sex and ChestPainType"); the two a
    correlation reads ("Age and Fare")."""
    if isinstance(program, Agg) and program.also is not None:
        return f"{_name(catalog, program.measure)} and {_name(catalog, program.also)}"
    return _name(catalog, program.measure)


_NAMES_ONE = (A_CODE, A_DATE, A_PERSON, A_COMPANY, A_PLACE)     # the types of answer that say which one, never how much


def reply_unit(program: Program, catalog: Catalog, asked: str) -> str | list[str | None] | None:
    """How a reply writes what a program answers with (the response's ``unit``): of an answer of one column its figures'
    (_figure_unit), of one of several each column's, in their order, None where none has one. The columns before the figures
    are the sheet's own cells, a figure among percents with its sign (CatalogTable.in_percent)."""
    columns = answer_columns(program, catalog)
    if len(columns) < 2:
        return _figure_unit(program, catalog, asked)
    if isinstance(program, Breakdown) and program.by_column:     # a figure of each of several columns: in percent where all are
        parts = one_by_one(program)
        figures = [_shared([_figure_unit(part, catalog, asked) for part in parts[at::len(columns) - 1]]) for at in range(len(columns) - 1)]
    elif isinstance(program, (Show, Groups)) or isinstance(program, Rank) and (program.blanks or isinstance(program.measure, LineOrder)):
        figures = []
    else:
        figures = [_figure_unit(part, catalog, asked) for part in one_by_one(program) or (program,)]
    cells = [column for column in sheet_columns(program)][:len(columns) - len(figures)]
    units = [None if column is None or column.position < 0 or not catalog.table(column.table).in_percent(column.position) else "percent" for column in cells]
    units += [None] * (len(columns) - len(figures) - len(units)) + figures
    order = answer_order(program)
    units = units if order is None else [units[at] for at in order]
    return units if any(units) else None


def _shared(units: list[str | None]) -> str | None:
    return units[0] if len(set(units)) == 1 else None


def _figure_unit(program: Program, catalog: Catalog, asked: str) -> str | None:
    """How a reply writes the one figure of a program, from the program and the type of
    thing the question asks for (answer.Answer.thing): "percent", a share asked as a percentage or written as one
    (units.read_in_percent); "in percent", one the engine worked out in percent already;
    "as written", a number that only says which one (a year, a code, a line's running number); "rounded", one rounded as the
    question asks, whose decimals stand and whose thousands are parted as any figure's are; None, any other figure, which the
    reply groups and rounds (engine/answer_presentation.py readable_value)."""
    if isinstance(program, Stated):
        if program.per == IN_PERCENT and (asked == A_PERCENT or not isinstance(program.figure, Calc)):     # "sales per 100 visits" are no percentage
            return "in percent"
        if program.places is None:
            return None
        year = isinstance(program.figure, Agg) and isinstance(program.figure.measure, Col) and program.figure.measure.position in index_of(catalog.table(program.figure.table)).year_columns
        return "as written" if year else "rounded"     # "the average year they opened, rounded" is 1995
    if read_in_percent(program, catalog, asked == A_PERCENT):
        return "percent"
    if answer_type_of(program, catalog.column_kind) == A_PERCENT:
        return None
    if asked in _NAMES_ONE or isinstance(program, Show) and program.parts:
        return "as written"     # "2008", a year, is no 2,008
    cells = (program.shown if isinstance(program, Show) and len(program.shown) == 1
             else (program.measure,) if isinstance(program.measure, Col) and (program.function in (MIN, MAX) or isinstance(program, Rank) and program.entity == ENTITY_LINE and program.place is None) else ()
             ) if isinstance(program, (Show, Rank, Agg, Breakdown)) else ()
    for column in cells:
        if index_of(catalog.table(column.table)).says_which(column.position):
            return "as written"
    return None


def _shown_heads(program: Show | Rank, catalog: Catalog) -> tuple[str, ...]:
    """The name of each column a program shows (_headers), one said as a part of its day by that part of it."""
    return tuple(grouped_name(name, part) for name, (_column, part) in zip(_headers(catalog, program.shown), shown_as(program)))


def answer_columns(program: Program, catalog: Catalog) -> tuple[str, ...]:
    """The names of a program's answer columns, in the order its query shows them (engine/program/lowering.py), in the
    sheet's own words: a shown or key column by its header, the figure by what it computes."""
    if isinstance(program, (Check, Calc, Stated)):
        return ("answer",)
    if isinstance(program, (Breakdown, Rank)) and program.power:     # "total Likes (in thousands)"
        names, said = answer_columns(replace(program, power=0, written=0), catalog), sized_figures(program, catalog)
        first = 0 if isinstance(program, Rank) and program.figure else len(names) - len(said)     # the top group's figure asked stands before the group (execute.answer_order)
        return tuple(f"{name} (in {STATED_SIZES[program.power]})" if 0 <= at - first < len(said) and said[at - first] else name for at, name in enumerate(names))
    if isinstance(program, Show):
        return _shown_heads(program, catalog)
    if isinstance(program, Groups):
        if program.listing and program.named is not None:
            return _headers(catalog, (program.key, program.named))
        key = header(catalog, program.key)
        return (grouped_name(key, program.grain),) if program.listing else (f"{_AGG_WORDS[COUNT_DISTINCT]} {grouped_name(key, program.grain, many=True)}",)
    if isinstance(program, Rank) and program.place is not None:
        return (RANK_WORD,)
    if isinstance(program, Agg):
        return (_figure_name(program, catalog),)
    if isinstance(program, Breakdown) and program.by_column:     # the column, then each figure of its cells
        return ("column", *((_AGG_WORDS[function] for function, _measure in program.figures) if program.bounds is None else (_count_words(program, catalog.table(program.table)),)))
    if isinstance(program, Breakdown):
        return (*(grouped_name(name, grain) for name, grain in zip(_headers(catalog, program.groups), program.grains)), *(_figure_name(part, catalog) for part in one_by_one(program) or (program,)))
    if program.each is not None:     # the group's cell, then the line's shown cells or the group it names, then the figure
        shown = ((program.key, program.grain),) if program.entity == ENTITY_GROUP else () if program.values else shown_as(program)
        named = ((program.each, program.each_grain), *shown)
        figure = (_figure_name(program, catalog) if program.entity == ENTITY_GROUP else _measure_head(catalog, program.measure),) if not isinstance(program.measure, LineOrder) else ()
        return (*(grouped_name(name, grain) for name, (_column, grain) in zip(_headers(catalog, [column for column, _grain in named]), named)), *figure)
    if program.entity == ENTITY_LINE:
        if isinstance(program.measure, LineOrder):     # where the lines stand picked them; no figure of it is shown
            return _shown_heads(program, catalog)
        if program.values:     # the column's own number at a place: the one number the query shows (lowering._rank_query); two names over it read "Age: 76 · Age: " (outside review, 2026-12-24)
            return (_measure_head(catalog, program.measure),)
        return _shown_heads(program, catalog) + (_measure_head(catalog, program.measure),)
    if program.entity == ENTITY_GROUP:
        key = header(catalog, program.key)
        keyed = f"item of {key}" if program.items else grouped_name(key, program.grain)
        if program.also is not None:     # a pair's two cells, then its figure
            return (keyed, grouped_name(header(catalog, program.also), program.second), _figure_name(program, catalog))
        return (_figure_name(program, catalog), keyed) if program.figure else (keyed, _figure_name(program, catalog))     # execute.answer_order puts a figure first
    if program.blanks:     # the column, then how many blank cells it holds
        return ("column", BLANK_CELLS)
    return ("column", f'count of "{program.mark}"' if program.mark is not None else "total")


# ----------------------------------------------------------------------------------------------------------- cells
def _units_added(program: Agg, table: CatalogTable, catalog: Catalog) -> str:
    """A figure over a table whose lines name their currency, no condition fixing one, adds amounts in several
    currencies together: the read-as says so, as the person and the chooser should both see it. A measure column that
    states its own currency (TableIndex.states_currency) adds none."""
    index = index_of(table)
    unit = index.currency_column
    if unit is None or program.function != RATIO and program.function not in _SHEET_FUNCTION:
        return ""
    if program.measure is not None and index.stated_currency(program.measure) is not None:
        return ""
    if any(isinstance(condition, (Equals, OneOf)) and condition.column.position == unit for condition in program.where):
        return ""
    return f" (all {_name(catalog, Col(table.id, unit))} together)"


def _kept_mask(program: Program, table: CatalogTable, index) -> int:
    """The lines a program's conditions keep, as a mask: the lines its query reads, before any are taken by place."""
    every_line = (isinstance(program, Show) and not program.listing) or (isinstance(program, Agg) and program.summaries) or (isinstance(getattr(program, "measure", None), Col) and program.measure.position in table.printed_only_columns)
    mask = table.all_mask if every_line else table.lines_read(program.where)
    for condition in program.where:
        mask &= index.mask(condition)
    if isinstance(program, (Breakdown, Rank)) and program.function == GROUP_CALC and all(figure.where for figure in program.measure.figures):     # a line neither of a group's two figures reads is in no group
        either = 0
        for figure in program.measure.figures:
            held = mask
            for condition in figure.where:
                held &= index.mask(condition)
            either |= held
        return either
    return mask


def _summary_clause(program: Agg, table: CatalogTable) -> str:
    """Whether a figure reads a long table's summary lines (language.Agg summaries): where the table states
    some and the conditions keep some, both readings are listed, and each says which, naming the values that make
    them summaries, those on the most kept lines first ("without its 4 summary lines ("Statewide")"; "its 4 summary
    lines ("Statewide") among them")."""
    kept = index_of(table).summary_lines(program)
    if not kept:
        return ""
    held = [(word, (lines & kept).bit_count()) for word, lines in table.summary_values if lines & kept]
    named = [word for word, _count in sorted(held, key=lambda item: -item[1])][:3]     # those on the most kept lines first
    count = kept.bit_count()
    lines = f"{count} summary line{'s' if count != 1 else ''}" + (" (" + ", ".join(f'"{word}"' for word in named) + ")" if named else "")
    return f", its {lines} among them" if program.summaries else f", without its {lines}"


def _lone_figure(program: Agg, table: CatalogTable) -> str:
    """An average, a lowest or a highest over one kept line is that line's own figure: the read-as says so, as the person
    and the chooser should both see that nothing was averaged or compared ("the average across all 50 states" is not
    the figure of the one line that totals them). Cell by cell, a line's cells are the numbers read."""
    if program.function not in CELL_AGGREGATES or program.cells:
        return ""
    mask = _kept_mask(program, table, index_of(table))
    if mask.bit_count() != 1 or table.line_value(program.measure, mask.bit_length() - 1) is None:
        return ""
    return " (one line: its own figure)"


def _taken_by_number(program: Agg, table: CatalogTable, kept: list[int]) -> list[int]:
    """Of the lines a figure's conditions keep, those it takes by its own measure's number (language.Taken.by_number):
    the lines holding a number, as far as the last number taken (CatalogTable.taken_bound), a line holding that number
    only as far as the last of them taken. The same lines the query keeps (engine/program/lowering.py _number_cut)."""
    numbers, bound = table.numbers[program.measure.position], table.taken_bound(program.where, program.taken, program.measure.position)
    kept = [i for i in kept if numbers[i] is not None]
    if bound is None:
        return kept
    value, last = bound
    sign = -1 if program.taken.end == HIGHEST else 1
    return [i for i in kept if sign * numbers[i] < sign * value or (numbers[i] == value and (last is None or i <= last))]


def _order_words(table: CatalogTable, taken) -> str:
    """The end of another column's values lines are taken from (language.Taken.by), as a person says it: a date
    column's latest or earliest, any other column's highest or lowest."""
    if table.is_date_column(taken.by.position):
        return "latest" if taken.end == HIGHEST else "earliest"
    return taken.end


def _taken_by_column(program: Agg, table: CatalogTable) -> list[int]:
    """The lines a figure takes by another column's values (language.Taken.by), in sheet order: those the catalog takes
    (CatalogTable.taken_lines), or every line it orders where no more hold a value than it takes. The same lines the
    query keeps (engine/program/lowering.py _order_cut)."""
    taken = table.taken_lines(program.where, program.taken, program.measure.position)
    return sorted(taken) if taken is not None else table.order_held(program.where, program.taken, program.measure.position)


def kept_lines(program: Program, table: CatalogTable, index) -> list[int]:
    """The line positions a program's conditions keep, in sheet order: the same lines its query reads."""
    mask = _kept_mask(program, table, index)
    kept = [i for i in range(len(table.lines)) if mask >> i & 1]
    if isinstance(program, Agg) and program.taken is not None and program.taken.by_column:
        return _taken_by_column(program, table)
    if isinstance(program, Agg) and program.taken is not None and program.taken.by_number:
        return _taken_by_number(program, table, kept)
    if isinstance(program, Agg) and program.taken is not None:     # lines taken by place: those on the taken side of the cut
        cut = table.taken_cut(program.where, program.taken, program.function == COUNT)
        if cut is not None:
            kept = [i for i in kept if (i <= cut if program.taken.end == FIRST else i >= cut)]
    return kept


def _read_line(program: Show, table: CatalogTable, kept: list[int]) -> int | None:
    """The line a read takes: the shortest matching label, then the first in sheet order; for a neighbouring line,
    the data line nearest the first kept line, below it (after) or above it (before), as its query reads."""
    if not kept:
        return None
    if program.step is not None:
        data = [i for i in range(len(table.lines)) if table.data_mask >> i & 1]
        beside = [i for i in data if i > kept[0]] if program.step == AFTER else [i for i in data if i < kept[0]][::-1]
        return beside[0] if beside else None
    if addresses_labels(program.where):
        return min(kept, key=lambda i: (len(table.label_folds[i]), i))
    return kept[0]


def _cell_address(table: CatalogTable, i: int, position: int) -> str | None:
    if position == SECTION:
        return None
    cell = table.lines[i].cells.get(position)
    return None if cell is None else cell.address


def _with_tab(table: CatalogTable, i: int, address: str) -> str:
    return f"'{table.lines[i].tab}'!{address}"


def _cell_named(catalog: Catalog, table: CatalogTable, i: int, position: int) -> str | None:
    """The cell that says what line ``i`` holds in a column, with the tab it stands on: a column a key reaches stands on
    the other tab, on the line the key names ("Customer -> City" of a sale is a cell of the customers' tab, and was named
    as one of the sales')."""
    address = _cell_address(table, i, position)
    if address is None:
        return None
    for hop in catalog.hops(table.id, position):
        other, _key, lines = catalog.parents[hop]
        table, i = catalog.table(other), lines[i]
    return _with_tab(table, i, address)


def _grain_keys(key: Col, grain: str | None, table: CatalogTable) -> list[str | None]:
    """Each line's day as the group it falls in under a rank's grain, as the answer shows that group: its year, its
    year-month, its month by name (execute.month_names), its weekday's name or its hour; None for a line
    with no day. A group rank by weekday showed no cells and the formula =NA(): its key "Monday" was matched with each
    cell's fold, "2026-01-05", and so were a year's and a month's (outside review, 2026-12-24)."""
    if worked_group(grain):
        return table.groups(key.position, grain)
    days = table.days[key.position]
    if grain == GRAIN_YEAR:
        return [None if day is None else day[:4] for day in days]
    if grain == GRAIN_MONTH:
        named = table.columns[key.position].no_year
        return [None if day is None else month_names(table, key.position, int(day[5:7]))[0] if named else day[:7] for day in days]
    if grain == GRAIN_CALENDAR_MONTH:
        return [None if day is None else month_names(table, key.position, int(day[5:7]))[0] for day in days]
    if grain == GRAIN_WEEKDAY:
        return [None if day is None else WEEKDAY_NAMES[date.fromisoformat(day[:10]).isoweekday() - 1] for day in days]
    return [None if minutes is None else str(minutes // 60) for minutes in table.times(key.position)] if grain == GRAIN_HOUR else [None] * len(days)


def _group_keys(key: Col, grain: str | None, table: CatalogTable) -> list[str | None]:
    """Each line's group under a key of a pair, as _grain_keys names it, and by its fold where the key groups by its own values."""
    return _grain_keys(key, grain, table) if grain is not None else table.section_folds if key.position == SECTION else table.folds[key.position]


def _shown_key(value) -> str:
    """A grained group's key as an answer's row holds it, as text: a year or a month's number as a whole number."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and value == int(value):
        return str(int(value))
    return str(value)


def cells_used(program: Program, tables: RequestTables, rows: tuple[tuple, ...]) -> tuple[str, ...]:
    """The exact cells behind an answer: the cell a read takes; the measure cells of the kept lines; for a rank, the top line's, the top group's or the top peer column's."""
    if isinstance(program, Stated):
        return cells_used(program.figure, tables, ())
    if isinstance(program, Calc) and group_gap(program) is not None:
        return _gap_cells(group_gap(program), tables)
    if isinstance(program, Calc):
        return tuple(dict.fromkeys(cells_used(program.left, tables, ()) + cells_used(program.right, tables, ())))
    if isinstance(program, Check):
        sides = (program.left,) + ((program.right,) if program.right is not None else ())
        return tuple(dict.fromkeys(cell for side in sides for cell in cells_used(side, tables, ())))
    if parts := one_by_one(program):     # what each of the figures side by side reads
        return tuple(dict.fromkeys(cell for part in parts for cell in cells_used(part, tables, ())))
    catalog = tables.catalog
    table = catalog.table(program.table)
    index = index_of(table)
    if isinstance(program, Rank) and program.each is not None:
        return _best_cells(program, tables, rows)
    kept = kept_lines(program, table, index)
    out: list[str] = []

    def add(i: int, position: int) -> None:
        cell = _cell_named(catalog, table, i, position)
        if cell is not None:
            out.append(cell)

    if isinstance(program, Show):
        if program.every:
            for i in kept:
                for column in program.shown:
                    add(i, column.position)
        elif program.listing:
            for i in absent_lines(program, catalog, kept):
                asked = [column for column in program.shown if not _names_any(catalog, program.shown, column)]
                if says_enough([table.folds[column.position][i] is not None for column in asked], [len(asked) > 1 and names_its_lines(column, catalog) for column in asked]):
                    for column in program.shown:
                        add(i, column.position)
        else:
            line = _read_line(program, table, kept)
            if line is not None:
                for column in program.shown:
                    add(line, column.position)
    elif isinstance(program, Groups) or (isinstance(program, Rank) and program.place is not None and program.entity == ENTITY_GROUP):
        # every group's figure says which are kept, or where the named one stands: the key cell of each line in a
        # group, and the cells its figure reads; the whole a share is of reads those of a line in no group too
        columns = measure_columns(program.measure) if program.measure is not None else ()
        if isinstance(program, Groups) and program.named is not None:
            columns = (program.named, *columns)
        folds = _group_keys(program.key, program.grain, table)
        whole = isinstance(program, Groups) and program.share
        for i in kept:
            if folds[i] is not None or whole:
                for column in (program.key, *columns) if folds[i] is not None else columns:
                    add(i, column.position)
    elif isinstance(program, Rank) and program.place is not None:     # the named line, and the figures that stand before its own
        named, before = _placed_lines(program, table, kept)
        if named is not None:
            add(named, program.place.column.position)
            for i in (named, *before):
                for column in measure_columns(program.measure):
                    add(i, column.position)
    elif isinstance(program, Agg) and program.function == COLUMN_COUNT:     # the sheet's own columns: the header cell of each
        header = table.table.header_rows[-1] if table.table.header_rows else table.table.first_row
        out.extend(f"'{table.tab}'!{column.letter or column_letter(column.col)}{header}" for column in table.columns if column.col >= 0)
    elif isinstance(program, (Agg, Breakdown)):
        columns = measure_columns(program.measure) if program.measure is not None else ()
        if isinstance(program.measure, (DaysBetween, YearsBetween)) or any(figure.both for figure in worked_figures(program.measure)):     # a line with no day in either column has no time between the two, nor a difference of lines holding both
            kept = [i for i in kept if table.line_value(program.measure, i) is not None]
        if isinstance(program, Breakdown):      # a line with a blank key or unit is in no group
            groups = [_group_keys(column, grain, table) for column, grain in zip(program.groups, program.grains) if not _names_any(catalog, program.groups, column)]     # nor one whose cell writes no time, in an hour
            kept = [i for i in kept if all(held[i] is not None for held in groups)]
        elif program.function == CORRELATION:   # both cells of each line the correlation pairs
            columns, kept = (program.measure, program.also), _paired_lines(program, table, kept)
        elif program.also is not None:          # the pairs counted: both cells of each line that holds one
            columns = (program.measure, program.also)
            kept = [i for i in kept if all(table.folds[column.position][i] is not None for column in columns)]
        elif program.absent is not None:        # the lines absent from the table that holds their key: a count's cell is the key
            columns, kept = columns or (program.absent.key,), absent_lines(program, catalog, kept)
        for i in kept:
            if program.measure is not None and not table.holds_both(program.measure, i):
                continue
            for column in columns:
                add(i, column.position)
            if not columns and table.lines[i].cells:
                add(i, min(table.lines[i].cells))      # a count: one cell of each line it counts
    elif program.entity == ENTITY_LINE and isinstance(program.measure, LineOrder):     # the first or last kept lines, as listed
        data = [i for i in kept if table.is_data[i]]
        for i in (data[:program.count] if program.direction != HIGHEST else data[-program.count:]):
            for column in program.shown:
                add(i, column.position)
    elif program.entity == ENTITY_LINE:
        top, written = {str(row[-1]) for row in rows}, figure_written(program, catalog)
        for i in kept:
            if table.line_value(program.measure, i) is not None if program.every else _line_is_top(program, table, i, top, written):
                for column in (*program.shown, *measure_columns(program.measure)):
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.items:     # the key cells that list a top item
        winners = {str(row[0]) for row in rows}
        held = table.items(program.key.position)
        for i in kept:
            if held[i] and winners.intersection(held[i]):
                add(i, program.key.position)
    elif program.entity == ENTITY_GROUP and program.also is not None:     # the lines of a top pair: its figure's cells, or both key cells of a count
        winners = {tuple(None if cell is None else fold(cell) if grain is None else _shown_key(cell) for cell, grain in zip(row, (program.grain, program.second))) for row in rows}
        first, second = _group_keys(program.key, program.grain, table), _group_keys(program.also, program.second, table)
        columns = measure_columns(program.measure) if program.measure is not None else (program.key, program.also)
        for i in kept:
            if (first[i], second[i]) in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.grain == GRAIN_HOUR:     # the lines of a top hour: its figure's cells, or the key cell of a count
        winners = {int(float(row[0])) for row in rows if row and row[0] is not None}
        times = table.times(program.key.position)
        columns = _figure_columns(program)
        for i in kept:
            if times[i] is not None and times[i] // 60 in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.grain is not None:     # the lines of a top year, month or weekday: its figure's cells, or the key cell of a count
        winners = {_shown_key(row[0]) for row in rows if row}
        shown = _grain_keys(program.key, program.grain, table)
        columns = _figure_columns(program)
        for i in kept:
            if shown[i] is not None and shown[i] in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP:
        winners = {fold(row[0]) for row in rows}
        folds = table.section_folds if program.key.position == SECTION else table.folds[program.key.position]
        columns = _figure_columns(program)
        for i in kept:
            if folds[i] in winners:
                for column in columns:
                    add(i, column.position)
    elif program.blanks:     # the blank cells of each column holding the most, on the data lines: cells no line holds, by their place
        winners = {str(row[0]) for row in rows}
        for column in table.columns:
            if column.col >= 0 and column.name in winners:
                letter = column.letter or column_letter(column.col)
                out.extend(_with_tab(table, i, f"{letter}{table.lines[i].row}") for i in kept if table.folds[column.position][i] is None)
    else:
        winners = {str(row[0]) for row in rows}
        stood = table.stands_in(program.peers)
        for position in program.peers:
            if stood.get(table.columns[position].name, table.columns[position].name) in winners:
                for i in kept:
                    add(i, position)
    return tuple(dict.fromkeys(out))


def _best_cells(program: Rank, tables: RequestTables, rows: tuple[tuple, ...]) -> tuple[str, ...]:
    """The cells behind the best of each group (Rank.each): of each line the answer names, its group's cell, those it
    shows and its figure's; of each group of lines it names, its figure's cells, or its key's where it counts lines."""
    table = tables.catalog.table(program.table)
    index, written = index_of(table), figure_written(program, tables.catalog)
    groups = _group_keys(program.each, program.each_grain, table)
    members = _group_keys(program.key, program.grain, table) if program.key is not None else None
    said = lambda cell, grain: fold(cell) if grain is None else _shown_key(cell)     # noqa: E731
    best: dict[str, set[str]] = {}
    for row in rows:
        best.setdefault(said(row[0], program.each_grain), set()).add(said(row[1], program.grain) if members is not None else str(row[-1]))
    kept = [i for i in kept_lines(program, table, index) if groups[i] in best]
    if isinstance(program.measure, LineOrder):     # the first or the last of each group's data lines, as listed
        held: dict[str, list[int]] = {}
        for i in kept:
            if table.is_data[i]:
                held.setdefault(groups[i], []).append(i)
        lines = sorted(i for at in held.values() for i in (at[:program.count] if program.direction != HIGHEST else at[-program.count:]))
    else:
        lines = [i for i in kept if (members[i] in best[groups[i]] if members is not None else _line_is_top(program, table, i, best[groups[i]], written))]
    figure = _figure_columns(program) if members is not None else () if isinstance(program.measure, LineOrder) else measure_columns(program.measure)
    out = []
    for i in lines:
        for column in dict.fromkeys((program.each, *program.shown, *figure)):
            address = _cell_address(table, i, column.position)
            if address is not None:
                out.append(_with_tab(table, i, address))
    return tuple(dict.fromkeys(out))


def _figure_columns(program: Rank) -> tuple[Col, ...]:
    """The columns a group rank's figure reads; its key's where it counts lines alone."""
    return (measure_columns(program.measure) if program.measure is not None else ()) or (program.key,)


def _gap_cells(program: Rank, tables: RequestTables) -> tuple[str, ...]:
    """The cells behind the highest group's figure against the lowest's (language.group_gap): every group's figure
    decides both ends, so the key cell of each kept line in a group and, for a total or an average, its number; a line
    whose figure cell holds no number is in no part of it."""
    table = tables.catalog.table(program.table)
    keys = table.folds[program.key.position]
    numbers = table.numbers[program.measure.position] if program.measure is not None else None
    positions = (program.key.position,) if program.measure is None else (program.key.position, program.measure.position)
    out = []
    for i in kept_lines(program, table, index_of(table)):
        if keys[i] is None or (numbers is not None and numbers[i] is None):
            continue
        for position in positions:
            cell = _cell_named(tables.catalog, table, i, position)
            if cell is not None:
                out.append(cell)
    return tuple(dict.fromkeys(out))


def _placed_lines(program: Rank, table: CatalogTable, kept: list[int]) -> tuple[int | None, list[int]]:
    """The line a line rank's place names (Rank.place), and the lines that stand before it: of the kept lines with a
    figure, the first the value names, and those whose figure is above its own (below, from the lowest). (None, [])
    where no such line holds the value, as its query counts none."""
    values = {i: table.line_value(program.measure, i) for i in kept}
    ranked = [i for i in kept if values[i] is not None]
    name = fold(program.place.value)
    named = next((i for i in ranked if table.folds[program.place.column.position][i] == name), None)
    if named is None:
        return None, []
    own = values[named]
    return named, [i for i in ranked if (values[i] > own if program.direction == HIGHEST else values[i] < own)]


def _ranked_among(program: Rank, table: CatalogTable) -> int:
    """How many lines, or groups, a named one's place is among (Rank.place): the kept lines holding a figure, or the
    different keys of those lines; one without a figure stands nowhere in the ranking. The read-as says it: "counting
    every province and territory, where does Saskatchewan rank for its major assault rate" left open whether the
    sheet's line for the whole country was ranked with the thirteen, the choice decided on no reading, and the rate
    itself was served (358 for 5th: the generated sweep, 2026-12-25)."""
    ranked = [i for i in kept_lines(program, table, index_of(table)) if program.measure is None or table.line_value(program.measure, i) is not None]
    if program.entity == ENTITY_LINE:
        return len(ranked)
    folds = _group_keys(program.key, program.grain, table)
    return len({folds[i] for i in ranked if folds[i]})


def _line_is_top(program: Rank, table: CatalogTable, i: int, top: set[str], written: Callable[[object], str] | None) -> bool:
    """Whether a line is one a line rank kept: its measure, read the way the query reads it and written as the answer writes
    it (execute.figure_written), is the top value. A rank by a line's day, or by the days between two, cited no cell at all
    until 2026-12-25: only a column of numbers was read here."""
    value = table.line_value(program.measure, i)
    if value is None:
        return False
    if written is not None:
        return written(value) in top
    for shown in top:
        try:
            if isinstance(value, str):
                if value == shown:
                    return True
            elif abs(float(shown) - value) <= 1e-9 * max(1.0, abs(value)):
                return True
        except ValueError:
            continue
    return False


def compress(addresses: tuple[str, ...]) -> tuple[str, ...]:
    """Runs of one column as a range: 'T'!D5:D9. Stable and exact, so the list stays short where the lines are contiguous."""
    by_column: dict[tuple[str, str], list[int]] = {}
    order: list[tuple[str, str]] = []
    for address in addresses:
        tab, cell = address.rsplit("!", 1)
        letters = "".join(ch for ch in cell if ch.isalpha())
        key = (tab, letters)
        if key not in by_column:
            order.append(key)
            by_column[key] = []
        by_column[key].append(int(cell[len(letters):]))
    out: list[str] = []
    for key in order:
        tab, letters = key
        rows = sorted(set(by_column[key]))
        start = previous = rows[0]
        for row in rows[1:] + [None]:
            if row is not None and row == previous + 1:
                previous = row
                continue
            out.append(f"{tab}!{letters}{start}" if start == previous else f"{tab}!{letters}{start}:{letters}{previous}")
            start = previous = row
    return tuple(out)


# --------------------------------------------------------------------------------------------------------- formulas
def _range(table: CatalogTable, position: int) -> str:
    """A column's whole range on its tab, from its first line to its last."""
    column = table.columns[position]
    letter = column.letter or column_letter(column.col)
    rows = [line.row for line in table.lines if line.tab == table.tab] or [table.table.first_row]
    first, last = min(rows), max(rows)
    return f"'{table.tab}'!{letter}{first}:{letter}{last}"


def _has_printed_inside(table: CatalogTable) -> bool:
    return any(not data for data in table.is_data)


def _plain_range(table: CatalogTable) -> bool:
    """Whether a column's range from first line to last holds this table's data lines and nothing else: no printed line
    inside it, not a family spread over tabs, and no cell of it standing elsewhere (Table.wrapped)."""
    return table.kind != KIND_FAMILY and not table.table.wrapped and not _has_printed_inside(table)


_WILDCARDS = re.compile(r"[*?~]")


def _plainly(text: str) -> str:
    """A text inside the quotes of a formula that reads patterns (a SUMIFS criterion, SEARCH, MATCH): its own quotes
    doubled, a "~" before each character such a formula takes for others. The criterion "Ann Lee*" kept every name that
    begins so, where the condition keeps the one cell (2026-12-25)."""
    return _WILDCARDS.sub(lambda found: "~" + found.group(), text).replace('"', '""')


def _bound(table: CatalogTable, position: int, number: float) -> str:
    """A number a column's cells are held against, as a formula writes it. A sheet keeps a time as a part of a day, so one
    of a column of hours and minutes (CatalogTable.in_hours) is its hours over 24: "under 4 hours" is <4/24."""
    if not table.in_hours(position):
        return number_text(number)
    seconds = round(number * HOUR_SECONDS)
    over = next((over for over in (24, 1440) if seconds * over % DAY_SECONDS == 0), DAY_SECONDS)
    return f"{seconds * over // DAY_SECONDS}/{over}"


def _bound_written(table: CatalogTable, position: int, number: float) -> str:
    """The same inside a criterion's quotes, which a sheet reads as a cell typed so: "<4:00"."""
    return time_written(round(number * HOUR_SECONDS)) if table.in_hours(position) else number_text(number)


def _beside(measure: Measure | None, table: CatalogTable, cells: str | None) -> str | None:
    """A measure's cells inside arithmetic with others that are no times, a column of hours and minutes as its hours: the
    hours worked times an hourly rate are (F2*24)*G2, where a sheet keeps F2's 8:05 as 0.3368 of a day."""
    return f"({cells}*24)" if cells is not None and isinstance(measure, Col) and table.in_hours(measure.position) else cells


def _as_time(program: Program, body: str, catalog: Catalog) -> str:
    """A figure of a column of hours and minutes, which a sheet comes to as a part of a day, written as the time it is:
    =TEXT(SUM(F2:F19),"[h]:mm") is 133:47 where the total alone shows 5.57. Any other figure as it is."""
    held = catalog.figure_times(program) if isinstance(program, (Agg, Calc)) or isinstance(program, Rank) and program.figure else None
    if held is None or body == "=NA()" or not catalog.table(held[0].table).in_hours(held[0].position):
        return body
    column, table = held[0], catalog.table(held[0].table)
    length = held[1] or table.columns[column.position].times != OF_DAY
    texts = [text for text in table.texts[column.position] if text is not None]
    whole = getattr(program, "function", None) in (AVG, MEDIAN, DEVIATION, PERCENTILE) or any(text.count(":") > 1 for text in texts)
    marked = not length and any(twelve_hours(text) for text in texts)
    return f'=TEXT({body[1:]},"{"[h]" if length else "h"}:mm{":ss" if whole else ""}{" AM/PM" if marked else ""}")'


def _in_unit(program: Stated, body: str, catalog: Catalog) -> str:
    """A figure of times as a number of the unit it is stated in (Stated.time): a part of a day times the unit's number in
    a day, 1,440 minutes. A sheet reads the "3:36" of a column of minutes and seconds as hours and minutes, sixty times
    as long. A number of days as its weeks, months or years."""
    if program.time in DAY_UNITS:
        times, over = DAY_UNITS[program.time]
        return f"{body}/{number_text(over / times)}"
    column, _length = catalog.figure_times(program.figure)
    table = catalog.table(column.table)
    exact = table.in_hours(column.position) or any(text is not None and text.count(":") > 1 for text in table.texts[column.position])
    return f"{body}*{number_text((DAY_SECONDS if exact else DAY_SECONDS // 60) / TIME_UNITS[program.time])}"


def _criteria(catalog: Catalog, where: tuple[Condition, ...]) -> list[str] | None:
    """Conditions as SUMIFS criteria, or None when one has no plain criterion in a sheet."""
    out: list[str] = []
    for condition in where:
        if isinstance(condition, (Equals, Contains)) and (form := catalog.table(condition.column.table).list_forms.get(condition.column.position)) is not None and form.breaks:
            return None                          # its cells list an item to a line: no criterion reads a line break
        if isinstance(condition, Equals):
            table = catalog.table(condition.column.table)
            range_ = _range(table, condition.column.position)
            value = number_text(condition.value) if isinstance(condition.value, (int, float)) else f'"{_plainly(_value_words(catalog, condition.column, condition.value))}"'
            out.extend((range_, value))
        elif isinstance(condition, Contains):
            if condition.negated or condition.anchor in ITEMS or condition.anchor in WORDS_AT:
                return None                      # a sheet's "<>*x*" also passes a blank, as with NotEquals; an item has several forms, no one criterion; and no wildcard knows a word's end
            table = catalog.table(condition.column.table)
            text = _plainly(condition.text)
            pattern = {ANYWHERE: f"*{text}*", STARTS: f"{text}*", OPENS: f"{text} *", ENDS: f"*{text}"}[condition.anchor]
            out.extend((_range(table, condition.column.position), f'"{pattern}"'))
        elif isinstance(condition, Both):
            # one range under two criteria. A sheet's "<>*x*" also passes a blank and a number, which is why a part not
            # held has no criterion of its own; beside the part held, which passes neither, it keeps the lines the query does
            if any(side.anchor in ITEMS or side.anchor in WORDS_AT for side in condition.sides):
                return None
            held = _criteria(catalog, (condition.first,))
            other = _criteria(catalog, (Contains(condition.second.column, condition.second.text, condition.second.anchor),))
            out.extend((*held, other[0], '"<>' + other[1][1:] if condition.second.negated else other[1]))
        elif isinstance(condition, (NotEquals, CompareLength)):
            return None                          # a sheet's "<>X" also passes a blank; this does not, so it has no plain criterion: nor has a text's length
        elif isinstance(condition, Compare):
            table, position = catalog.table(condition.column.table), condition.column.position
            for op, number in condition.bounds:
                out.extend((_range(table, position), f'"{"<>" if op == NE else op}{_bound_written(table, position, number)}"'))
        elif isinstance(condition, CompareOwn) and (condition.grain is not None or not isinstance(condition.measure, Col)):
            return None                          # a date's year against the column's latest, or what a line's cells come to: an array's test, no plain criterion
        elif isinstance(condition, CompareOwn) and condition.within is not None:     # a band about the average: its two ends
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            low, high = _within_formula(condition, range_)
            out.extend((range_, f'">="&{low}', range_, f'"<="&{high}'))
        elif isinstance(condition, CompareOwn):     # against the column's own figure: ">"&AVERAGE(range), a multiple of it ">"&2*AVERAGE(range)
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            out.extend((range_, f'"{condition.op}"&{_own_formula(condition, range_)}'))
        elif isinstance(condition, InPeriod) and condition.span.start is not None:
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            for op, day in condition.span.bounds:
                out.extend((range_, f'"{op}{day}"'))
        elif isinstance(condition, InYears):
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            out.extend((range_, f'">={condition.first}"', range_, f'"<={condition.last}"'))
        elif isinstance(condition, Between):
            table, position = catalog.table(condition.column.table), condition.column.position
            range_ = _range(table, position)
            out.extend((range_, f'"{condition.ops[0]}{_bound_written(table, position, condition.low)}"', range_, f'"{condition.ops[1]}{_bound_written(table, position, condition.high)}"'))
        elif isinstance(condition, IsBlank):
            table = catalog.table(condition.column.table)
            out.extend((_range(table, condition.column.position), '"<>"' if condition.filled else '""'))
        elif isinstance(condition, CompareLine) and not isinstance(condition.column, LineOrder) and not condition.within:      # "<>X" passes a blank key, as the line kept out is only X's
            table = catalog.table(condition.column.table)
            if condition.of == CELL_DAYS and condition.column.position in table.time_columns:     # a criterion reads a cell to the second
                return None
            range_, keys = _range(table, condition.column.position), _range(table, condition.key.position)
            named = _plainly(_value_words(catalog, condition.key, condition.value))
            op = "<>" if condition.op == NE else condition.op
            out.extend((range_, f'"{op}"&{_times_formula(condition.factor)}INDEX({range_},MATCH("{named}",{keys},0))', keys, f'"<>{named}"'))
        else:
            return None
    return out


# a day said as a part of it (names.DAY_SAID), of the cell that holds it, as the answer writes that part
_PART_FORMULA = {GRAIN_YEAR: "YEAR({})", GRAIN_MONTH: 'TEXT({},"yyyy-mm")', GRAIN_CALENDAR_MONTH: 'TEXT({},"mmmm")', GRAIN_WEEKDAY: 'TEXT({},"dddd")',
                 GRAIN_QUARTER: 'YEAR({0})&"-Q"&ROUNDUP(MONTH({0})/3,0)', GRAIN_WEEK: 'TEXT({0}-WEEKDAY({0},3),"yyyy-mm-dd")'}


def formula(program: Program, tables: RequestTables) -> str:
    """The formula a person can paste for a program's answer (_formula), a figure of times written as one (_as_time). None
    reads the days of a column written without a year (Column.no_year): a sheet holds "February 21" as a text, or as a
    day of the year it was typed in."""
    if any(tables.catalog.table(column.table).columns[column.position].no_year for column in days_of(program)):
        return "=NA()"
    return _as_time(program, _formula(program, tables), tables.catalog)


def _formula(program: Program, tables: RequestTables) -> str:
    """An equivalent spreadsheet formula a user can paste. A printed line read is its own cell. Where the kept lines cannot be stated as plain criteria (a band, printed lines inside the range, a month of any year, row arithmetic), it adds the kept cells themselves, which is the same number on these cells."""
    catalog = tables.catalog
    if isinstance(program, Check):
        left = _formula(program.left, tables).lstrip("=")
        times = catalog.figure_times(program.left)     # a figure of times is held against a part of a day
        if program.quantifier in (ANY, NO) or (program.quantifier == EVERY and program.right is None):     # every line is on one where none is absent
            return f"=({left}){'>' if program.quantifier == ANY else '='}0"
        number = None if program.number is None else number_words(program.number) if times is None else _bound(catalog.table(times[0].table), times[0].position, program.number)
        right = number if number is not None else f'"{program.text}"' if program.text is not None else f"({_formula(program.right, tables).lstrip('=')})"
        if program.said is not None:
            return f'=IF(({left})>{right},"{program.said[0]}",IF(({left})<{right},"{program.said[1]}",""))'
        return f"=({left}){'=' if program.quantifier in (EVERY, SAME) else _VERDICT_FORMULA[program.op]}{right}"
    if isinstance(program, Stated):
        body = f"({_formula(program.figure, tables).lstrip('=')})"
        if program.per is not None:
            body = f"{body}*{program.per}"
        if program.time is not None:
            body = _in_unit(program, body, catalog)
        if program.power:
            body = f"{body}{_tens(program.unit - program.power)}"
        return f"=ROUND({body},{program.places})" if program.places is not None else f"={body}"
    if isinstance(program, Calc):
        weighted = _weighted_formula(program, catalog)
        if weighted is not None:
            return weighted
        gap = group_gap(program)
        if gap is not None:     # the groups' figures (_group_figures), those of groups with lines that count, their highest against their lowest
            figures = _group_figures(catalog.table(gap.table), catalog, gap)
            return "=NA()" if figures is None else f"=LET({figures},g,FILTER(f,n>0),MAX(g){program.op}MIN(g))"
        left, right = _formula(program.left, tables).lstrip("="), _formula(program.right, tables).lstrip("=")
        body = _span_formula(right, left, program.unit, program.left.measure.timed) if day_spread(program) else f"({left}){_tens(program.powers[0])} {program.op} " + (f"(({right}){_tens(program.powers[1])})" if program.powers[1] else f"({right})")
        return f"=ABS({body})" if program.magnitude else f"={body}"
    if getattr(program, "power", 0):     # a list told in a size: its read-as line and its cells state it
        return "=NA()"
    table = catalog.table(program.table)
    if any(column.position != SECTION and catalog.table(column.table).columns[column.position].col < 1 for column in columns_of(program)):
        return "=NA()"     # a column no range of the sheet holds: a part of its cells ("Length km" of "3 miles (4.8 km)"), a tab's name, one a key reaches
    if getattr(program, "parts", ()):     # a day, said as a part of it: of one cell alone, a list's stated by its read-as line and its cells
        alone = len(program.shown) == 1 and not (program.listing if isinstance(program, Show) else program.several or program.each is not None)
        cell = _formula(end_of_days(program) or replace(program, parts=()), tables) if alone else "=NA()"
        return "=NA()" if cell == "=NA()" else "=" + _PART_FORMULA[program.parts[0]].format(cell.lstrip("="))
    if isinstance(program, Show):
        if not program.listing:
            cells = cells_used(program, tables, ())
            if program.magnitude:
                return f"=ABS({cells[0]})" if cells else "=NA()"
            return f"={cells[0]}" if len(cells) == 1 else "={" + ",".join(cells) + "}" if cells else "=NA()"
        if program.every:     # every kept line: the table's columns side by side, filtered by the conditions
            tests = _filter_array(catalog, program.where)
            if tests is None or not _plain_range(table):
                return "=NA()"
            body = "HSTACK(" + ",".join(_range(table, column.position) for column in program.shown) + ")"
            if program.by is not None:     # and in the order of one of them
                ordered = _range(table, program.by.position)
                body, ordered = (f"FILTER({body},{tests})", f"FILTER({ordered},{tests})") if tests else (body, ordered)
                return f"=SORTBY({body},{ordered},{-1 if program.order == HIGHEST else 1})"
            return f"=FILTER({body},{tests})" if tests else f"={body}"
        if len(program.shown) > 1:     # the combinations: the shown ranges side by side, the lines kept that say enough (says_enough)
            tests = _filter_array(catalog, program.where)
            if tests is None or program.absent is not None or not _plain_range(table) or any(column.position == SECTION for column in program.shown):
                return "=NA()"
            ranges = [_range(table, column.position) for column in program.shown]
            filled = [f'({range_}<>"")' for range_ in ranges]
            named = [test for column, test in zip(program.shown, filled) if names_its_lines(column, catalog)]     # a line that fills the column naming the lines says enough by it
            several = [f"({'+'.join(filled)}>=2)"] if len(filled) > 2 else []
            enough = ([f"({'+'.join([*named, *several])}>0)"] if len(named) + len(several) > 1 else [*named, *several]) if named else several or filled
            keep = "*".join(enough + ([tests] if tests else []))
            return _in_order(f"UNIQUE(FILTER(HSTACK({','.join(ranges)}),{keep}))", program)
        cells = compress(cells_used(program, tables, ()))
        return _in_order("UNIQUE(VSTACK(" + ",".join(cells) + "))", program) if cells else "=NA()"
    if isinstance(program, Agg):
        return _agg_formula(program, table, tables)
    if parts := one_by_one(program):
        return _together_formula(program, [_formula(part, tables) for part in parts], catalog)
    if isinstance(program, Breakdown):
        return _breakdown_formula(program, table, tables)
    if isinstance(program, Groups):
        return _groups_formula(program, table, tables)
    if program.place is not None:
        return _place_formula(program, table, tables)
    return _rank_formula(program, table, tables)


def _group_figures(table: CatalogTable, catalog: Catalog, program: "Groups | Rank") -> str | None:
    """A key's groups and their figures over whole ranges, as the names a LET binds: k the different filled keys, n each
    group's lines that count (the lines the conditions keep; with a measure, those holding a number), f its figure.
    None where the lines have no plain criteria, the figure is no count, total or average of one column, a cell of
    that column holds text, which a sheet's count of filled cells would count as a number, or the groups are no values of
    the key (a date's years, the groups no column lists)."""
    key, function, measure, criteria = program.key, program.function, program.measure, _criteria(catalog, program.where)
    if criteria is None or not _plain_range(table) or key.position == SECTION or function not in (COUNT, SUM, AVG) or program.grain is not None:
        return None
    keys = _range(table, key.position)
    groups = f'k,UNIQUE(FILTER({keys},{keys}<>""))'
    tail = "," + ",".join(criteria) if criteria else ""
    if function == COUNT:
        return f"{groups},n,COUNTIFS({keys},k{tail}),f,n"
    if not isinstance(measure, Col) or any(folded is not None and number is None for folded, number in zip(table.folds[measure.position], table.numbers[measure.position])):
        return None
    values = _range(table, measure.position)
    figure = f"SUMIFS({values},{keys},k{tail})" if function == SUM else f"IF(n>0,AVERAGEIFS({values},{keys},k{tail}),0)"
    return f'{groups},n,COUNTIFS({keys},k,{values},"<>"{tail}),f,{figure}'


def _groups_test(program: Groups, table: CatalogTable, tables: RequestTables) -> tuple[str, str] | None:
    """The kept groups over whole ranges: the names of each different key's figure (_group_figures), and the test of the
    groups with lines whose figure compares with the number. None where the figures have no plain ranges."""
    figures = _group_figures(table, tables.catalog, program)
    if figures is None:
        return None

    def against(number: float | None) -> str:
        if number is None:      # the average of the groups' own figures, or the measure's own
            return "AVERAGE(FILTER(f,n>0))" if program.kept == KEPT_AVERAGE else f"AVERAGE({_range(table, program.measure.position)})"
        whole = Agg(program.function, program.measure, program.table, program.where)
        if program.share:
            return f"{number_text(number)}*{_agg_formula(whole, table, tables).lstrip('=')}"
        return number_text(number) if program.function == COUNT else _bound(table, program.measure.position, number)
    return figures, "(n>0)" + "".join(f"*(f{_VERDICT_FORMULA[op]}{against(number)})" for op, number in program.bounds)


def _groups_formula(program: Groups, table: CatalogTable, tables: RequestTables) -> str:
    """The kept groups (_groups_test) counted, or listed with the largest figure first. Where the figures have no plain
    ranges, the read-as and the cells state it."""
    held = _groups_test(program, table, tables)
    if held is None:
        return "=NA()"
    figures, kept = held
    if program.listing:
        listed = f"SORTBY(FILTER(k,{kept}),FILTER(f,{kept}),-1,FILTER(k,{kept}),1)"
        if program.named is not None:     # each with the name its line has
            return f"=LET({figures},g,{listed},HSTACK(g,XLOOKUP(g,{_range(table, program.key.position)},{_range(table, program.named.position)})))"
        return f"=LET({figures},{listed})"
    return f"=LET({figures},SUMPRODUCT({kept}))"


def _kept_rank_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """The top of the groups a figure of their own keeps (Rank.kept): g the keys of those kept (_groups_test), v the
    figure each is ranked by. Where the figures have no plain ranges, the read-as and the cells state it."""
    kept = _groups_test(program.kept, table, tables)
    if kept is None:
        return "=NA()"
    figures, passing = kept
    criteria = _criteria(tables.catalog, program.where)
    keyed = f"{_range(table, program.key.position)},g" + ("," + ",".join(criteria) if criteria else "")
    figure = f"COUNTIFS({keyed})" if program.function == COUNT else f"{_IFS[program.function]}({_range(table, program.measure.position)},{keyed})"
    groups = f"g,LET({figures},FILTER(k,{passing})),v,{figure}"
    if program.figure:     # the top group's own figure
        return f"=LET({groups},{'MAX' if program.direction == HIGHEST else 'MIN'}(v))"
    ordered = f"SORTBY(g,v,{-1 if program.direction == HIGHEST else 1},g,{-1 if program.tie == TIE_DOWN else 1})"     # tied groups by their key, as the query orders them
    if program.nth > 1 and program.tie is None:     # every group with the figure of that place
        return f"=LET({groups},FILTER({ordered},SORT(v,1,{-1 if program.direction == HIGHEST else 1})={'LARGE' if program.direction == HIGHEST else 'SMALL'}(UNIQUE(v),{program.nth})))"
    return f"=LET({groups},{f'TAKE({ordered},{program.count})' if program.count > 1 else f'INDEX({ordered},{program.nth})'})"


def _place_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """The place the named line or group holds: one more than those whose figure stands before its own. A group's over
    the groups' figures (_group_figures); a line's a COUNTIFS of the measure against the named line's own cell. Where
    those have no plain ranges, or nothing is named, the read-as and the cells state it."""
    catalog = tables.catalog
    before = ">" if program.direction == HIGHEST else "<"
    if program.entity == ENTITY_GROUP:
        figures = _group_figures(table, catalog, program)
        if figures is None:
            return "=NA()"
        named = _plainly(_value_words(catalog, program.place.column, program.place.value))
        return f'=LET({figures},own,MATCH("{named}",k,0),IF(INDEX(n,own)>0,SUMPRODUCT((n>0)*(f{before}INDEX(f,own)))+1,NA()))'
    criteria = _criteria(catalog, program.where)
    named, _before = _placed_lines(program, table, kept_lines(program, table, index_of(table)))
    if criteria is None or named is None or not isinstance(program.measure, Col) or not _plain_range(table):
        return "=NA()"
    measure = _range(table, program.measure.position)
    own = _with_tab(table, named, _cell_address(table, named, program.measure.position))
    return f'=COUNTIFS({measure},"{before}"&{own}{"," + ",".join(criteria) if criteria else ""})+1'


def _hour_test(range_: str, condition: InHours) -> str:
    """A part of the day as one array's test of each cell (semantics.cell_time): the cell writes a time (a text that
    holds one, or a typed day's fraction), and its hour, read by HOUR or from the two digits before the text's first
    colon ("2023-01-09 18:00:35+00:00", which no sheet reads as a time), falls from the part's first hour up to its
    last, or, over midnight, from the first on or before the last. A day alone writes no time and is no hour's."""
    hour = f"IFERROR(HOUR({range_}),VALUE(MID({range_},SEARCH(\":\",{range_})-2,2)))"
    tests = [f"({hour}{op}{bound})" for op, bound in ((">=", condition.start), ("<", condition.end)) if bound is not None]
    bounds = f"*(({'+'.join(tests)})>0)" if condition.over_midnight else "".join(f"*{test}" for test in tests)
    return f'(((ISNUMBER(SEARCH(":",{range_}))+(IFERROR(MOD({range_},1),0)>0))>0){bounds})'


def _filter_array(catalog: Catalog, where: tuple[Condition, ...]) -> str | None:
    """Conditions as one array of 1s and 0s over a table's ranges (GROUPBY's filter), or None when one has no plain test."""
    tests = []
    for condition in where:
        if isinstance(condition, Either):     # a line either test passes: the two added, above none
            sides = [_filter_array(catalog, (side,)) for side in condition.sides]
            if None in sides:
                return None
            tests.append(f"(({sides[0]}+{sides[1]})>0)")
            continue
        if isinstance(condition, InPeriods):     # a day in any of the periods, which share no day
            sides = [_filter_array(catalog, (side,)) for side in condition.each]
            if None in sides:
                return None
            tests.append(f"({'+'.join(sides)})")
            continue
        if isinstance(condition, InHours):     # a cell that writes a time, its hour of the day against the part's whole hours
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            tests.append(_hour_test(range_, condition))
            continue
        if isinstance(condition, (Both, FigureBetween)):       # a line both tests pass: the two multiplied
            sides = [_filter_array(catalog, (side,)) for side in condition.sides]
            if None in sides:
                return None
            tests.append(f"({sides[0]}*{sides[1]})")
            continue
        if isinstance(condition, (Equals, Compare, Between, Contains, InPeriod, InYears, IsBlank, CompareLength, CompareOwn)):
            table = catalog.table(condition.column.table)
            range_ = _range(table, condition.column.position)
            if isinstance(condition, (Equals, Contains)) and (form := table.list_forms.get(condition.column.position)) is not None and form.breaks:     # a line break between two items reads as the query reads it
                range_ = f'TRIM(SUBSTITUTE({range_},CHAR(10),"{form.mark} "))'
        if isinstance(condition, Equals):
            value = number_text(condition.value) if isinstance(condition.value, (int, float)) else '"' + _value_words(catalog, condition.column, condition.value).replace('"', '""') + '"'
            tests.append(f"({range_}={value})")
        elif isinstance(condition, Compare):
            tests.extend(f"({range_}{_VERDICT_FORMULA[op]}{_bound(table, condition.column.position, number)})" for op, number in condition.bounds)
        elif isinstance(condition, CompareOwn) and condition.grain is not None:     # a filled date's year, or year-month, against that of the column's latest or earliest day
            part = "YEAR({})" if condition.grain == GRAIN_YEAR else 'TEXT({},"yyyy-mm")'
            tests.append(f'(({range_}<>"")*({part.format(range_)}={part.format(f"{_SHEET_FUNCTION[condition.function]}({range_})")}))')
        elif isinstance(condition, CompareOwn):     # a number cell, or what a line comes to, against the same of the whole column: a multiple of it, or between a band's two ends
            figure, held = (range_, f"ISNUMBER({range_})") if isinstance(condition.measure, Col) else _worked_ranges(condition.measure, table, hours=True)
            own = range_ if isinstance(condition.measure, Col) else f"IF({held},{figure})"
            if condition.within is not None:
                low, high = _within_formula(condition, own)
                met = f"({figure}>={low})*({figure}<={high})"
            else:
                met = f"({figure}{_VERDICT_FORMULA[condition.op]}{_own_formula(condition, own)})"
            tests.append(f"({held}*{met})" if isinstance(condition.measure, Col) else f"({held}*IFERROR({met},0))")
        elif isinstance(condition, CompareLength):     # a filled cell's characters, items or words against the number
            counted = _count_formula(range_, catalog.table(condition.column.table), condition.column.position, condition.measure.characters)
            tests.append(f'(({counted}{_VERDICT_FORMULA[condition.op]}{number_text(condition.number)})*({range_}<>""))')
        elif isinstance(condition, Contains) and condition.anchor in WORDS_AT:     # Excel and Sheets share no function that knows where a word ends
            return None
        elif isinstance(condition, Contains) and condition.negated:     # a filled cell the part is not found in, or does not begin or end with
            tests.append(f'({_part_test(condition, range_, negated=True)}*({range_}<>""))')
        elif isinstance(condition, Contains):
            tests.append(_part_test(condition, range_))
        elif isinstance(condition, InPeriod) and condition.span.start is not None:
            tests.append("*".join(f'({range_}{op}DATEVALUE("{day}"))' for op, day in condition.span.bounds))
        elif isinstance(condition, InPeriod) and condition.span.months:     # a day whose month is the one named, or one of several, of any year
            tests.append(f"(ISNUMBER({range_})*(({'+'.join(f'(MONTH({range_})={month})' for month in condition.span.months)})>0))")
        elif isinstance(condition, InYears):
            tests.append(f"({range_}>={condition.first})*({range_}<={condition.last})")
        elif isinstance(condition, Between):
            low, high = (_bound(table, condition.column.position, number) for number in (condition.low, condition.high))
            tests.append(f"({range_}{condition.ops[0]}{low})*({range_}{condition.ops[1]}{high})")
        elif isinstance(condition, IsBlank):
            tests.append(f'({range_}{"<>" if condition.filled else "="}"")')
        elif isinstance(condition, CompareDays):     # a line holding a day in both: its later day less its earlier against the number
            dated = catalog.table(condition.column.table)
            start, end = (_range(dated, column.position) for column in measure_columns(condition.measure))
            times, over = DAY_UNITS[condition.unit] if isinstance(condition.apart, DaysBetween) and condition.unit in DAY_UNITS else (1, 1)
            whichever = "ABS" if isinstance(condition.measure, Size) else ""
            tests.append(f"(ISNUMBER({start})*ISNUMBER({end})*IFERROR({whichever}({_apart_formula(condition.apart, start, end)}){_VERDICT_FORMULA[condition.op]}{number_text(condition.number * over / times)},0))")
        elif isinstance(condition, CompareEach):     # how many of the line's cells meet the limit
            table = catalog.table(condition.column.table)
            met = "+".join(f"ISNUMBER({cells})*({cells}{_VERDICT_FORMULA[condition.op]}{_bound(table, column.position, condition.number)})"
                           for column in condition.columns for cells in (_range(table, column.position),))
            tests.append(f"(({met}){'=' if condition.low == condition.high else '<=' if condition.low == 0 else '>='}{condition.low or condition.high})")
        elif isinstance(condition, CompareFigure):     # a line that has the figure worked out from its cells, against the number
            figure, held = _worked_ranges(condition.measure, catalog.table(condition.column.table), hours=True)
            tests.append(f"({held}*IFERROR({figure}{_VERDICT_FORMULA[condition.op]}{number_text(condition.number)},0))")
        elif isinstance(condition, CompareColumns):     # a line filled in both, the one cell against the other: numbers, texts, or dates, a time of day dropped where the days are compared
            pair = catalog.table(condition.column.table)
            left, right = (_range(pair, column.position) for column in (condition.column, condition.other))
            filled = f'({left}<>"")*({right}<>"")' if condition.of == CELL_TEXTS else f"ISNUMBER({left})*ISNUMBER({right})"
            sides = (f"INT({left})", f"INT({right})") if condition.of == CELL_DAYS else (left, _times_formula(condition.factor) + right)
            tests.append(f"({filled}*IFERROR({sides[0]}{_VERDICT_FORMULA[condition.op]}{sides[1]},0))")
        else:
            return None
    return "*".join(tests)


def _part_test(condition: Contains, range_: str, negated: bool = False) -> str:
    """A text part's test over a range where the query holds it: anywhere in the cell (SEARCH), or at its start or its
    end (the cell's first or last letters, LEFT or RIGHT, which a sheet compares with the part as the query does, case
    aside). Until 2026-12-24 a part held to an end was searched anywhere: a breakdown of the names that begin with "v"
    kept "Kuwait" in its sheet's filter, and inside both parts or a negation such a part had no test (=NA())."""
    if condition.anchor in ITEMS:     # the forms the query reads (semantics.item_forms), added: a cell passes that has any
        ways = {"is": '({range}="{piece}")', "starts": '(LEFT({range},{size})="{piece}")', "ends": '(RIGHT({range},{size})="{piece}")', "holds": 'ISNUMBER(SEARCH("{piece}",{range}))'}
        tests = "+".join(ways[way].format(range=range_, piece=_plainly(piece) if way == "holds" else piece.replace('"', '""'), size=len(piece))
                         for way, piece in item_forms(condition.text, ITEMS[condition.anchor]))
        return f'(({tests}){"=0" if negated else ">0"})'
    if condition.anchor == ANYWHERE:
        return f'ISERROR(SEARCH("{_plainly(condition.text)}",{range_}))' if negated else f'ISNUMBER(SEARCH("{_plainly(condition.text)}",{range_}))'
    part, anchor = part_sought(condition.text, condition.anchor)
    quoted = part.replace('"', '""')
    return f'({"LEFT" if anchor == STARTS else "RIGHT"}({range_},{len(part)}){"<>" if negated else "="}"{quoted}")'


def _together_formula(program: Breakdown, parts: "list[str]", catalog: Catalog) -> str:
    """Several figures side by side, of the formula of each: on one row; or a row a column, its name first; or a row a
    group, the groups of the first figure's formula, whose lines the others' are too, and each other figure's column."""
    if "=NA()" in parts:
        return "=NA()"
    plain = [part.lstrip("=") for part in parts]
    if program.by_column:
        wide = len(program.figures) if program.bounds is None else 1
        named = [_name(catalog, column).replace('"', '""') for column in program.measure.columns]
        return "=VSTACK(" + ",".join(f'HSTACK("{name}",{",".join(plain[at * wide:(at + 1) * wide])})' for at, name in enumerate(named)) + ")"
    if not program.groups:
        return f"=HSTACK({','.join(plain)})"
    return f"=HSTACK({','.join([plain[0], *(f'DROP({part},,{len(program.groups)})' for part in plain[1:])])})"


def _breakdown_formula(program: Breakdown, table: CatalogTable, tables: RequestTables) -> str:
    """GROUPBY over the groups' ranges and the measure's, the kept lines as its filter; a band, a printed line inside the
    range or a measure computed line by line has no plain range, and is stated by its read-as and cells."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table) or any(column.position == SECTION for column in program.groups) or any(program.grains) or program.function in (GROUP_CALC, RATIO):
        return "=NA()"
    if program.function == COUNT:
        values, function = _range(table, program.groups[0].position), "COUNTA"
    elif program.function == COUNT_DISTINCT:     # the different cells of each group that are not blank
        values, function = _range(table, program.measure.position), _SHEET_DIFFERENT
    elif isinstance(program.measure, Col) or worked_out(program.measure) or isinstance(program.measure, (DaysBetween, YearsBetween)) and _over_ranges(program.measure, table):
        values, function = _range_terms(program.measure, table, program.function), _SHEET_FUNCTION[program.function]
    else:
        return "=NA()"
    ranges = [_range(table, column.position) for column in program.groups]
    fields = ranges[0] if len(ranges) == 1 else "HSTACK(" + ",".join(ranges) + ")"
    return f"=GROUPBY({fields},{values},{function},0,0" + (f",,{tests})" if tests else ")")


def _agg_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    catalog = tables.catalog
    if program.function == COLUMN_COUNT:     # the sheet's own columns: the headers from its first to its last
        return _columns_formula(table)
    if isinstance(program.measure, InUnit):     # the column's own figure, then worked out in the unit asked
        return "=" + _unit_formula(_formula(replace(program, measure=program.measure.column), tables).removeprefix("="), program.measure)
    if program.function == LONGEST_RUN:     # the longest run of kept lines: FREQUENCY counts the kept rows between misses
        tests = _filter_array(catalog, program.where)
        if not tests or not _plain_range(table):
            return "=NA()"
        rows = f"ROW({_range(table, 0)})"
        return f"=MAX(FREQUENCY(IF({tests},{rows}),IF(NOT({tests}),{rows})))"
    if program.function == RATIO:     # the total of the one over the total of the other, each as its own formula writes it
        one, other = (_agg_formula(replace(program, function=SUM, measure=side), table, tables).removeprefix("=") for side in (program.measure.left, program.measure.right))
        if "NA()" in (one, other) or not all(table.holds_both(program.measure, i) for i in kept_lines(program, table, index_of(table))):
            return "=NA()"            # nor a margin where a line holds one of its two and is in neither total: stated by its read-as and cells
        return f"=({one}{_tens(program.measure.powers[0])})/({other}{_tens(program.measure.powers[1])})"
    criteria = _criteria(catalog, program.where)
    whole = _plain_range(table) and program.absent is None     # an absence is no criterion: the cells of the lines it keeps are listed
    plain = criteria is not None and whole
    # either of two conditions is no COUNTIFS criterion, nor is any of several periods or a limit several cells of a line are
    # held to: the lines' tests as one array, counted or multiplied in
    either = _filter_array(catalog, program.where) if any(isinstance(condition, (Either, InPeriods, CompareEach)) for condition in program.where) and whole and program.taken is None and not program.summaries else None
    if (either is None and any(isinstance(condition, InHours) or isinstance(condition, InPeriod) and len(condition.span.months) > 1 for condition in program.where)
            and whole and program.taken is None and not program.summaries):
        either = _filter_array(catalog, program.where)     # a part of the day, or several months of any year, is no COUNTIFS criterion: each line's hour or month, tested in the one array
    if either and program.function == COUNT:
        return f"=SUMPRODUCT(--({either}))"
    if either and program.function == SUM and isinstance(program.measure, Col) and not program.magnitude:
        return f"=SUMPRODUCT({_range(table, program.measure.position)},--({either}))"
    # nor is a line's days between two of its dates, two of its cells against each other, or a figure worked out from its columns: the lines' tests as one array, counted
    apart = _filter_array(catalog, program.where) if any(isinstance(condition, (CompareDays, CompareColumns, CompareFigure, FigureBetween)) for condition in program.where) and whole and program.taken is None and not program.summaries else None
    if apart and program.function == COUNT:
        return f"=SUMPRODUCT(--({apart}))"
    if program.function == COUNT:
        if plain and criteria and program.taken is None:     # lines taken by place are no whole range: their cells are listed
            return f"=COUNTIFS({','.join(criteria)})"
        cells = compress(cells_used(program, tables, ()))
        return "=COUNTA(" + ",".join(cells) + ")" if cells else "=0"
    if program.function == COUNT_DISTINCT and program.items:     # a list's items: stated by its read-as and cells
        return "=NA()"
    if program.function == COUNT_DISTINCT and program.also is not None:
        # the different lines of the two ranges side by side, a line blank in either left out, counted; none kept is 0
        tests = _filter_array(catalog, program.where)
        if tests is None or not _plain_range(table):
            return "=NA()"
        first, second = _range(table, program.measure.position), _range(table, program.also.position)
        kept = f'({first}<>"")*({second}<>"")' + (f"*{tests}" if tests else "")
        return f"=IFERROR(ROWS(UNIQUE(FILTER(HSTACK({first},{second}),{kept}))),0)"
    if program.function == COUNT_DISTINCT:
        cells = compress(cells_used(Show(program.table, (program.measure,), program.where, listing=True, absent=program.absent), tables, ()))
        if worked_group(program.grain):     # its groups are in no cell: the read-as line and the cells state them
            return "=NA()"
        if program.grain is not None:     # the years, or the year-months, of the kept dates
            part = "YEAR({})" if program.grain == GRAIN_YEAR else 'TEXT({},"yyyy-mm")'
            return "=COUNTA(UNIQUE(" + part.format("VSTACK(" + ",".join(cells) + ")") + "))" if cells else "=0"
        return "=COUNTA(UNIQUE(VSTACK(" + ",".join(cells) + ")))" if cells else "=0"
    if program.function in (PERCENTILE, CORRELATION):
        return _two_argument_formula(program, table, tables, plain and not criteria)
    if program.taken is not None and program.taken.by_column:
        written = _taken_by_column_formula(program, table, tables)
        if written is not None:
            return written
    if program.taken is not None and program.taken.by_number:
        written = _taken_formula(program, table, tables)
        if written is not None:
            return written
    multiplied = _product_formula(program, table, catalog)     # a total of two columns multiplied line by line
    if multiplied is not None:
        return f"=ABS({multiplied})" if program.magnitude else f"={multiplied}"
    function = program.function
    if isinstance(program.measure, Col) and plain and program.taken is None and (not criteria or function in _IFS):     # no MEDIANIFS: its kept cells are listed
        target = _range(table, program.measure.position)
        body = f"{_IFS[function]}({target},{','.join(criteria)})" if criteria else f"{_SHEET_FUNCTION[function]}({target})"
    elif isinstance(program.measure, (DaysBetween, YearsBetween)):     # each kept line's later day less its earlier
        body = _days_formula(program, table, tables)
    elif isinstance(program.measure, (RowArithmetic, PercentOf, LineAmount, Size, Across, AverageAcross, Words)) and not program.cells:     # cell by cell, the cells are listed
        body = _arithmetic_formula(program, table, tables)
    else:
        cells = compress(cells_used(program, tables, ()))
        body = f"{_SHEET_FUNCTION[function]}({','.join(cells)})" if cells else "0"
    return f"=ABS({body})" if program.magnitude else f"={body}"


def _taken_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str | None:
    """A figure of the highest or lowest numbers of its own measure (language.Taken.by_number) as a spreadsheet writes
    it, SUM(LARGE(range, {1,2,3})): the places as many as the lines taken, which are fewer than asked where fewer hold
    a number. Under conditions the numbers are those of the lines they keep (FILTER over the conditions as one array,
    a blank or a text cell left out as the figure leaves it out). None where no line is taken, the range holds a line
    that is no data or a condition has no plain test: the taken cells are listed, the same number on these cells."""
    taken = len(kept_lines(program, table, index_of(table)))
    tests = _filter_array(tables.catalog, program.where)
    if not taken or tests is None or not _plain_range(table):
        return None
    numbers = _range(table, program.measure.position)
    if tests:
        numbers = f"FILTER({numbers},ISNUMBER({numbers})*{tests})"
    places = ",".join(str(place) for place in range(1, taken + 1))
    return f"={_SHEET_FUNCTION[program.function]}({'LARGE' if program.taken.end == HIGHEST else 'SMALL'}({numbers},{{{places}}}))"


def _taken_by_column_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str | None:
    """A figure of the lines holding another column's highest or lowest values (language.Taken.by) as a spreadsheet
    writes it: the figure's numbers, a blank or a text cell left out as the figure leaves it out, sorted by the other
    column's values and the first ``count`` of them taken, =AVERAGE(TAKE(SORTBY(FILTER(numbers, kept), FILTER(order,
    kept), -1), 10)). SORTBY keeps tied lines as the sheet lists them, as the figure does; the kept lines are those that
    hold a value in the order column (a number of a number column, any cell of a date column) and meet the
    conditions as one array. =NA() where no line is taken; None where the range holds a line that is no data, a
    condition has no plain test, or a date column holds a cell that is no day ("n/a" is no blank, and a sheet sorts a
    text above its dates): the taken cells are listed, the same number on these cells."""
    if not kept_lines(program, table, index_of(table)):
        return "=NA()"
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table):
        return None
    by = program.taken.by.position
    if table.is_date_column(by) and any(day is None and is_filled(line.cells.get(by)) for day, line in zip(table.days[by], table.lines)):
        return None
    numbers, order = _range(table, program.measure.position), _range(table, by)
    held = f'({order}<>"")' if table.is_date_column(by) else f"ISNUMBER({order})"
    kept = held + (f"*{tests}" if tests else "")
    figure = f'FILTER(IF(ISNUMBER({numbers}),{numbers},""),{kept})'
    return f"={_SHEET_FUNCTION[program.function]}(TAKE(SORTBY({figure},FILTER({order},{kept}),{-1 if program.taken.end == HIGHEST else 1}),{program.taken.count}))"


def _paired_lines(program: Agg, table: CatalogTable, kept: list[int]) -> list[int]:
    """Of the kept lines, those a correlation pairs: the ones holding a number in both of its columns."""
    first, second = table.numbers[program.measure.position], table.numbers[program.also.position]
    return [i for i in kept if first[i] is not None and second[i] is not None]


def _stacked(cells: tuple[str, ...]) -> str | None:
    """Kept cells as the one array a function of an array reads: the range they make, or their ranges stacked; None of none."""
    held = compress(cells)
    return None if not held else held[0] if len(held) == 1 else "VSTACK(" + ",".join(held) + ")"


def _two_argument_formula(program: Agg, table: CatalogTable, tables: RequestTables, whole: bool) -> str:
    """A percentile's formula, PERCENTILE(numbers, share of the way up), and a correlation's, CORREL(numbers, numbers):
    over the columns' whole ranges where no condition keeps lines of a plain range (``whole``), else over the kept
    cells as one array (no PERCENTILEIFS and no CORRELIFS, as no MEDIANIFS), a correlation's two arrays line beside
    line, of the lines holding both numbers. NA() where no cell is kept: of nothing there is no such figure."""
    function = _SHEET_FUNCTION[program.function]
    if program.function == PERCENTILE:
        numbers = _range(table, program.measure.position) if whole else _stacked(cells_used(program, tables, ()))
        return "=NA()" if numbers is None else f"={function}({numbers},{number_text(program.level / 100)})"
    columns = (program.measure, program.also)
    if whole:
        return f"={function}({','.join(_range(table, column.position) for column in columns)})"
    lines = _paired_lines(program, table, kept_lines(program, table, index_of(table)))
    sides = [[_cell_address(table, i, column.position) for i in lines] for column in columns]
    if not lines or any(address is None for side in sides for address in side):
        return "=NA()"
    return f"={function}({','.join(_stacked(tuple(_with_tab(table, i, address) for i, address in zip(lines, side))) for side in sides)})"


def _multiplied(measure) -> bool:
    """Two columns multiplied line by line."""
    return isinstance(measure, RowArithmetic) and measure.op == TIMES and isinstance(measure.left, Col) and isinstance(measure.right, Col)


def _over_ranges(measure: Measure, table: CatalogTable, function: str | None = None) -> bool:
    """Whether what a table's lines come to can be worked out over their columns' whole ranges: the ranges hold the
    data lines alone, no cell of them holds a text, which no sheet multiplies, and every line comes to a figure. A
    range counts a blank 0, so a line left out for one still adds nothing to a total of units times a price; units
    times (a blank price less a cost) is less than nothing. How long lies between a line's two dates needs a day in
    both on every line: a blank is day 0 of the calendar there."""
    if isinstance(measure, (DaysBetween, YearsBetween)):
        return _plain_range(table) and all(table.line_value(measure, i) is not None for i in range(len(table.lines)))
    texts = any(number is None and folded is not None for column in measure_columns(measure) for number, folded in zip(table.numbers[column.position], table.folds[column.position]))
    if texts or not _plain_range(table):
        return False
    product = _multiplied(measure) or isinstance(measure, PercentOf) or isinstance(measure, LineAmount) and measure.cost is None
    return function == SUM and product or all(table.line_value(measure, i) is not None for i in range(len(table.lines)))


def _product_formula(program: Agg, table: CatalogTable, catalog: Catalog) -> str | None:
    """A total of two columns multiplied line by line as SUMPRODUCT over the two whole ranges ("the total of price
    times quantity": =SUMPRODUCT(prices,quantities)). A cell of either range that is blank or holds text counts 0 in a
    SUMPRODUCT of ranges given apart, so its line adds nothing: the same total as leaving the line out, which the
    figure does. A line's amount (language.LineAmount) is one array worked out from its columns' ranges,
    =SUMPRODUCT(units*(prices*(1-shares)-costs)), where they say what its lines do (_over_ranges). The
    conditions, where any, are the lines' tests as one more array of 1s and 0s (_filter_array). None
    for any other figure: an average, a lowest or a highest must leave such a line out, not count it 0, so its kept
    lines are written out (_arithmetic_formula), as a total's are where the range holds more than the table's data
    lines, the lines are taken by place, or a condition has no plain test."""
    amount = isinstance(program.measure, LineAmount) and _over_ranges(program.measure, table, SUM)
    if program.function != SUM or not (amount or _multiplied(program.measure)) or program.taken is not None or program.summaries or not _plain_range(table):
        return None
    tests = _filter_array(catalog, program.where)
    if tests is None:
        return None
    ranges = _range_terms(program.measure, table) if amount else f"{_range(table, program.measure.left.position)},{_range(table, program.measure.right.position)}"
    hours = "" if amount else "24*" * sum(table.in_hours(column.position) for column in (program.measure.left, program.measure.right))     # each column of hours and minutes, a part of a day to the sheet
    return f"{hours}SUMPRODUCT({ranges},--({tests}))" if tests else f"{hours}SUMPRODUCT({ranges})"


def _weighted_formula(program: Calc, catalog: Catalog) -> str | None:
    """One column's average weighted by another over the two whole ranges (language.weighted_average):
    =SUMPRODUCT(figures,weights)/SUMPRODUCT(--ISNUMBER(figures),weights). A blank or a text cell of either range counts 0
    in a SUMPRODUCT, so a line with no number in the figure adds nothing to the top (its product is left out) and, by
    ISNUMBER, nothing to the bottom (its weight is not added); a line with no number in the weight adds nothing to
    either. The conditions, where any, are one more array of 1s and 0s on each side (_filter_array). None for any other
    calc, and where the range holds more than the table's data lines or a condition has no plain test: the two sides'
    own formulas then (their kept cells written out)."""
    weighted = weighted_average(program)
    if weighted is None:
        return None
    table = catalog.table(program.left.table)
    tests = _filter_array(catalog, program.left.where) if _plain_range(table) else None
    if tests is None or program.left.taken is not None or program.left.summaries:
        return None
    figures, weights = (_beside(column, table, _range(table, column.position)) for column in weighted)
    kept = f",--({tests})" if tests else ""
    return f"=SUMPRODUCT({figures},{weights}{kept})/SUMPRODUCT(--ISNUMBER({figures}),{weights}{kept})"


def _worked_ranges(measure: Measure, table: CatalogTable, hours: bool = False) -> tuple[str, str]:
    """A figure worked out from a line's number columns (language.CompareFigure) over their whole ranges, and the test of
    the lines that have it: a number in each of them, or in any where a blank side counts 0. A sheet's subtraction reads a
    blank as 0 too but no text, so a column holding one ("n/a") counts 0 where its cell is no number. hours: a column of
    hours and minutes as its hours (_beside), for a figure held against a number of them."""
    if isinstance(measure, Col):
        cells = _range(table, measure.position)
        return _beside(measure, table, cells) if hours else cells, f"ISNUMBER({cells})"
    if isinstance(measure, Size):
        figure, held = _worked_ranges(measure.measure, table, hours)
        return f"ABS{figure}", held
    if isinstance(measure, PercentOf):
        (figure, held), (rate, stated) = (_worked_ranges(side, table, hours) for side in (measure.measure, measure.rate))
        return f"({figure}*{rate}{'' if measure.whole == 1 else '/100'})", f"{held}*{stated}"
    if isinstance(measure, LineAmount):     # what a line comes to: the price it needs, and no share or cost where the cell is no number
        needed = [column for column in (measure.units, measure.price, measure.share if measure.amount == AMOUNT_SHARE else None) if column is not None]
        cells = [None if column is None else _worked_ranges(column, table, hours) for column in (measure.units, measure.price, measure.share, measure.cost)]
        terms = [cell and (cell[0] if column in needed else f"IF({cell[1]},{cell[0]},0)") for column, cell in zip((measure.units, measure.price, measure.share, measure.cost), cells)]
        return _amount_terms(measure, *terms), "*".join(_worked_ranges(column, table, hours)[1] for column in needed)
    if isinstance(measure, AverageAcross):     # their sum over how many of them are numbers, a line of none out
        cells = [_worked_ranges(column, table, hours) for column in measure.columns]
        filled = "+".join(held for _figure, held in cells)
        return f"(({'+'.join(f'IF({held},{figure},0)' for figure, held in cells)})/({filled}+(({filled})=0)))", f"(({filled})>0)"
    op, sides, powers = (PLUS, measure.columns, (0,) * len(measure.columns)) if isinstance(measure, Across) else (measure.op, (measure.left, measure.right), measure.powers)
    worked = [_worked_ranges(side, table, hours) for side in sides]
    if op in (PLUS, MINUS) and not getattr(measure, "both", False):     # a side worked out itself leaves out the line that has none (language.needed_sides)
        needed = needed_sides(measure) if isinstance(measure, RowArithmetic) else ()
        held = "*".join(test for side, (_figure, test) in zip(sides, worked) if side in needed) or f"(({'+'.join(test for _figure, test in worked)})>0)"
        texts = [side not in needed and not isinstance(side, Across) and any(folded is not None and number is None for column in measure_columns(side) for folded, number in zip(table.folds[column.position], table.numbers[column.position])) for side in sides]
        figures = [f"IF({test},{figure},0)" if written else figure for (figure, test), written in zip(worked, texts)]
    else:
        figures = [figure for figure, _test in worked]
        needed = [_worked_ranges(side, table, hours)[1] for side in (measure.left.left, measure.left.right)] if part_of_itself(measure) else [test for _figure, test in worked]
        held = "*".join(needed) + (f"*({figures[1]}<>0)" if op == OVER else "")
    return f"({op.join(figure + _tens(power) for figure, power in zip(figures, powers))})", held


def _arithmetic_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    """Row arithmetic adds line by line: a few kept lines written out, one term each, so it reads as the sheet does. Of
    more, a figure worked out from two columns stands over their whole ranges, the lines that have it and pass the
    conditions kept (_worked_ranges); written out it left out every line after the first 2,000, and a function takes
    255 terms in a sheet."""
    kept = kept_lines(program, table, index_of(table))
    tests = _filter_array(tables.catalog, program.where) if len(kept) > _MAX_LINES_ADDED and worked_out(program.measure) and program.taken is None and not program.summaries and _plain_range(table) else None
    if tests is not None:
        figure, held = _worked_ranges(program.measure, table)
        return f"{_SHEET_FUNCTION[program.function]}(FILTER({figure},{held}{'*' + tests if tests else ''}))"
    terms = []
    for i in kept[:_MAX_CELLS]:
        term = _line_term(program.measure, table, i)
        if term is not None:
            terms.append(term)
    function = _SHEET_FUNCTION[program.function]
    return f"{function}({','.join(terms)})" if terms else "0"


def _apart_formula(measure: "DaysBetween | YearsBetween", start: str, end: str) -> str:
    """The end's cells less the start's: the time between two dates (_span_formula), or the years they write or are dates of."""
    if isinstance(measure, DaysBetween):
        return _span_formula(start, end, measure.unit, measure.timed)
    first, last = (f"YEAR({cells})" if isinstance(side, DateOf) else cells for side, cells in ((measure.start, start), (measure.end, end)))
    return f"{last}-{first}"


def _days_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    """A figure of each kept line's days between two of its dates (language.DaysBetween) as a sheet subtracts two dates, or
    of its years between two columns (language.YearsBetween: _apart_formula), of the lines holding a date in both: over
    whole ranges where the kept lines are one array of tests (_filter_array), else the kept lines written out, one term
    each, as row arithmetic is."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table):
        return _arithmetic_formula(program, table, tables)
    start, end = (_range(table, column.position) for column in measure_columns(program.measure))
    kept = "*".join([f"ISNUMBER({start})", f"ISNUMBER({end})", *([tests] if tests else [])])
    return f"{_SHEET_FUNCTION[program.function]}(FILTER({_apart_formula(program.measure, start, end)},{kept}))"


def _span_formula(start: str, end: str, unit: str | None, timed: bool) -> str:
    """The time from one date to another as a sheet subtracts them: INT of the end less INT of the start, a time of day
    dropped as the engine's whole days drop it, or the one less the other where the span is timed; a sheet counts
    days, so in another unit times how many of it a day is, or over how many days it is: (end-start)*24 in hours."""
    days = f"{end}-{start}" if timed else f"INT({end})-INT({start})"
    if unit in (None, DAYS):
        return days
    seconds = span_seconds(unit)
    return f"({days})*{number_text(SECONDS_PER_DAY / seconds)}" if seconds < SECONDS_PER_DAY else f"({days})/{number_text(seconds / SECONDS_PER_DAY)}"


def _unit_formula(figure: str, measure: InUnit) -> str:
    """A figure of a column worked out in another unit (units.steps): AVERAGE(minutes)/60 in hours, (AVERAGE(degrees)-32)*5/9
    from Fahrenheit in Celsius. The average, the highest or the total of the converted cells is the converted figure of the cells."""
    less, times, over, plus = steps(measure.held, measure.unit)
    body = f"({figure}-{number_text(less)})" if less else figure
    return body + (f"*{number_text(times)}" if times != 1 else "") + (f"/{number_text(over)}" if over != 1 else "") + (f"+{number_text(plus)}" if plus else "")


def _words_formula(cells: str) -> str:
    """A cell's number of words as a sheet counts them: its spaces, trimmed, plus one."""
    return f'(LEN(TRIM({cells}))-LEN(SUBSTITUTE(TRIM({cells})," ",""))+1)'


def _items_formula(cells: str, table: CatalogTable, position: int) -> str:
    """A list cell's number of items as a sheet counts them (CatalogTable.list_forms). Of a list by a mark, its marks plus
    one ("Ann Lee, Bo Day"), its line breaks where the sheet writes an item to a line; NA() where a cell holds a mark
    that parts no items ("1,500 seats, a stage"), or a word joins two ("Ann Lee and Bo Day"). Of one in brackets, none in "[]", one in a cell written otherwise, else
    its separators plus one, a separator the column's quote, a comma, a space and the quote ("', '" between "['a',
    'b']"; ", " between numbers)."""
    form = table.list_forms[position]
    if form.mark != QUOTES:
        if any(text and text.count(form.mark) + 1 != len(split_items(text, form.mark, form.joint, form.whole, form.numbers)) for text in table.texts[position]):
            return "NA()"
        mark = "CHAR(10)" if form.breaks else f'"{form.mark}"'
        return f'(LEN({cells})-LEN(SUBSTITUTE({cells},{mark},""))+1)'
    quote = next((text[1] for text in table.texts[position] if text and len(text) > 2 and text[0] == "[" and text[1] in "'\""), "")
    separator = '"' + f"{quote}, {quote}".replace('"', '""') + '"'
    trimmed = f"TRIM({cells})"
    return (f'IF({trimmed}="[]",0,IF(LEFT({trimmed},1)<>"[",1,'
            f'(LEN({trimmed})-LEN(SUBSTITUTE({trimmed},{separator},"")))/LEN({separator})+1))')


def _count_formula(cells: str, table: CatalogTable, position: int, characters: bool = False) -> str:
    """A counted column's number per cell: its characters, a list's items, or prose's words."""
    if characters:
        return f"LEN({cells})"
    return _items_formula(cells, table, position) if position in table.list_columns else _words_formula(cells)


def _line_term(measure: Measure, table: CatalogTable, i: int) -> str | None:
    if isinstance(measure, Words):
        address = _cell_address(table, i, measure.column.position)
        return None if address is None or table.counted(measure.column.position, measure.characters)[i] is None else _count_formula(_with_tab(table, i, address), table, measure.column.position, measure.characters)
    if isinstance(measure, Col):
        address = _cell_address(table, i, measure.position)
        return None if address is None or table.numbers[measure.position][i] is None else _with_tab(table, i, address)
    if isinstance(measure, Size):
        inner = _line_term(measure.measure, table, i)
        return None if inner is None else f"ABS({inner})"
    if isinstance(measure, PercentOf):
        inner, rate = _beside(measure.measure, table, _line_term(measure.measure, table, i)), _line_term(measure.rate, table, i)
        return None if inner is None or rate is None else f"({inner}*{rate}{'' if measure.whole == 1 else '/100'})"
    if isinstance(measure, LineAmount):
        cells = [None if column is None else _beside(column, table, _line_term(column, table, i)) for column in (measure.units, measure.price, measure.share, measure.cost)]
        missing = cells[1] is None or (measure.units is not None and cells[0] is None) or (measure.amount == AMOUNT_SHARE and cells[2] is None)
        return None if missing else _amount_terms(measure, *cells)
    if isinstance(measure, DateOf):
        return _line_term(measure.column, table, i)
    if isinstance(measure, (DaysBetween, YearsBetween)):     # the line's later day less its earlier, a time of day dropped, where it holds both
        cells = [_cell_address(table, i, column.position) for column in measure_columns(measure)]
        if None in cells or table.line_value(measure, i) is None:
            return None
        return f"({_apart_formula(measure, *(_with_tab(table, i, cell) for cell in cells))})"
    if isinstance(measure, InUnit):
        term = _line_term(measure.column, table, i)
        return None if term is None else f"({_unit_formula(term, measure)})"
    if isinstance(measure, (Across, AverageAcross)):
        terms = [term for term in (_line_term(column, table, i) for column in measure.columns) if term is not None]
        return None if not terms else f"({'+'.join(terms)})" if isinstance(measure, Across) else f"AVERAGE({','.join(terms)})"
    if not table.holds_both(measure, i):
        return None
    left, right = _line_term(measure.left, table, i), _line_term(measure.right, table, i)
    if measure.op in (PLUS, MINUS) and not measure.both:
        if left is None and right is None or any(term is None and side in needed_sides(measure) for side, term in ((measure.left, left), (measure.right, right))):
            return None
        return f"({left or 0}{measure.op}{right or 0})"
    return None if left is None or right is None else f"({_beside(measure.left, table, left)}{measure.op}{_beside(measure.right, table, right)})"


def _amount_terms(measure: LineAmount, units: str | None, price: str, share: str | None, cost: str | None) -> str:
    """What a line comes to as a sheet writes it, of its cells or of its columns' ranges: (C2*(D2*(1-E2)-F2)). A blank
    share or cost is written nowhere: it takes nothing off."""
    amount = price
    if share is not None:
        share = f"{share}/100" if measure.percent else share
        amount = f"{price}*{share}" if measure.amount == AMOUNT_SHARE else f"{price}*(1{PLUS if measure.amount == AMOUNT_PLUS else MINUS}{share})"
    if cost is not None:
        amount = f"{amount}-{cost}" if units is None else f"({amount}-{cost})"
    return f"({amount})" if units is None else f"({units}*{amount})"


def _tens(power: int) -> str:
    """A formula's "times ten to power": *1000, /1000, or nothing."""
    return "" if not power else f"{'*' if power > 0 else '/'}1{'0' * abs(power)}"


def _range_terms(measure: Measure, table: CatalogTable, function: str | None = None) -> str:
    """Row arithmetic over whole columns, for a rank's MATCH: the measure's columns as ranges under its operators. A line
    without the figure is left out, but where ``function`` adds the lines up and the ranges say so themselves (_over_ranges)."""
    if isinstance(measure, (Col, DateOf)):
        return _range(table, measure_columns(measure)[0].position)
    if isinstance(measure, Words):
        return _count_formula(_range(table, measure.column.position), table, measure.column.position, measure.characters)
    if worked_out(measure) and any(table.is_data[i] and table.line_value(measure, i) is None for i in range(len(table.lines))) and not _over_ranges(measure, table, function):
        figure, held = _worked_ranges(measure, table)
        return f'IF({held},{figure},"")'
    if isinstance(measure, Size):
        return f"ABS({_range_terms(measure.measure, table)})"
    if isinstance(measure, Across):
        return "(" + "+".join(_range(table, column.position) for column in measure.columns) + ")"
    if isinstance(measure, AverageAcross):
        return _worked_ranges(measure, table)[0]
    if isinstance(measure, PercentOf):
        return f"({_beside(measure.measure, table, _range_terms(measure.measure, table))}*{_range(table, measure.rate.position)}{'' if measure.whole == 1 else '/100'})"
    if isinstance(measure, LineAmount):
        return _amount_terms(measure, *(None if column is None else _beside(column, table, _range(table, column.position)) for column in (measure.units, measure.price, measure.share, measure.cost)))
    if isinstance(measure, InUnit):
        return f"({_unit_formula(_range(table, measure.column.position), measure)})"
    if isinstance(measure, (DaysBetween, YearsBetween)):
        start, end = (_range(table, column.position) for column in measure_columns(measure))
        apart = _apart_formula(measure, start, end)
        if _over_ranges(measure, table):
            return f"({apart})"
        return f'IF(ISNUMBER({start})*ISNUMBER({end}),{apart},"")'     # a line with no day in either has none
    left, right = _range_terms(measure.left, table), _range_terms(measure.right, table)
    if measure.op in (TIMES, OVER):
        left, right = _beside(measure.left, table, left), _beside(measure.right, table, right)
    left, right = (f"({side}{_tens(power)})" if power else side for side, power in zip((left, right), measure.powers))
    return f"({left}{measure.op}{right})"


def _in_order(body: str, program: Show) -> str:
    """A listing's formula, in the order of its first column where the question asks for one."""
    return f"={body}" if program.order is None else f"=SORT({body},1,{-1 if program.order == HIGHEST else 1})"


def _whole_ranking(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """Every line or group in the order of a figure (Rank.every): the shown range beside the figure's, the lines the
    conditions keep and that hold a number, sorted by it; or a key's groups and their figures (_group_figures). Where the
    kept lines or the figure have no plain range, the read-as and the cells state it."""
    order = -1 if program.direction == HIGHEST else 1
    if program.entity == ENTITY_GROUP and program.kept is None and program.also is None and not (program.items or program.by_size or program.grain is not None):
        figures = _group_figures(table, tables.catalog, program)
        return "=NA()" if figures is None else f"=LET({figures},SORT(FILTER(HSTACK(k,f),n>0),{{2,1}},{{{order},{-1 if program.tie == TIE_DOWN else 1}}}))"
    tests = _filter_array(tables.catalog, program.where)
    measured = program.measure.column if isinstance(program.measure, DateOf) else program.measure
    if program.entity != ENTITY_LINE or tests is None or not _plain_range(table) or not isinstance(measured, Col) or any(column.position == SECTION for column in program.shown):
        return "=NA()"
    figure = _range(table, measured.position)
    shown = ",".join(_range(table, column.position) for column in program.shown)
    return f"=SORT(FILTER(HSTACK({shown},{figure}),ISNUMBER({figure}){f'*{tests}' if tests else ''}),{len(program.shown) + 1},{order})"


def _pairs_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """A rank of the pairs two keys make (Rank.also): GROUPBY over the two ranges side by side, a line blank in either
    left out, its rows ordered by the figure (the third column), the top ones taken or the one at the place asked.
    Where the kept lines, the figure or a key's groups have no plain range, the read-as and the cells state it."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table) or program.grain is not None or program.second is not None or (program.measure is not None and not isinstance(program.measure, Col)):
        return "=NA()"
    first, second = _range(table, program.key.position), _range(table, program.also.position)
    kept = f'({first}<>"")' + ("" if tables.catalog.names_key(program.key, program.also) else f'*({second}<>"")') + (f"*{tests}" if tests else "")
    if program.function == COUNT:
        values, function = first, "COUNTA"
    else:
        values, function = _range(table, program.measure.position), _SHEET_FUNCTION[program.function]
        kept += f'*({values}<>"")'
    groups = f"GROUPBY(HSTACK({first},{second}),{values},{function},0,0,{'-3' if program.direction == HIGHEST else '3'},{kept})"
    if program.nth > 1:     # every pair with the figure of that place
        return f"=LET(g,{groups},v,CHOOSECOLS(g,3),FILTER(g,v={'LARGE' if program.direction == HIGHEST else 'SMALL'}(UNIQUE(v),{program.nth})))"
    return f"=TAKE({groups},{program.count})"


def _rank_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    way = "MAX" if program.direction == HIGHEST else "MIN"
    if program.ends:       # the top of the ranking, and under it its other end, each as it is alone
        first, last = (_rank_formula(end, table, tables) for end in both_ends(program))
        return "=NA()" if "=NA()" in (first, last) else f"=VSTACK({first[1:]},{last[1:]})"
    if program.each is not None or program.function in (GROUP_CALC, RATIO) or program.function == COUNT_DISTINCT and (program.also is not None or program.kept is not None):     # a ranking inside each group, each group's figure worked out of two, or the different values of pairs or of groups a figure keeps: stated by its read-as and cells
        return "=NA()"
    if program.blanks:     # each own column's blank cells counted, the headers of those holding the most
        return _blanks_formula(table)
    if program.every and program.entity != ENTITY_PEER:
        return _whole_ranking(program, table, tables)
    if program.entity == ENTITY_GROUP and program.also is not None:
        return _pairs_formula(program, table, tables)
    if program.kept is not None:
        return _kept_rank_formula(program, table, tables)
    if program.nth > 1 and isinstance(program.measure, LineOrder):     # the line at that place of the range, from either end
        if program.where or program.shown[0].position == SECTION or not _plain_range(table):
            return "=NA()"
        return f"=CHOOSEROWS({_range(table, program.shown[0].position)},{program.nth if program.direction != HIGHEST else -program.nth})"
    if program.nth > 1:     # the nth largest or smallest of a column finds its line; any other is stated by its read-as and cells
        if program.values and not program.where:     # of its different numbers, a blank left out (UNIQUE reads one as 0), over a range of data lines alone (a total line inside it is a number too)
            if not _plain_range(table):
                return "=NA()"
            numbers = _range(table, program.measure.position)
            return f"={'LARGE' if program.direction == HIGHEST else 'SMALL'}(UNIQUE(FILTER({numbers},{numbers}<>\"\")),{program.nth})"
        if program.entity == ENTITY_LINE and isinstance(program.measure, Col) and program.shown and program.shown[0].position != SECTION and not program.where:
            shown, measure = _range(table, program.shown[0].position), _range(table, program.measure.position)
            if program.tie is not None or not _plain_range(table):
                return "=NA()"
            return f"=FILTER({shown},{measure}={'LARGE' if program.direction == HIGHEST else 'SMALL'}(UNIQUE(FILTER({measure},{measure}<>\"\")),{program.nth}))"
        return "=NA()"
    if program.entity == ENTITY_LINE and not program.shown:      # the figures themselves, the top ones first
        return f"=TAKE(SORT({_range_terms(program.measure, table)},1,{-1 if program.direction == HIGHEST else 1}),{program.count})"
    if program.entity == ENTITY_LINE and isinstance(program.measure, LineOrder):     # the first or last lines of the range
        if program.where or program.shown[0].position == SECTION or not _plain_range(table):
            return "=NA()"
        shown = _range(table, program.shown[0].position)
        return f"=TAKE({shown},{program.count if program.direction != HIGHEST else -program.count})"
    if program.entity == ENTITY_LINE and program.tie is not None and isinstance(program.measure, Col) and not program.where and _plain_range(table):
        shown, measure = _range(table, program.shown[0].position), _range(table, program.measure.position)
        return f"=TAKE(SORTBY({shown},{measure},{-1 if program.direction == HIGHEST else 1},{shown},{1 if program.tie == TIE_UP else -1}),{program.count})"
    if program.entity == ENTITY_LINE:
        shown = _range(table, program.shown[0].position) if program.shown[0].position != SECTION else "Section"
        if isinstance(program.measure, Col):
            measure = _range(table, program.measure.position)
            return f"=INDEX({shown},MATCH({way}({measure}),{measure},0))"
        if isinstance(program.measure, DateOf):
            measure = _range(table, program.measure.column.position)
            return f"=INDEX({shown},MATCH({way}({measure}),{measure},0))"
        if isinstance(program.measure, Size) and isinstance(program.measure.measure, Col):
            measure = _range(table, program.measure.measure.position)
            return f"=INDEX({shown},MATCH({way}(ABS({measure})),ABS({measure}),0))"
        if isinstance(program.measure, Size) and not _over_ranges(program.measure, table):
            return "=NA()"
        if isinstance(program.measure, Across):
            added = "+".join(_range(table, column.position) for column in program.measure.columns)
            return f"=INDEX({shown},MATCH({way}({added}),{added},0))"
        if isinstance(program.measure, (LineAmount, YearsBetween)) and (program.where or not _over_ranges(program.measure, table)):
            return "=NA()"
        ranged = _range_terms(program.measure, table)
        if isinstance(program.measure, RowArithmetic) and ranged.startswith("("):     # its own brackets are the function's
            ranged = ranged[1:-1]
        return f"=INDEX({shown},MATCH({way}({ranged}),{ranged},0))"
    if program.entity == ENTITY_GROUP and (program.grain is not None or program.items):     # a date key's month or year, a list's items, groups no column lists: stated by its read-as and cells
        return "=NA()"
    if program.entity == ENTITY_GROUP:
        key = _range(table, program.key.position) if program.key.position != SECTION else "Section"
        criteria = _criteria(tables.catalog, program.where) or []
        tail = "," + ",".join(criteria) if criteria else ""
        order = "-1" if program.direction == HIGHEST else "1"
        if program.function == COUNT:
            inner = f"COUNTIFS({key},UNIQUE({key}){tail})"
        elif isinstance(program.measure, Words):
            return "=NA()"      # words have no range a MAXIFS reads: the read-as and the cells state it
        elif program.function in (MEDIAN, DEVIATION, COUNT_DISTINCT) or not isinstance(program.measure, Col):
            # no MEDIANIFS or STDEVIFS, and no SUMIFS of what a line's own columns come to: each group's figure from
            # GROUPBY, the kept lines its filter. "Which customer ordered the most, in money" was written as the
            # customers' totals of the first of the two columns multiplied (2026-12-25)
            tests = _filter_array(tables.catalog, program.where)
            whole = _plain_range(table) if isinstance(program.measure, (Col, DaysBetween)) or worked_out(program.measure) else _over_ranges(program.measure, table, program.function)
            if tests is None or not whole or program.key.position == SECTION:
                return "=NA()"
            groups = f"GROUPBY({key},{_range_terms(program.measure, table, program.function)},{_SHEET_DIFFERENT if program.function == COUNT_DISTINCT else _SHEET_FUNCTION[program.function]},0,0" + (f",,{tests})" if tests else ")")
            figures = "ABS(TAKE(g,,-1))" if program.by_size else "TAKE(g,,-1)"
            if program.figure:     # the top group's own figure
                return f"=LET(g,{groups},{way}({figures}))"
            if program.count > 1 or program.tie is not None:
                return f"=LET(g,{groups},TAKE(SORTBY(TAKE(g,,1),{figures},{order}),{program.count}))"
            return f"=LET(g,{groups},f,{figures},FILTER(TAKE(g,,1),f={way}(f)))"
        else:
            columns = measure_columns(program.measure)
            inner = f"{_IFS[program.function]}({_range(table, columns[0].position)},{key},UNIQUE({key}){tail})"
            if program.by_size:
                inner = f"ABS({inner})"
        if program.figure:     # the top group's own figure
            return f"={way}({inner})"
        if program.tie is not None:     # the order stated for ties: the key's, after the figure's
            return f"=TAKE(SORTBY(UNIQUE({key}),{inner},{order},UNIQUE({key}),{1 if program.tie == TIE_UP else -1}),{program.count})"
        return f"=INDEX(SORTBY(UNIQUE({key}),{inner},{order}),1)"
    first, last = program.peers[0], program.peers[-1]
    head = table.columns[first], table.columns[last]
    if head[0].col < 1:     # a part of the cells of each, which no range of the sheet holds
        return "=NA()"
    header = table.table.header_rows[-1] if table.table.header_rows else table.table.first_row
    head_range = f"'{table.tab}'!{head[0].letter}{header}:{head[1].letter}{header}"
    line = _peer_line(program, table, tables)
    if program.mark is not None:
        rows = [table.lines[i].row for i in kept_lines(program, table, index_of(table))]
        return f"""=LET(n,BYCOL('{table.tab}'!{head[0].letter}{min(rows)}:{head[1].letter}{max(rows)},LAMBDA(c,COUNTIF(c,"{program.mark}"))),INDEX({head_range},MATCH({way}(n),n,0)))""" if rows else "=NA()"
    if program.several:        # that many peer columns, or every one, the top first
        order = -1 if program.direction == HIGHEST else 1
        ranked = f"SORTBY({head_range},{f'ABS({line})' if program.by_size else line},{order})"
        return f"={ranked}" if program.every else f"=TAKE({ranked},,{program.count})"
    if program.by_size:
        return f"=INDEX({head_range},MATCH(MAX(ABS({line})),ABS({line}),0))"
    return f"=INDEX({head_range},MATCH({way}({line}),{line},0))"


def _peer_line(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """The row the peers are read across: one kept line's cells, several lines' added cell by cell, many lines' a column total per peer."""
    kept = kept_lines(program, table, index_of(table))
    first, last = table.columns[program.peers[0]].letter, table.columns[program.peers[-1]].letter
    if len(kept) <= _MAX_LINES_ADDED:
        return "+".join(f"'{table.lines[i].tab}'!{first}{table.lines[i].row}:{last}{table.lines[i].row}" for i in kept) or "NA()"
    rows = [table.lines[i].row for i in kept]
    return f"BYCOL('{table.tab}'!{first}{min(rows)}:{last}{max(rows)},LAMBDA(c,SUM(c)))"


def _own_block(table: CatalogTable) -> tuple[str, str] | None:
    """The letters of the first and the last of a table's own columns, where they stand side by side on one tab: the
    block the sheet itself is. None where they do not (a family over several tabs, a list broken into blocks side by side,
    a gap between them)."""
    own = [column for column in table.columns if column.col >= 0]
    if not own or table.kind == KIND_FAMILY or table.table.wrapped or [column.col for column in own] != list(range(own[0].col, own[0].col + len(own))):
        return None
    return own[0].letter or column_letter(own[0].col), own[-1].letter or column_letter(own[-1].col)


def _columns_formula(table: CatalogTable) -> str:
    """The number of a table's own columns (COLUMN_COUNT) as a sheet counts them: COLUMNS of its header row, from its
    first own column to its last; stated by its read-as and cells where they do not stand side by side."""
    block = _own_block(table)
    if block is None:
        return "=NA()"
    header = table.table.header_rows[-1] if table.table.header_rows else table.table.first_row
    return f"=COLUMNS('{table.tab}'!{block[0]}{header}:{block[1]}{header})"


def _blanks_formula(table: CatalogTable) -> str:
    """Which of a table's own columns holds the most blank cells (Rank.blanks) as a sheet finds it: each column's blank
    cells over the data lines counted (COUNTBLANK), the headers of those holding the most, every tied one; none where
    no column holds a blank, as the query keeps none. Stated by its read-as and cells where the columns do not stand
    side by side, are headed by other than one row, or a printed line or a row of no line stands among the data lines."""
    block = _own_block(table)
    rows = [line.row for line in table.lines if line.tab == table.tab]
    if block is None or len(table.table.header_rows) != 1 or not _plain_range(table) or not rows or max(rows) - min(rows) + 1 != len(rows):
        return "=NA()"
    header = table.table.header_rows[0]
    cells = f"'{table.tab}'!{block[0]}{min(rows)}:{block[1]}{max(rows)}"
    heads = f"'{table.tab}'!{block[0]}{header}:{block[1]}{header}"
    return f"=LET(n,BYCOL({cells},LAMBDA(c,COUNTBLANK(c))),IF(MAX(n)=0,NA(),FILTER({heads},n=MAX(n))))"


def explain(scored: ScoredProgram, tables: RequestTables, rows: tuple[tuple, ...]) -> Explanation:
    """The proof for a chosen program and its answer."""
    program = scored.program
    also = ()
    if answer_type_of(program, tables.catalog.column_kind) == A_PERCENT and len(rows) == 1 and len(rows[0]) == 1:
        also = (f"{share_forms(float(rows[0][0]))[1]:g}%",)
    return Explanation(read_as(program, tables.catalog), compress(cells_used(program, tables, rows)), formula(program, tables), tuple(term.record() for term in scored.contributions), also)


__all__ = ["Explanation", "answer_columns", "cells_used", "compress", "explain", "formula", "header", "in_header_words", "read_as", "reply_unit"]
