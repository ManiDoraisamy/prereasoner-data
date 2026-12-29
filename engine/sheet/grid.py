"""One tab's payload read into typed cells, with the formula shapes and merges a line reader needs. Each cell's kind comes from the one number parser and the one period parser."""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from copy import copy
from functools import lru_cache

from engine.sheet.formulas import FormulaShape, classify, column_number, mark_runs
from engine.sheet.lists import NUMBERS, numbers_apart
from engine.sheet.model import Cell
from engine.sheet.names import F_DATE, F_DURATION, F_GENERAL, F_PERCENT, F_TIME, P_DAY, V_BOOL, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.payload import TabPayload
from engine.sheet.values import (BY_COMMA, BY_POINT, COMMA, COMMA_PAIR, COMMA_THREE, COMMA_ZERO, DAY_SECONDS, DAYS_ZERO, LED_POINT, POINT, POINT_THREE, POINTED, SEVERAL_BY_COMMA,
                                 SEVERAL_BY_POINT, SEVERAL_SPACED, SPACED, aside_number, digits_kept, format_kind, is_error, is_marker, number_alone, parse_number, parse_period, period_of_serial,
                                 seconds_after_day, time_written, typed_period, unit_way, with_unit, without_day_zero, written_digits)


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


_DIGIT = re.compile(r"\d")
_PLAIN = re.compile(r"-?\d+(?:\.\d+)?")


@lru_cache(maxsize=131072)
def _read_text(text: str, typed: str | None = None) -> tuple:
    """(kind, value, period, format kind, way) of a text cell, as far as the cell alone says it. typed: the day or month
    (ISO text) the workbook's loading read this text as (engine/program/dates.py), parsed in the text's place; the cell
    keeps its own text. way: what the number in it says of how its column's are written (engine/sheet/values.py), None for
    most texts."""
    stripped = clean(text)
    if is_error(stripped):
        return (V_ERROR, stripped, None, F_GENERAL, None)
    if is_marker(stripped):
        return (V_MARKER, stripped, None, F_GENERAL, None)
    way = None
    if _DIGIT.search(stripped):
        reading, way = number_alone(stripped)
        reading = reading or aside_number(stripped)     # "41(11)", "38 (100)": a number and its bracketed aside
        way = way or unit_way(stripped)
        if reading is not None:
            return (V_NUMBER, reading.value, None, F_PERCENT if reading.percent else F_GENERAL, way)
    period = parse_period(stripped) if typed is None else typed_period(typed)
    if period is not None:
        return (V_DATE, period.start or stripped, period, F_DATE, None) if period.kind == P_DAY else (V_PERIOD, stripped, period, F_GENERAL, None)
    return (V_TEXT, stripped, None, F_GENERAL, way)


@lru_cache(maxsize=131072)
def _number_by(text: str, mark: str) -> tuple[float, str] | None:
    """(value, format kind) of a cell's text as the number it writes by one mark, or None."""
    reading = parse_number(text, mark) or aside_number(text, mark)
    return None if reading is None else (reading.value, F_PERCENT if reading.percent else F_GENERAL)


def read_cell(row: int, col: int, raw: object, number_format: str | None, date1904: bool, typed: Mapping[str, str] | None = None,
              ways: dict[int, dict[str, list[Cell]]] | None = None) -> Cell | None:
    """The typed cell, or None when the cell is blank. typed: text cells read as days or months when the workbook was
    loaded, by their text (engine/program/dates.py). ways: grid column -> what a cell says of how its column's numbers are
    written -> the cells that say it, this one added where it says anything."""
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
    kind, value, period, fmt, way = _read_text(text, typed.get(clean(text)) if typed else None)
    # "1.234" comes as text, since its column may write 1,234 so (engine/tables.py sheet_cell); until it does, it is a number like any other
    cell = Cell(row, col, value if way == POINT_THREE and _PLAIN.fullmatch(text.strip()) else raw, kind, value, period, fmt)
    if way is not None and ways is not None:
        ways.setdefault(col, {}).setdefault(way, []).append(cell)
    return cell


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


