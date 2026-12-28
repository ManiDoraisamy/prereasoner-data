"""One tab's payload read into typed cells, with the formula shapes and merges a line reader needs. Each cell's kind comes from the one number parser and the one period parser."""
from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Collection, Mapping
from copy import copy
from functools import lru_cache

from engine.sheet.formulas import FormulaShape, classify, column_number, mark_runs
from engine.sheet.lists import DECIMALS, NUMBERS
from engine.sheet.model import Cell
from engine.sheet.names import F_DATE, F_DURATION, F_GENERAL, F_PERCENT, F_TIME, P_DAY, V_BOOL, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.payload import TabPayload
from engine.sheet.values import (DAY_SECONDS, DAYS_ZERO, aside_number, comma_number, decimals_after_comma, digits_kept, dotted_columns, format_kind, is_error, is_marker, parse_number, parse_period, period_of_serial,
                                 seconds_after_day, time_written, typed_period, without_day_zero)


_RULE = re.compile(r"^(?:[-=_~]\s*){2,}$|^(?:[*.]\s*){3,}$")
_LETTER_NAME = re.compile(r"Column ([A-Z]{1,3})")     # the name the importer gives a column by its letter
# The leader a printed table runs from a label to its figures ("Alabama...............", "  United States......."):
# four dots or more ending a text that holds something else. An ellipsis is three.
# A leader: four or more dots to the cell's end, or two or more of the one-character leaders a word processor writes
# for a run of dots (the ellipsis, the two-dot leader, the middle dot), with any dots after them.
_LEADER = re.compile(r"(?<=\S)\s*(?:(?:\.\s*){4,}|(?:[\u2026\u2025\u00b7]\s*){2,}[.\u2026\u2025\u00b7\s]*)$")
_LEADER_ENDS = frozenset(".\u2026\u2025\u00b7")     # the last mark of a text with no trailing space that _LEADER finds a leader in
_LEADERS_FEWEST = 3
_DAYS_OF_A_LENGTH = 366   # a length of time a sheet writes in hours stays under a year; a moment's count of days does not
_MOMENT = 0.002           # seconds: what a part of a day loses to its digits, no part of the time
_LED_SHARE = 0.2          # of a column's labels, those beginning with dots are its levels where they are at least this share
_PARTS_OVER = 0.01        # how much more than the line over them its parts may be together, each rounded


def clean(text: str) -> str:
    return " ".join(text.split())


def _leader_at(text: str) -> int | None:
    """Where _LEADER finds a leader in a text with no trailing space, or None. A leader is spaces and leader marks to the
    text's end, so it is searched for over that tail alone (and the character before it, which the leader must follow):
    a search over the whole text tried every one of a review's hundreds of characters, over half a second of the grid
    of 20,000 reviews (TripAdvisor's, 2026-12-18)."""
    if text[-1:] not in _LEADER_ENDS:
        return None
    start = len(text)
    while start and (text[start - 1] in _LEADER_ENDS or text[start - 1].isspace()):
        start -= 1
    found = _LEADER.search(text, max(start - 1, 0))
    return None if found is None else found.start()


# Dots a label begins with, two or more: how far it stands under the labels before it ("..Science and Technology",
# "......Radio networks", "..15 to 24 years old", "..1990"), as a printed table indents without spaces. One dot is a
# figure's (".5"). Labels that begin with a digit kept their dots and no indent: "..Under 15 years" stood under "Age:"
# and "..15 to 24 years" beside it, under no heading. 114 of the 681 open tables that write dots have both kinds
# (2026-12-25). The two dots of a path ("../reports/may.xlsx") say no level.
_LED_BY = re.compile(r"\s*((?:\.\s?){2,}|\u2026\s?)(?=[^\s.\u2026/\\])")

_CASED_FEWEST = 5         # labels that begin with a letter, and
_CASED_SHARE = 0.8        # the share of them that begin with a capital: a column whose labels begin with one
_ITEM_MARK = re.compile(r"\((?:\d{1,3}|[a-z]|[ivx]{2,4})\)", re.I)      # the mark an item of a list begins with ("(1) Lump sum", "(b)", "(iv)"), or a telephone's area


