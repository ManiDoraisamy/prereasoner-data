"""What a chosen program shows a person: the read-as sentence in the sheet's own words, the exact cells used, an equivalent spreadsheet formula, and the named contributions behind it.

The cells and the formula come from the same lines the query keeps, so a person can check the answer by eye or by pasting the formula. A section or a printed line has no plain criterion in a sheet, so a formula over such lines lists the kept cells; a printed line is cited by its own cell.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from engine.program.catalog import Catalog, CatalogTable, KIND_FAMILY
from engine.program.execute import month_words
from engine.program.index import index_of
from engine.program.language import (Between, LineOrder, Words, Across, Agg, Breakdown, Calc, Check, Col, Stated, OneOf, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, Contains, DateOf, Either, Equals, Groups, InPeriod, InYears, InSection, IsBlank, IsNumber, Measure, NotEquals, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, addresses_labels, addresses_printed, answer_type_of, change_sides, group_average, measure_columns, day_spread)
from engine.program.language import weighted_average
from engine.program.names import (CELL_AGGREGATES, A_PERCENT, AFTER, ANY, FIRST, DEVIATION, MEDIAN, SAME, ANYWHERE, EQ, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_WEEKDAY, GRAIN_YEAR, KEPT_REPEATED, KEPT_SINGLE, EVERY, IS, NO, AVG, COUNT, COUNT_DISTINCT, LONGEST_RUN, ENDS, ENTITY_GROUP, ENTITY_LINE, GE, GT, HIGHEST, LE, LT, MAX, MIN, MINUS, NE, OVER, PLUS, STARTS, SUM, TIMES, TIE_UP)
from engine.program.names import CORRELATION, PERCENTILE
from engine.program.language import InHours
from engine.program.names import GRAIN_HOUR
from engine.program.language import Both
from engine.program.language import CompareDays, DaysBetween
from engine.program.language import group_gap
from engine.program.names import COLUMN_COUNT
from engine.program.scoring import ScoredProgram
from engine.sql_ast import WEEKDAY_NAMES
from engine.program.semantics import band_labels, band_of, fold, number_text, share_forms
from engine.program.semantics import is_filled
from engine.program.store import RequestTables
from engine.sheet.formulas import column_letter

_GRAIN_WORDS = {GRAIN_MONTH: "month", GRAIN_YEAR: "year", GRAIN_CALENDAR_MONTH: "calendar month", GRAIN_WEEKDAY: "day of the week"}
_GRAIN_WORDS[GRAIN_HOUR] = "hour of the day"
_AGG_WORDS = {SUM: "total", AVG: "average", MIN: "lowest", MAX: "highest", COUNT: "number of lines", COUNT_DISTINCT: "number of different",
              LONGEST_RUN: "most lines in a row", MEDIAN: "median", DEVIATION: "standard deviation", PERCENTILE: "percentile", CORRELATION: "correlation"}
_AGG_WORDS[COLUMN_COUNT] = "number of columns"
BLANK_CELLS = "blank cells"     # the Result's head of the figure a rank of the sheet's columns by their blank cells counts (Rank.blanks)
_COMPARE_WORDS = {EQ: "equal to", GE: "at least", GT: "above", LE: "at most", LT: "below", NE: "other than"}
RANK_WORD = "rank"     # the Result's head of a place (Rank.place): the lines or groups that stand before the named one, and itself, counted
_LINES_WORDS = {EQ: "exactly", GE: "at least", GT: "more than", LE: "at most", LT: "fewer than", NE: "other than"}     # how many lines a kept group has (Groups)
_OP_WORDS = {PLUS: "plus", MINUS: "minus", TIMES: "times", OVER: "over"}
_UNIT_WORDS = {9: "billions", 12: "trillions"}     # a stated figure's unit, by its power of ten (language.py STATED_POWERS)
_VERDICT_WORDS = {GT: "above", GE: "at least", LT: "below", LE: "at most", EQ: "equal to", NE: "different from"}
_VERDICT_FORMULA = {GT: ">", GE: ">=", LT: "<", LE: "<=", EQ: "=", NE: "<>"}
_DAY_WORDS = {MIN: "earliest", MAX: "latest"}     # a date column's lowest and highest day (Agg of a DateOf)
_SHEET_FUNCTION = {SUM: "SUM", AVG: "AVERAGE", MIN: "MIN", MAX: "MAX", MEDIAN: "MEDIAN", DEVIATION: "STDEV", PERCENTILE: "PERCENTILE", CORRELATION: "CORREL"}
_IFS = {SUM: "SUMIFS", AVG: "AVERAGEIFS", MIN: "MINIFS", MAX: "MAXIFS"}
_MAX_CELLS = 2000
_MAX_LINES_ADDED = 30


def ordinal(number: int) -> str:
    """A whole number as the place it names: a rank's place below its top (Rank.nth, "the 2nd highest") and a
    percentile's percent (Agg.level, "the 90th percentile"). 1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st, 22nd, 23rd."""
    return f"{number}{'th' if number % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')}"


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


def _headers(catalog: Catalog, columns) -> tuple[str, ...]:
    """header() of each column, a header another column already shows replaced by the column's own name."""
    names: list[str] = []
    for column in columns:
        name = header(catalog, column)
        names.append(_name(catalog, column) if name in names else name)
    return tuple(names)


def _number_words(catalog: Catalog, column: Col, number: float) -> str:
    """A number a condition compares with, as its column writes it: a column of times as a time ("5:00", "1:02:05"),
    the seconds it counts in; any other as the number's one exact decimal (number_text), never rounded or in exponent
    form: "{:g}" wrote 30,308,047 as 3.0308e+07 and 1,234,567.5 as 1.23457e+06, in the read-as line and the options
    the choice reads (2026-12-20)."""
    if column.position not in catalog.table(column.table).durations or number < 0:
        return number_text(number)
    hours, rest = divmod(number, 3600)
    minutes, seconds = divmod(rest, 60)
    tail = f"{seconds:05.2f}".rstrip("0").rstrip(".") if seconds % 1 else f"{int(seconds):02d}"
    if len(tail.split(".")[0]) < 2:
        tail = "0" + tail
    return f"{int(hours)}:{int(minutes):02d}:{tail}" if hours else f"{int(minutes)}:{tail}"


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


def _own_words(name: str, condition: CompareOwn) -> str:
    """The figure a CompareOwn holds a cell against, in words: "the average of Age", a multiple of it "2 times the
    average of Age", or standard deviations from it "the average of Age plus 2 standard deviations"."""
    figure = f"{_times_words(condition.factor)}the {_AGG_WORDS[condition.function]} of {name}"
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
    reach = f"{number_text(condition.within / 100)}*ABS({figure})"
    return f"{figure}-{reach}", f"{figure}+{reach}"