# What a column's text cells say of how its numbers are written (engine/sheet/values.py): the writings that show each mark,
# the writings a mark reads otherwise than the cell alone does, and, for each writing that is one number or several, the
# writing that is always several: where a column holds one of those, the other is several too.
_SHOW = {POINT: (BY_POINT,), COMMA: (BY_COMMA, COMMA_ZERO, POINTED)}
_READ_OTHERWISE = {POINT: (SPACED,), COMMA: (POINT_THREE, COMMA_THREE, COMMA_ZERO, COMMA_PAIR, SPACED, POINTED)}
_LISTED = {COMMA_ZERO: SEVERAL_BY_COMMA, COMMA_PAIR: SEVERAL_BY_COMMA, SPACED: SEVERAL_SPACED, POINTED: SEVERAL_BY_POINT, LED_POINT: SEVERAL_BY_POINT}
MARK_OPEN = (POINT_THREE, COMMA_PAIR, COMMA_THREE)     # what the workbook's other columns settle by their mark (read_alike)
_ASKED_TEXTS, _ASKED_BESIDE = 5, 3     # the cells a column left open is asked by: so many written the way that leaves it open, and of its other numbers
_SHOWN_LEAST = 20     # a column shows a mark where at least 1 in 20 of the cells the other one reads as thousands do: fewer are slips
_CODE_DIGITS = 6      # digits set apart by threes that are a code hold this many or more ("612 345 678")