def _bare(cell: Cell) -> str:
    """A label without the dots it begins with (_LED_BY)."""
    text = str(cell.value)
    led = _LED_BY.match(text)
    return text if led is None else text[led.end():]


def _goes_on(label: str, under: str, cased: bool) -> bool:
    """Whether a label goes on in the one under it: it ends in a comma, in "&" or in the hyphen of a word, or leaves open
    a bracket the one under it closes; or the one under it is a bracket ("(excluding food)"), or, in a column whose labels
    begin with capitals (cased), begins with a word in small letters ("iPhone" is none, nor a word of a script that has no
    capitals) where this one ends in a word. The mark of an item begins a label of its own ("(1) Lump sum" and "(2)
    Annuity" under "Payment structure"), as a bracket a name goes on after does ("(old) Mill Lane"), and the small letter
    alone joins neither a single word, which no one breaks (a builder's "Drywall" over "sheetrock | 13000"), nor the name
    of a form's field ("3-yrs to build" over "est cost: | 363.5")."""
    if _ITEM_MARK.match(under):
        return False
    if label[-1] in ",&" or label[-1] == "-" and label[-2:-1].islower() or under[0] == "(" and ")" not in under[:-1]:
        return True
    opened, closed = under.find("("), under.find(")")
    if label.count("(") > label.count(")") and closed >= 0 and not 0 <= opened < closed:
        return True
    word = under.split(" ", 1)[0]
    return cased and " " in label and word[0].isalpha() and word.islower() and (label[-1].isalnum() or label[-1] == ")") and under[-1] not in ":="


def _without_leader(text: str) -> str:
    """A text with no trailing space, without the leader it ends in (_leader_at), if any."""
    at = _leader_at(text)
    return text if at is None else text[:at]


@lru_cache(maxsize=131072)
def _read_text(text: str, typed: str | None = None) -> tuple:
    """(kind, value, period, format kind) of a text cell. typed: the day or month (ISO text) the workbook's loading read
    this text as (engine/program/dates.py), parsed in the text's place; the cell keeps its own text."""
    stripped = clean(text)
    if is_error(stripped):
        return (V_ERROR, stripped, None, F_GENERAL)
    if is_marker(stripped):
        return (V_MARKER, stripped, None, F_GENERAL)
    reading = parse_number(stripped) or aside_number(stripped)     # "41(11)", "38 (100)": a number and its bracketed aside
    if reading is not None:
        return (V_NUMBER, reading.value, None, F_PERCENT if reading.percent else F_GENERAL)
    period = parse_period(stripped) if typed is None else typed_period(typed)
    if period is not None:
        return ((V_DATE, period.start or stripped, period, F_DATE) if period.kind == P_DAY else (V_PERIOD, stripped, period, F_GENERAL))
    return (V_TEXT, stripped, None, F_GENERAL)