def _condition_words(catalog: Catalog, condition: Condition) -> str:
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
        where = ({ANYWHERE: "does not hold", STARTS: "does not start with", ENDS: "does not end with"} if condition.negated
                 else {ANYWHERE: "holds", STARTS: "starts with", ENDS: "ends with"})[condition.anchor]
        return f'{_name(catalog, condition.column)} {where} "{condition.text}"'
    if isinstance(condition, InPeriod):
        if condition.span.monthday is not None:     # "where recorded_date falls on day 15 of a month"
            return f"{_name(catalog, condition.column)} falls on day {condition.span.monthday} of a month"
        if condition.span.weekdays is not None:
            days = [WEEKDAY_NAMES[day - 1] for day in condition.span.weekdays]
            return f"{_name(catalog, condition.column)} falls on a {' or '.join(days) if len(days) < 5 else days[0] + ' to ' + days[-1]}"
        return f"{_name(catalog, condition.column)} falls in {condition.span.name}"
    if isinstance(condition, InHours):     # "the time of Seen is before 6:00", "... is from 20:00 on", "... is from 9:00 up to 17:00"
        part = (f"before {condition.end}:00" if condition.start is None else f"from {condition.start}:00 on" if condition.end is None
                else f"from {condition.start}:00 up to {condition.end}:00")
        return f"the time of {_name(catalog, condition.column)} is {part}"
    if isinstance(condition, Between) and (condition.open_low or condition.open_high):
        said = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}
        return (f"{_name(catalog, condition.column)} is {said[condition.ops[0]]} {_number_words(catalog, condition.column, condition.low)} and "
                f"{said[condition.ops[1]]} {_number_words(catalog, condition.column, condition.high)}")
    if isinstance(condition, Between):
        return f"{_name(catalog, condition.column)} is between {_number_words(catalog, condition.column, condition.low)} and {_number_words(catalog, condition.column, condition.high)}"
    if isinstance(condition, InYears):
        years = (f"{condition.first}" if condition.first == condition.last else f"at most {condition.last}" if condition.first <= 1
                 else f"at least {condition.first}" if condition.last >= 9999 else f"from {condition.first} to {condition.last}")
        return f"{_name(catalog, condition.column)} is {years}"
    if isinstance(condition, Compare):
        return f"{_name(catalog, condition.column)} is {_COMPARE_WORDS[condition.op]} {_number_words(catalog, condition.column, condition.number)}"
    if isinstance(condition, CompareLength):
        return f"{_measure_words(catalog, condition.measure)} is {_COMPARE_WORDS[condition.op]} {number_text(condition.number)}"
    if isinstance(condition, CompareOwn) and condition.grain is not None:     # "Published is in the latest year of Published"
        name = _name(catalog, condition.column)
        return f"{name} is in the {_DAY_WORDS[condition.function]} {_GRAIN_WORDS[condition.grain]} of {name}"
    if isinstance(condition, CompareOwn) and condition.within is not None:     # "Age is within 10% of the average of Age"
        name = _name(catalog, condition.column)
        return f"{name} is within {number_text(condition.within)}% of {_own_words(name, condition)}"
    if isinstance(condition, CompareOwn):     # "Age is above the average of Age", "Fare is equal to the highest of Fare"
        name = _name(catalog, condition.column)     # a multiple of it: "Age is above 2 times the average of Age"
        return f"{name} is {_COMPARE_WORDS[condition.op]} {_own_words(name, condition)}"
    if isinstance(condition, CompareColumns):     # "Age is above Fare", a multiple of it: "Age is at least 2 times Fare"
        return f"{_name(catalog, condition.column)} is {_COMPARE_WORDS[condition.op]} {_times_words(condition.factor)}{_name(catalog, condition.other)}"
    if isinstance(condition, CompareDays):     # "published_date is more than 104 days after recorded_date"
        days = f"{number_text(condition.number)} {'day' if condition.number == 1 else 'days'}"
        return f"{_name(catalog, condition.measure.end)} is {_LINES_WORDS[condition.op]} {days} after {_name(catalog, condition.measure.start)}"
    if isinstance(condition, CompareLine):
        named = f'the line where {_name(catalog, condition.key)} is "{_value_words(catalog, condition.key, condition.value)}"'
        if isinstance(condition.column, LineOrder):
            return f"listed {'before' if condition.op == LT else 'after'} {named}"
        name = _name(catalog, condition.column)
        return f'{name} is {_COMPARE_WORDS[condition.op]} the {name} of {named}'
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


def _where_words(catalog: Catalog, where: tuple[Condition, ...]) -> str:
    """The conditions, all of which hold: an either among others in brackets, so its "or" reads inside it."""
    words = [f"({_condition_words(catalog, condition)})" if isinstance(condition, Either) and len(where) > 1 else _condition_words(catalog, condition) for condition in where]
    return " and ".join(words)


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
    if isinstance(measure, DaysBetween):     # "the average of the days from recorded_date to published_date"
        return f"the days from {_name(catalog, measure.start)} to {_name(catalog, measure.end)}"
    if isinstance(measure, Size):
        return f"the size of {_measure_words(catalog, measure.measure)}"
    if isinstance(measure, PercentOf):
        return f"{_name(catalog, measure.rate)} % of {_measure_words(catalog, measure.measure)}"
    if isinstance(measure, Across):
        names = [_name(catalog, column) for column in measure.columns]
        return f"{names[0]} to {names[-1]} added across" if len(names) > 3 else " plus ".join(names)
    return f"{_measure_words(catalog, measure.left)} {_OP_WORDS[measure.op]} {_measure_words(catalog, measure.right)}"


FAMILY_TABS_NAMED = 3     # a family of more member tabs is named by its first and last


def _in_tab(table: CatalogTable) -> str:
    """Where a program reads. A family merging several tabs reads all of them, and says so: named by its first tab
    alone it read as that one tab ("SI" for SI and FF together)."""
    tabs = list(dict.fromkeys(line.tab for line in table.lines)) if table.kind == KIND_FAMILY else []
    if len(tabs) < 2:
        return f'on "{table.tab}"'
    if len(tabs) <= FAMILY_TABS_NAMED:
        return "on " + " and ".join(f'"{tab}"' for tab in tabs) + " together"
    return f'on the {len(tabs)} tabs "{tabs[0]}" to "{tabs[-1]}" together'


def _kept_words(program: Groups, catalog: Catalog) -> tuple[bool, str]:
    """How a group is kept, in words: (by its lines, "more than one line") or (by a figure, "a total of Amount above
    500"); a group is "on" the first and "with" the second."""
    op, number = program.comparison
    if number is None:      # against the measure's own average (KEPT_OVERALL), as "Age is above the average of Age" reads
        name = _name(catalog, program.measure)
        return False, f"an average of {name} {_COMPARE_WORDS[op]} the average of {name}"
    if program.function == COUNT:
        return True, "more than one line" if program.kept == KEPT_REPEATED else "exactly one line" if program.kept == KEPT_SINGLE else f"{_LINES_WORDS[op]} {number_text(number)} line{'' if number == 1 else 's'}"
    return False, f"{'a total' if program.function == SUM else 'an average'} of {_name(catalog, program.measure)} {_COMPARE_WORDS[op]} {_number_words(catalog, program.measure, number)}"


def _check_words(program: Check, catalog: Catalog) -> str:
    if program.quantifier in (ANY, NO) and isinstance(program.left, Groups):     # some group, or none, kept by its own figure
        groups = program.left
        lines, kept = _kept_words(groups, catalog)
        where = _where_words(catalog, groups.where)
        return (f"whether {'any' if program.quantifier == ANY else 'no'} {_name(catalog, groups.key)} {_in_tab(catalog.table(groups.table))} {'is on' if lines else 'has'} {kept}"
                + (f", among the lines where {where}" if where else ""))
    if program.quantifier in (ANY, NO, EVERY):
        table = catalog.table(program.left.table)
        place = _in_tab(table)
        if program.quantifier == EVERY:
            base = _where_words(catalog, program.right.where)
            extra = _where_words(catalog, tuple(c for c in program.left.where if c not in program.right.where))
            return f"whether every line {place}" + (f" where {base}" if base else "") + f" also has {extra}"
        if program.left.function != COUNT:     # some, or none, of a figure: its total over the kept lines against zero
            return f"whether {read_as(program.left, catalog)} is {'above 0' if program.quantifier == ANY else '0'}"
        where = _where_words(catalog, program.left.where)
        return f"whether there is {'any' if program.quantifier == ANY else 'no'} line {place}" + (f" where {where}" if where else "")
    if program.quantifier == SAME:
        return f"whether {read_as(program.left, catalog)} is also {read_as(program.right, catalog)}"
    if program.quantifier == IS and program.text is not None:
        return f'whether {read_as(program.left, catalog)} is {"not " if program.op == NE else ""}"{program.text}"'
    other = number_text(program.number) if program.number is not None else read_as(program.right, catalog)
    if program.said is not None:
        return f"'{program.said[0]}' if {read_as(program.left, catalog)} is {_VERDICT_WORDS[GT]} {other}, '{program.said[1]}' if {_VERDICT_WORDS[LT]}"
    return f"whether {read_as(program.left, catalog)} is {_VERDICT_WORDS[program.op]} {other}"


def _absent_words(program: Show, catalog: Catalog) -> str:
    """A listing's absence: whose key no line holds, on its own table or in the column of another that holds it."""
    absent = program.absent
    if absent is None:
        return ""
    other = "" if absent.by.table == program.table else f" {_in_tab(catalog.table(absent.by.table))}"
    held = "" if absent.by == absent.key else f" in {_name(catalog, absent.by)}"
    return f" whose {_name(catalog, absent.key)} no line{other} holds{held} where {_where_words(catalog, absent.where)}"


def absent_lines(program: Show, catalog: Catalog, kept: list[int]) -> list[int]:
    """The kept lines a listing's absence keeps: a filled key no data line of its table holding the conditions holds,
    as the query reads it (NOT IN over the folded keys)."""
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