class Grid:
    """A tab's filled cells by row, 1-based, each row's cells in column order.

    marks: grid column -> the mark that stands before its numbers' decimals (engine/sheet/values.py POINT or COMMA), where
    its cells show it, the workbook's other columns do (read_alike) or the caller says it. several: grid column -> what the
    caller says its whole numbers with a mark between them are, where that is no one number (lists.NUMBERS): each of its
    cells is the text the sheet writes. told: both, as another grid of these cells is told them. open: grid column -> (how its
    cells are written, some of its numbers as the sheet writes them, one written so first), where nothing says yet which
    number they write, or whether they write one."""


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
                read = read_cell(cell.row, cell.col, _without_leader(cell.raw.rstrip()), None, self.tab.date1904, typed, self._ways)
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

    def _text(self, cell: Cell) -> str:
        """A cell as its sheet writes it: a plain number written as text is held as the number it is (read_cell), one of a
        line whose label goes on in the next stands with it there (_join_labels)."""
        row = next((line for held, line in self.moved if held is cell), cell.row)
        raw = cell.raw if isinstance(cell.raw, str) else self.tab.rows[row - 1][cell.col - 1]
        return clean(raw) if isinstance(raw, str) else str(int(raw) if float(raw).is_integer() else raw)

    def _written(self, c: int, way: str) -> list[Cell]:
        """A column's cells written in one way, none where the column writes several numbers in a cell so (_LISTED)."""
        ways = self._ways[c]
        return ways.get(way, []) if _LISTED.get(way) not in ways else []

    def _like_codes(self, c: int, way: str) -> bool:
        """Whether a column's digits set apart by threes ("612 345 678", "12.345.678") may be codes: at least 4 in 5 of its
        numbers hold one count of digits, _CODE_DIGITS or more, and fewer than half end in 0, as telephone numbers do.
        Amounts differ in size, or carry a sign."""
        texts = [self._text(cell) for cell in (*self._written(c, way), *(self._written(c, POINT_THREE) if way == POINTED else ()), *self._written(c, COMMA_PAIR))]
        if any(text[0] in "-(\u2212\u2013" for text in texts):
            return False
        held = ["".join(character for character in text if character.isdigit()) for text in texts]
        held += [f"{abs(raw):.0f}" for row in self.tab.rows if len(row) >= c and isinstance(raw := row[c - 1], (int, float)) and not isinstance(raw, bool)]
        sizes = Counter(map(len, held))
        size, most = max(sizes.items(), key=lambda item: (item[1], item[0]))
        return size >= _CODE_DIGITS and most * 5 >= len(held) * 4 and sum(digits.endswith("0") for digits in held) * 2 < len(held)

    def _shown(self, c: int) -> str | None:
        """The mark a column's own cells show before their decimals, or None: the one more of them show, where at least 1
        in _SHOWN_LEAST of the cells the other mark reads as thousands do. A cell the sheet gives as a number with a
        fraction was written with a point. A text whose digits points set apart by threes shows the comma, a code aside; so
        does "980,50" beside "1.250", "1.234.567" or "1 234", one number each: no list of pairs holds those."""
        held = {way: len(self._written(c, way)) for way in self._ways[c]}
        apart = [way for way in (POINTED, SPACED) if held.get(way) and not self._like_codes(c, way)]
        commas = held.get(BY_COMMA, 0) + held.get(COMMA_ZERO, 0) + (held[POINTED] if POINTED in apart else 0)
        if apart or held.get(POINT_THREE):
            commas += held.get(COMMA_PAIR, 0)
        points = held.get(BY_POINT, 0)
        if commas or held.get(POINT_THREE) or held.get(COMMA_PAIR):
            points += sum(1 for r, line in self.rows.items() if (cell := line.get(c)) is not None and cell.kind == V_NUMBER and _fraction(self.tab.rows[r - 1][c - 1]))
        if commas > points and commas * _SHOWN_LEAST >= held.get(COMMA_THREE, 0):
            return COMMA
        return POINT if points > commas and points * _SHOWN_LEAST >= held.get(POINT_THREE, 0) else None

    def read_column(self, c: int, mark: str) -> None:
        """A column's text cells read as the numbers they write by one mark. A cell that writes none by it stays as it is, as
        "12,5 kg" does: its number is read with its column's unit (compiler._type_column). Of one whose whole numbers with a
        mark between them are several, or one thing they tell together (lists.NUMBERS), every cell is a text."""
        self.open.pop(c, None)
        if mark.startswith(NUMBERS):
            self.several[c] = mark
            for cell in (cell for line in self.rows.values() if (cell := line.get(c)) is not None and cell.kind == V_NUMBER):
                text = self._text(cell)
                cell.raw, cell.kind, cell.value, cell.period, cell.format_kind = text, V_TEXT, text, None, F_GENERAL
            return
        self.marks[c] = mark
        for way in _READ_OTHERWISE[mark]:
            for cell in self._written(c, way):
                read = _number_by(text := self._text(cell), mark)
                if read is not None:
                    cell.raw, cell.kind, cell.value, cell.period, cell.format_kind = text, V_NUMBER, read[0], None, read[1]

    def _leave_open(self, c: int) -> None:
        """What no cell of a column settles: which number "1.234" or "12,5" writes, whether "612 345 678" is one, whether
        "Rs. 12.50" is an amount. Asked of a column mostly of numbers alone. Digits set apart by threes that do not look
        like codes are numbers by either mark, and a "1,1024" among many written "16,416" is a slip (_SHOWN_LEAST)."""
        apart = self._written(c, SPACED)
        if apart and not self._like_codes(c, SPACED):
            self.read_column(c, POINT)
            del self.marks[c]
            apart = []
        left = [(way, cells) for way in (POINT_THREE, COMMA_PAIR, SPACED, POINTED, LED_POINT, COMMA_THREE) if (cells := apart if way == SPACED else self._written(c, way))
                and (way != COMMA_PAIR or len(cells) * _SHOWN_LEAST >= len(self._written(c, COMMA_THREE)))]
        if left and self.holds_numbers(c, {id(cell) for _, cells in left for cell in cells}):
            way, cells = left[0]
            written = {id(cell) for cell in cells}
            others = (cell for line in self.rows.values() if (cell := line.get(c)) is not None and id(cell) not in written and _writes_a_number(cell))
            self.open[c] = (way, (*_first(map(self._text, cells), _ASKED_TEXTS), *_first(map(self._text, others), _ASKED_BESIDE)))

    def holds_numbers(self, c: int, may_be: Iterable[int] = ()) -> bool:
        """Whether at least half of a column's filled cells are numbers, write one with its unit, or may be one (their ids)."""
        cells = [cell for line in self.rows.values() if (cell := line.get(c)) is not None and cell.kind not in (V_ERROR, V_MARKER)]
        return sum(id(cell) in may_be or _writes_a_number(cell) for cell in cells) * 2 >= len(cells)

    @property
    def told(self) -> dict[int, str]:
        return {**self.marks, **self.several}

    def marks_shown(self) -> set[str]:
        """The marks the tab's columns of numbers show in their texts. One whose cells leave open whether they hold one number
        or several (lists.numbers_apart) shows none: "103,104,105" may be three rooms."""
        return {mark for c, mark in self.marks.items() if any(self._written(c, way) for way in _SHOW[mark]) and self.holds_numbers(c)
                and numbers_apart(self._text(cell) for line in self.rows.values() if (cell := line.get(c)) is not None and cell.kind in (V_NUMBER, V_TEXT)) is None}

    def amounts(self, c: int) -> bool:
        """Whether nothing leaves open that a column's numbers are amounts: what is open of it, if anything, is their mark
        alone, never whether they are numbers at all."""
        return c not in self.open or self.open[c][0] in MARK_OPEN

    def __init__(self, tab: TabPayload, typed: Mapping[str, str] | None = None, kept: Collection[tuple[int, int]] = (), marks: Mapping[int, str] | None = None,
                 summed: Mapping[tuple[int, int], tuple[int, int]] | None = None):
        self.tab = tab
        self.typed: Mapping[str, str] = typed or {}     # what the workbook's loading read text cells as (engine/program/dates.py)
        self.rows: dict[int, dict[int, Cell]] = {}
        self.moved: list[tuple[Cell, int]] = []
        self.marks: dict[int, str] = {}
        self.several: dict[int, str] = {}
        self.open: dict[int, tuple[str, tuple[str, ...]]] = {}
        self._ways: dict[int, dict[str, list[Cell]]] = {}     # what each column's text cells say of its numbers (read_cell)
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
                cell = read_cell(r, c, raw, fmt, date1904, typed, self._ways)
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
        for c, said, first, last in tab.beside:
            for r in range(first, min(last, len(tab.rows)) + 1):
                cell = self.rows.get(r, {}).get(c)
                if cell is not None and cell.kind == V_NUMBER and not isinstance(cell.raw, str):
                    cell.beside = said
        self._read_times()
        self._drop_leaders(typed)
        said = marks or {}
        for c in dict.fromkeys((*self._ways, *(c for c, mark in said.items() if mark.startswith(NUMBERS)))):     # before anything asks which cells are figures
            mark = said.get(c) or self._shown(c)
            if mark is None:
                self._leave_open(c)
            else:
                self.read_column(c, mark)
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


