"""A compiled workbook as programs see it: every table (the compiler's tables, its families, each tab's notes as a one-line-per-note table) under a stable id, each column read once.

A catalog table holds its lines in sheet order, data and printed together, and per column the one reading of each cell (semantics.py): text, fold, number, day. The store loads those into SQLite and the decoder's index reads them,
so no second reading of a cell exists. Everything here is computed once per workbook at index time; nothing depends on a question.
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import cached_property
from itertools import islice

from engine.numeric import hundredth
from engine.program.language import (Between, Col, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, LineOrder, Contains, Either, Equals, InPeriod, InPeriods, InYears, InSection, IsBlank, IsNumber, NotEquals, OnLine, OneOf, SECTION)
from engine.program.language import Both, FigureBetween, addresses_labels, addresses_printed
from engine.program.names import ANYWHERE, AVG, ENDS, EQ, FIRST, GE, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_YEAR, GT, LE, LT, MAX, MEDIAN, MIN, NE, STARTS
from engine.program.names import A_DATE, A_NAME, A_NUMBER, AMOUNT_PLUS, AMOUNT_SHARE, DAY_UNITS, ENTITY_LINE, ENTITY_PEER, MINUS, PLUS, TIMES
from engine.program.names import CELL_DAYS, CELL_MOMENTS, CELL_TEXTS, HIGHEST, TIME_UNITS
from engine.program.names import DEVIATION, NUMBER_AGGREGATES, PERCENTILE, SERIES_AGGREGATES, SUM
from engine.program.names import ITEMS, WORDS_AT
from engine.program.names import DAY_GROUPS, GRAIN_HALF, GRAIN_QUARTER, GRAIN_RANGES, GRAIN_WEEK, GRAIN_WEEKDAY, GRAIN_WEEKEND
from engine.program.language import Across, AverageAcross, CompareDays, PeriodSpan, YearsBetween, counts_days
from engine.program.language import Agg, Breakdown, Calc, CompareEach, CompareFigure, DateOf, DaysBetween, InUnit, LineAmount, Measure, PercentOf, Program, Rank, RowArithmetic, Show, Size, Words, measure_columns
from engine.sql_ast import SECONDS_PER_DAY, day_number
from engine.program.semantics import cell_day, cell_number, cell_text, cell_written, clock_hours, digits_stated, duration_numbers, fold, is_filled, number_text
from engine.program.language import InHours, needed_sides, one_by_one, part_of_itself
from engine.program.semantics import cell_time
from engine.program.semantics import cell_seconds
from engine.program.semantics import holds_words, lists_item, part_sought, spaced
from engine.sheet.arranged import ARRANGED_SHEETS, Layout, Step, gathered_name
from engine.program.semantics import band_of, bands_named, day_group, width_band
from engine.program.quantities import DAYS, HOURS, MINUTES, SECONDS, span_seconds, steps
from engine.sheet.compiler import NOTE_MARK, PART_MARK, SECTION_MARK
from engine.sheet.footnotes import pieces_of, statements
from engine.sheet.lists import ListForm, cell_items
from engine.sheet.grid import clean
from engine.sheet.model import Cell, Column, Context, Line, SheetModel, Table, TabModel
from engine.sheet.names import F_PERCENT, IN_HOURS, LABEL, NOTE, OF_DAY, P_YEAR, PRINTED_ROLES, RECORD, S_KEY_STATED, TAB_NAME, V_DATE, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import COMMA, HOUR_SECONDS, POINT, SECONDS_ALONE, decimal_mark, digits_kept, parse_number, time_written, twelve_hour_written, twelve_hours, unmarked, year_last, year_number

DAY_CELLS = 50      # the cells of one column of days read to see which way the sheet writes them (Catalog.day_first)
NUMBER_CELLS = 50   # and of one column of numbers (Catalog.comma_numbers)
NUMBERS_SHOWN = 3   # the numbers of the sheet a question's own is read beside

KIND_TABLE = "table"
KIND_FAMILY = "family"
KIND_NOTES = "notes"
KIND_SAID = "said"      # what a tab's titles and notes state, a sentence a line (_said_table)
SAID, STATES, SAID_OF = 0, 1, 2      # its columns: the sentence, a thing it states that can be asked for by itself, and what carries its sign
_STATES_MARK, _OF_MARK, _OF_MOST = "states", "said of", 3
SECTION_NAME = SECTION_MARK      # the band column's shown name: a sign, not a word a question could hold
TAB_HEADING = "Tab"              # the shown name of the column that names each line's tab, where a table merges tabs alike: it has no header on any of them
FAMILY_TABS_NAMED = 3            # a table merging more tabs than these is named by its first and its last
WORKED_PLACES = 9       # a figure worked out of two cells is held against a number at this many decimal places: the sum of two decimals, not of their binary halves
PROSE_WORDS = 5         # a text column of prose: half its cells hold at least this many words
PROSE_LINES = 5         # ... over at least this many filled text cells
# two figures or three a cell writes with nothing but a dash between them: "W 27–21", "10–3–1", "1936–1967 (retired)"
_JOINED = re.compile(r"^\D*(\d{1,4}(?:\.\d+)?\s*[-–—−]\s*\d{1,4}(?:\.\d+)?|\d{1,3}(?:\s*[-–—−]\s*\d{1,3}){2})(?!\d|\s*[-–—−]\s*\d|[.,/:]\d|.*\d\s*[-–—−]\s*\d)", re.S)
_CODED = re.compile(r"(?<!\d)0\d")     # digits that count nothing: the "0142" of a telephone number, the "05" of a date
TAB_HEADERS = ("Sheet", "Sheet tab")     # what an answer heads the column naming each line's tab, the first no column of the sheet is headed by


SPAN_ROUNDED = 0.005     # a printed total of the lines a span names is their sum but for this share of it: each figure is rounded
SPANNED_LEAST = 3        # the fewest lines, each a number further on by the same step, that the line beside them can be a span of (CatalogTable.printed_spans)


def tabs_named(tabs: Sequence[str]) -> str:
    """Tabs as one name for them all: each of a few, more by the first and the last."""
    return " + ".join(tabs) if len(tabs) <= FAMILY_TABS_NAMED else f"{tabs[0]} to {tabs[-1]} ({len(tabs)} tabs)"


def as_stored(held: dict) -> dict:
    """An object's fields as a stored workbook holds them (engine/prepared.py workbook_blob): each dictionary as it
    stands now, since the question the workbook was prepared for goes on filling them while it is stored."""
    return {name: value.copy() if type(value) is dict else value for name, value in held.copy().items()}


class CatalogTable:
    """One table a program can read. id is stable for a workbook: "t3" by compiled order, "f1" a family, "n2" a tab's
    notes, "s2" what its titles and notes state.
    knowledgebase: the positions of the columns a request's link added from the knowledgebase, itself or through a key
    (engine/program/connected.py connect): facts of the entity a cell names (a city's country, that country's
    currency), never a statement the sheet makes of its lines.
    layout: of a table the engine laid out anew (id "a4"), what it is of (engine/sheet/arranged.py Layout); None for one of
    the workbook's own."""

    __slots__ = ("id", "table", "kind", "adds_twice", "knowledgebase", "lines", "folds", "numbers", "days", "texts", "written", "__dict__")

    def __init__(self, table_id: str, table: Table, kind: str, adds_twice: bool = False, knowledgebase: frozenset[int] = frozenset(),
                 read: CatalogTable | None = None, layout: Layout | None = None):
        """``read``: a table of the same lines, in the same order, with the same cells in each column it reads, of
        which ``table`` adds columns (engine/program/connected.py connect, on its copy of a linked table): its reading of
        those columns is this one's, and only the columns it lacks are read."""
        self.id = table_id
        self.table = table
        self.of: CatalogTable | None = None     # the table this one shows by its tabs' own names (titled)
        self.names: dict[str, str] = {}         # ... each tab -> the name its person gave it
        self.kind = kind
        self.adds_twice = adds_twice
        self.knowledgebase = frozenset(knowledgebase)
        self.layout = layout
        order = {}
        for line in (*table.lines, *table.printed):
            order.setdefault(line.tab, len(order))
        self.lines: list[Line] = sorted((*table.lines, *table.printed), key=lambda line: (order[line.tab], line.row))
        self.texts: list[list[str | None]] = []
        self.written: list[list[str | None]] = []      # each cell as an answer prints it: as the sheet wrote it (cell_written)
        self.folds: list[list[str | None]] = []
        self.numbers: list[list[float | None]] = []
        self.days: list[list[str | None]] = []
        # the columns of times: their numbers are hours where the times are hours and minutes (Column.times OF_DAY,
        # IN_HOURS), else seconds, an a:b as a * 60 + b ("3:36", "2:05:31": semantics.duration_seconds)
        self.durations: set[int] = set()
        self.none_texts: dict[int, tuple[str, ...]] = {}      # {position: the column's folded texts that say a line has none ("None", "N/A"; engine/program/answer.py nones_of)}
        self.leftovers: dict[int, tuple[str, ...]] = {}       # {position: the column's folded texts of lines for what is left over beside the things it names ("Undistributed"; engine/program/answer.py leftovers_of)}
        self.members: dict[str, dict[int, int]] = {} if read is None else read.members     # of a family, {each table it merges: {a column's position there: its position here}}
        self.lines_named: int | None = None if read is None else read.lines_named      # the position of the column that names its lines, as the loading reads it (engine/program/answer.py names_of); named_by
        self.scale = 0      # the power of ten its figures are written in, 6 of a table in millions (engine/program/answer.py scales_of; 0 in full, or nothing says)
        self.tallies: frozenset[int] = frozenset() if read is None else read.tallies     # the positions of the columns whose numbers are no money, where the lines name their currency (engine/program/answer.py tallies_of)
        self.told: dict[int, list[str | None]] = {}      # {position of an amount read at the exchange rate of the day the question is asked on: its cells as every closed question is told them, by what they are and never by that day's figure} (engine/program/connected.py _told)
        self.units: dict[int, int] = {}      # {position: a number column's own power of ten} where the table's columns differ ("GDP (billion USD)" beside "Population (millions)"); scale_of
        self.unread: dict[int, list[str | None]] = {} if read is None else dict(read.unread)     # {position of a column this form of its workbook reads nothing of: its cells, as its sheets still show them} (engine/program/rolled.py)
        self.first = 0 if layout is None else layout.own      # of a table laid out by its cells, or by the items of those, the sheet column from which on its columns are each cell's own, not its line's (Layout.own); 0 of any other
        if read is not None:
            if len(read.lines) != len(self.lines) or len(read.texts) > len(table.columns):
                raise ValueError(f"{table_id}: a reading of other lines or of more columns")
            self.texts, self.written, self.folds = list(read.texts), list(read.written), list(read.folds)
            self.numbers, self.days, self.durations = list(read.numbers), list(read.days), set(read.durations)
        for position in range(len(self.texts), len(table.columns)):
            cells = [line.cells.get(position) for line in self.lines]
            # each cell read once: its written form and its fold are its text itself where they equal it (semantics.py
            # _cleaned, fold), so a column holds one text a cell, the sheet's own, rather than three copies of it
            texts = [cell_text(cell) for cell in cells]
            self.texts.append(texts)
            self.written.append([cell_written(cell, text) for cell, text in zip(cells, texts)])
            self.folds.append([None if text is None else fold(text) for text in texts])
            numbers = [cell_number(cell) for cell in cells]
            if table.columns[position].times in (OF_DAY, IN_HOURS):     # "8:15" of a clock, "4:08" of hours worked
                numbers = clock_hours(self.texts[-1])
                self.durations.add(position)
            elif table.columns[position].kind != V_NUMBER and not any(number is not None for number in numbers):
                times = duration_numbers(self.texts[-1], bool(table.columns[position].times))     # "35:00", "2:05:31": times read as numbers too
                if times is not None:
                    numbers = times
                    self.durations.add(position)
            self.numbers.append(numbers)
            self.days.append([cell_day(cell) for cell in cells])

    def __repr__(self) -> str:
        return f"CatalogTable({self.id}, {self.table.tab!r}, {len(self.table.columns)} columns, {len(self.lines)} lines)"

    def __getstate__(self) -> tuple[dict, dict]:
        return as_stored(self.__dict__), {name: getattr(self, name) for name in self.__slots__ if name != "__dict__"}

    @property
    def columns(self) -> list[Column]:
        return self.table.columns

    @property
    def tab(self) -> str:
        """The table's tab, by the name its person gave it on a table that shows it (titled); ``table.tab`` is always
        the request's own name of it."""
        return self.names.get(self.table.tab, self.table.tab)

    @cached_property
    def tabs(self) -> tuple[str, ...]:
        """The tabs its lines stand on, in the workbook's order: several for a family that merges tabs."""
        return tuple(self.names.get(tab, tab) for tab in dict.fromkeys(line.tab for line in self.lines))

    @cached_property
    def tab_position(self) -> int | None:
        """The position of the column naming each line's tab, on a family that merges several tabs; None on any other
        table (a family of one tab's side-by-side blocks numbers its blocks there)."""
        if self.kind != KIND_FAMILY or len(self.tabs) < 2:
            return None
        return next((column.position for column in self.table.columns if column.role == TAB_NAME), None)

    def tab_name(self, position: int, cell):
        """A cell of the column at ``position`` as the person reads it: a tab in the column naming each line's tab
        (tab_position) by the name they gave it, any other cell as it is."""
        return self.names.get(cell, cell) if self.names and position == self.tab_position and isinstance(cell, str) else cell

    def titled(self, names: dict[str, str]) -> "CatalogTable":
        """This table as an answer shows it: its tabs by ``names`` (a tab -> the name its person gave it), and the column
        naming each line's tab, which no sheet holds, headed (TAB_HEADERS). Itself where nothing of it reads otherwise.
        It is the same table in all a program reads: its id, lines, folds, numbers and conditions, and the index read
        of it (index.index_of), so a program of the one is a program of the other. The tab of a table laid out anew is
        called after the one it lays out, and so is what its step says of that one (Layout.titled)."""
        at = self.tab_position
        if self.layout is not None and self.layout.tabs:
            names = {**names, self.table.tab: gathered_name(self.layout.titled(names).tabs, self.layout.by)}
        elif self.layout is not None and self.layout.tab in names:
            names = {**names, self.table.tab: names[self.layout.tab] + self.table.tab.removeprefix(self.layout.tab)}
        rolled = {column.position: replace(column, **{part: getattr(column, part).replace(said.format(tab), said.format(name), 1) for part, said in (("name", " in {}"), ("rolled", 'rows of "{}"'))})
                  for tab, name in names.items() if tab != name for column in self.table.columns if f'rows of "{tab}"' in column.rolled}
        if at is None and names.get(self.table.tab, self.table.tab) == self.table.tab and not rolled:
            return self
        shown = copy.copy(self)
        if rolled:      # what another tab's rows come to, that tab by its name (engine/program/rolled.py)
            shown.table = replace(self.table, columns=[rolled.get(column.position, column) for column in self.table.columns])
        shown.of, shown.names = self, names
        shown.layout = None if self.layout is None else self.layout.titled(names)
        for held in ("tabs", "sheets", "spelling", "written_spelling"):     # what a tab's name stands in
            shown.__dict__.pop(held, None)
        if at is not None and not self.table.columns[at].name:
            held = {column.name.casefold() for column in self.table.columns}
            header = next((name for name in TAB_HEADERS if name.casefold() not in held), "")
            shown.table = replace(shown.table, columns=[replace(column, name=header) if column.position == at else column for column in shown.table.columns])
        return shown

    def _tabs_named(self, spelling: dict[int, dict[str, str]]) -> dict[int, dict[str, str]]:
        """The spellings of the table this one shows, its tabs by their names."""
        at = self.tab_position
        return spelling if at is None else {**spelling, at: {folded: self.tab_name(at, text) for folded, text in spelling[at].items()}}

    def printed_spans(self, position: int, function: str) -> dict[tuple[float, float], frozenset[int]]:
        """The ranges of the numbers at ``position`` that a line of the table is itself labelled with, each with the
        columns whose figure that line gives for the lines it spans: their average (``function`` AVG) or their total
        (SUM). Of a line a year and one right below or above them, "2016 to 2018 average", 2016 to 2018. The line's own
        figures say which it is: more than half of them lie between the least and the most of the lines it spans, or are their sums. A line
        "percent change 2009 to 2019" gives neither."""
        held = self.__dict__.setdefault("spans_printed", {})
        if position not in held:
            held[position] = self._spans_printed(position)
        return held[position].get(function, {})

    def _spans_printed(self, position: int) -> dict[str, dict[tuple[float, float], frozenset[int]]]:
        out: dict[str, dict[tuple[float, float], frozenset[int]]] = {AVG: {}, SUM: {}}
        labels = self.numbers[position]
        numbers = [number for number in labels if number is not None]
        if len(numbers) < SPANNED_LEAST or len(set(numbers)) != len(numbers):     # not a line each: goals of a season "10+2", a year on many lines
            return out
        for at, text in enumerate(self.texts[position]):
            if text is None or labels[at] is not None:
                continue
            ends = tuple(digits_stated(text))
            spanned = [line for line, number in enumerate(labels) if number is not None and len(ends) == 2 and ends[0] <= number <= ends[1]]
            run = [labels[line] for line in spanned]
            if len(run) < SPANNED_LEAST or (run[0], run[-1]) != ends or len({after - before for before, after in zip(run, run[1:])}) != 1 or spanned[-1] - spanned[0] >= len(spanned) or at not in (spanned[0] - 1, spanned[-1] + 1):
                continue
            given, averages, totals = set(), 0, 0
            for column in self.table.columns:
                own = self.numbers[column.position][at] if column.position != position else None
                figures = [self.numbers[column.position][line] for line in spanned] if own is not None else []
                figures = [figure for figure in figures if figure is not None]
                if len(figures) < 2:
                    continue
                given.add(column.position)
                averages += min(figures) <= own <= max(figures)
                totals += abs(own - math.fsum(figures)) <= SPAN_ROUNDED * abs(own)
            for function, alike in ((SUM, totals), (AVG, averages)):
                if alike * 2 > len(given):
                    out[function][ends] = frozenset(given)
                    break
        return out

    @property
    def named_by(self) -> int | None:
        """The position of the column whose cells name the things its lines are: the one the loading reads as theirs, or,
        where that holds a person's first or last name alone, the column of the whole name (engine/sheet/full_names.py).
        None where the lines have no name."""
        return next((column.position for column in self.columns if len(column.of) > 1 and not column.times and self.lines_named in column.of), self.lines_named)

    @cached_property
    def steps(self) -> dict[int, Step]:
        """{the position of a column of changes -> the figures it is computed from}, of a table laid out by change
        (engine/sheet/arranged.py by_change)."""
        held = {} if self.layout is None else self.layout.steps
        return {column.position: held[column.col] for column in self.columns if column.col in held}

    @cached_property
    def stepped_by(self) -> int | None:
        """The position of the column of periods a table laid out by change has a line for each of, the one before its
        changes; None of any other table."""
        first = min(self.layout.steps, default=None) if self.layout is not None else None
        return None if first is None else next((column.position for column in self.columns if column.col == first - 1), None)

    @cached_property
    def steps_a_year(self) -> bool:
        """Whether a table laid out by change has one line a year at most for each of whom its lines are of (a figure a year,
        every country's too), so that the change into a year is one line. Changes from day to day, from month to month or
        from quarter to quarter stand several to a year. False of any other table."""
        position = self.stepped_by
        if position is None:
            return False
        if not self.is_date_column(position):     # a column of years holds each of them once for each of whom; one of quarters, seasons or weeks several a year
            return all(text.isdigit() and year_number(float(text)) for text in self.texts[position] if text)
        held = [(tuple(self.texts[before][i] for before in range(position)), day[:4]) for i, day in enumerate(self.days[position]) if day]
        return len(set(held)) == len(held)

    @cached_property
    def stepped(self) -> frozenset[int]:
        """The positions of the columns that hold no cell of the upload but a change computed from two of them: each column
        of changes, and the one after it that holds the changes as percents."""
        cols = {col for col, step in (self.layout.steps.items() if self.layout is not None else ()) for col in ((col, col + 1) if step.percent else (col,))}
        return frozenset(column.position for column in self.columns if column.col in cols)

    def step_figures(self, position: int) -> list[tuple[str | None, str | None]]:
        """The two figures the change at ``position`` is computed from on each line, the line's own and the one before it,
        each a cell's text, but a percent as the upload writes it ("33.3%", whose text is 0.33299999999999996)."""
        step, first = self.steps[position], self.layout.first

        def written(cell: Cell | None) -> str | None:
            percent = cell is not None and cell.format_kind == F_PERCENT and isinstance(cell.raw, str)
            return " ".join(cell.raw.split()) if percent else cell_written(cell)
        return [tuple(written(held[line.row - first]) if line.row >= first else None for held in (step.now, step.was)) for line in self.lines]

    @cached_property
    def month_cells(self) -> frozenset[tuple[int, int]]:
        """(position, line) of each cell read as a month in its heading's year: a period column's own cells
        (engine/sheet/compiler.py _section_months, its path ending SECTION_MARK) and the label cells they were read
        from. A question's month there is a period, read by the period questions, not a value (index.value_lines)."""
        periods = [column.position for column in self.table.columns if column.col < 0 and column.path and column.path[-1] == SECTION_MARK]
        out: set[tuple[int, int]] = set()
        for i, line in enumerate(self.lines):
            sources = {(line.cells[position].row, line.cells[position].col) for position in periods if position in line.cells}
            if not sources:
                continue
            for position, cell in line.cells.items():
                if position in periods or (cell.row, cell.col) in sources:
                    out.add((position, i))
        return frozenset(out)

    def is_measured(self, position: int) -> bool:
        """Whether a column's cells are figures of their own: numbers, or times ("shifts longer than the average")."""
        return self.columns[position].kind == V_NUMBER or position in self.durations

    def in_hours(self, position: int) -> bool:
        """Whether a column's times are hours and minutes, its numbers hours (Column.times): a clock's "8:15", a timesheet's
        "4:08"."""
        return position in self.durations and self.columns[position].times in (OF_DAY, IN_HOURS)

    def time_text(self, position: int, number: float, length: bool = False) -> str:
        """A figure of a column of times as its cells write one: "81:04" for 81.0667 hours, "8:15 PM" where the column
        writes a twelve-hour clock and the figure is a time of day and no ``length``, "35:05" for 2,105 seconds of a
        column of minutes and seconds, "46.62" where that column writes seconds alone. An average is written to the whole
        second where the cells write no part of one."""
        alone, whole, parted, marked = self._times_written(position)
        if abs(seconds := number * HOUR_SECONDS if self.in_hours(position) else number) < 60 and alone:
            return number_text(round(seconds, 3))
        if self.in_hours(position):
            seconds = number * HOUR_SECONDS if parted else round(number * HOUR_SECONDS)
            return time_written(seconds, whole) if marked is None or length else twelve_hour_written(seconds, marked, whole)
        hours, rest = divmod(abs(number), HOUR_SECONDS)
        minutes, seconds = divmod(round(rest, 3), 60)
        tail = f"{seconds:06.3f}".rstrip("0").rstrip(".") if seconds % 1 else f"{int(seconds):02d}"
        return ("-" if number < 0 else "") + (f"{int(hours)}:{int(minutes):02d}:{tail}" if hours else f"{int(minutes)}:{tail}")

    def _times_written(self, position: int) -> tuple[bool, bool, bool, str | None]:
        """How the cells of a column of times write them, read once: whether one writes seconds alone and a part of one
        ("46.62"), one hours, minutes and seconds, and one a part of a second behind them; and the first time by the
        twelve-hour clock, None where none is."""
        held = self.__dict__.setdefault("_times_form", {})
        if position not in held:
            texts = dict.fromkeys(text for text in self.texts[position] if text is not None)
            held[position] = (any("." in text and SECONDS_ALONE.fullmatch(text) for text in texts), any(text.count(":") > 1 for text in texts),
                              any("." in text and ":" in text for text in texts), next((time for text in texts if (time := twelve_hours(text)) is not None), None))
        return held[position]

    def in_percent(self, position: int) -> bool:
        """Whether a column's numbers are percents, every one of them: one that leaves its sign out among them is told
        with it (0.5 beside "45%" is 50%), and none is an amount, which has none."""
        held = self.__dict__.setdefault("_in_percent", {})
        if position not in held:
            held[position] = 0 <= position < len(self.columns) and self.columns[position].format_kind == F_PERCENT and all(
                line.cells[position].format_kind == F_PERCENT for line, number in zip(self.lines, self.numbers[position]) if number is not None and position in line.cells)
        return held[position]

    def percent_written(self, position: int, value: float) -> str | None:
        """How a column of percents writes `value`, where the sheet writes it one way on every line that holds it and
        that writing reads back as exactly the value ("25%" for 0.25): what a condition on the column shows. None
        elsewhere, and the number's canonical decimal is shown (semantics.number_text): a writing the sheet rounded
        ("33%" for 0.3333...) or wrote two ways would show another number than the one compared."""
        if position < 0 or position >= len(self.columns) or self.columns[position].format_kind != F_PERCENT:
            return None
        ways = self.__dict__.setdefault("_percents_written", {})
        if position not in ways:
            held: dict[float, str | None] = {}
            for line, number in zip(self.lines, self.numbers[position]):
                cell = line.cells.get(position)
                text = " ".join(cell.raw.split()) if cell is not None and isinstance(cell.raw, str) else None
                if number is not None:
                    held[number] = text if held.setdefault(number, text) == text else None
            ways[position] = held
        text = ways[position].get(value)
        reads = [parse_number(text, mark) for mark in (POINT, COMMA)] if text else []
        return text if any(read is not None and read.percent and read.value == value for read in reads) else None

    def column_name(self, position: int) -> str:
        """A column's name as an answer shows it: its header; of the one that names each line's tab, TAB_HEADING, and of the
        headings its lines stand under, a section's or a merged block's, SECTION_NAME. "The highest of Amount for each  on the
        4 tabs" named nothing, and its sheet's first column had no heading (2026-12-25). The two columns of a tab's notes
        have none in the sheet, and are named by what they hold: nameless, "states ... where note is ..." read ' on "568"
        where  is "Internet release date"', the note's label and its date in the same words, and "When was this table
        released on the internet?" was marked likely wrong for it at 0.994 (sa_12s0568, 2026-12-25)."""
        if position == SECTION:
            return SECTION_NAME
        if self.kind == KIND_NOTES:
            return (NOTE_MARK, _STATES_MARK)[position]
        column = self.table.columns[position]
        if column.name or column.role != TAB_NAME:
            return column.name
        return TAB_HEADING if self.merges_tabs else SECTION_NAME

    @cached_property
    def sheets(self) -> tuple[str, ...]:
        """The request's sheets whose lines this table holds, in their order: its own tab, each of the tabs alike it
        merges (engine/sheet/families.py), or, of a table laid out anew, the tab of the table it lays out, and of one
        gathered from several tabs those."""
        if self.layout is not None and self.layout.tabs:
            return self.layout.tabs
        held = self.tabs if self.kind == KIND_FAMILY else ()
        return held or (self.tab if self.layout is None else self.names.get(self.layout.tab, self.layout.tab),)

    @property
    def sheet_name(self) -> str:
        """Those sheets as one name."""
        return tabs_named(self.sheets)

    @property
    def merges_tabs(self) -> bool:
        """Whether this table merges tabs alike, rather than the blocks of one."""
        return self.kind == KIND_FAMILY and len(self.sheets) > 1

    def holds_notes(self, position: int) -> bool:
        """Whether a column holds the notes that another's cells are signed with (compiler._notes_told)."""
        column = self.table.columns[position] if position != SECTION else None
        return column is not None and column.col < 0 and not column.path and column.name.endswith(f" {NOTE_MARK}")

    def col(self, position: int) -> Col:
        return Col(self.id, position)

    @cached_property
    def is_data(self) -> list[bool]:
        return [line.role not in PRINTED_ROLES for line in self.lines]

    @cached_property
    def data_mask(self) -> int:
        return _mask(i for i, data in enumerate(self.is_data) if data)

    @cached_property
    def all_mask(self) -> int:
        return (1 << len(self.lines)) - 1

    @cached_property
    def stated_mask(self) -> int:
        """The printed lines a long table's key column states as summaries of its other values ("Statewide" beside the
        counties; the compiler's S_KEY_STATED, from the loading's group question); 0 where it states none. Only on such
        a table is a count or an average read with its summary lines as well as without (language.Agg summaries)."""
        return _mask(i for i, line in enumerate(self.lines) if S_KEY_STATED in line.signals)

    @cached_property
    def reads_as_record(self) -> list[bool]:
        """The lines a question names as it names records: the data lines and the stated lines. A stated line is named by
        its value (Equals.stated, a line a CompareLine names), never by its label as a printed total is: on a long table
        a stated value stands on a line of every year or week, none of them "the line labelled United States"
        (fresh dev FD-0351, 2026-12-16: a question naming Alabama was read on a United States line's label)."""
        stated = self.stated_mask
        return [data or bool(stated >> i & 1) for i, data in enumerate(self.is_data)]

    def stated_lines(self, position: int, value: str) -> int:
        """The stated lines holding the value in the column at position, where the column is a key column the loading
        reads and the value one it holds a summary of the others (Table.stated): a mask, 0 where none does. A stated line
        holding the value in another column ("yes" in a flag column of the Statewide line) is no line the value names."""
        values = self.table.stated.get(position) if self.stated_mask and position >= 0 else None
        want = fold(value)
        if not values or want not in {fold(held) for held in values}:
            return 0
        return _mask(i for i, held in enumerate(self.folds[position]) if held == want and self.stated_mask >> i & 1)

    @cached_property
    def total_values(self) -> dict[int, tuple[str, ...]]:
        """{position: the values, folded, whose lines are set apart as totals of the column's others}: those the loading's
        group question holds so (Table.stated) and those the sheet's own figures show (Table.totals). A value a data
        line holds too is no such mark: that line stayed a record, one that sums up nothing beside it."""
        out: dict[int, tuple[str, ...]] = {}
        for position in sorted({*self.table.stated, *self.table.totals}):
            values = dict.fromkeys(fold(value) for value in (*self.table.stated.get(position, ()), *self.table.totals.get(position, ())))
            on_data = {held for held, data in zip(self.folds[position], self.is_data) if data}
            if kept := tuple(value for value in values if value not in on_data):
                out[position] = kept
        return out

    @cached_property
    def wholes(self) -> dict[int, str]:
        """{position: the one value, as written, that stands for all the others of a column of two or more}: "Total
        Electric Industry" beside the kinds of provider, "All" beside the organs. Its lines are set apart as totals, by
        the key or by the block they close, some of them at least: a line alone in its group stays a record. A column of
        several such values ("Adams County", "Asotin County"; a total and a total without the students) has no one whole."""
        out: dict[int, str] = {}
        for position in sorted({*self.table.stated, *self.table.totals}):
            totals = {fold(value) for value in (*self.table.stated.get(position, ()), *self.table.totals.get(position, ()))}
            folds = self.folds[position]
            held = {fold_ for fold_ in folds if fold_ in totals}
            if len(held) == 1 and len({fold_ for fold_, data in zip(folds, self.is_data) if data and fold_ is not None} - held) >= 2:
                at = next((i for i, fold_ in enumerate(folds) if fold_ in held and not self.is_data[i]), None)
                if at is not None:
                    out[position] = self.written[position][at]
        return out

    def other_totals(self, where: tuple[Condition, ...]) -> tuple[tuple[int, tuple[str, ...]], ...]:
        """Where the conditions name one key column's total ("Organ: All"), the other key columns' totals, which they do
        not name: a line holding one is a total of that column too ("State: All, Organ: All", the nation's line), and no
        line the question asks for. "How many states had more than 500 deceased donors in 2024" was 11, the line of all
        states among the ten, and "All" the state with the most (the generated sweep, 2026-12-25). () where no condition
        names such a total, or one names a printed line by its label: that line is meant, whatever it adds up."""
        if addresses_labels(where) or not addresses_printed(where):
            return ()
        named = {condition.column.position for condition in where if isinstance(condition, (Equals, OneOf, Contains))}
        return tuple((position, values) for position, values in self.total_values.items() if position not in named)

    @cached_property
    def total_masks(self) -> dict[int, int]:
        """{position: the lines holding one of the column's total_values}."""
        return {position: _mask(i for i, held in enumerate(self.folds[position]) if held in values) for position, values in self.total_values.items()}

    def lines_read(self, where: tuple[Condition, ...]) -> int:
        """The lines a program may read under its conditions, before they keep any: the data lines; every line where one
        names a printed line (addresses_printed), but the other totals it does not name (other_totals)."""
        if not addresses_printed(where):
            return self.data_mask
        out = 0
        for position, _values in self.other_totals(where):
            out |= self.total_masks[position]
        return self.all_mask & ~out

    @cached_property
    def summary_values(self) -> tuple[tuple[str, int], ...]:
        """What makes the stated lines summaries, as the sheet writes it, each with the mask of the stated lines that
        hold it: the value of a key column the loading holds a summary of the column's others (Table.stated: "Statewide"
        beside the counties), in sheet order. The same value may stand on lines it sums up nothing beside, which stay
        records. A read-as names them (output._summary_clause)."""
        if not self.stated_mask:
            return ()
        found: dict[str, int] = {}
        for position, values in sorted(self.table.stated.items()):
            folded = {fold(value) for value in values}
            for i, held in enumerate(self.folds[position]):
                if self.stated_mask >> i & 1 and held in folded and self.written[position][i]:
                    found[self.written[position][i]] = found.get(self.written[position][i], 0) | 1 << i
        return tuple(sorted(found.items(), key=lambda item: ((item[1] & -item[1]).bit_length(), item[0])))

    def stated_probability(self, lines: int) -> float:
        """The probability that the stated lines among these (a mask) are summaries of their column's others, as the
        loading's group question read each value they hold (Table.stated, closed.group_values): the product over the
        distinct values, each read apart; 1.0 where the lines hold no stated value. A figure that leaves them out rests
        on that reading (answer.stated_probabilities)."""
        lines &= self.stated_mask
        if not lines:
            return 1.0
        probability = 1.0
        for position, values in sorted(self.table.stated.items()):
            read = {fold(value): p for value, p in values.items()}
            held = {self.folds[position][i] for i in range(len(self.lines)) if lines >> i & 1}
            for value in sorted(held & read.keys()):
                probability *= read[value]
        return probability

    @cached_property
    def section_texts(self) -> list[str | None]:
        """Each line's section as a column an answer shows or groups by: the innermost heading printed over it. The
        labels of the subtotals that add a line up (Line.summed) are none: they are a condition's (section_paths), not
        values of the line."""
        out = []
        for line in self.lines:
            bands = line.section[:len(line.section) - int(line.summed)]
            out.append(" ".join(bands[-1].split()) if bands else None)
        return out

    @cached_property
    def section_paths(self) -> list[str | None]:
        """Each line's bands, outermost first, folded, between markers: "| atlanta gas light | ibss |" holds a band whole only between two of them."""
        return ["| " + " | ".join(fold(band) for band in line.section) + " |" if line.section else None for line in self.lines]

    @cached_property
    def section_folds(self) -> list[str | None]:
        return [None if text is None else fold(text) for text in self.section_texts]

    def header_level(self, positions) -> int | None:
        """The level of their headers that alone tells these columns apart, or None. Each header is a path of two or
        more cells, one under another, all of one length, holding the same cells but at one level, where every column
        holds its own: "women > percent" beside "men > percent" (level 0), "65 to 74 years > women" beside "65 to 74
        years > men" (level 1). A column the sheet does not hold (a section's period, a link's fact) has no header."""
        columns = [self.columns[position] for position in positions if position < len(self.columns)]
        paths = [column.path for column in columns if column.col >= 0]
        if len(paths) != len(tuple(positions)) or len(paths) < 2 or len(paths[0]) < 2 or any(len(path) != len(paths[0]) for path in paths):
            return None
        levels = [level for level in range(len(paths[0])) if len({fold(path[level]) for path in paths}) > 1]
        if len(levels) != 1 or len({fold(path[levels[0]]) for path in paths}) != len(paths):
            return None
        return levels[0]

    def is_cells_own(self, position: int) -> bool:
        """Whether a column of a table laid out by its cells is each cell's own, the heading it stands under, the cell or a
        part of the cell, and not one its line holds once for all its cells; a part, by the column it was read from."""
        column = self.columns[position]
        stands = column.col if column.col >= 0 else next((line.cells[position].col for line in self.lines if position in line.cells), -1)
        return bool(self.first) and stands >= self.first

    @cached_property
    def cell_column(self) -> int | None:
        """The column the cells stand in, of a table laid out by its cells; None of any other."""
        own = [(column.col, position) for position, column in enumerate(self.columns) if self.first and column.col >= self.first]
        return max(own)[1] if own else None

    @property
    def gaps(self) -> tuple[str, ...]:
        """The texts that say there is none in the column of the cells, of a table laid out by its cells: "None" on a
        rota's Thursday is a shift nobody works. Counted as a cell it was a person of the rota, 6 for 5, and "were any
        games on cable in 1995" was yes by the cell that says there were none, with no warning (made-up sheets and
        WikiTableQuestions csv/202-csv/218.csv, 2026-12-25)."""
        return self.none_texts.get(self.cell_column, ()) if self.first else ()

    @cached_property
    def cells_at(self) -> int | None:
        """The column the cells stand in, of a table laid out by its cells where a line of the sheet has none and stands
        once all the same (a person beside whom nothing is marked); None of any other."""
        own = sorted((column.col, position) for position, column in enumerate(self.columns) if self.first and column.col >= self.first)
        return own[-1][1] if own and None in self.folds[own[0][1]] else None

    def stands_in(self, positions) -> dict[str, str]:
        """{a column's name -> the sheet's column it stands in}, where each of these columns is one and the same part of
        the cells of a column of its own: "Rome #1" and "Oslo #1", the marks of two cities' winners. {} for any others.
        "Which city saw the longest jump?" is Rome: answered "Rome #1", a name the sheet writes nowhere, it was another
        answer than the "Rome" of the sheet laid out by its cells, and each took the other's certainty (2026-12-25)."""
        columns = [self.columns[position] for position in positions if position < len(self.columns)]
        written = {column.name for column in self.columns if column.col >= 0}
        stood = {column.name: column.name.removesuffix(f" {column.path[-1]}") for column in columns if column.col < 0 and column.path}
        alike = len(stood) == len(tuple(positions)) and len({column.path[-1] for column in columns}) == 1 and len(set(stood.values())) == len(stood)
        return stood if alike and written.issuperset(stood.values()) else {}

    @cached_property
    def prose_columns(self) -> tuple[int, ...]:
        """Text columns of prose: at least PROSE_LINES filled text cells, half of them PROSE_WORDS words or more (a post,
        a review, a comment), and the columns written as lists (list_columns). Their words, or a list's items, are a
        number a question can rank or add ("the longest post", "the article with the most keywords")."""
        out = []
        lists = set(self.list_columns)
        for position, column in enumerate(self.table.columns):
            if column.kind == V_NUMBER:
                continue
            counts = sorted(len(text.split()) for text, number in zip(self.texts[position], self.numbers[position]) if text is not None and number is None)
            if position in lists or (len(counts) >= PROSE_LINES and counts[len(counts) // 2] >= PROSE_WORDS):
                out.append(position)
        return tuple(out)

    @cached_property
    def list_forms(self) -> dict[int, ListForm]:
        """{position: how its cells list their items} of each text column written as lists (Column.items): in brackets
        ("['Politics', 'Economy']", "[]"), or by a mark between items ("Ann Lee, Bo Day" beside "Bo Day"). A cell's
        number is its items, not its words: "the highest number of keywords associated with a single article" read the
        words of NYTimes' keyword lists (DataBench's find set, 2026-12-14).
        A cell written otherwise in such a column is one item: a list of one is exported as its item, so a column of
        mostly single values holds few written lists ("[]" in 37% of Professionals' General Segments and no other list;
        two names or more in 18% of Predict's artists). Until 2026-12-25 only brackets made a list, and "who is named on
        the most investigations?" was answered with the two names of the cell most lines hold."""
        return {position: column.items for position, column in enumerate(self.table.columns) if column.items is not None}

    @property
    def list_columns(self) -> tuple[int, ...]:
        """The positions of the columns written as lists (list_forms)."""
        return tuple(self.list_forms)

    @cached_property
    def marks(self) -> dict[int, tuple[tuple[str, str], ...]]:
        """{position: each mark that tells some of its cells from the others, with where in the cell it stands} of the
        columns that have one (Column.marks): ("@", STARTS) of the opponents "@ Elm", "Oak", "@ Fir"."""
        return {position: column.marks for position, column in enumerate(self.table.columns) if column.marks}

    @cached_property
    def joined(self) -> dict[int, tuple[int, ...]]:
        """{position: the columns of its cells' own figures, first to last} of the columns whose cells write two figures,
        or three, with a dash between them (_JOINED), as a score, a record of wins and losses or a span of years does: 4
        in 5 of the cells that hold two write them so, and none a code's digits. What the two say of a line together, a
        margin or a share, no header names (closed.figures_record)."""
        parts = {column.name: position for position, column in enumerate(self.columns) if column.col < 0 and column.kind == V_NUMBER}
        out: dict[int, tuple[int, ...]] = {}
        for position, column in enumerate(self.columns):
            figures = [at for k in (1, 2, 3) if (at := parts.get(f"{column.name} {PART_MARK}{k}")) is not None]
            if len(figures) < 2:
                continue
            texts = [text for text, *held in zip(self.texts[position], *(self.numbers[at] for at in figures[:2])) if text is not None and None not in held]
            found = [m.group(1) for text in texts if (m := _JOINED.match(text))]
            if len(found) * 5 >= len(texts) * 4 and found and not any(_CODED.search(text) for text in found):
                three = sum(len(re.findall(r"[-–—−]", text)) == 2 for text in found)
                out[position] = tuple(figures[:3 if three * 2 >= len(found) else 2])
        return out

    @cached_property
    def listings(self) -> dict[int, dict[str, tuple[str, ...]]]:
        """{position: {folded cell: its items}} of the cells of each column of lists that list several."""
        return {position: {fold(text): items for text, items in zip(self.texts[position], self.items(position)) if items and len(items) > 1} for position in self.list_columns}

    @cached_property
    def word_counts(self) -> dict[int, list[float | None]]:
        """Each prose column's cells as their number of words (texts are stored with spaces cleaned), and each list
        column's as its items; None for a blank, and for a figure of a list (items) or of a column of times."""
        lists = set(self.list_columns)

        def count(position: int, i: int, text: str) -> float:
            return float(len(self.items(position)[i])) if position in lists else float(len(text.split()))
        return {position: [None if self._uncounted(position, text, number) or (number is not None and position in lists) else count(position, i, text)
                           for i, (text, number) in enumerate(zip(self.texts[position], self.numbers[position]))]
                for position in self.prose_columns}

    def _uncounted(self, position: int, text: str | None, number: float | None) -> bool:
        """A cell of a text column with no words or characters to count: a blank, or a time of a column of times. A
        figure a text column holds is a text of it as the sheet wrote it: "117" is a listing's name of one word and of
        three characters, which a spreadsheet's LEN counts too, where the count left it out ("how many listings have a
        one-word name" answered 217 of Airbnb's where 222 names are one word, 5 of them figures: the generated sweep's
        second round, 2026-12-24)."""
        return text is None or (number is not None and position in self.durations)

    @cached_property
    def character_columns(self) -> frozenset[int]:
        """The text columns whose cells have a number of characters a question can measure ("which name is the
        longest", "titles of more than 40 characters"): every column the sheet does not type as numbers, lists aside
        (a list's number is its items). Until 2026-12-23 only prose held it, and "how many names have more than 29
        characters" counted the one line holding a name the question's words were nearest (the generated sweep: none
        of the four length families right)."""
        lists = set(self.list_columns)
        return frozenset(position for position, column in enumerate(self.table.columns) if column.kind != V_NUMBER and position not in lists)

    @cached_property
    def _character_cells(self) -> dict[int, list[float | None]]:
        return {}

    def characters(self, position: int) -> list[float | None]:
        """A text column's cells (character_columns) as their number of characters, each cell as the sheet wrote it: a
        spreadsheet's LEN of the cell, which the answer's formula is (engine/program/output.py), so a run of spaces and
        a space at either end count as they stand, and a figure's as written (_uncounted). None for a blank. Read once a
        program measures the column. Counted of the text with its spaces cleaned, "how many names have more than 47
        characters" answered 8,230 of Airbnb's listings where LEN of the cells counts 8,339: 109 names hold a run of
        spaces or end in one (the generated sweep, 2026-12-23)."""
        if position not in self.character_columns:
            raise KeyError(position)
        held = self._character_cells.get(position)
        if held is None:
            cells = (line.cells.get(position) for line in self.lines)
            held = self._character_cells[position] = [
                None if self._uncounted(position, text, number) else float(len(cell.raw if isinstance(cell.raw, str) else text))
                for cell, text, number in zip(cells, self.texts[position], self.numbers[position])]
        return held

    def counted(self, position: int, characters: bool) -> list[float | None]:
        """A Words measure's numbers per line: characters, or words (a list's items)."""
        return self.characters(position) if characters else self.words(position)

    @cached_property
    def time_columns(self) -> frozenset[int]:
        """The columns whose cells write a time of day: a column of days where some cell stands past midnight
        (semantics.cell_time), and a column of times of day alone (Column.times: a rota's "8:15"). A column of days where
        every time is midnight or absent writes none: a day typed as a date-time shows 00:00:00 and says nothing of the
        hour. Until 2026-12-23 a cell's day was read and its time dropped: "how many respondents have a submitted at
        before 6 am" counted every line (the generated sweep over DataBench's training tables, 2026-12-23: 2 of 25
        questions of the time of day right)."""
        return frozenset(position for position, column in enumerate(self.table.columns) if column.times == OF_DAY or self.is_date_column(position)
                         and any(cell_time(line.cells.get(position)) for line in self.lines))

    @cached_property
    def _time_cells(self) -> dict[int, list[int | None]]:
        return {}

    def own_kind(self, position: int) -> str:
        """What puts a column's values in their own order (language.Show ``order``): its numbers (A_NUMBER) or its days
        (A_DATE), where every filled cell of the data lines holds one, else its texts, A to Z (A_NAME)."""
        filled = [i for i, data in enumerate(self.is_data) if data and self.folds[position][i] is not None]
        for kind, held in ((A_NUMBER, self.numbers[position]), (A_DATE, self.days[position])):
            if filled and all(held[i] is not None for i in filled):
                return kind
        return A_NAME

    def times(self, position: int) -> list[int | None]:
        """Each line's time of day in a column of time_columns, in minutes after midnight (a cell at 17:23 is 1043, one
        written at 00:00, or as the 24:00 a day ends at, is 0); None where the cell writes no time (a day alone), for a
        blank cell, one that is no day and one whose time is not read (semantics.cell_time). Read when a time condition
        or the hour groups ask, as
        characters are (the store holds the hour only where a query reads it: store.hour_column); KeyError for a
        column that writes no time."""
        if position not in self.time_columns:
            raise KeyError(position)
        held = self._time_cells.get(position)
        if held is None:
            held = self._time_cells[position] = ([None if hours is None else round(hours * HOUR_SECONDS) // 60 % 1440 for hours in self.numbers[position]]
                                                 if self.columns[position].times == OF_DAY else [cell_time(line.cells.get(position)) for line in self.lines])
        return held

    @cached_property
    def _group_cells(self) -> dict[tuple[int, str], list[str | None]]:
        return {}

    def groups(self, position: int, grain: str) -> list[str | None]:
        """Each line's group of a column under a grain no column lists (names.GROUP_GRAINS), by its label: a date column's
        days by their quarter, half-year, week, weekday or weekend (semantics.day_group) or run of years, a number
        column's figures by equally wide ranges (width_band) or by those the question writes out (band_of). None for a
        cell holding no day, or no number, and for a number in none of the ranges. Read when a program groups by them, as
        hours are (the store holds them only where a query reads them: store.group_column)."""
        held = self._group_cells.get((position, grain))
        if held is None:
            kind, _, spelled = grain.partition(":")
            if kind in DAY_GROUPS:
                held = [day_group(day, kind) for day in self.days[position]]
            else:
                numbers = [None if day is None else float(day[:4]) for day in self.days[position]] if self.is_date_column(position) else self.numbers[position]     # a date's year
                if kind == GRAIN_RANGES:
                    bands = bands_named(spelled)
                    held = [band_of(number, bands) for number in numbers]
                else:
                    width = float(spelled)
                    whole = width.is_integer() and all(number is None or float(number).is_integer() for number in numbers)
                    held = [width_band(number, width, whole) for number in numbers]
            self._group_cells[(position, grain)] = held
        return held

    @cached_property
    def _own_figures(self) -> dict[tuple[int, str], float | None]:
        return {}

    def own_figure(self, measure: Measure, function: str) -> float | None:
        """A figure of a column over its number cells on the data lines, or of what those lines' cells come to (CompareOwn):
        its average, median, highest or lowest; None where no data line holds a number."""
        key = (measure, function)
        if key not in self._own_figures:
            held = [number for number, data in zip(self.held_figures(measure), self.is_data) if data and number is not None]
            self._own_figures[key] = None if not held else {AVG: lambda: sum(held) / len(held), MEDIAN: lambda: statistics.median(held), MAX: lambda: max(held), MIN: lambda: min(held),
                                                            DEVIATION: lambda: statistics.stdev(held) if len(held) > 1 else None}[function]()
        return self._own_figures[key]

    def held_figures(self, measure: Measure) -> list[float | None]:
        """What each line holds against a figure of its own (CompareOwn): a column's number, or what its cells come to
        (line_value), as decimals are written: 30.1 less 20.1 is 10; None where it holds none."""
        if isinstance(measure, Col):
            return self.numbers[measure.position]
        key = (measure, "lines")
        if key not in self._own_figures:
            self._own_figures[key] = [None if figure is None else round(figure, WORKED_PLACES) for figure in (self.line_value(measure, i) for i in range(len(self.lines)))]
        return self._own_figures[key]

    def own_bound(self, condition: CompareOwn) -> float | None:
        """The number a column's cells are held against (CompareOwn): the column's own figure, that figure times the
        condition's factor ("more than twice the average"), or the average and that many standard deviations above or
        below it ("more than two standard deviations above the average"); None where no data line holds a number, or,
        of standard deviations, fewer than two do."""
        figure = self.own_figure(condition.measure, condition.function)
        if figure is not None and condition.deviations is not None:
            spread = self.own_figure(condition.measure, DEVIATION)
            figure = None if spread is None else figure + condition.deviations * spread if condition.op in (GT, GE) else figure - condition.deviations * spread
        elif figure is not None and condition.factor is not None:
            figure = condition.factor * figure
        return figure if figure is None or isinstance(condition.measure, Col) else round(figure, WORKED_PLACES)

    def own_period(self, position: int, function: str, grain: str) -> str | None:
        """The latest or the earliest year ("2021") or year-month ("2021-12") a date column's days hold on the data
        lines (CompareOwn.grain), as the first digits of its ISO days; None where no data line holds a day."""
        key = (position, function, grain)
        if key not in self._own_figures:
            cut = 4 if grain == GRAIN_YEAR else 7
            held = [day[:cut] for day, data in zip(self.days[position], self.is_data) if data and day is not None]
            self._own_figures[key] = None if not held else max(held) if function == MAX else min(held)
        return self._own_figures[key]

    def own_days(self, position: int) -> tuple[str, str] | None:
        """The earliest and the latest day a date column holds on the data lines: every line of the column that holds
        a day falls between them (an average over the column's years or months, language.group_average); None where no
        data line holds a day."""
        key = (position, "days")
        if key not in self._own_figures:
            held = [day for day, data in zip(self.days[position], self.is_data) if data and day is not None]
            self._own_figures[key] = (min(held), max(held)) if held else None
        return self._own_figures[key]

    def days_between(self, start: int, end: int, i: int) -> float | None:
        """Line ``i``'s days from the day of its column ``start`` to the day of its column ``end`` (language.DaysBetween):
        the end's day number less the start's, as a spreadsheet subtracts two dates and as both programs compute it
        (engine/sql_ast.py day_number); None where either cell holds no day."""
        first, last = self.days[start][i], self.days[end][i]
        if first is None or last is None:
            return None
        return float(day_number(last) - day_number(first))

    @cached_property
    def _moment_cells(self) -> dict[int, list[int | None]]:
        return {}

    @cached_property
    def _timed_cells(self) -> dict[int, list[str | None]]:
        return {}

    def timed(self, position: int) -> list[str | None]:
        """A time column's cells as days with the time each writes ("2024-02-02 17:23", its seconds where any cell of the
        column writes some): what the kinds list's choice is shown (closed.choice_record), and a moment as its answers
        show it. None for a line holding no day, and the day alone where a cell writes no time."""
        held = self._timed_cells.get(position)
        if held is None:
            seconds = [cell_seconds(line.cells.get(position)) for line in self.lines]
            whole = all(second is None or second % 60 == 0 for second in seconds)
            clock = lambda second: f"{second // 3600:02d}:{second // 60 % 60:02d}" + ("" if whole else f":{second % 60:02d}")     # noqa: E731
            held = self._timed_cells[position] = [None if day is None else day if second is None else f"{day} {clock(second)}" for day, second in zip(self.days[position], seconds)]
        return held

    def stored_moments(self, position: int) -> list[str | None]:
        """Each line's moment as the store holds it (store.moment_column): ISO text to the second, a day alone its
        start; None for a line holding no day."""
        return [None if moment is None else f"{day} {moment // 3600 % 24:02d}:{moment // 60 % 60:02d}:{moment % 60:02d}"
                for day, moment in zip(self.days[position], self.moments(position))]

    def moment_texts(self, position: int) -> dict[str, str]:
        """{a moment as the store holds it (stored_moments) -> as an answer shows it (timed)}, by the first line that
        holds it."""
        held: dict[str, str] = {}
        for stored, shown in zip(self.stored_moments(position), self.timed(position)):
            if stored is not None:
                held.setdefault(stored, shown)
        return held

    def moments(self, position: int) -> list[int | None]:
        """Each line's moment in a date column, in seconds: its day's number, 86,400 a day, and the time of day its cell
        writes after it (semantics.cell_seconds), a day alone its start; None for a line holding no day. The store
        holds it as ISO text, only where a query reads it (store.moment_column)."""
        held = self._moment_cells.get(position)
        if held is None:
            held = self._moment_cells[position] = [None if day is None else day_number(day) * int(SECONDS_PER_DAY) + (cell_seconds(line.cells.get(position)) or 0)
                                                   for day, line in zip(self.days[position], self.lines)]
        return held

    def cells_as(self, of: str | None, position: int) -> list:
        """A column's cells line by line as two cells of a line are compared (language.CompareColumns.of): their
        numbers, or their texts folded, their days or their moments; None for a cell that holds none."""
        return {None: lambda at: self.numbers[at], CELL_TEXTS: lambda at: self.folds[at], CELL_DAYS: lambda at: self.days[at], CELL_MOMENTS: self.moments}[of](position)

    def time_between(self, measure: DaysBetween, i: int) -> float | None:
        """Line ``i``'s time from one of its dates to another as the measure counts it (language.DaysBetween): their
        days, or the time in its unit, to the second where it is timed and by the days alone where it is not; None
        where either cell holds no day."""
        start, end = measure.start.position, measure.end.position
        if measure.timed:
            first, last = self.moments(start)[i], self.moments(end)[i]
            return None if first is None or last is None else (last - first) / span_seconds(measure.unit)
        days = self.days_between(start, end, i)
        if days is None or measure.unit is None:
            return days
        length = span_seconds(measure.unit) / SECONDS_PER_DAY
        return days / length if length >= 1 else days * (SECONDS_PER_DAY / span_seconds(measure.unit))

    def year_of(self, side: "Col | DateOf", i: int) -> float | None:
        """The year line ``i`` holds in a side of the years between two columns (language.YearsBetween): its day's, or the
        number a column of years writes."""
        if isinstance(side, Col):
            return self.numbers[side.position][i]
        day = self.days[side.column.position][i]
        return None if day is None else float(day[:4])

    def scale_of(self, position: int) -> int:
        """The power of ten one column's figures are written in: its own where the table's columns differ, else the table's."""
        return self.units.get(position, self.scale)

    @property
    def powers(self) -> frozenset[int]:
        """The powers of ten this table's figures are written in, those in full aside."""
        return frozenset({self.scale, *self.units.values()} - {0})

    def line_value(self, measure: Measure, i: int):
        """Line ``i``'s own figure of a measure, read as the query reads it: a number, or a date column's day, or its
        moment where the measure is timed; None where the line has none."""
        if isinstance(measure, Col):
            return self.numbers[measure.position][i]
        if isinstance(measure, Words):
            return self.counted(measure.column.position, measure.characters)[i]
        if isinstance(measure, DateOf):
            return (self.timed if measure.timed else self.days.__getitem__)(measure.column.position)[i]
        if isinstance(measure, DaysBetween):     # the line's later day less its earlier, as both programs compute it
            return self.time_between(measure, i)
        if isinstance(measure, YearsBetween):
            first, last = self.year_of(measure.start, i), self.year_of(measure.end, i)
            return None if first is None or last is None else last - first
        if isinstance(measure, InUnit):
            figure = self.numbers[measure.column.position][i]
            less, times, over, plus = steps(measure.held, measure.unit)
            return None if figure is None else (figure - less) * times / over + plus
        if isinstance(measure, Size):
            inner = self.line_value(measure.measure, i)
            return None if inner is None else abs(inner)
        if isinstance(measure, PercentOf):
            inner, rate = self.line_value(measure.measure, i), self.numbers[measure.rate.position][i]
            return None if inner is None or rate is None else inner * rate / measure.whole
        if isinstance(measure, LineAmount):
            units, amount, share, cost = (None if column is None else self.numbers[column.position][i] for column in (measure.units, measure.price, measure.share, measure.cost))
            if amount is None or (measure.units is not None and units is None) or (measure.amount == AMOUNT_SHARE and share is None):
                return None
            if measure.share is not None:
                share = (share or 0.0) / (100.0 if measure.percent else 1.0)
                amount *= share if measure.amount == AMOUNT_SHARE else 1.0 + share if measure.amount == AMOUNT_PLUS else 1.0 - share
            return (amount - (cost or 0.0)) * (1.0 if measure.units is None else units)
        if isinstance(measure, (Across, AverageAcross)):     # added up, or their average: a blank cell is none of them
            held = [value for column in measure.columns if (value := self.numbers[column.position][i]) is not None]
            return None if not held else sum(held) if isinstance(measure, Across) else sum(held) / len(held)
        if not self.holds_both(measure, i):
            return None
        left, right = (value if value is None or not power else value * 10 ** power
                       for value, power in ((self.line_value(measure.left, i), measure.powers[0]), (self.line_value(measure.right, i), measure.powers[1])))
        if measure.op in (PLUS, MINUS):
            if left is None and right is None or measure.both and (left is None or right is None) or any(side is None and held in needed_sides(measure) for held, side in ((measure.left, left), (measure.right, right))):
                return None
            return (left or 0.0) + (right or 0.0) if measure.op == PLUS else (left or 0.0) - (right or 0.0)
        if left is None or right is None:
            return None
        return left * right if measure.op == TIMES else (left / right if right else None)

    def span_unit(self, start: int, end: int) -> str | None:
        """The unit the time between two of a line's dates is told in where a question names none: of two columns that
        write times of day, the largest of days, hours, minutes and seconds that half the data lines' times reach, a
        trip in minutes and a ticket in days; None, their days, where either column writes no time."""
        if not {start, end} <= self.time_columns:
            return None
        lengths = [abs(last - first) for first, last, data in zip(self.moments(start), self.moments(end), self.is_data) if data and first is not None and last is not None]
        typical = statistics.median(lengths) if lengths else 0
        return next((unit for unit in (DAYS, HOURS, MINUTES) if typical >= span_seconds(unit)), SECONDS)

    def holds_both(self, measure: Measure, i: int) -> bool:
        """Whether line ``i`` holds both columns of a margin or a change (language.part_of_itself): a difference alone
        counts a blank as nothing, and a revenue whose cost no cell writes is no margin of 100%. True of any other measure."""
        return not part_of_itself(measure) or None not in (self.line_value(measure.left.left, i), self.line_value(measure.left.right, i))

    def items(self, position: int) -> list[tuple[str, ...] | None]:
        """A list column's cells as their items (list_forms), a cell written otherwise one item, its text; None for a
        blank or a figure. Each item is a value a question can count lines by ("the most mentioned user", Rank.items) or
        count apart ("how many unique speakers", Agg.items). An item of a list by a mark goes by its name, without the
        bracket after it where the column writes the name without one too ("Lee" of "Lee (2)"), each name spelled as
        first written, and an item with nothing in it is none: "['Alice', 'Bob']" and "['alice', '']" name two people,
        where the most mentioned one was a tie of Alice and Bob at 3 for Alice's 4 (review, 2026-12-25)."""
        if position not in self._item_cells:
            form, spelled = self.list_forms[position], {}

            def items_of(text: str) -> tuple[str, ...]:
                names = [name for name, _number in cell_items(text, form)]
                return tuple(spelled.setdefault(fold(name), name) for name in names if name)
            self._item_cells[position] = [None if text is None or number is not None else items_of(text) for text, number in zip(self.texts[position], self.numbers[position])]
        return self._item_cells[position]

    @cached_property
    def _item_cells(self) -> dict[int, list[tuple[str, ...] | None]]:
        return {}

    def words(self, position: int) -> list[float | None]:
        """A text column's cells as their number of words (texts are stored with spaces cleaned), a list's as its items,
        a figure's as written (_uncounted); None for a blank. Prose's are counted with the table (word_counts); any
        other text column's (character_columns) once a program measures it: "how many passengers have a name longer than
        4 words" counted the one line holding the name the question's words were nearest, no column but prose holding
        words (the generated sweep's second round, 2026-12-23: none of 13 right)."""
        if position in self.word_counts:
            return self.word_counts[position]
        if position not in self.character_columns:
            raise KeyError(position)
        held = self._worded_cells.get(position)
        if held is None:
            held = self._worded_cells[position] = [None if self._uncounted(position, text, number) else float(len(text.split()))
                                                   for text, number in zip(self.texts[position], self.numbers[position])]
        return held

    def spaced(self, position: int) -> list[str | None]:
        """A column's cells as their words (semantics.spaced); None for a blank. Read once a condition asks for a text as
        words of its own, as characters are."""
        held = self._spaced_cells.get(position)
        if held is None:
            words = {text: spaced(text) for text in {self._fold_of(position, i) for i in range(len(self.lines))} if text is not None}
            held = self._spaced_cells[position] = [words.get(self._fold_of(position, i)) for i in range(len(self.lines))]
        return held

    @cached_property
    def _spaced_cells(self) -> dict[int, list[str | None]]:
        return {}

    @cached_property
    def _worded_cells(self) -> dict[int, list[float | None]]:
        return {}

    @cached_property
    def label_folds(self) -> list[str]:
        return [fold(line.label) for line in self.lines]

    @cached_property
    def printed_only_columns(self) -> frozenset[int]:
        """Columns that hold numbers only on printed lines: those lines are the column's data, since nothing else fills it."""
        out = set()
        for position, numbers in enumerate(self.numbers):
            on_data = any(number is not None and data for number, data in zip(numbers, self.is_data))
            on_printed = any(number is not None and not data for number, data in zip(numbers, self.is_data))
            if on_printed and not on_data:
                out.add(position)
        return frozenset(out)

    @cached_property
    def codes(self) -> dict[int, frozenset[str]]:
        """Per number column, the folds of its cells that are values as they are written and not by the number they say:
        one that writes digits a number does not give back (values.digits_kept), and any other of the same number.
        "How many orders have the number 00123" counted order 123 too, and the likeliest value of the question scored no
        condition, for a condition on a number column went by its number (review, 2026-12-26)."""
        out = {}
        for position, column in enumerate(self.columns):
            if column.kind != V_NUMBER:
                continue
            said = {folded: number for folded, number in zip(self.folds[position], self.numbers[position]) if folded is not None and number is not None}
            kept = {number for folded, number in said.items() if digits_kept(folded)}
            if kept:
                out[position] = frozenset(folded for folded, number in said.items() if number in kept)
        return out

    @cached_property
    def spelling(self) -> dict[int, dict[str, str]]:
        """Per column, fold -> the first stored spelling, so an answer keyed by the fold shows the sheet's words."""
        if self.of is not None:
            return self._tabs_named(self.of.spelling)
        out: dict[int, dict[str, str]] = {}
        for position in range(len(self.table.columns)):
            words: dict[str, str] = {}
            for text, folded in zip(self.texts[position], self.folds[position]):
                if folded is not None and folded not in words:
                    words[folded] = text
            out[position] = words
        words = {}
        for text, folded in zip(self.section_texts, self.section_folds):
            if folded is not None and folded not in words:
                words[folded] = text
        out[SECTION] = words
        return out

    @cached_property
    def written_spelling(self) -> dict[int, dict[str, str]]:
        """Per column, fold -> the first cell as the sheet wrote it: what an answer keyed by the fold prints. spelling
        keeps the cleaned text, which a read-as line quotes."""
        if self.of is not None:
            return self._tabs_named(self.of.written_spelling)
        out: dict[int, dict[str, str]] = {}
        for position in range(len(self.table.columns)):
            words: dict[str, str] = {}
            for text, folded in zip(self.written[position], self.folds[position]):
                if folded is not None and folded not in words:
                    words[folded] = text
            out[position] = words
        out[SECTION] = self.spelling[SECTION]
        return out

    @cached_property
    def column_order(self) -> tuple[int, ...]:
        """Positions in an order read from each column's words and distinct cells, not from where it stands. Two columns tying here hold the same words and cells, so either order reads the same."""
        keys = []
        for column in self.table.columns:
            cells = sorted({value for value in self.folds[column.position] if value is not None})
            keys.append((" ".join(column.name.split()).casefold(), column.kind, hashlib.blake2b("|".join(cells).encode("utf-8", "surrogatepass"), digest_size=8).hexdigest(), column.position))
        return tuple(key[-1] for key in sorted(keys))

    @cached_property
    def column_rank(self) -> dict[int, int]:
        """A column's place in column_order: what ties break on, so a tie never follows the sheet's order. The section sorts first."""
        return {SECTION: -1, **{position: at for at, position in enumerate(self.column_order)}}

    def written_days(self, position: int) -> list[str | None]:
        """A column's days as its cells write them. A plain number writes none, though a condition may read it as a
        serial day (semantics.cell_day): a loan of 40,000 is no 2009-07-06."""
        return [None if number is not None else day for day, number in zip(self.days[position], self.numbers[position])]

    def is_date_column(self, position: int) -> bool:
        """A column conditions read as days: the dates and periods the file types as such (a date format, a written
        date). A column of plain numbers is not read as days by its header's words."""
        return self.table.columns[position].kind in (V_DATE, V_PERIOD)

    def period_text(self, position: int, day: str) -> str:
        """The first day of a month, a quarter or a year a cell of a column writes, as that cell writes it ("Dec 2025" of
        2025-12-01); any other day as it is."""
        return self._periods_written[position].get(day, day) if position in self._periods_written else day

    def writes_periods(self, position: int) -> bool:
        """Whether a cell of a column of dates writes a month, a quarter or a year and no day of it."""
        return position in self._periods_written

    @cached_property
    def _periods_written(self) -> dict[int, dict[str, str]]:
        """{a column of dates: {the first day of each month, quarter or year one of its cells writes: that cell's text}}, the
        days it writes as days left out."""
        out: dict[int, dict[str, str]] = {}
        for position, column in enumerate(self.columns):
            if column.kind not in (V_DATE, V_PERIOD) or column.no_year:
                continue
            held = [(day, line.cells.get(position), text) for line, day, text in zip(self.lines, self.days[position], self.written[position]) if day and text]
            days = {day for day, cell, _text in held if cell is None or cell.kind != V_PERIOD}
            texts: dict[str, str] = {}
            for day, _cell, text in held:
                if day not in days:
                    texts.setdefault(day, text)
            if texts:
                out[position] = texts
        return out

    def tells_grain(self, position: int, grain: str) -> bool:
        """Whether a date column's days say which year, month, week or day of the week they are in: days written without a year
        (Column.no_year) their month alone, the year they stand in being none the sheet writes; cells that write a month
        ("Dec 2025") no week and no day of one, and cells that write a year ("FY 2021") no part of it either."""
        if self.columns[position].no_year:
            return grain in (GRAIN_MONTH, GRAIN_CALENDAR_MONTH)
        finest = self._finest_written.get(position)
        return finest is None or grain not in (GRAIN_WEEKDAY, GRAIN_WEEK, GRAIN_WEEKEND) and (finest == GRAIN_MONTH or grain not in (GRAIN_QUARTER, GRAIN_HALF))

    def says_part(self, position: int, part: str) -> bool:
        """Whether a cell of a date column says that part of its day (names.DAY_SAID) and something beside it: one that writes
        a year alone is no part of a day, and says no month; one that writes a month is itself the month asked, and says its
        year. "Which month saw the steepest drop" of a line a month, "2022-07", was told as "July" (a made-up sheet, 2026-12-28)."""
        finest = self._finest_written.get(position)
        whole = finest == GRAIN_MONTH and part in (GRAIN_MONTH, GRAIN_CALENDAR_MONTH)
        return self.is_date_column(position) and finest != GRAIN_YEAR and not whole and self.tells_grain(position, part)

    @cached_property
    def _finest_written(self) -> dict[int, str]:
        """{a column of dates most of whose filled cells write a month, a quarter or a year and no day of it: the finest of
        these they write}."""
        out = {}
        for position, column in enumerate(self.columns):
            if column.kind not in (V_DATE, V_PERIOD):
                continue
            held = [(day, line.cells.get(position)) for line, day in zip(self.lines, self.days[position]) if day]
            periods = [day for day, cell in held if cell is not None and cell.kind == V_PERIOD]
            if len(periods) * 2 > len(held):
                out[position] = GRAIN_MONTH if any(day[5:7] != "01" for day in periods) else GRAIN_YEAR
        return out

    def tells_period(self, position: int, span: PeriodSpan) -> bool:
        """Whether a date column's days say if they fall in a period: days written without a year in none of a year the
        question names, nor on a day of the week. Theirs are the months of any year, and the periods read in the years
        they stand in (closed.sheet_years)."""
        if not self.columns[position].no_year:
            return True
        years = {day[:4] for day in self.days[position] if day}
        return span.weekdays is None and (span.start is None or span.kind != P_YEAR and bool(years & {span.start[:4], (span.end or span.start)[:4]}))

    def condition_mask(self, condition: Condition) -> int:
        """The lines a condition keeps, as a bitmask over self.lines. The same reading the SQL makes: tests hold the two together."""
        return _mask(i for i in range(len(self.lines)) if self._holds(condition, i))

    def _holds(self, condition: Condition, i: int) -> bool:
        if isinstance(condition, Either):
            return self._holds(condition.first, i) or self._holds(condition.second, i)
        if isinstance(condition, (Both, FigureBetween)):     # the cell holds the first part, and the second too or not, as that side says; a figure's two ends
            return self._holds(condition.first, i) and self._holds(condition.second, i)
        if isinstance(condition, Equals):
            if isinstance(condition.value, (int, float)):
                number = self.numbers[condition.column.position][i]
                return number is not None and number == condition.value
            return self._fold_of(condition.column.position, i) == fold(condition.value)
        if isinstance(condition, OneOf):
            if condition.numbers:
                return self.numbers[condition.column.position][i] in condition.values
            return self._fold_of(condition.column.position, i) in {fold(value) for value in condition.values}
        if isinstance(condition, NotEquals):
            if condition.numbers:
                number = self.numbers[condition.column.position][i]
                return number is not None and number not in condition.values
            text = self._fold_of(condition.column.position, i)
            return text is not None and all(text != fold(value) for value in condition.values)
        if isinstance(condition, Contains):
            text = self._fold_of(condition.column.position, i)
            if text is None:
                return False
            want, anchor = part_sought(condition.text, condition.anchor)
            held = (holds_words(self.spaced(condition.column.position)[i], spaced(want), WORDS_AT[condition.anchor]) if condition.anchor in WORDS_AT
                    else lists_item(text, want, ITEMS[anchor]) if anchor in ITEMS
                    else want in text if anchor == ANYWHERE else text.startswith(want) if anchor == STARTS else text.endswith(want) if anchor == ENDS else False)
            return held != condition.negated
        if isinstance(condition, InPeriods):
            day = self.days[condition.column.position][i]
            return day is not None and any(span.keeps(day) for span in condition.spans)
        if isinstance(condition, InPeriod):
            day = self.days[condition.column.position][i]
            if day is None:
                return False
            return condition.span.keeps(day)
        if isinstance(condition, InHours):
            minutes = self.times(condition.column.position)[i] if condition.column.position in self.time_columns else None
            return minutes is not None and condition.keeps(minutes // 60)
        if isinstance(condition, InYears):
            number = self.numbers[condition.column.position][i]
            return number is not None and condition.first <= number <= condition.last
        if isinstance(condition, Between):
            number = self.numbers[condition.column.position][i]
            return number is not None and (condition.low < number if condition.open_low else condition.low <= number) and (number < condition.high if condition.open_high else number <= condition.high)
        if isinstance(condition, Compare):
            number = self.numbers[condition.column.position][i]
            return number is not None and all(_compared(number, op, bound) for op, bound in condition.bounds)
        if isinstance(condition, CompareOwn) and condition.grain is not None:     # a day in the column's latest or earliest year or month
            day, end = self.days[condition.column.position][i], self.own_period(condition.column.position, condition.function, condition.grain)
            return day is not None and end is not None and day.startswith(end)
        if isinstance(condition, CompareOwn) and condition.within is not None:     # between the average less and plus the percent of it, both ends kept
            number, figure = self.held_figures(condition.measure)[i], self.own_figure(condition.measure, condition.function)
            ends = None if figure is None else (figure - hundredth(condition.within) * figure, figure + hundredth(condition.within) * figure)
            return number is not None and ends is not None and min(ends) <= number <= max(ends)
        if isinstance(condition, CompareOwn):
            number, figure = self.held_figures(condition.measure)[i], self.own_bound(condition)
            return number is not None and figure is not None and _compared(number, condition.op, figure)
        if isinstance(condition, CompareColumns):
            a, b = (self.cells_as(condition.of, column.position)[i] for column in (condition.column, condition.other))
            return a is not None and b is not None and _compared(a, condition.op, b if condition.factor is None else condition.factor * b)
        if isinstance(condition, CompareLength):
            length = self.counted(condition.column.position, condition.measure.characters)[i]
            return length is not None and _compared(length, condition.op, condition.number)
        if isinstance(condition, CompareDays):
            apart = self.line_value(condition.measure, i)
            times, over = DAY_UNITS[condition.unit] if isinstance(condition.apart, DaysBetween) and condition.unit in DAY_UNITS else (1, 1)
            return apart is not None and _compared(apart * times, condition.op, condition.number * over)
        if isinstance(condition, CompareFigure):     # as decimals are written: 30.1 less 20.1 is 10, and no more than it
            figure = self.line_value(condition.measure, i)
            return figure is not None and _compared(round(figure, WORKED_PLACES), condition.op, condition.number)
        if isinstance(condition, CompareEach):     # so many of its cells meet the limit
            numbers = [self.numbers[column.position][i] for column in condition.columns]
            return condition.low <= sum(number is not None and _compared(number, condition.op, condition.number) for number in numbers) <= condition.high
        if isinstance(condition, CompareLine):
            number = float(i) if isinstance(condition.column, LineOrder) else self.cells_as(condition.of, condition.column.position)[i]
            anchor = self.line_number(condition)
            return number is not None and anchor is not None and self._fold_of(condition.key.position, i) != fold(condition.value) and _compared(number, condition.op, anchor)
        if isinstance(condition, IsBlank):
            filled = is_filled(self.lines[i].cells.get(condition.column.position))
            return filled if condition.filled else not filled
        if isinstance(condition, IsNumber):
            return self.numbers[condition.column.position][i] is not None
        if isinstance(condition, InSection):
            if condition.years is not None:
                return any(f"| {year} |" in (self.section_paths[i] or "") for year in condition.year_bands)
            if condition.direct:
                return (self.section_paths[i] or "").endswith(f"| {fold(condition.text)} |")
            if condition.partial:
                return fold(condition.text) in (self.section_paths[i] or "")
            return f"| {fold(condition.text)} |" in (self.section_paths[i] or "")
        if isinstance(condition, OnLine):
            if condition.role is not None and self.lines[i].role != condition.role:
                return False
            want = fold(condition.text)
            return want in self.label_folds[i] if want else not self.label_folds[i]
        raise TypeError(f"unknown condition: {type(condition).__name__}")

    def taken_cut(self, where: tuple[Condition, ...], taken, counted: bool) -> int | None:
        """Where lines taken by place end (engine/program/language.py Taken): the place of the last of the first
        ``count`` lines, or of the first of the last ``count``, among the data lines ``where`` keeps; for a count
        (``counted``) among all the data lines, since a count applies its conditions to the lines taken. None where
        there are no more lines than it takes: nothing is cut. The query compares each line's place with it
        (engine/program/lowering.py), and the cells an answer cites are read the same way (output.kept_lines)."""
        mask = self.data_mask if counted else self.lines_read(where)
        if not counted:
            for condition in where:
                mask &= self.condition_mask(condition)
        lines = [i for i in range(len(self.lines)) if mask >> i & 1]
        if len(lines) <= taken.count:
            return None
        return lines[taken.count - 1] if taken.end == FIRST else lines[-taken.count]

    def taken_bound(self, where: tuple[Condition, ...], taken, position: int) -> tuple[float, int | None] | None:
        """Where lines taken by their figure's own number end (engine/program/language.py Taken.by_number): of the
        lines ``where`` keeps that hold a number in column ``position``, ordered by that number (the highest first, or
        the lowest) and, where two hold the same number, as the sheet lists them, the first ``count``. The number the
        last of them holds, and that line's place where a line holding the same number stands after it and is left out
        (None where every line holding that number is taken). None where no more lines hold a number than it takes:
        nothing is cut. The lines are those the query reads (lines_read), or every line of a column only printed lines
        fill (engine/program/lowering.py), which holds each line against the bound; the cells an answer cites are
        read the same way (output.kept_lines)."""
        mask = self.all_mask if position in self.printed_only_columns else self.lines_read(where)
        for condition in where:
            mask &= self.condition_mask(condition)
        numbers = self.numbers[position]
        lines = [i for i in range(len(self.lines)) if mask >> i & 1 and numbers[i] is not None]
        if len(lines) <= taken.count:
            return None
        lines.sort(key=lambda i: (-numbers[i] if taken.end == HIGHEST else numbers[i], i))
        last = lines[taken.count - 1]
        return numbers[last], (last if numbers[lines[taken.count]] == numbers[last] else None)

    @cached_property
    def _order_keys(self) -> dict[int, list[tuple | None]]:
        return {}

    def order_keys(self, position: int) -> list[tuple | None]:
        """Each line's value in a column as lines taken by it are ordered (engine/program/language.py Taken.by): a date
        column's day, as ISO text, and its time of day in seconds where the column writes times (time_columns; a day
        alone, or one whose time is not read, at its start), as (day, seconds); any other column's number, as (number,
        0). None for a cell holding no day, or no number."""
        held = self._order_keys.get(position)
        if held is None:
            if self.is_date_column(position):
                timed = position in self.time_columns
                held = [None if day is None else (day, (cell_seconds(line.cells.get(position)) or 0) if timed else 0)
                        for day, line in zip(self.days[position], self.lines)]
            else:
                held = [None if number is None else (number, 0) for number in self.numbers[position]]
            self._order_keys[position] = held
        return held

    def order_held(self, where: tuple[Condition, ...], taken, position: int) -> list[int]:
        """The lines a figure of column ``position`` taken by another column's values orders (engine/program/language.py
        Taken.by), in sheet order: those ``where`` keeps that hold a value in that column (order_keys). The lines are the
        ones the query reads (lines_read), or every line where only printed lines fill the figure's column
        (engine/program/lowering.py _order_cut); the cells an answer cites are read the same way (output.kept_lines)."""
        mask = self.all_mask if position in self.printed_only_columns else self.lines_read(where)
        for condition in where:
            mask &= self.condition_mask(condition)
        keys = self.order_keys(taken.by.position)
        return [i for i in range(len(self.lines)) if mask >> i & 1 and keys[i] is not None]

    def taken_lines(self, where: tuple[Condition, ...], taken, position: int) -> list[int] | None:
        """The lines such a figure takes: of the lines it orders (order_held), ordered by their values (the highest or
        the latest first, or the lowest or the earliest) and, where two hold the same value, as the sheet lists them,
        the first ``count``, in that order. None where no more lines hold a value than it takes: every such line is
        taken, nothing is cut."""
        lines = self.order_held(where, taken, position)
        if len(lines) <= taken.count:
            return None
        keys = self.order_keys(taken.by.position)
        lines.sort(key=lambda i: keys[i], reverse=taken.end == HIGHEST)     # a sort stays stable reversed: a tie as the sheet lists it
        return lines[:taken.count]

    def line_number(self, condition: CompareLine) -> float | int | str | None:
        """What a CompareLine compares with, a number, a day or a moment (CompareLine.of): its column's cell on the first
        data line whose key is its value, or the one line holding a stated value (CompareLine.stated), of the lines under
        what it stands within, or a multiple of it (CompareLine.factor); for a line's place, that line's place among the
        lines."""
        want = fold(condition.value)
        for i, data in enumerate(self.is_data):
            if (data or condition.stated) and self._fold_of(condition.key.position, i) == want and all(self._holds(held, i) for held in condition.within):
                number = float(i) if isinstance(condition.column, LineOrder) else self.cells_as(condition.of, condition.column.position)[i]
                return number if number is None or condition.factor is None else condition.factor * number
        return None

    def _fold_of(self, position: int, i: int) -> str | None:
        return self.section_folds[i] if position == SECTION else self.folds[position][i]


def _compared(a: float, op: str, b: float) -> bool:
    return a >= b if op == GE else a > b if op == GT else a <= b if op == LE else a < b if op == LT else a != b if op == NE else a == b if op == EQ else False


def _mask(indices) -> int:
    out = 0
    for i in indices:
        out |= 1 << i
    return out


def _notes_table(tab: str, notes: list, index: int) -> Table | None:
    """A tab's label: value notes as a table of two columns. The label cell traces to the note's address, the value to its own."""
    lines = []
    for note in notes:
        if note.value is None:
            continue
        address_letters = "".join(ch for ch in note.address if ch.isalpha())
        col = 0
        for ch in address_letters:
            col = col * 26 + ord(ch.upper()) - 64
        label = Cell(note.row, col, note.label, V_TEXT, note.label)
        lines.append(Line(tab=tab, row=note.row, role=RECORD, cells={0: label, 1: note.value}, label=note.label))
    if not lines:
        return None
    columns = [Column(position=0, col=0, letter="", name="", role=LABEL, kind=V_TEXT, filled=len(lines), distinct=len(lines)),
               Column(position=1, col=0, letter="", name="", role=NOTE, kind=V_TEXT, filled=len(lines), distinct=len(lines))]
    return Table(tab=tab, index=index, name=tab, columns=columns, lines=lines, printed=[], header_rows=(), first_row=lines[0].row, last_row=lines[-1].row, context=Context(tab=tab))


def _said_table(tab: TabModel) -> Table | None:
    """What a tab's titles and notes state (footnotes.statements) as a table: a line for each sentence, with what carries
    its sign, and after it one more for each thing it states that a question may ask for by itself (footnotes.pieces_of:
    a date, a figure, the words after a label), and for what it is said of where that is one thing: "Which tax column
    leaves out what customs collected?" asks for the column headed "Excise taxes [5]" by its note (gv_irs, 2026-12-25).
    Its cells trace to the cell the words begin in."""
    lines: list[Line] = []
    told: set[str] = set()
    for one in statements(tab.said):
        if fold(one.text) in told:
            continue
        told.add(fold(one.text))
        of = ", ".join(one.of[:_OF_MOST]) + (", ..." if len(one.of) > _OF_MOST else "")
        for piece in dict.fromkeys(("", *pieces_of(one.text), *(one.of if len(one.of) == 1 else ()))):
            words = {SAID: one.text, STATES: piece, SAID_OF: of}
            lines.append(Line(tab=tab.name, row=one.cell.row, role=one.role, label=one.text,
                              cells={at: Cell(one.cell.row, one.cell.col, text, V_TEXT, text) for at, text in words.items() if text}))
    if not lines:
        return None
    columns = [Column(position=at, col=0, letter="", name=name, role=LABEL, kind=V_TEXT, filled=sum(at in line.cells for line in lines),
                      distinct=len({fold(line.cells[at].value) for line in lines if at in line.cells})) for at, name in enumerate((NOTE_MARK, _STATES_MARK, _OF_MARK))]
    return Table(tab=tab.name, index=0, name=tab.name, columns=columns, lines=lines, printed=[], header_rows=(), first_row=lines[0].row, last_row=lines[-1].row, context=Context(tab=tab.name))


class Catalog:
    """Every table of one compiled workbook, in a stable order: compiled tables, then families, then notes.

    ``said``: what each tab's titles and notes state (_said_table), a table a tab, read by its id alone: none of
    ``tables``, so no reading, link or target reads it; the note call names a line of it (closed.note_record).

    ``identities``: (table id, position) -> (table id, position) of a column that holds another column's values, the
    one it holds them from at the end of its chain: a key the request's links find and each column a key reaches
    (engine/program/connected.py connect). ``starts``: (table id, position) -> (position, type, named) of a column a
    place or entity link or a conversion reaches, the table's own column whose cells the link matched (the money
    column a conversion reads), what it matched them as, and the column whose cell names a line it left out (the
    currency code a conversion found no rate of). ``conversions``: (table id, position) of a converted column -> what
    each line was read at (engine/program/connected.py Rates), which the trail shows. ``parents``: (table id, position)
    of a key into another request table -> (that table's id, its key's position, each line's line of it or None), which
    the trail's combined sheet shows the other table's own key by. ``restated``: (table id, position, other table) of
    a column of the table that a column of another request table a key reaches restates, so the catalog holds no copy
    of it -> (the key's position, that table's column), which that table's side of the combined sheet shows beside its
    key: it is that table's own (engine/program/connected.py connect; no reading reads it). Never a column the other
    table's side holds already, and on any other side the column is itself (``restates``). ``held``: (table id,
    position) of a column a key holds from another request table -> (the key's position, that table's id, the column of
    it whose values the column holds), one key away: the first step of the chain ``identities`` gives the end of, which
    the trail's sides and the sheets' names follow (``owner``, ``hops``, ``parent``). A compiled workbook has none."""

    def __init__(self, tables: list[CatalogTable], name: str = "", identities: dict | None = None, starts: dict | None = None,
                 conversions: dict | None = None, parents: dict | None = None, restated: dict | None = None, held: dict | None = None,
                 said: Sequence[CatalogTable] = ()):
        self.name = name
        self.tables = tables
        self.said = tuple(said)
        self.by_id = {table.id: table for table in (*tables, *self.said)}
        self.identities: dict[tuple[str, int], tuple[str, int]] = dict(identities or {})
        self.starts: dict[tuple[str, int], tuple[int, str, int]] = dict(starts or {})
        self.conversions: dict = dict(conversions or {})
        self.parents: dict[tuple[str, int], tuple[str, int, tuple]] = dict(parents or {})
        self.restated: dict[tuple[str, int, str], tuple[int, int]] = dict(restated or {})
        self.held: dict[tuple[str, int], tuple[int, str, int]] = dict(held or {})

    def __getstate__(self) -> dict:
        """Stored with its own tables alone, none of those a question holds beside them (hold)."""
        return {**as_stored(self.__dict__), "by_id": {table.id: table for table in (*self.tables, *self.said)}}

    @cached_property
    def day_first(self) -> bool | None:
        """Whether the sheets write their days in digits with the day before the month, as most of the cells that say so
        were read (compiler._days_in_order); None where no cell says so, as no date cell does: it holds a day in no order."""
        read = [int(day[5:7]) == figures[1] for table in self.tables for position, column in enumerate(table.columns) if column.kind == V_DATE
                for line, day in zip(table.lines, table.days[position]) if day and isinstance(raw := line.cells[position].raw, str)
                and (figures := year_last(unmarked(raw))) is not None and figures[0] != figures[1]]
        return 2 * sum(read) > len(read) if read else None

    @cached_property
    def _day_spans(self) -> list[tuple[str, str]]:
        held = [[day for day in table.days[position] if day] for table in self.tables for position, column in enumerate(table.columns) if column.kind == V_DATE and not column.no_year]
        return [(min(days), max(days)) for days in held if days]

    def years_from(self, tens: int) -> list[int]:
        """The years ending in ``tens`` that begin ten of which the sheets hold one: 1980 for 80 where a column's days or
        years are of 1975 to 2003."""
        from engine.program.index import index_of
        spans = [(int(first[:4]), int(last[:4])) for first, last in self._day_spans]
        for table in self.tables:
            for position in index_of(table).year_columns:
                held = [int(number) for number in table.numbers[position] if number is not None]
                spans += [(min(held), max(held))] if held else []
        return [year for year in range(1000 + tens, 2200, 100) if any(first <= year + 9 and year <= last for first, last in spans)]

    def reaches(self, day: str) -> bool:
        """Whether a day lies among those the sheets hold: from the first to the last day of one of their columns of days."""
        return any(first <= day <= last for first, last in self._day_spans)

    @cached_property
    def units_stated(self) -> frozenset[str]:
        """The units the sheets' columns state in letters, folded: "rs" of "Price (Rs)" and of cells "Rs 500"."""
        return frozenset(fold(column.unit) for table in self.tables for column in table.columns if column.unit.isalpha())

    def holds_text(self, text: str) -> bool:
        """Whether a column of texts holds a text as a cell of its own, whatever its case."""
        folded = fold(text)
        return any(folded in table.spelling.get(position, ()) for table in self.tables for position, column in enumerate(table.columns) if column.kind == V_TEXT)

    def holds_in_text(self, text: str) -> bool:
        """Whether a cell of a column of texts holds a text, whatever its case, with no letter or digit against it."""
        whole = re.compile(rf"(?<!\w){re.escape(fold(text))}(?!\w)")
        return any(whole.search(held) for table in self.tables for position, column in enumerate(table.columns) if column.kind == V_TEXT for held in table.spelling.get(position, ()))

    def hold(self, arranged: "Catalog") -> None:
        """The tables of ``arranged`` read by their ids beside this catalog's own: a program over a table laid out
        another way is lowered, run and shown as one over the sheet's own layout is. They are none of ``tables``: no
        reading, link or target of this catalog reads them."""
        self.by_id.update(arranged.by_id)

    def hops(self, table_id: str, position: int) -> tuple[tuple[str, int], ...]:
        """The keys the chain of the column at ``position`` passes, from its own table to its owner's (``owner``):
        each (table id, the key's position). None for a column of the table's own or one the knowledgebase reaches."""
        out, column, seen = [], (table_id, position), set()
        while column in self.held and column not in seen and self.table(column[0]).columns[column[1]].col == -1:
            seen.add(column)
            key, other, at = self.held[column]
            out.append((column[0], key))
            column = (other, at)
        return tuple(out)

    def owner(self, table_id: str, position: int) -> tuple[str, int]:
        """The column whose cells the column at ``position`` holds: along its chain of keys (``held``), the first column
        a table has of its own, or the column the chain ends at (one the knowledgebase reaches on the other table). A
        column the other table holds of its own and keys a third table by (customers' Tier, a key into the tiers) is the
        other table's: the trail put it on the side of the table at its chain's end (``identities``), and the combined
        sheet of production's demo showed the customers without their "name", a key into the owner's saved reference
        table "name" (2026-12-16). Itself for a column no key holds."""
        column = (table_id, position)
        for _hop in self.hops(table_id, position):
            _key, other, at = self.held[column]
            column = (other, at)
        return column

    def parent(self, table_id: str, position: int) -> tuple[str, int, tuple] | None:
        """(the table the column at ``position`` is a key into, its key's position, each line's line of it or None): a
        key of the table's own (``parents``), or a column a key holds whose owner is a key of the other table into a
        third (the customers' Tier the orders hold, a key into the tiers), each line's line of it through the chain.
        None for any other column."""
        if (table_id, position) in self.parents:
            return self.parents[(table_id, position)]
        hops = self.hops(table_id, position)
        owner = self.owner(table_id, position)
        if not hops or owner not in self.parents:
            return None
        other, key, lines = self.parents[owner]
        for hop in reversed(hops):
            lines = tuple(None if line is None else lines[line] for line in self.parents[hop][2])
        return other, key, lines

    @cached_property
    def _thing_keys(self) -> dict[tuple[str, tuple[int, ...]], int | None]:
        return {}

    def thing_key(self, table_id: str, positions: tuple[int, ...]) -> int | None:
        """The position of the column that names, on each line of table ``table_id``, the one thing all the columns at
        ``positions`` are facts of, as another tab holds them: the leaves' Name, of the pay and the age the staff's tab
        holds; the orders' "Order → Customer", of a city reached through both. None where one of them is the line's own (a
        quantity, an amount at the rate of the line's day), where they are of two things, where two writings of the key name
        one thing (it would be read once for each), and where every line names another thing, so nothing is read again."""
        if (held := self._thing_keys.get((table_id, positions), "")) != "":
            return held
        chains = {self.hops(table_id, position) if position >= 0 else () for position in positions}
        key, chain = None, next(iter(chains), ())
        if len(chains) == 1 and chain:
            key = chain[0][1] if len(chain) == 1 else next(
                (at for at in range(len(self.table(table_id).columns)) if self.hops(table_id, at) == chain[:-1] and self.owner(table_id, at) == chain[-1]), None)
        if key is not None:
            table, parent = self.table(table_id), self.parent(table_id, key)
            named = [(fold_of, line) for fold_of, line, data in zip(table.folds[key], parent[2], table.is_data) if data and line is not None] if parent is not None else []
            things = {line for _fold, line in named}
            if not things or len(things) == len(named) or len(things) != len({fold_of for fold_of, _line in named}):
                key = None
        self._thing_keys[(table_id, positions)] = key
        return key

    def keys_again(self, table_id: str, position: int, part: str) -> bool:
        """Whether the column at ``position``, on the side of request table ``part`` (store.py trail_table), is a column
        of that table's own that is a key into the same table: the customers' rep reports to another line of the staff.
        It stands there as itself, and the key it is, where the reading goes on through it, beside it
        (store.py key_column)."""
        parent = self.parent(table_id, position)
        return parent is not None and parent[0] == part and bool(self.hops(table_id, position)) and self.owner(table_id, position)[0] == part

    def passes_on(self, table_id: str, position: int, part: str) -> tuple[tuple[str, int], ...] | None:
        """The chain of keys by which the key at ``position`` reaches request table ``part`` through further keys no column
        of this table stands for: the sales' Product is a key into the stock's Product, and that very column a key into
        the prices'. The sales hold the prices' columns (``hops``) and no copy of the stock's Product (connected.connect),
        it being the sales' own cell again; so no column of theirs is a key into the prices (``parent``), and the combined
        sheet showed the prices without their Product (2026-12-29). On the prices' side it stands by the sales' key
        (store.py key_column). None for any other column, one that is itself a key into ``part`` among them."""
        own = (*self.hops(table_id, position), self.owner(table_id, position))
        chain, seen = own, {table_id}
        while chain[-1] in self.parents:
            into, key, _lines = self.parents[chain[-1]]
            if into == part:
                return chain if len(chain) > len(own) else None
            if into in seen:     # keys that run in a ring
                return None
            seen.add(into)
            chain = (*chain, (into, key))
        return None

    def lines_through(self, chain: tuple[tuple[str, int], ...]) -> tuple:
        """Each line's line of the table a chain of keys ends at, or None."""
        lines = self.parents[chain[0]][2]
        for hop in chain[1:]:
            lines = tuple(None if line is None else self.parents[hop][2][line] for line in lines)
        return lines

    @cached_property
    def names(self) -> dict[tuple[str, int], int]:
        """{(table id, the position of a column that holds a table's key) -> the position of the same table's column that
        names what the key stands for (CatalogTable.named_by)}: a table's own key other tables read it by, a key into it,
        and a key a key reaches ("RootBeerID → CustomerID"), each beside the name reached through it."""
        out: dict[tuple[str, int], int] = {}
        for other, key, _lines in self.parents.values():
            named = self.table(other).named_by
            if named is not None and named != key:
                out[(other, key)] = named
        reached = {(table, key, other, at): position for (table, position), (key, other, at) in self.held.items()}
        reached.update({(table, key, other, at): position for (table, position, other), (key, at) in self.restated.items()})     # the table's own column that says it
        for (table, position), (other, key, _lines) in self.parents.items():
            if (other, key) in out and (at := reached.get((table, position, other, out[(other, key)]))) is not None:
                out[(table, position)] = at
        for _hop in self.tables:     # a chain passes each table once at most
            further = {(table, position): beside for (table, position), (key, other, at) in self.held.items()
                       if (table, position) not in out and (other, at) in out and (beside := reached.get((table, key, other, out[(other, at)]))) is not None}
            if not further:
                break
            out.update(further)
        return out

    @cached_property
    def shared_names(self) -> dict[tuple[str, int], int]:
        """{(table id, the position of a column of names) -> the position of the key they stand for}, of the names two
        different keys share on the table's lines: two customers called Ann Lee, a Springfield of each state."""
        out = {}
        for (table_id, key), named in self.names.items():
            table = self.table(table_id)
            keyed: dict[str, str] = {}
            if any(name is not None and code is not None and keyed.setdefault(name, code) != code for name, code in zip(table.folds[named], table.folds[key])):
                out[(table_id, named)] = key
        return out

    def names_key(self, key: Col, named: Col | None) -> bool:
        """Whether the second of two columns is the name another tab holds for the first, a key. A line whose key that
        tab does not hold has no name, and stays in its key's group: an order of a customer nobody listed is an order."""
        return named is not None and key.table == named.table and self.names.get((key.table, key.position)) == named.position

    @cached_property
    def picks(self) -> frozenset[tuple[str, int]]:
        """The keys (table id, position) that say which one of several lines: a country's capital among the cities that
        name the country, a team's captain among its players, a person's boss among the staff. What such a key reaches is
        that one's alone, and no copy of what the other table's lines hold."""
        out = set()
        for (table_id, position), (other, _key, lines) in self.parents.items():
            back = [held for (table, _at), (into, _its, held) in self.parents.items() if table == other and into == table_id]
            if other == table_id or any(sum(line is not None for line in held) > sum(line is not None for line in lines) for held in back):
                out.add((table_id, position))
        return frozenset(out)

    def picked(self, table_id: str, position: int) -> bool:
        """Whether the column at ``position`` holds a fact of one line a key picks (``picks``), itself or on the way."""
        return any(hop in self.picks for hop in self.hops(table_id, position))

    def restates(self, table_id: str, position: int, part: str) -> tuple[int, int] | None:
        """(the key's position, the other table's column) where, on the side of request table ``part`` (store.py
        trail_table), that table's own column stands for ``table_id``'s column at ``position`` (``restated``); None on
        every other side, where the column is itself: customers' Level restating the Tier a key reaches took Tier's
        place and its folded column on the customers' side, and reps' Grade restating it took it on the customers'
        (the Accuracy review of 40f606bb, finding 1)."""
        return self.restated.get((table_id, position, part))

    @classmethod
    def from_model(cls, model: SheetModel, arranged_from: int | None = None, layouts: Mapping[str, Layout] | None = None) -> "Catalog":
        """``arranged_from``: the model holds another catalog's tables laid out one other way (engine/sheet/arranged.py),
        each table named "a" and the number of its sheet, counted from here, so it is told from that catalog's own
        wherever a table is read by its id, and a second one read in one sheet past every sheet's; ``layouts``: what
        the sheet on each of its tabs is of."""
        if arranged_from is not None:
            return cls([CatalogTable(f"a{arranged_from + at + place * ARRANGED_SHEETS}", table, KIND_TABLE, layout=layouts[table.tab])
                        for at, tab in enumerate(model.tabs) for place, table in enumerate(tab.tables)], model.name)
        tables: list[CatalogTable] = []
        ids: dict[tuple[str, int], str] = {}
        for tab in model.tabs:
            for table in tab.tables:
                ids[table.tab, table.index] = f"t{len(ids)}"
                tables.append(CatalogTable(ids[table.tab, table.index], table, KIND_TABLE))
        for at, family in enumerate(model.families):
            tables.append(CatalogTable(f"f{at}", family.table, KIND_FAMILY, family.adds_twice))
            tables[-1].members = {ids[member]: held for member, held in zip(family.members, family.held)}
        for at, tab in enumerate(model.tabs):
            notes = _notes_table(tab.name, tab.notes, 0)
            if notes is not None:
                tables.append(CatalogTable(f"n{at}", notes, KIND_NOTES))
        said = [CatalogTable(f"s{at}", stated, KIND_SAID) for at, tab in enumerate(model.tabs) if (stated := _said_table(tab)) is not None]
        return cls(tables, model.name, said=said)

    def table(self, table_id: str) -> CatalogTable:
        return self.by_id[table_id]

    def merging(self, tables: Sequence[str]) -> CatalogTable | None:
        """The table that merges just these (CatalogTable.members): the family of two tabs alike, of two blocks of one; None where none does."""
        return next((table for table in self.tables if table.members and table.members.keys() == set(tables)), None)

    def titled(self, names: dict[str, str]) -> "Catalog":
        """This workbook as an answer shows it, its tabs by the names their person gave them (``names``: a tab -> its
        name, CatalogTable.titled): what the read-as line, the answer's cells and columns and the steps' sheets are
        worded from, once a program is chosen. The workbook the question is read on, which the readings and the choice
        state, is this one. Itself where no table of it reads otherwise."""
        titled = {table_id: table.titled(names) for table_id, table in dict(self.by_id).items()}     # those held beside its own too (hold), which another question may add to meanwhile
        if all(shown is self.by_id[table_id] for table_id, shown in titled.items()):
            return self
        shown = Catalog([titled[table.id] for table in self.tables], self.name, self.identities, self.starts, self.conversions, self.parents, self.restated,
                        self.held, [titled[table.id] for table in self.said])
        shown.by_id = titled
        return shown

    def lay_clocks(self, clocks: Mapping[str, int]) -> None:
        """Each day cell whose time of day takes a word to read ("5:20 PM") told that time, in seconds, by its text
        (engine/program/dates.py TypedDates.clocks), when the workbook is loaded: its day stays, so no table of it is
        compiled again."""
        for table in self.tables:
            for position in (position for position in range(len(table.columns)) if any(table.days[position])):
                for line in table.lines:
                    cell = line.cells.get(position)
                    if cell is not None and cell.kind == V_DATE and isinstance(cell.raw, str) and (clock := clocks.get(clean(cell.raw))) is not None:
                        cell.period = replace(cell.period, clock=clock)
            for read in ("time_columns", "_time_cells", "_moment_cells", "_timed_cells"):     # what was read of the times before
                table.__dict__.pop(read, None)

    @cached_property
    def tab_columns(self) -> frozenset[str]:
        """The columns that name each line's tab, of the tables that merge tabs alike (CatalogTable.tab_position)."""
        return frozenset(Col(table.id, table.tab_position).name for table in self.tables if table.tab_position is not None)

    @cached_property
    def unsure(self) -> dict[tuple[str, int], float]:
        """(table id, position) -> how sure the reading of its numbers is (Column.sure), of the columns the loading asked it of."""
        return {(table.id, column.position): column.sure for table in self.tables for column in table.columns if column.sure < 1.0}

    @cached_property
    def comma_numbers(self) -> tuple[str, ...]:
        """Some of the sheet's numbers as its cells write them, where those are read by a comma before the decimals ("1.234,56 €",
        "1.234" for 1234): what a question's own numbers are read beside (closed.numbers_record); () where no cell is. A
        column's first NUMBER_CELLS written cells say how it writes them."""
        shown: list[str] = []
        for table in self.tables:
            for position, column in enumerate(table.columns):
                if column.kind != V_NUMBER or len(shown) >= NUMBERS_SHOWN:
                    continue
                cells = (cell for line in table.lines if (cell := line.cells.get(position)) is not None and cell.kind == V_NUMBER and isinstance(cell.raw, str))
                written = next((clean(cell.raw) for cell in islice(cells, NUMBER_CELLS) if decimal_mark(cell.raw, cell.value) == COMMA), None)
                if written is not None:
                    shown.append(written)
        return tuple(dict.fromkeys(shown))

    def column_kind(self, column: Col) -> str:
        if column.position == SECTION:
            return V_TEXT
        return self.table(column.table).columns[column.position].kind

    def figure_times(self, program: Program) -> tuple[Col, bool] | None:
        """(a column of times, whether the figure is a length of time and no time of day) where the program's figure is a
        time: a total, an average, a lowest or a highest of such columns (CatalogTable.durations), of their sum or
        difference on a line, or the difference of two such figures. None for a count, a ratio, an amount of money. A
        figure of times was shown as the number it is counted in, 291,840 for the 81:04 worked in February."""
        if isinstance(program, Calc):
            first, second = self.figure_times(program.left), self.figure_times(program.right)
            return (first[0], True) if program.op in (PLUS, MINUS) and first is not None and second is not None else None
        if isinstance(program, Show):
            return self.measure_times(program.shown[0]) if len(program.shown) == 1 and not program.listing and isinstance(program.shown[0], Col) else None
        if not isinstance(program, (Agg, Rank, Breakdown)) or one_by_one(program):     # of several figures each is asked of alone
            return None
        function = program.function
        if isinstance(program, Rank) and program.entity == ENTITY_LINE:
            function = MAX
        if function not in (*NUMBER_AGGREGATES, *SERIES_AGGREGATES, PERCENTILE):
            return None
        peers = program.peers if isinstance(program, Rank) and program.entity == ENTITY_PEER else ()
        held = self.measure_times(Across(tuple(Col(program.table, position) for position in peers)) if len(peers) > 1 else program.measure)
        return (held[0], held[1] and not peers or function in (SUM, DEVIATION)) if held is not None else None

    def figure_day(self, program: Program) -> Col | None:
        """The column whose cells write no whole day, a day without its year (Column.no_year) or a month, a quarter or a year
        (CatalogTable.period_text), and one of whose days the program's figure is: its earliest or latest day, the day lines
        are ranked by. None for any other figure, and any other column."""
        measure = program.measure if isinstance(program, (Agg, Rank, Breakdown)) and not one_by_one(program) else None
        ends = isinstance(program, Rank) and program.entity == ENTITY_LINE or isinstance(measure, DateOf) and program.function in (MIN, MAX)
        if not isinstance(measure, DateOf) or not ends:
            return None
        table, position = self.table(program.table), measure.column.position
        return measure.column if table.columns[position].no_year or table.writes_periods(position) else None

    def time_scale(self, figure: Program, unit: str) -> tuple[int, int] | None:
        """(times, over): what a figure is multiplied by and divided by to be a number of ``unit``: a figure of times
        (names.TIME_UNITS), (60, 1) for the minutes of a column counted in hours, (1, 60) of one counted in seconds; one
        of days (language.counts_days), (4, 1461) for its years. None for a figure the unit says nothing of."""
        if unit in DAY_UNITS:
            return DAY_UNITS[unit] if counts_days(figure) else None
        held = self.figure_times(figure)
        if held is None:
            return None
        counted = HOUR_SECONDS if self.table(held[0].table).in_hours(held[0].position) else 1
        return (counted // TIME_UNITS[unit], 1) if counted >= TIME_UNITS[unit] else (1, TIME_UNITS[unit] // counted)

    def measure_times(self, measure) -> tuple[Col, bool] | None:
        """The same of a measure, line by line: a column of times, its size, or several such columns added, averaged or
        subtracted, all counted in one unit."""
        if isinstance(measure, Size):
            held = self.measure_times(measure.measure)
            return held and (held[0], True)
        if isinstance(measure, Col):
            return (measure, False) if measure.position in self.table(measure.table).durations else None
        if not (isinstance(measure, (Across, AverageAcross)) or isinstance(measure, RowArithmetic) and measure.op in (PLUS, MINUS)):
            return None
        columns = measure_columns(measure)
        if any(self.measure_times(column) is None for column in columns) or len({self.table(column.table).in_hours(column.position) for column in columns}) > 1:
            return None
        return columns[0], True

    def peers_kind(self, table_id: str, peers: tuple[int, ...]) -> str:
        """What a rank across these columns answers with: a date where each is called by a period, its name written in
        digits ("1978") or what tells it apart from the others ("2023" of "2023 Production", "2005/2006" over "number
        of completed cases"; engine/program/execute.py told_apart); else a name."""
        from engine.program.execute import told_apart
        from engine.program.names import A_DATE, A_NAME
        from engine.sheet.values import parse_period
        table = self.table(table_id)
        apart = told_apart(table, peers)
        named = [table.columns[position].name for position in peers if position < len(table.columns)]
        return A_DATE if named and all(parse_period(apart.get(name, name)) is not None for name in named) else A_NAME

    def unit_of(self, column: Col) -> int | None:
        """The power of ten the figures of ``column`` are written in, 0 in full (CatalogTable.scale_of), read on its own
        table where a key reaches it; None for a column of no figures."""
        table_id, position = self.identities.get((column.table, column.position), (column.table, column.position))
        table = self.by_id.get(table_id)
        return table.scale_of(position) if table is not None and position != SECTION and table.columns[position].kind == V_NUMBER else None

    def writes_times(self, column: Col) -> bool:
        """Whether a column of days writes a time of day beside them (CatalogTable.time_columns); one of times of day alone
        holds no moment."""
        table = self.table(column.table)
        return column.position in table.time_columns and table.is_date_column(column.position)

    def amounts_put(self) -> dict[Col, Col]:
        """{a column of amounts: the column that holds each of them put in the currency a question names (conversions)}."""
        return {Col(table_id, rates.amount): Col(table_id, position) for (table_id, position), rates in self.conversions.items()}

    def reached(self, column: Col) -> bool:
        """Whether ``column`` is one the request's links reach in the knowledgebase ("city → country", "amount →
        USD"; engine/program/connected.py connect), itself or through a key ("customer → city → country"): its
        values are no cell of the upload. A column a key holds from another request table is that table's own, and one
        read out of the upload's cells is no lookup (``read_out``): "45 kW (60 hp)"'s hp was looked up in a
        knowledgebase, by its sheet, from the European Central Bank (2026-12-25)."""
        if column.position == SECTION:
            return False
        return self.identities.get((column.table, column.position), (column.table, column.position)) in self.starts

    def read_out(self, column: Col) -> tuple[str, int] | None:
        """(the table, the position there) of ``column`` where it is one the engine reads out of the upload's cells
        (engine/sheet/model.py Column.of: a figure or a word of a cell, a person's first and last name as one, what a
        note says of a cell), itself or through a key; None for every other column."""
        if column.position == SECTION or column.table not in self.by_id:
            return None
        table_id, position = self.identities.get((column.table, column.position), (column.table, column.position))
        return (table_id, position) if self.table(table_id).columns[position].of else None


__all__ = ["Catalog", "CatalogTable", "KIND_FAMILY", "KIND_NOTES", "KIND_SAID", "KIND_TABLE", "SAID", "SAID_OF", "STATES"]