def read_as(program: Program, catalog: Catalog) -> str:
    """The program in the sheet's own words."""
    if isinstance(program, Check):
        return _check_words(program, catalog)
    if isinstance(program, Stated):
        unit = f", in {_UNIT_WORDS[program.power]}" if program.power else ""
        rounded = "" if program.places is None else ", rounded to a whole number" if program.places == 0 else f", rounded to {program.places} decimal place{'s' if program.places != 1 else ''}"
        return f"{read_as(program.figure, catalog)}{unit}{rounded}"
    if isinstance(program, Calc):
        change, key = change_sides(program), group_average(program)
        if change is not None:     # new less old, over old: "the change from A to B, as a share of the first"
            return f"the change from {read_as(change[1], catalog)} to {read_as(change[0], catalog)}, as a share of the first"
        if key is not None and program.right.grain is not None:      # a date key's years or months: only where the lines counted are all that hold a day
            span = program.left.where[-1].span
            key = key if catalog.table(program.left.table).own_days(key.position) == (span.start, span.end) else None
        if key is not None:        # each group's lines or total, over the number of groups
            table = catalog.table(program.left.table)
            where = _where_words(catalog, program.right.where)
            figure = "number of lines" if program.left.function == COUNT else f"total of {_measure_words(catalog, program.left.measure)}"
            groups = f"different {_name(catalog, key)}" if program.right.grain is None else f"{_GRAIN_WORDS[program.right.grain]} of {_name(catalog, key)}"
            return f"the average {figure} per {groups} {_in_tab(table)}" + (f" where {where}" if where else "")
        weighted = weighted_average(program)
        if weighted is not None:   # "the average of Age weighted by RestingBP": the kept lines are the product's
            where = _where_words(catalog, program.left.where)
            return (f"the average of {_measure_words(catalog, weighted[0])} weighted by {_measure_words(catalog, weighted[1])} {_in_tab(catalog.table(program.left.table))}"
                    + (f" where {where}" if where else ""))
        gap = group_gap(program)
        if gap is not None:        # "the highest average of Tmin for each Season on "Climate", minus the lowest": one ranking's two ends
            where = _where_words(catalog, gap.where)
            figure = "number of lines" if gap.function == COUNT else f"{_AGG_WORDS[gap.function]} of {_measure_words(catalog, gap.measure)}"
            return f"the highest {figure} for each {_name(catalog, gap.key)} {_in_tab(catalog.table(gap.table))}" + (f" where {where}" if where else "") + f", {_OP_WORDS[program.op]} the lowest"
        if day_spread(program):     # day less day: "the number of days from the earliest of Day ... to the latest of Day ..."
            sentence = f"the number of days from {read_as(program.right, catalog)} to {read_as(program.left, catalog)}"
        else:
            sentence = f"{read_as(program.left, catalog)}, {_OP_WORDS[program.op]} {read_as(program.right, catalog)}"
        return f"the size of ({sentence})" if program.magnitude else sentence
    table = catalog.table(program.table)
    place = _in_tab(table)
    if isinstance(program, Groups):
        where = _where_words(catalog, program.where)
        lines, kept = _kept_words(program, catalog)
        head = f"the different {_name(catalog, program.key)}" if program.listing else f"the number of different {_name(catalog, program.key)}"
        return f"{head} {place}, each {'on' if lines else 'with'} {kept}" + (f", among the lines where {where}" if where else "")
    if isinstance(program, Rank) and program.place is not None:
        where = _where_words(catalog, program.where)
        first = "highest" if program.direction == HIGHEST else "lowest"
        named = f'"{_value_words(catalog, program.place.column, program.place.value)}"'
        if program.entity == ENTITY_GROUP:
            by = "number of lines" if program.function == COUNT else f"{_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)}"
            return f"the rank of {named} among the different {_name(catalog, program.key)} {place} by {by}, the {first} first" + (f", among the lines where {where}" if where else "")
        return (f"the rank of the line where {_name(catalog, program.place.column)} is {named} among the lines {place} by {_measure_words(catalog, program.measure)}, the {first} first"
                + (f", among the lines where {where}" if where else ""))
    if isinstance(program, Show):
        shown = ", ".join(_name(catalog, column) for column in program.shown)
        where = _where_words(catalog, program.where)
        if program.every:     # the wording the readers' ask-back used ("every column of subscriptions")
            return f"every column of {table.tab or table.id}, line by line" + (f" where {where}" if where else "")
        if program.listing and len(program.shown) > 1:
            pairs = " and ".join(_name(catalog, column) for column in program.shown)
            return f"the different combinations of {pairs} {place}" + (f" where {where}" if where else "")
        if program.listing:
            return f"the different {shown} {place}" + (f" where {where}" if where else "") + _absent_words(program, catalog)
        if program.magnitude:
            shown = f"the size of {shown}"
        if program.step is not None:
            return f"{shown} {place} on the line {program.step} the line where {where}"
        return f"{shown} {place} where {where}"
    if isinstance(program, Breakdown):
        where = _where_words(catalog, program.where)
        head = "the number of lines" if program.function == COUNT else f"the {_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)}"
        each = " and ".join(f"{_GRAIN_WORDS[program.grain]} of {_name(catalog, column)}" if program.grain is not None and at == 0 else _name(catalog, column) for at, column in enumerate(program.groups))
        return f"{head} for each {each} {place}" + (f" where {where}" if where else "")
    if isinstance(program, Agg) and program.function == COLUMN_COUNT:     # "the number of columns of "Heart"": the sheet itself, no line
        return f'the {_AGG_WORDS[COLUMN_COUNT]} of "{table.tab}"'
    if isinstance(program, Agg):
        where = _where_words(catalog, program.where)
        if program.taken is not None and program.taken.by_column:     # the lines holding another column's highest or lowest values, of those the conditions keep
            return (f"the {_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)} of the {program.taken.count} lines with the "
                    f"{_order_words(table, program.taken)} {_name(catalog, program.taken.by)} {place}" + (f" where {where}" if where else "")
                    + _lone_figure(program, table) + _units_added(program, table, catalog))
        if program.taken is not None and program.taken.by_number:     # the lines holding the measure's highest or lowest numbers, of those the conditions keep
            return (f"the {_AGG_WORDS[program.function]} of the {program.taken.count} {program.taken.end} {_measure_words(catalog, program.measure)} {place}" + (f" where {where}" if where else "")
                    + _lone_figure(program, table) + _units_added(program, table, catalog))
        if program.taken is not None:     # lines taken by place: the first or last of those the conditions keep; a count's, of the table's
            lines = f"the {program.taken.end} {program.taken.count} lines"
            if program.function == COUNT:
                return f"the number of {lines} {place} where {where}"
            return f"the {_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)} of {lines} {place}" + (f" where {where}" if where else "") + _lone_figure(program, table) + _units_added(program, table, catalog)
        if program.function in (COUNT, LONGEST_RUN):
            head = f"the {_AGG_WORDS[program.function]} {place}"
        elif program.function == COUNT_DISTINCT:
            head = f"the number of different {_counted_apart(program)}{_counted_columns(program, catalog)} {place}"
        elif program.cells:     # cell by cell: said apart from the same columns added across each line
            names = [_name(catalog, column) for column in program.measure.columns]
            columns = f"{names[0]} to {names[-1]}" if len(names) > 3 else ", ".join(names[:-1]) + f" and {names[-1]}"
            head = f"the {_AGG_WORDS[program.function]} of the cells in {columns} {place}"
        elif program.function in CELL_AGGREGATES and isinstance(program.measure, Across):     # each line's sum one number: said so, as cell by cell it is another figure
            head = f"the {_AGG_WORDS[program.function]} per line of {_measure_words(catalog, program.measure)} {place}"
        elif program.function == PERCENTILE:      # "the 90th percentile of Age"
            head = f"the {ordinal(program.level)} {_AGG_WORDS[PERCENTILE]} of {_measure_words(catalog, program.measure)} {place}"
        elif program.function == CORRELATION:     # "the correlation of Age and Fare"
            head = f"the {_AGG_WORDS[CORRELATION]} of {_counted_columns(program, catalog)} {place}"
        else:
            head = f"the {_DAY_WORDS[program.function] if isinstance(program.measure, DateOf) else _AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)} {place}"
        if program.magnitude:
            head = f"the size of {head}"
        return head + (f" where {where}" if where else "") + _summary_clause(program, table) + _lone_figure(program, table) + _units_added(program, table, catalog)
    way = "highest" if program.direction == HIGHEST else "lowest"
    if program.nth > 1:     # the place asked: "the 2nd highest", "the 3rd most lines"
        way = f"{ordinal(program.nth)} {way}"
    where = _where_words(catalog, program.where)
    tail = f" where {where}" if where else ""
    if program.entity == ENTITY_LINE and not program.shown:
        return f"the {program.count} {way} of {_measure_words(catalog, program.measure)} {place}{tail}"
    if program.values:     # the column's own number at a place below the top: "the 2nd highest of the different Age"
        return f"the {way} of the different {_measure_words(catalog, program.measure)} {place}{tail}"
    if program.entity == ENTITY_LINE and isinstance(program.measure, LineOrder):     # the first or the last lines as the sheet lists them
        end = "first" if program.direction != HIGHEST else "last"
        shown = ", ".join(_name(catalog, column) for column in program.shown)
        lines = f"the {end} {program.count} lines" if program.count > 1 else f"the {end} line"
        return f"{shown} of {lines} {place}{tail}"
    if program.entity == ENTITY_LINE:
        shown = ", ".join(_name(catalog, column) for column in program.shown)
        lines = f"the {program.count} lines" if program.count > 1 else "the line"
        measure = _measure_words(catalog, program.measure)
        if isinstance(program.measure, Words):     # "with the highest number of characters of Name"
            measure = measure.removeprefix("the ")
        return f"{shown} of {lines} with the {way} {measure} {place}{tail}{_tie_words(program, catalog)}"
    if program.entity == ENTITY_GROUP and program.items:     # each item of the lists a group, counted as often as listed
        nth = f"{ordinal(program.nth)} " if program.nth > 1 else ""
        often = f"{nth}most often" if program.direction == HIGHEST else f"{nth}least often"
        which = f"the {program.count} items of {_name(catalog, program.key)}" if program.count > 1 else f"the item of {_name(catalog, program.key)}"
        if program.figure:     # the top item's count the answer
            return f"how often {which} listed {often} is listed {place}{tail}{_tie_words(program, catalog)}"
        return f"{which} listed {often} {place}{tail}{_tie_words(program, catalog)}"
    if program.entity == ENTITY_GROUP:
        nth = f"{ordinal(program.nth)} " if program.nth > 1 else ""
        what = f"the {nth}most lines" if program.function == COUNT and program.direction == HIGHEST else f"the {nth}fewest lines" if program.function == COUNT else f"the {way} {_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)}"
        if program.by_size:
            what += " by size"
        keyed = f"{_GRAIN_WORDS[program.grain]} of {_name(catalog, program.key)}" if program.grain is not None else _name(catalog, program.key)
        which = f"the {program.count} values of the {keyed}" if program.count > 1 and program.grain is not None else f"the {program.count} values of {keyed}" if program.count > 1 else f"the {keyed}"
        if program.also is not None:     # "the pair of Sex and ChestPainType with the most lines"
            pair = f"{keyed} and {_name(catalog, program.also)}"
            which = f"the {program.count} pairs of {pair}" if program.count > 1 else f"the pair of {pair}"
        if program.bands:      # "the range of Age (0-18, 18-30, 30-50, 50+) with the most lines"
            ranges = f"{_name(catalog, program.key)} ({', '.join(band_labels(program.bands))})"
            which = f"the {program.count} ranges of {ranges}" if program.count > 1 else f"the range of {ranges}"
        if program.figure:     # the top group's figure the answer: "the number of lines of the release_year with the most lines"
            figure = "the number of lines" if program.function == COUNT else f"the {_AGG_WORDS[program.function]} of {_measure_words(catalog, program.measure)}"
            return f"{figure} of {which} with {what} {place}{tail}{_tie_words(program, catalog)}"
        return f"{which} with {what} {place}{tail}{_tie_words(program, catalog)}"
    if program.blanks:     # each of the sheet's own columns, by its blank cells over the data lines
        return f'which of the columns of "{table.tab}" holds the most {BLANK_CELLS}'
    names = [table.columns[position].name for position in program.peers]
    span = f"{names[0]} to {names[-1]}" if len(names) > 3 else ", ".join(names)
    if program.mark is not None:
        return f'which of {span} holds the most "{program.mark}" {place}{tail}'
    if program.count > 1:
        return f"which {program.count} of {span} are {way}{' by size' if program.by_size else ''} {place}{tail}"
    return f"which of {span} is {way}{' by size' if program.by_size else ''} {place}{tail}"