def read_cell(row: int, col: int, raw: object, number_format: str | None, date1904: bool, typed: Mapping[str, str] | None = None) -> Cell | None:
    """The typed cell, or None when the cell is blank. typed: text cells read as days or months when the workbook was
    loaded, by their text (engine/program/dates.py)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return Cell(row, col, raw, V_BOOL, raw)
    if isinstance(raw, int) and digits_kept(str(raw)):
        raw = str(raw)
    if isinstance(raw, (int, float)):
        value = float(raw)
        if not math.isfinite(value):
            return None
        fmt = format_kind(number_format)
        if fmt == F_DATE:
            period = period_of_serial(value, number_format, date1904)
            if period is not None:
                return Cell(row, col, raw, V_DATE if period.kind == P_DAY else V_PERIOD, period.start, period, F_DATE)
        return Cell(row, col, raw, V_NUMBER, value, None, fmt)
    text = str(raw)
    if not text.strip():
        return None
    kind, value, period, fmt = _read_text(text, typed.get(clean(text)) if typed else None)
    return Cell(row, col, raw, kind, value, period, fmt)


def reads_typed(tab: TabPayload, typed: Mapping[str, str]) -> bool:
    """Whether a text cell of the tab is one typed reads, as written or without a leader (read_cell, Grid._drop_leaders).
    Every text a tab's model holds is one of its cells', so a tab with none compiles the same with typed as without."""
    for values in tab.rows:
        for raw in values:
            if raw is None or raw == "" or isinstance(raw, (bool, int, float)):
                continue
            if clean(str(raw)) in typed or isinstance(raw, str) and (text := raw.rstrip())[-1:] in _LEADER_ENDS and clean(_without_leader(text)) in typed:
                return True
    return False


class Grid:
    """A tab's filled cells by row, 1-based, each row's cells in column order."""

    def _drop_leaders(self, typed: Mapping[str, str] | None) -> None:
        """A column of labels a printed table fills with leader dots is read without them: the dots are the page's, as
        a rule line is, and no part of a name ("California.........." is California: a question finds it, an answer
        prints it). Only where at least _LEADERS_FEWEST text cells of a grid column end in a leader and they are at
        least half of its text cells; a cell alone that ends in dots (a sentence trailing off) keeps them."""
        columns: dict[int, list[Cell]] = {}
        for line in self.rows.values():
            for c, cell in line.items():
                if cell.kind == V_TEXT and isinstance(cell.raw, str):
                    columns.setdefault(c, []).append(cell)
        for cells in columns.values():
            led = [cell for cell in cells if _leader_at(cell.raw.rstrip()) is not None]
            if len(led) < _LEADERS_FEWEST or len(led) * 2 < len(cells):
                continue
            for cell in led:
                read = read_cell(cell.row, cell.col, _without_leader(cell.raw.rstrip()), None, self.tab.date1904, typed)
                if read is not None:
                    cell.raw, cell.kind, cell.value, cell.period, cell.format_kind = read.raw, read.kind, read.value, read.period, read.format_kind

    def _join_labels(self) -> tuple[dict[int, int], list[tuple[Cell, int]]]:
        """A label printed on several lines is one label, on the line of its figures: "Production, transportation, and"
        alone on its line and "material moving occupations | 698 | 720" under it were a heading over every line to the next
        one and a line of half a name; the Census Bureau's retail table lost four of its thirteen kinds of business so
        ("444 | Building material & garden eq. &" over "supplies dealers | 45,914"), and 52 of 2,658 open tables hold such a
        label (2026-12-25). The first line ends with the label and the next begins with the rest of it, in the same
        column, with figures beside it, and one of the two says the label goes on (_goes_on). Where only the small letter
        says so, the label after both begins with none: "Fresh fruit" over "apples | 5" and "pears | 7" is a heading.
        Returns {the line of the figures: the line its label begins on}, and each cell moved down with the label, a code
        left of it, with the line it stands on."""
        begins: dict[int, int] = {}
        moved: list[tuple[Cell, int]] = []
        capitals: dict[int, bool] = {}          # a column -> whether its labels begin with a capital
        merged = {r1: (c1, c2) for r1, c1, _, c2 in self.tab.merges if c2 > c1}
        figures = {r: r for r in self.rows}     # a line -> the line its figures stand on
        for r in sorted(self.rows, reverse=True):
            line, below = self.rows[r], figures.get(r + 1, 0)
            under, c = self.rows.get(below), max(line)
            if under is None or min(under) != c or line[c].kind != V_TEXT or under[c].kind != V_TEXT or not any(cell.kind in (V_NUMBER, V_MARKER) for cell in under.values()):
                continue
            if r in merged and merged[r][0] <= c <= merged[r][1]:
                continue
            if c not in capitals:
                small = [text[0].islower() for held in self.rows.values() if c in held and held[c].kind == V_TEXT and (text := _bare(held[c]))[0].lower() != text[0].upper()]
                capitals[c] = len(small) >= _CASED_FEWEST and small.count(False) >= _CASED_SHARE * len(small)
            after = self.rows.get(below + 1, {}).get(c)
            label, rest = _bare(line[c]), _bare(under[c])
            if not _goes_on(label, rest, capitals[c] and not (after is not None and _bare(after)[:1].islower())):
                continue
            joined = "" if label[-1] == "-" else " "
            under[c].raw, under[c].value = (f"{str(text).rstrip()}{joined}{rest}" for text in (line[c].raw, line[c].value))
            for k, cell in line.items():
                if k != c:
                    under[k], cell.row = cell, below
                    moved.append((cell, r))
            self.rows[below] = dict(sorted(under.items()))
            del self.rows[r]
            begins[below], figures[r] = r, below
        return begins, moved

    def gather(self, lines: list[int], columns: list[int], indents: Mapping[int, int]) -> dict[tuple[int, int], tuple[int, int]]:
        """Sets the one label each of ``lines`` holds in ``columns`` in the first of them, and the lines as far in as
        ``indents`` says. Returns {(line, column) a label is set at: where it stands in the sheet}."""
        stood: dict[tuple[int, int], tuple[int, int]] = {}
        for r in lines:
            held = [c for c in columns if c in self.rows[r]]
            if len(held) == 1 and held[0] != columns[0]:
                cell = self.rows[r].pop(held[0])
                stood[(r, columns[0])] = (cell.row, cell.col)
                cell.col = columns[0]
                self.rows[r] = dict(sorted({**self.rows[r], columns[0]: cell}.items()))
        self.indents = {r: indent for r, indent in {**self.indents, **indents}.items() if indent}
        self._drop_leaders(self.typed)
        return stood

    def _read_leading_dots(self, typed: Mapping[str, str] | None) -> dict[int, int]:
        """How far each row is indented: what its host sent (TabPayload.row_indents), and the dots its first label
        begins with, a character each. Three dots are an ellipsis too, and say a level only where at least
        _LEADERS_FEWEST labels of that column begin with dots and they are at least _LED_SHARE of its text cells (three
        titles of a list of albums that open with an ellipsis are no levels). Two dots or four begin no name, and are a
        printer's wherever they stand: "..Softwoods" and "..Hardwoods" under each kind of lumber, four labels of
        twenty-two, kept their dots and stood under none, as in 130 of the 674 published tables that write dots
        (2026-12-25). Where they are so few, the figures must allow the level (_few_levels). The dots are then no part
        of the label, as a trailing leader's are not."""
        out = {r: indent for r in self.rows if (indent := self.tab.row_indents.get(self.begins.get(r, r), 0))}
        led: dict[int, dict[int, re.Match]] = {}
        texts: dict[int, int] = {}
        for r, line in self.rows.items():
            c = min(line)
            cell = line[c]
            if cell.kind == V_TEXT and isinstance(cell.raw, str):
                texts[c] = texts.get(c, 0) + 1
                dots = _LED_BY.match(cell.raw)
                if dots is not None:
                    led.setdefault(c, {})[r] = dots
        for c, held in led.items():
            levels = {r: 3 if "\u2026" in dots.group(1) else dots.group(1).count(".") for r, dots in held.items()}
            if len(held) < _LEADERS_FEWEST or len(held) < _LED_SHARE * texts[c]:
                levels = self._few_levels(c, {r: level for r, level in levels.items() if level != 3})
            for r, level in levels.items():
                cell = self.rows[r][c]
                read = read_cell(r, c, cell.raw[held[r].end():], None, self.tab.date1904, typed)
                if read is not None:
                    out[r] = out.get(r, 0) + level
                    cell.raw, cell.kind, cell.value, cell.period, cell.format_kind = read.raw, read.kind, read.value, read.period, read.format_kind
        return {r: indent for r, indent in out.items() if indent}

    def _few_levels(self, c: int, dotted: dict[int, int]) -> dict[int, int]:
        """{row: how far it is set in} of a column few of whose labels begin with dots ({row: their number}): the lines
        set in under a line are its own where the figures allow it, in more than half of the columns. Together they are no
        more than it is ("..Softwoods" and "..Hardwoods" under "Production, total"); or, where a line comes back to its
        place after them, one of them is no more than it is, as rates and overlapping amounts are ("..Main stem" and
        "..Ohio River system" under "Mississippi River system", which share their freight). "..Total supply" under
        "Imports" adds up the lines before it, "..$7,500 to $14,999" stands beside a "Less than $7,500" the printer left
        without dots, and "..Puerto Rico" after "Wyoming" ends the list of the states: none is part of the line over it.
        A column of nothing but zeros says nothing, and a heading holds no figure to ask."""
        placed = {r: dotted.get(r, 0) for r, line in self.rows.items() if min(line) == c}
        figures = {r: {at: abs(cell.value) for at, cell in self.rows[r].items() if at != c and cell.kind == V_NUMBER} for r in placed}
        over: list[int] = []                    # the lines the next one may stand under, each set further in than the one before it
        under: dict[int, list[int]] = {}        # a line -> the lines set in right under it
        for r, dots in placed.items():
            while over and placed[over[-1]] >= dots:
                over.pop()
            if over:
                under.setdefault(over[-1], []).append(r)
            over.append(r)
        out = dict(dotted)
        for head, lines in under.items():
            back = any(figures[r] and placed[r] <= placed[head] for r in placed if r > lines[-1])
            held = [(own, parts) for at, own in figures[head].items() if (parts := [figures[r][at] for r in lines if at in figures[r]]) and any((own, *parts))]
            allowed = sum(min(parts) <= own if back else sum(parts) <= own * (1 + _PARTS_OVER) for own, parts in held)
            if held and allowed * 2 <= len(held):
                out.update(dict.fromkeys(lines, out.get(head, 0)))
        return out

    def __init__(self, tab: TabPayload, typed: Mapping[str, str] | None = None, kept: Collection[tuple[int, int]] = (), summed: Mapping[tuple[int, int], tuple[int, int]] | None = None,
                 lists: Mapping[int, str] | None = None):
        self.tab = tab
        self.typed: Mapping[str, str] = typed or {}     # what the workbook's loading read text cells as (engine/program/dates.py)
        self.rows: dict[int, dict[int, Cell]] = {}
        formats, exceptions = tab.formats, tab.format_exceptions
        date1904 = tab.date1904
        shapes: dict[tuple[int, int], FormulaShape] = {}
        for at, text in sorted(tab.formulas.items()):
            shapes[at] = classify(text, *at)
        self.shapes = mark_runs(shapes, tab.formulas)
        for r, values in enumerate(tab.rows, 1):
            line = None
            for c, raw in enumerate(values, 1):
                if raw is None or raw == "":
                    continue
                fmt = exceptions.get((r, c), formats.get(c)) if isinstance(raw, (int, float)) else None
                cell = read_cell(r, c, raw, fmt, date1904, typed)
                if cell is None:
                    continue
                if (r, c) in tab.error_cells:
                    cell.kind = V_ERROR
                shape = self.shapes.get((r, c))
                if shape is not None:
                    cell.formula = tab.formulas[(r, c)]
                    cell.shape = shape.kind
                if line is None:
                    line = self.rows[r] = {}
                line[c] = cell
        self.commas = self._read_commas({c: mark.removeprefix(NUMBERS) for c, mark in (lists or {}).items() if mark.startswith(NUMBERS)})     # the columns that write their decimals after a comma, or their thousands parted by dots
        self._read_times()
        self._drop_leaders(typed)
        self.begins, self.moved = self._join_labels()
        self.indents: dict[int, int] = self._read_leading_dots(typed)     # row -> how far its first filled cell is indented, in characters
        # A line of rule characters is a spacer, decided before anything reads the lines: it names nothing, holds nothing, and its neighbours see a gap.
        self.rule_lines = frozenset(r for r, line in self.rows.items() if all(isinstance(cell.raw, str) and _RULE.match(clean(cell.raw)) for cell in line.values()))
        self.filled = sorted(r for r in self.rows if r not in self.rule_lines)
        self.letters = _letter_names(self.rows.get(1, {}))     # column -> the name an importer gave it, where the first line is the importer's
        self.last_row = max(self.rows, default=0)
        self.width = max((max(line) for line in self.rows.values()), default=0)
        # the lines that hold a cell of ``kept``: lines of the list, none of them a total whatever its figures add up to
        self.kept = frozenset(r for r, line in self.rows.items() if any((r, c) in kept for c in line)) if kept else frozenset()
        # the lines whose name says they stand for the lines beside them together: row -> the first and the last row of those lines
        self.summed: dict[int, tuple[int, int]] = {r: next(summed[(r, c)] for c in line if (r, c) in summed) for r, line in self.rows.items() if any((r, c) in summed for c in line)} if summed else {}
        # A merge's covered cells point at its top-left cell.
        self.spans: dict[tuple[int, int], tuple[int, int]] = {}
        self.wide_merge: dict[int, tuple[int, int]] = {}          # row -> (first column, last column) of its widest merge
        self.blocks: tuple | None = None     # line_facts._blocks's reading, until a cell is retyped
        for r1, c1, r2, c2 in tab.merges:
            if (r2 - r1 + 1) * (c2 - c1 + 1) <= 4096:
                for r in range(r1, r2 + 1):
                    for c in range(c1, c2 + 1):
                        self.spans[(r, c)] = (r1, c1)
            if c2 > c1 and (r1 not in self.wide_merge or c2 - c1 > self.wide_merge[r1][1] - self.wide_merge[r1][0]):
                self.wide_merge[r1] = (c1, c2)

    def _read_commas(self, said: Mapping[int, str]) -> frozenset[int]:
        """Reads the cells of each column that writes its decimals after a comma ("4,02", "12,41", "1.234,56", "1 234,50 €":
        values.decimals_after_comma) or its thousands parted by dots ("1.200": values.dotted_columns) as those numbers
        (comma_number), each still showing what the sheet wrote, and gives those
        columns: beside a unit ("2,10 kg", "1,5 Mio."), the figure is read with it (compiler._type_column). Before 2026-12-25
        a country's hundred fertility rates written "4,02" were two figures each, 4 and 2; and read of a table's lines alone,
        after their roles, a price list's closing "24,50" was one more price and no total (2026-12-26). ``said``: {column:
        what the workbook's loading read its whole numbers with a comma between them to be} (lists.NUMBERS): one number with
        its decimals (DECIMALS), or several or one thing, whose cells then stay the texts the sheet wrote."""
        columns: dict[int, list[Cell]] = {}
        for line in self.rows.values():
            for c, cell in line.items():
                if cell.kind == V_NUMBER or cell.kind == V_TEXT and isinstance(cell.raw, str):
                    columns.setdefault(c, []).append(cell)
        for cell in (cell for c, mark in said.items() if mark != DECIMALS for cell in columns.pop(c, ()) if cell.kind == V_NUMBER):
            cell.kind, cell.value, cell.format_kind = V_TEXT, clean(cell.raw if isinstance(cell.raw, str) else f"{cell.raw:.15g}"), F_GENERAL
        texts = {c: [cell.raw if isinstance(cell.raw, str) else f"{cell.raw:.15g}" for cell in cells] for c, cells in columns.items()
                 if any(isinstance(cell.raw, str) and ("," in cell.raw or "." in cell.raw) for cell in cells)}
        out = dotted_columns(texts).union(c for c, held in texts.items() if said.get(c) == DECIMALS or decimals_after_comma(held))
        for cell in (cell for c in out for cell in columns[c] if isinstance(cell.raw, str)):
            if (read := comma_number(cell.raw)) is not None:
                cell.kind, cell.value, cell.format_kind = V_NUMBER, read.value, F_PERCENT if read.percent else cell.format_kind
        return out

    def _read_times(self) -> None:
        """Each cell that holds a time and no day, read as the time it shows ("4:08", "27:30"), its raw text too. A sheet's
        program keeps a time as a part of a day, and a host hands it over as a number under a time format or as a moment
        of the day the program's count of days begins at ("1899-12-31T04:08:00.000"). Read as dates, a timesheet's
        clock-ins and its hours worked were one day of 1899 on every line: "on 20 February how many minutes were worked"
        was answered 1899-12-31, and "how many shifts came in under 4 hours" 74 of 74 (the generated sweep, 2026-12-25).

        A time on such a day is one, whatever else its column holds. Where half a column's days or more are the first of
        them and every other lies within a year of it, they all count from it: "1900-01-01T06:00" under it is 30 hours,
        and the day alone 0:00. The day alone is 0:00 on a line that holds such times too, where its column holds nothing
        but such days. A column where one time has seconds writes them in every time."""
        times: dict[int, list[tuple[Cell, float]]] = {}
        zeros: dict[int, list[Cell]] = {}
        for line in self.rows.values():
            for c, cell in line.items():
                if cell.kind == V_NUMBER:
                    if cell.format_kind in (F_TIME, F_DURATION) and cell.value >= 0:
                        moment = cell.format_kind == F_TIME and cell.value >= _DAYS_OF_A_LENGTH      # a day and its time, its time alone shown
                        times.setdefault(c, []).append((cell, (cell.value % 1 if moment else cell.value) * DAY_SECONDS))
                elif not isinstance(cell.raw, str):
                    continue
                elif cell.kind == V_DATE and cell.value in DAYS_ZERO:
                    zeros.setdefault(c, []).append(cell)
                elif cell.kind == V_TEXT and (shown := without_day_zero(cell.raw)) is not None:
                    cell.raw = cell.value = shown
        first: dict[int, int] = {}      # row -> the day its times count from

        def days(cell: Cell) -> int:
            return dt.date.fromisoformat(cell.period.start).toordinal()
        for c, cells in zeros.items():
            start = min((days(cell) for cell in cells if seconds_after_day(cell.raw)), default=None)
            if start is None:
                continue
            held = [cell for line in self.rows.values() if (cell := line.get(c)) is not None and cell.kind == V_DATE and cell.period.start is not None and isinstance(cell.raw, str)]
            if any(not start <= days(cell) < start + _DAYS_OF_A_LENGTH for cell in held) or sum(days(cell) == start for cell in held) * 2 < len(held):
                held = [cell for cell in cells if seconds_after_day(cell.raw)]
            times.setdefault(c, []).extend((cell, (days(cell) - start) * DAY_SECONDS + seconds_after_day(cell.raw)) for cell in held)
            first.update((cell.row, start) for cell in held)
        for c, cells in zeros.items():
            start = next((first[cell.row] for cell in cells if cell.row in first), None)
            if c not in times and start in map(days, cells) and max(map(days, cells)) <= start + 1 and sum(c in line and line[c].kind == V_DATE for line in self.rows.values()) == len(cells):
                times[c] = [(cell, (days(cell) - start) * DAY_SECONDS) for cell in cells]
        for cells in times.values():
            cells = [(cell, round(seconds) if abs(seconds - round(seconds)) < _MOMENT else round(seconds, 3)) for cell, seconds in cells]
            whole = any(seconds % 60 for _cell, seconds in cells)
            for cell, seconds in cells:
                cell.raw = cell.value = time_written(seconds, whole)
                cell.kind, cell.period, cell.format_kind = V_TEXT, None, F_DURATION if cell.format_kind == F_DURATION else F_TIME

    def without_letters(self) -> Grid:
        """The grid as the sheet holds it, without the importer's line over it (``letters``); itself where there is none."""
        if not self.letters:
            return self
        out = copy(self)
        out.rows = {r: line for r, line in self.rows.items() if r != 1}
        out.filled = [r for r in self.filled if r != 1]
        out.width = max((max(line) for line in out.rows.values()), default=0)
        out.blocks = None
        return out


def _letter_names(line: Mapping[int, Cell]) -> dict[int, str]:
    """{column: its name} of a line that says the letter of each column it fills and nothing else ("Column A | Column B"):
    what the importer writes over a sheet whose header line it did not find (web/public/lib/workbook-import.js), no line
    of the sheet. The letters are the sheet's: over cells that begin at column D the first is "Column D", and each stands
    as far from the next as its column does. Empty for any other line."""
    named = {c: _LETTER_NAME.fullmatch(str(cell.raw)) for c, cell in line.items()}
    if not all(named.values()) or len({column_number(name[1]) - c for c, name in named.items()}) != 1:
        return {}
    return {c: name[0] for c, name in named.items()}