def _writes_a_number(cell: Cell) -> bool:
    """Whether a cell is a number, or writes one with its unit."""
    return cell.kind == V_NUMBER or cell.kind == V_TEXT and with_unit(str(cell.value))


def _first(texts: Iterable[str], most: int) -> list[str]:
    """The first different texts, at most ``most``."""
    held: dict[str, None] = {}
    for text in texts:
        held.setdefault(text)
        if len(held) == most:
            break
    return list(held)


def _pairs_ascend(texts: Iterable[str]) -> bool:
    """Whether every pair of numbers the texts write with a comma between ascends, as the ends of a range or the sizes a shoe
    comes in do ("38,40", "39,41", "42")."""
    pairs = [written_digits(text).split(COMMA) for text in texts if COMMA in text]
    return all(len(pair) == 2 and pair[0].isdigit() and pair[1].isdigit() and int(pair[0]) < int(pair[1]) for pair in pairs)


def as_read(way: str | None, mark: str) -> bool:
    """Whether a column's cells written one way (Grid.open; None: a column of which nothing is open) are read by the mark as
    they stand: "1.234" and "1,234" are read by the point until their column shows the comma."""
    return mark == POINT and way in (POINT_THREE, None)


def _fraction(raw: object) -> bool:
    """Whether the sheet gives a cell as a number with a fraction: written with a point, or no text at all."""
    return isinstance(raw, float) and not raw.is_integer()


def read_alike(grids: list[Grid]) -> list[Grid]:
    """The columns whose own cells leave open which number "1.234", "12,5" or "1,234" writes, read as the workbook's other
    columns write theirs: by the comma where the texts that show a mark all show that one and no number comes with a
    fraction, which a point wrote; as they stand where all show the point. What is left open is asked
    (engine/program/answer.py), but for "1,234" alone: thousands, unless the workbook shows the comma. Whether "612 345
    678" or "Sec. 4.12" is a number at all, no other column says; nor whether pairs that all ascend ("38,40", "39,41") are
    sizes or numbers with decimals. A tab with a column so read has its cells read again, since what else its lines say
    goes by which of them are figures (Grid._join_labels, _few_levels)."""
    if not any(grid.open for grid in grids):
        return grids
    shown = set().union(*(grid.marks_shown() for grid in grids))
    by_comma = shown == {COMMA} and not any(_fraction(raw) for grid in grids for row in grid.tab.rows for raw in row)
    out = []
    for grid in grids:
        alike = [c for c, (way, texts) in grid.open.items() if way in MARK_OPEN and by_comma and not (way == COMMA_PAIR and _pairs_ascend(texts))]
        if alike:
            grid = Grid(grid.tab, grid.typed, {(r, c) for r in grid.kept for c in grid.rows[r]}, {**grid.told, **dict.fromkeys(alike, COMMA)}, {(r, c): run for r, run in grid.summed.items() for c in grid.rows[r]})
        for c, (way, _texts) in list(grid.open.items()):
            if way == COMMA_THREE or way in MARK_OPEN and shown == {POINT}:
                del grid.open[c]
        out.append(grid)
    return out