def _tie_words(program: Rank, catalog: Catalog) -> str:
    """How a ranking breaks its ties where the question states an order for them (Rank.tie), else nothing."""
    if program.tie is None:
        return ""
    column = program.shown[0] if program.entity == ENTITY_LINE else program.key
    return f", ties broken by {_name(catalog, column)} in {'ascending' if program.tie == TIE_UP else 'descending'} order"


def _figure_name(program: Agg | Breakdown | Rank, catalog: Catalog) -> str:
    if isinstance(program, Rank) and program.items:     # an item's count is how often the lists hold it, not its lines
        return "times listed"
    if program.function == COLUMN_COUNT:     # the sheet's own columns, counted: no measure
        return _AGG_WORDS[COLUMN_COUNT]
    if program.function in (COUNT, LONGEST_RUN):
        return _AGG_WORDS[program.function]
    if program.function == COUNT_DISTINCT:
        return f"{_AGG_WORDS[COUNT_DISTINCT]} {_counted_apart(program)}{_counted_columns(program, catalog)}"
    if program.function == PERCENTILE:      # "90th percentile Age"
        return f"{ordinal(program.level)} {_AGG_WORDS[PERCENTILE]} {_measure_words(catalog, program.measure)}"
    if program.function == CORRELATION:     # "correlation Age and Fare"
        return f"{_AGG_WORDS[CORRELATION]} {_counted_columns(program, catalog)}"
    return f"{_AGG_WORDS[program.function]} {_measure_words(catalog, program.measure)}"


def _counted_apart(program) -> str:
    """What a distinct count counts of its column, where not its cells: a list's items, a date's years or months, the
    pairs it makes with another column."""
    if getattr(program, "items", False):
        return "items of "
    if isinstance(program, Agg) and program.also is not None:
        return "pairs of "
    grain = getattr(program, "grain", None) if isinstance(program, Agg) else None
    return f"{_GRAIN_WORDS[grain]}s of " if grain is not None else ""


def _counted_columns(program: Agg, catalog: Catalog) -> str:
    """The column a distinct count reads, or the two whose pairs it counts ("Sex and ChestPainType"); the two a
    correlation reads ("Age and Fare")."""
    if program.also is not None:
        return f"{_name(catalog, program.measure)} and {_name(catalog, program.also)}"
    return _name(catalog, program.measure)


def answer_columns(program: Program, catalog: Catalog) -> tuple[str, ...]:
    """The names of a program's answer columns, in the order its query shows them (engine/program/lowering.py), in the
    sheet's own words: a shown or key column by its header, the figure by what it computes."""
    if isinstance(program, (Check, Calc, Stated)):
        return ("answer",)
    if isinstance(program, Show):
        return _headers(catalog, program.shown)
    if isinstance(program, Groups):
        return (header(catalog, program.key),) if program.listing else (f"{_AGG_WORDS[COUNT_DISTINCT]} {header(catalog, program.key)}",)
    if isinstance(program, Rank) and program.place is not None:
        return (RANK_WORD,)
    if isinstance(program, Agg):
        return (_figure_name(program, catalog),)
    if isinstance(program, Breakdown):
        keys = _headers(catalog, program.groups)
        return tuple(f"{_GRAIN_WORDS[program.grain]} of {key}" if program.grain is not None and at == 0 else key for at, key in enumerate(keys)) + (_figure_name(program, catalog),)
    if program.entity == ENTITY_LINE:
        if isinstance(program.measure, LineOrder):     # where the lines stand picked them; no figure of it is shown
            return _headers(catalog, program.shown)
        if program.values:     # the column's own number at a place: the one number the query shows (lowering._rank_query); two names over it read "Age: 76 · Age: " (outside review, 2026-12-24)
            return (_measure_words(catalog, program.measure),)
        return _headers(catalog, program.shown) + (_measure_words(catalog, program.measure),)
    if program.entity == ENTITY_GROUP:
        key = header(catalog, program.key)
        keyed = f"{_GRAIN_WORDS[program.grain]} of {key}" if program.grain is not None else f"item of {key}" if program.items else f"range of {key}" if program.bands else key
        if program.also is not None:     # a pair's two cells, then its figure
            return (keyed, header(catalog, program.also), _figure_name(program, catalog))
        return (_figure_name(program, catalog), keyed) if program.figure else (keyed, _figure_name(program, catalog))     # execute.answered puts a figure first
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
    if unit is None or program.function not in _SHEET_FUNCTION:
        return ""
    if program.measure is not None and index.stated_currency(program.measure) is not None:
        return ""
    if any(isinstance(condition, (Equals, OneOf)) and condition.column.position == unit for condition in program.where):
        return ""
    return f" (all {_name(catalog, Col(table.id, unit))} together)"


def _kept_mask(program: Program, table: CatalogTable, index) -> int:
    """The lines a program's conditions keep, as a mask: the lines its query reads, before any are taken by place."""
    every_line = addresses_printed(program.where) or (isinstance(program, Show) and not program.listing) or (isinstance(program, Agg) and program.summaries) or (isinstance(getattr(program, "measure", None), Col) and program.measure.position in table.printed_only_columns)
    mask = table.all_mask if every_line and not isinstance(program, Groups) else table.data_mask     # a key's groups are of data lines
    for condition in program.where:
        mask &= index.mask(condition)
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
    if mask.bit_count() != 1 or _line_value(program.measure, table, mask.bit_length() - 1) is None:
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


def _grain_keys(program: Rank, table: CatalogTable) -> list[str | None]:
    """Each line's day as the group it falls in under a rank's grain, as the answer shows that group: its year, its
    year-month, its month as the column writes it (execute.month_words) or its weekday's name; None for a line with
    no day. A group rank by weekday showed no cells and the formula =NA(): its key "Monday" was matched with each
    cell's fold, "2026-01-05", and so were a year's and a month's (outside review, 2026-12-24)."""
    days = table.days[program.key.position]
    if program.grain == GRAIN_YEAR:
        return [None if day is None else day[:4] for day in days]
    if program.grain == GRAIN_MONTH:
        return [None if day is None else day[:7] for day in days]
    if program.grain == GRAIN_CALENDAR_MONTH:
        words = month_words(table, program.key.position)
        return [None if day is None else str(words.get(int(day[5:7]), int(day[5:7]))) for day in days]
    if program.grain == GRAIN_WEEKDAY:
        return [None if day is None else WEEKDAY_NAMES[date.fromisoformat(day[:10]).isoweekday() - 1] for day in days]
    return [None] * len(days)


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
    catalog = tables.catalog
    table = catalog.table(program.table)
    index = index_of(table)
    kept = kept_lines(program, table, index)
    out: list[str] = []

    def add(i: int, position: int) -> None:
        address = _cell_address(table, i, position)
        if address is not None:
            out.append(_with_tab(table, i, address))

    if isinstance(program, Show):
        if program.every:
            for i in kept:
                for column in program.shown:
                    add(i, column.position)
        elif program.listing:
            for i in absent_lines(program, catalog, kept):
                if all(table.folds[column.position][i] is not None for column in program.shown):     # a line blank in a shown column is in no combination
                    for column in program.shown:
                        add(i, column.position)
        else:
            line = _read_line(program, table, kept)
            if line is not None:
                for column in program.shown:
                    add(line, column.position)
    elif isinstance(program, Groups) or (isinstance(program, Rank) and program.place is not None and program.entity == ENTITY_GROUP):
        # every group's figure says which are kept, or where the named one stands: the key cell of each line in a
        # group, and the cells its figure reads
        columns = measure_columns(program.measure) if program.measure is not None else ()
        folds = table.folds[program.key.position]
        for i in kept:
            if folds[i] is not None:
                for column in (program.key, *columns):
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
        columns = measure_columns(program.measure) if isinstance(program.measure, (Col, RowArithmetic, PercentOf, Size, DateOf, Across, Words)) else ()
        if isinstance(program, Breakdown):      # a line with a blank key or unit is in no group
            folds = [table.days[column.position] if program.grain is not None and at == 0 else table.section_folds if column.position == SECTION else table.folds[column.position] for at, column in enumerate(program.groups)]
            kept = [i for i in kept if all(held[i] is not None for held in folds)]
            if program.grain == GRAIN_HOUR:     # a line whose cell writes no time is in no hour
                kept = [i for i in kept if table.times(program.groups[0].position)[i] is not None]
        elif program.function == CORRELATION:   # both cells of each line the correlation pairs
            columns, kept = (program.measure, program.also), _paired_lines(program, table, kept)
        elif program.also is not None:          # the pairs counted: both cells of each line that holds one
            columns = (program.measure, program.also)
            kept = [i for i in kept if all(table.folds[column.position][i] is not None for column in columns)]
        for i in kept:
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
        columns = measure_columns(program.measure)
        reads = {column.position: table.counted(column.position, program.measure.characters) if isinstance(program.measure, Words) else table.numbers[column.position] for column in columns}
        top = {str(row[-1]) for row in rows}
        for i in kept:
            if any(reads[column.position][i] is not None for column in columns) and _line_is_top(program, table, i, top):
                for column in (*program.shown, *columns):
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.items:     # the key cells that list a top item
        winners = {str(row[0]) for row in rows}
        held = table.items(program.key.position)
        for i in kept:
            if held[i] and winners.intersection(held[i]):
                add(i, program.key.position)
    elif program.entity == ENTITY_GROUP and program.bands:     # the key cells whose number a top range holds
        winners = {str(row[0]) for row in rows}
        numbers = table.numbers[program.key.position]
        for i in kept:
            if band_of(numbers[i], program.bands) in winners:
                add(i, program.key.position)
    elif program.entity == ENTITY_GROUP and program.also is not None:     # the lines of a top pair: its figure's cells, or both key cells of a count
        winners = {(fold(row[0]), fold(row[1])) for row in rows}
        first, second = table.folds[program.key.position], table.folds[program.also.position]
        columns = measure_columns(program.measure) if program.measure is not None else (program.key, program.also)
        for i in kept:
            if (first[i], second[i]) in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.grain == GRAIN_HOUR:     # the lines of a top hour: its figure's cells, or the key cell of a count
        winners = {int(float(row[0])) for row in rows if row and row[0] is not None}
        times = table.times(program.key.position)
        columns = measure_columns(program.measure) if program.measure is not None else (program.key,)
        for i in kept:
            if times[i] is not None and times[i] // 60 in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP and program.grain is not None:     # the lines of a top year, month or weekday: its figure's cells, or the key cell of a count
        winners = {_shown_key(row[0]) for row in rows if row}
        shown = _grain_keys(program, table)
        columns = measure_columns(program.measure) if program.measure is not None else (program.key,)
        for i in kept:
            if shown[i] is not None and shown[i] in winners:
                for column in columns:
                    add(i, column.position)
    elif program.entity == ENTITY_GROUP:
        winners = {fold(row[0]) for row in rows}
        folds = table.section_folds if program.key.position == SECTION else table.folds[program.key.position]
        columns = measure_columns(program.measure) if program.measure is not None else (program.key,)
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
        for position in program.peers:
            if table.columns[position].name in winners:
                for i in kept:
                    add(i, position)
    return tuple(dict.fromkeys(out))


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
            address = _cell_address(table, i, position)
            if address is not None:
                out.append(_with_tab(table, i, address))
    return tuple(dict.fromkeys(out))


def _placed_lines(program: Rank, table: CatalogTable, kept: list[int]) -> tuple[int | None, list[int]]:
    """The line a line rank's place names (Rank.place), and the lines that stand before it: of the kept lines with a
    figure, the first the value names, and those whose figure is above its own (below, from the lowest). (None, [])
    where no such line holds the value, as its query counts none."""
    values = {i: _line_value(program.measure, table, i) for i in kept}
    ranked = [i for i in kept if values[i] is not None]
    name = fold(program.place.value)
    named = next((i for i in ranked if table.folds[program.place.column.position][i] == name), None)
    if named is None:
        return None, []
    own = values[named]
    return named, [i for i in ranked if (values[i] > own if program.direction == HIGHEST else values[i] < own)]


def _line_is_top(program: Rank, table: CatalogTable, i: int, top: set[str]) -> bool:
    """Whether a line is one a line rank kept: its measure, read the way the query reads it, is the top value."""
    value = _line_value(program.measure, table, i)
    if value is None:
        return False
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


def _line_value(measure: Measure, table: CatalogTable, i: int):
    if isinstance(measure, Col):
        return table.numbers[measure.position][i]
    if isinstance(measure, Words):
        return table.counted(measure.column.position, measure.characters)[i]
    if isinstance(measure, DateOf):
        return table.days[measure.column.position][i]
    if isinstance(measure, DaysBetween):     # the line's later day less its earlier, as both programs compute it
        return table.days_between(measure.start.position, measure.end.position, i)
    if isinstance(measure, Size):
        inner = _line_value(measure.measure, table, i)
        return None if inner is None else abs(inner)
    if isinstance(measure, PercentOf):
        inner, rate = _line_value(measure.measure, table, i), table.numbers[measure.rate.position][i]
        return None if inner is None or rate is None else inner * rate / 100.0
    if isinstance(measure, Across):
        held = [table.numbers[column.position][i] for column in measure.columns]
        return None if all(value is None for value in held) else sum(value or 0.0 for value in held)
    left, right = _line_value(measure.left, table, i), _line_value(measure.right, table, i)
    if measure.op in (PLUS, MINUS):
        if left is None and right is None:
            return None
        return (left or 0.0) + (right or 0.0) if measure.op == PLUS else (left or 0.0) - (right or 0.0)
    if left is None or right is None:
        return None
    return left * right if measure.op == TIMES else (left / right if right else None)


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
    """Whether a column's range from first line to last holds this table's data lines and nothing else: no printed line inside it, and not a family spread over tabs."""
    return table.kind != KIND_FAMILY and not _has_printed_inside(table)


def _criteria(catalog: Catalog, where: tuple[Condition, ...]) -> list[str] | None:
    """Conditions as SUMIFS criteria, or None when one has no plain criterion in a sheet."""
    out: list[str] = []
    for condition in where:
        if isinstance(condition, Equals):
            table = catalog.table(condition.column.table)
            range_ = _range(table, condition.column.position)
            value = number_text(condition.value) if isinstance(condition.value, (int, float)) else '"' + _value_words(catalog, condition.column, condition.value).replace('"', '""') + '"'
            out.extend((range_, value))
        elif isinstance(condition, Contains):
            if condition.negated:
                return None                      # a sheet's "<>*x*" also passes a blank, as with NotEquals
            table = catalog.table(condition.column.table)
            pattern = {ANYWHERE: f"*{condition.text}*", STARTS: f"{condition.text}*", ENDS: f"*{condition.text}"}[condition.anchor]
            out.extend((_range(table, condition.column.position), f'"{pattern}"'))
        elif isinstance(condition, Both):
            # one range under two criteria. A sheet's "<>*x*" also passes a blank and a number, which is why a part not
            # held has no criterion of its own; beside the part held, which passes neither, it keeps the lines the query does
            held = _criteria(catalog, (condition.first,))
            other = _criteria(catalog, (Contains(condition.second.column, condition.second.text, condition.second.anchor),))
            out.extend((*held, other[0], '"<>' + other[1][1:] if condition.second.negated else other[1]))
        elif isinstance(condition, (NotEquals, CompareLength)):
            return None                          # a sheet's "<>X" also passes a blank; this does not, so it has no plain criterion: nor has a text's length
        elif isinstance(condition, Compare):
            table = catalog.table(condition.column.table)
            op = "<>" if condition.op == NE else condition.op
            out.extend((_range(table, condition.column.position), f'"{op}{number_text(condition.number)}"'))
        elif isinstance(condition, CompareOwn) and condition.grain is not None:
            return None                          # a date's year against the column's latest: an array's test, no plain criterion
        elif isinstance(condition, CompareOwn) and condition.within is not None:     # a band about the average: its two ends
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            low, high = _within_formula(condition, range_)
            out.extend((range_, f'">="&{low}', range_, f'"<="&{high}'))
        elif isinstance(condition, CompareOwn):     # against the column's own figure: ">"&AVERAGE(range), a multiple of it ">"&2*AVERAGE(range)
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            out.extend((range_, f'"{condition.op}"&{_own_formula(condition, range_)}'))
        elif isinstance(condition, InPeriod) and condition.span.start is not None:
            table = catalog.table(condition.column.table)
            range_ = _range(table, condition.column.position)
            out.extend((range_, f'">={condition.span.start}"', range_, f'"<={condition.span.end or condition.span.start}"'))
        elif isinstance(condition, InYears):
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            out.extend((range_, f'">={condition.first}"', range_, f'"<={condition.last}"'))
        elif isinstance(condition, Between):
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            out.extend((range_, f'"{condition.ops[0]}{number_text(condition.low)}"', range_, f'"{condition.ops[1]}{number_text(condition.high)}"'))
        elif isinstance(condition, IsBlank):
            table = catalog.table(condition.column.table)
            out.extend((_range(table, condition.column.position), '"<>"' if condition.filled else '""'))
        elif isinstance(condition, CompareLine) and not isinstance(condition.column, LineOrder):      # "<>X" passes a blank key, as the line kept out is only X's
            table = catalog.table(condition.column.table)
            range_, keys = _range(table, condition.column.position), _range(table, condition.key.position)
            named = _value_words(catalog, condition.key, condition.value).replace('"', '""')
            op = "<>" if condition.op == NE else condition.op
            out.extend((range_, f'"{op}"&INDEX({range_},MATCH("{named}",{keys},0))', keys, f'"<>{named}"'))
        else:
            return None
    return out


def formula(program: Program, tables: RequestTables) -> str:
    """An equivalent spreadsheet formula a user can paste. A printed line read is its own cell. Where the kept lines cannot be stated as plain criteria (a band, printed lines inside the range, a month of any year, row arithmetic), it adds the kept cells themselves, which is the same number on these cells."""
    catalog = tables.catalog
    if isinstance(program, Check):
        left = formula(program.left, tables).lstrip("=")
        if program.quantifier in (ANY, NO):
            return f"=({left}){'>' if program.quantifier == ANY else '='}0"
        right = number_text(program.number) if program.number is not None else f'"{program.text}"' if program.text is not None else f"({formula(program.right, tables).lstrip('=')})"
        if program.said is not None:
            return f'=IF(({left})>{right},"{program.said[0]}",IF(({left})<{right},"{program.said[1]}",""))'
        return f"=({left}){'=' if program.quantifier in (EVERY, SAME) else _VERDICT_FORMULA[program.op]}{right}"
    if isinstance(program, Stated):
        body = f"({formula(program.figure, tables).lstrip('=')})"
        if program.power:
            body = f"{body}/1{'0' * program.power}"
        return f"=ROUND({body},{program.places})" if program.places is not None else f"={body}"
    if isinstance(program, Calc):
        weighted = _weighted_formula(program, catalog)
        if weighted is not None:
            return weighted
        gap = group_gap(program)
        if gap is not None:     # the groups' figures (_group_figures), those of groups with lines that count, their highest against their lowest
            figures = _group_figures(catalog.table(gap.table), catalog, gap.key, gap.function, gap.measure, gap.where)
            return "=NA()" if figures is None else f"=LET({figures},g,FILTER(f,n>0),MAX(g){program.op}MIN(g))"
        left, right = formula(program.left, tables).lstrip("="), formula(program.right, tables).lstrip("=")
        body = f"({left}) {program.op} ({right})"
        return f"=ABS({body})" if program.magnitude else f"={body}"
    table = catalog.table(program.table)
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
            return f"=FILTER({body},{tests})" if tests else f"={body}"
        if len(program.shown) > 1:     # the combinations: the shown ranges side by side, the lines filled in all and kept
            tests = _filter_array(catalog, program.where)
            if tests is None or program.absent is not None or not _plain_range(table) or any(column.position == SECTION for column in program.shown):
                return "=NA()"
            ranges = [_range(table, column.position) for column in program.shown]
            keep = "*".join([f'({range_}<>"")' for range_ in ranges] + ([tests] if tests else []))
            return f"=UNIQUE(FILTER(HSTACK({','.join(ranges)}),{keep}))"
        cells = compress(cells_used(program, tables, ()))
        return "=UNIQUE(VSTACK(" + ",".join(cells) + "))" if cells else "=NA()"
    if isinstance(program, Agg):
        return _agg_formula(program, table, tables)
    if isinstance(program, Breakdown):
        return _breakdown_formula(program, table, tables)
    if isinstance(program, Groups):
        return _groups_formula(program, table, tables)
    if program.place is not None:
        return _place_formula(program, table, tables)
    return _rank_formula(program, table, tables)


def _group_figures(table: CatalogTable, catalog: Catalog, key: Col, function: str, measure, where: tuple[Condition, ...]) -> str | None:
    """A key's groups and their figures over whole ranges, as the names a LET binds: k the different filled keys, n each
    group's lines that count (the lines the conditions keep; with a measure, those holding a number), f its figure.
    None where the lines have no plain criteria, the figure is no count, total or average of one column, or a cell of
    that column holds text, which a sheet's count of filled cells would count as a number."""
    criteria = _criteria(catalog, where)
    if criteria is None or not _plain_range(table) or key.position == SECTION or function not in (COUNT, SUM, AVG):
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


def _groups_formula(program: Groups, table: CatalogTable, tables: RequestTables) -> str:
    """The kept groups over whole ranges: each different key's figure, the groups with lines whose figure compares with
    the number counted, or listed with the largest figure first. Where the figures have no plain ranges
    (_group_figures), the read-as and the cells state it."""
    figures = _group_figures(table, tables.catalog, program.key, program.function, program.measure, program.where)
    if figures is None:
        return "=NA()"
    op, number = program.comparison
    against = f"AVERAGE({_range(table, program.measure.position)})" if number is None else number_text(number)
    kept = f"(n>0)*(f{_VERDICT_FORMULA[op]}{against})"
    if program.listing:
        return f"=LET({figures},SORTBY(FILTER(k,{kept}),FILTER(f,{kept}),-1,FILTER(k,{kept}),1))"
    return f"=LET({figures},SUMPRODUCT({kept}))"


def _place_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """The place the named line or group holds: one more than those whose figure stands before its own. A group's over
    the groups' figures (_group_figures); a line's a COUNTIFS of the measure against the named line's own cell. Where
    those have no plain ranges, or nothing is named, the read-as and the cells state it."""
    catalog = tables.catalog
    before = ">" if program.direction == HIGHEST else "<"
    if program.entity == ENTITY_GROUP:
        figures = _group_figures(table, catalog, program.key, program.function, program.measure, program.where)
        if figures is None:
            return "=NA()"
        named = _value_words(catalog, program.place.column, program.place.value).replace('"', '""')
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
    last. A day alone writes no time and is no hour's."""
    hour = f"IFERROR(HOUR({range_}),VALUE(MID({range_},SEARCH(\":\",{range_})-2,2)))"
    bounds = "".join(f"*({hour}{op}{bound})" for op, bound in ((">=", condition.start), ("<", condition.end)) if bound is not None)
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
        if isinstance(condition, InHours):     # a cell that writes a time, its hour of the day against the part's whole hours
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
            tests.append(_hour_test(range_, condition))
            continue
        if isinstance(condition, Both):       # a line both tests pass: the two multiplied
            sides = [_filter_array(catalog, (side,)) for side in condition.sides]
            if None in sides:
                return None
            tests.append(f"({sides[0]}*{sides[1]})")
            continue
        if isinstance(condition, (Equals, Compare, Between, Contains, InPeriod, InYears, IsBlank, CompareLength, CompareOwn)):
            range_ = _range(catalog.table(condition.column.table), condition.column.position)
        if isinstance(condition, Equals):
            value = number_text(condition.value) if isinstance(condition.value, (int, float)) else '"' + _value_words(catalog, condition.column, condition.value).replace('"', '""') + '"'
            tests.append(f"({range_}={value})")
        elif isinstance(condition, Compare):
            tests.append(f"({range_}{_VERDICT_FORMULA[condition.op]}{number_text(condition.number)})")
        elif isinstance(condition, CompareOwn) and condition.grain is not None:     # a filled date's year, or year-month, against that of the column's latest or earliest day
            part = "YEAR({})" if condition.grain == GRAIN_YEAR else 'TEXT({},"yyyy-mm")'
            tests.append(f'(({range_}<>"")*({part.format(range_)}={part.format(f"{_SHEET_FUNCTION[condition.function]}({range_})")}))')
        elif isinstance(condition, CompareOwn) and condition.within is not None:     # a number cell between the band's two ends
            low, high = _within_formula(condition, range_)
            tests.append(f"(ISNUMBER({range_})*({range_}>={low})*({range_}<={high}))")
        elif isinstance(condition, CompareOwn):     # a number cell against the column's own figure, or a multiple of it
            tests.append(f"(ISNUMBER({range_})*({range_}{_VERDICT_FORMULA[condition.op]}{_own_formula(condition, range_)}))")
        elif isinstance(condition, CompareLength):     # a filled cell's characters, items or words against the number
            counted = _count_formula(range_, catalog.table(condition.column.table), condition.column.position, condition.measure.characters)
            tests.append(f'(({counted}{_VERDICT_FORMULA[condition.op]}{number_text(condition.number)})*({range_}<>""))')
        elif isinstance(condition, Contains) and condition.negated:     # a filled cell the part is not found in, or does not begin or end with
            tests.append(f'({_part_test(condition, range_, negated=True)}*({range_}<>""))')
        elif isinstance(condition, Contains):
            tests.append(_part_test(condition, range_))
        elif isinstance(condition, InPeriod) and condition.span.start is not None:
            tests.append(f'({range_}>=DATEVALUE("{condition.span.start}"))*({range_}<=DATEVALUE("{condition.span.end or condition.span.start}"))')
        elif isinstance(condition, InYears):
            tests.append(f"({range_}>={condition.first})*({range_}<={condition.last})")
        elif isinstance(condition, Between):
            tests.append(f"({range_}{condition.ops[0]}{number_text(condition.low)})*({range_}{condition.ops[1]}{number_text(condition.high)})")
        elif isinstance(condition, IsBlank):
            tests.append(f'({range_}{"<>" if condition.filled else "="}"")')
        elif isinstance(condition, CompareDays):     # a line holding a day in both: its later day less its earlier against the number
            dated = catalog.table(condition.measure.start.table)
            start, end = (_range(dated, column.position) for column in (condition.measure.start, condition.measure.end))
            tests.append(f"(ISNUMBER({start})*ISNUMBER({end})*IFERROR((INT({end})-INT({start})){_VERDICT_FORMULA[condition.op]}{number_text(condition.number)},0))")
        else:
            return None
    return "*".join(tests)


def _part_test(condition: Contains, range_: str, negated: bool = False) -> str:
    """A text part's test over a range where the query holds it: anywhere in the cell (SEARCH), or at its start or its
    end (the cell's first or last letters, LEFT or RIGHT, which a sheet compares with the part as the query does, case
    aside). Until 2026-12-24 a part held to an end was searched anywhere: a breakdown of the names that begin with "v"
    kept "Kuwait" in its sheet's filter, and inside both parts or a negation such a part had no test (=NA())."""
    part = condition.text.replace('"', '""')
    if condition.anchor == ANYWHERE:
        return f'ISERROR(SEARCH("{part}",{range_}))' if negated else f'ISNUMBER(SEARCH("{part}",{range_}))'
    end = "LEFT" if condition.anchor == STARTS else "RIGHT"
    return f'({end}({range_},{len(condition.text)}){"<>" if negated else "="}"{part}")'


def _breakdown_formula(program: Breakdown, table: CatalogTable, tables: RequestTables) -> str:
    """GROUPBY over the groups' ranges and the measure's, the kept lines as its filter; a band, a printed line inside the
    range or a measure computed line by line has no plain range, and is stated by its read-as and cells."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table) or any(column.position == SECTION for column in program.groups) or program.grain is not None:
        return "=NA()"
    if program.function == COUNT:
        values, function = _range(table, program.groups[0].position), "COUNTA"
    elif isinstance(program.measure, Col):
        values, function = _range(table, program.measure.position), _SHEET_FUNCTION[program.function]
    else:
        return "=NA()"
    ranges = [_range(table, column.position) for column in program.groups]
    fields = ranges[0] if len(ranges) == 1 else "HSTACK(" + ",".join(ranges) + ")"
    return f"=GROUPBY({fields},{values},{function},0,0" + (f",,{tests})" if tests else ")")


def _agg_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    catalog = tables.catalog
    if program.function == COLUMN_COUNT:     # the sheet's own columns: the headers from its first to its last
        return _columns_formula(table)
    if program.function == LONGEST_RUN:     # the longest run of kept lines: FREQUENCY counts the kept rows between misses
        tests = _filter_array(catalog, program.where)
        if not tests or not _plain_range(table):
            return "=NA()"
        rows = f"ROW({_range(table, 0)})"
        return f"=MAX(FREQUENCY(IF({tests},{rows}),IF(NOT({tests}),{rows})))"
    criteria = _criteria(catalog, program.where)
    plain = criteria is not None and _plain_range(table)
    # either of two conditions is no COUNTIFS criterion: the lines' tests as one array, counted or multiplied in
    either = _filter_array(catalog, program.where) if any(isinstance(condition, Either) for condition in program.where) and _plain_range(table) and program.taken is None and not program.summaries else None
    if either is None and any(isinstance(condition, InHours) for condition in program.where) and _plain_range(table) and program.taken is None and not program.summaries:
        either = _filter_array(catalog, program.where)     # a part of the day is no COUNTIFS criterion: each line's hour, tested in the one array
    if either and program.function == COUNT:
        return f"=SUMPRODUCT(--({either}))"
    if either and program.function == SUM and isinstance(program.measure, Col) and not program.magnitude:
        return f"=SUMPRODUCT({_range(table, program.measure.position)},--({either}))"
    # nor is a line's days between two of its dates: the lines' tests as one array, counted
    apart = _filter_array(catalog, program.where) if any(isinstance(condition, CompareDays) for condition in program.where) and _plain_range(table) and program.taken is None and not program.summaries else None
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
        cells = compress(cells_used(Show(program.table, (program.measure,), program.where, listing=True), tables, ()))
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
    elif isinstance(program.measure, DaysBetween):     # each kept line's later day less its earlier
        body = _days_formula(program, table, tables)
    elif isinstance(program.measure, (RowArithmetic, PercentOf, Size, Across, Words)) and not program.cells:     # cell by cell, the cells are listed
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


def _product_formula(program: Agg, table: CatalogTable, catalog: Catalog) -> str | None:
    """A total of two columns multiplied line by line as SUMPRODUCT over the two whole ranges ("the total of price
    times quantity": =SUMPRODUCT(prices,quantities)). A cell of either range that is blank or holds text counts 0 in a
    SUMPRODUCT of ranges given apart, so its line adds nothing: the same total as leaving the line out, which the
    figure does. The conditions, where any, are the lines' tests as one more array of 1s and 0s (_filter_array). None
    for any other figure: an average, a lowest or a highest must leave such a line out, not count it 0, so its kept
    lines are written out (_arithmetic_formula), as a total's are where the range holds more than the table's data
    lines, the lines are taken by place, or a condition has no plain test."""
    if program.function != SUM or not _multiplied(program.measure) or program.taken is not None or program.summaries or not _plain_range(table):
        return None
    tests = _filter_array(catalog, program.where)
    if tests is None:
        return None
    ranges = f"{_range(table, program.measure.left.position)},{_range(table, program.measure.right.position)}"
    return f"SUMPRODUCT({ranges},--({tests}))" if tests else f"SUMPRODUCT({ranges})"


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
    figures, weights = (_range(table, column.position) for column in weighted)
    kept = f",--({tests})" if tests else ""
    return f"=SUMPRODUCT({figures},{weights}{kept})/SUMPRODUCT(--ISNUMBER({figures}),{weights}{kept})"


def _arithmetic_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    """Row arithmetic adds line by line: the kept lines written out, one term each, so it reads as the sheet does."""
    terms = []
    for i in kept_lines(program, table, index_of(table))[:_MAX_CELLS]:
        term = _line_term(program.measure, table, i)
        if term is not None:
            terms.append(term)
    function = _SHEET_FUNCTION[program.function]
    return f"{function}({','.join(terms)})" if terms else "0"


def _days_formula(program: Agg, table: CatalogTable, tables: RequestTables) -> str:
    """A figure of each kept line's days between two of its dates (language.DaysBetween) as a sheet subtracts two dates,
    INT of the end less INT of the start (a time of day dropped, as the engine's whole days drop it), of the lines
    holding a date in both: over whole ranges where the kept lines are one array of tests (_filter_array), else the
    kept lines written out, one term each, as row arithmetic is."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table):
        return _arithmetic_formula(program, table, tables)
    start, end = (_range(table, column.position) for column in (program.measure.start, program.measure.end))
    kept = "*".join([f"ISNUMBER({start})", f"ISNUMBER({end})", *([tests] if tests else [])])
    return f"{_SHEET_FUNCTION[program.function]}(FILTER(INT({end})-INT({start}),{kept}))"


def _words_formula(cells: str) -> str:
    """A cell's number of words as a sheet counts them: its spaces, trimmed, plus one."""
    return f'(LEN(TRIM({cells}))-LEN(SUBSTITUTE(TRIM({cells})," ",""))+1)'


def _items_formula(cells: str, table: CatalogTable, position: int) -> str:
    """A list cell's number of items as a sheet counts them (CatalogTable.list_columns): none in "[]", one in a cell
    written otherwise, else its separators plus one, a separator the column's quote, a comma, a space and the quote
    ("', '" between "['a', 'b']"; ", " between numbers)."""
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
        inner, rate = _line_term(measure.measure, table, i), _line_term(measure.rate, table, i)
        return None if inner is None or rate is None else f"({inner}*{rate}/100)"
    if isinstance(measure, DateOf):
        return _line_term(measure.column, table, i)
    if isinstance(measure, DaysBetween):     # the line's later day less its earlier, a time of day dropped, where it holds both
        cells = [_cell_address(table, i, column.position) for column in (measure.start, measure.end)]
        if None in cells or table.days[measure.start.position][i] is None or table.days[measure.end.position][i] is None:
            return None
        start, end = (_with_tab(table, i, cell) for cell in cells)
        return f"(INT({end})-INT({start}))"
    if isinstance(measure, Across):
        terms = [term for term in (_line_term(column, table, i) for column in measure.columns) if term is not None]
        return "(" + "+".join(terms) + ")" if terms else None
    left, right = _line_term(measure.left, table, i), _line_term(measure.right, table, i)
    if measure.op in (PLUS, MINUS):
        if left is None and right is None:
            return None
        return f"({left or 0}{measure.op}{right or 0})"
    return None if left is None or right is None else f"({left}{measure.op}{right})"


def _range_terms(measure: Measure, table: CatalogTable) -> str:
    """Row arithmetic over whole columns, for a rank's MATCH: the measure's columns as ranges under its operators."""
    if isinstance(measure, (Col, DateOf)):
        return _range(table, measure_columns(measure)[0].position)
    if isinstance(measure, Words):
        return _count_formula(_range(table, measure.column.position), table, measure.column.position, measure.characters)
    if isinstance(measure, Size):
        return f"ABS({_range_terms(measure.measure, table)})"
    if isinstance(measure, Across):
        return "(" + "+".join(_range(table, column.position) for column in measure.columns) + ")"
    if isinstance(measure, PercentOf):
        return f"({_range_terms(measure.measure, table)}*{_range(table, measure.rate.position)}/100)"
    return f"({_range_terms(measure.left, table)}{measure.op}{_range_terms(measure.right, table)})"


def _pairs_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    """A rank of the pairs two keys make (Rank.also): GROUPBY over the two ranges side by side, a line blank in either
    left out, its rows ordered by the figure (the third column), the top ones taken or the one at the place asked.
    Where the kept lines or the figure have no plain range, the read-as and the cells state it."""
    tests = _filter_array(tables.catalog, program.where)
    if tests is None or not _plain_range(table) or (program.measure is not None and not isinstance(program.measure, Col)):
        return "=NA()"
    first, second = _range(table, program.key.position), _range(table, program.also.position)
    kept = f'({first}<>"")*({second}<>"")' + (f"*{tests}" if tests else "")
    if program.function == COUNT:
        values, function = first, "COUNTA"
    else:
        values, function = _range(table, program.measure.position), _SHEET_FUNCTION[program.function]
        kept += f'*({values}<>"")'
    groups = f"GROUPBY(HSTACK({first},{second}),{values},{function},0,0,{'-3' if program.direction == HIGHEST else '3'},{kept})"
    return f"=CHOOSEROWS({groups},{program.nth})" if program.nth > 1 else f"=TAKE({groups},{program.count})"


def _rank_formula(program: Rank, table: CatalogTable, tables: RequestTables) -> str:
    way = "MAX" if program.direction == HIGHEST else "MIN"
    if program.blanks:     # each own column's blank cells counted, the headers of those holding the most
        return _blanks_formula(table)
    if program.entity == ENTITY_GROUP and program.also is not None:
        return _pairs_formula(program, table, tables)
    if program.nth > 1:     # the nth largest or smallest of a column finds its line; any other is stated by its read-as and cells
        if program.values and not program.where:     # of its different numbers, a blank left out (UNIQUE reads one as 0), over a range of data lines alone (a total line inside it is a number too)
            if not _plain_range(table):
                return "=NA()"
            numbers = _range(table, program.measure.position)
            return f"={'LARGE' if program.direction == HIGHEST else 'SMALL'}(UNIQUE(FILTER({numbers},{numbers}<>\"\")),{program.nth})"
        if program.entity == ENTITY_LINE and isinstance(program.measure, Col) and program.shown and program.shown[0].position != SECTION and not program.where:
            shown, measure = _range(table, program.shown[0].position), _range(table, program.measure.position)
            return f"=INDEX({shown},MATCH({'LARGE' if program.direction == HIGHEST else 'SMALL'}({measure},{program.nth}),{measure},0))"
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
        if isinstance(program.measure, Size):
            measure = _range(table, measure_columns(program.measure)[0].position)
            return f"=INDEX({shown},MATCH(MAX(ABS({measure})),ABS({measure}),0))"
        if isinstance(program.measure, Across):
            added = "+".join(_range(table, column.position) for column in program.measure.columns)
            return f"=INDEX({shown},MATCH({way}({added}),{added},0))"
        if isinstance(program.measure, RowArithmetic) and isinstance(program.measure.left, Col) and isinstance(program.measure.right, Col):
            a, b = (_range(table, column.position) for column in measure_columns(program.measure)[:2])
            return f"=INDEX({shown},MATCH({way}({a}{program.measure.op}{b}),{a}{program.measure.op}{b},0))"
        ranged = _range_terms(program.measure, table)
        return f"=INDEX({shown},MATCH({way}({ranged}),{ranged},0))"
    if program.entity == ENTITY_GROUP and (program.grain is not None or program.items or program.bands):     # a date key's month or year, a list's items, stated ranges: stated by its read-as and cells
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
        elif program.function in (MEDIAN, DEVIATION):     # no MEDIANIFS or STDEVIFS: each group's figure from GROUPBY, the kept lines its filter
            tests = _filter_array(tables.catalog, program.where)
            if tests is None or not _plain_range(table) or program.key.position == SECTION:
                return "=NA()"
            groups = f"GROUPBY({key},{_range(table, program.measure.position)},{_SHEET_FUNCTION[program.function]},0,0" + (f",,{tests})" if tests else ")")
            if program.count > 1 or program.tie is not None:
                return f"=LET(g,{groups},TAKE(SORTBY(TAKE(g,,1),TAKE(g,,-1),{order}),{program.count}))"
            return f"=LET(g,{groups},f,TAKE(g,,-1),FILTER(TAKE(g,,1),f={way}(f)))"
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
    header = table.table.header_rows[-1] if table.table.header_rows else table.table.first_row
    head_range = f"'{table.tab}'!{head[0].letter}{header}:{head[1].letter}{header}"
    line = _peer_line(program, table, tables)
    if program.mark is not None:
        return f'=INDEX({head_range},MATCH(MAX(COUNTIF(column,"{program.mark}")),COUNTIF(column,"{program.mark}"),0))'
    if program.count > 1:      # that many peer columns, the top first
        order = -1 if program.direction == HIGHEST else 1
        return f"=TAKE(SORTBY({head_range},{f'ABS({line})' if program.by_size else line},{order}),,{program.count})"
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
    block the sheet itself is. None where they do not (a family over several tabs, a gap between them)."""
    own = [column for column in table.columns if column.col >= 0]
    if not own or table.kind == KIND_FAMILY or [column.col for column in own] != list(range(own[0].col, own[0].col + len(own))):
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


__all__ = ["Explanation", "answer_columns", "cells_used", "compress", "explain", "formula", "header", "in_header_words", "read_as"]
