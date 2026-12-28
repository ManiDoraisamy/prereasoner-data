"""What a catalog table can be asked about, computed once per table: its conditions (atoms) and the lines each keeps, and a word index over names, values, labels and bands.

An atom is one possible condition with the coordinates that score it. A cell value, a printed label and a band are atoms from the sheet alone; a contained phrase, a period and a stated number come from a reading's coordinates at question time (decoder.py). Lines kept are
Python integers used as bitmasks, so "these two conditions sit together on a line" is one AND.
"""
from __future__ import annotations

import bisect
import math
import operator
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property, reduce

import numpy as np

from engine.program.catalog import Catalog, CatalogTable, as_stored
from engine.program.language import SECTION, SUMMED_IN, Agg, Between, Calc, Check, Col, Compare, CompareLength, CompareLine, CompareOwn, Condition, LineOrder, Contains, Either, Equals, InPeriod, InPeriods, InYears, InSection, IsBlank, IsNumber, OnLine, OneOf, PercentOf, RowArithmetic, Size, Stated, addresses_printed, condition_coordinates
from engine.program.language import Both
from engine.program.language import PeriodSpan, in_year
from engine.program.language import SUM_PLACES, Across, CompareEach, CompareFigure, CompareTogether, LineAmount, measure_columns, part_of_itself
from engine.program.names import AMOUNT_PLUS, AMOUNT_SHARE, AVG, ENDS, EQ, GE, GT, LE, LT, MINUS, NE, OVER, PLUS, STARTS
from engine.program.names import ITEMS
from engine.program.semantics import CURRENCY_CODES, fold, item_mark, items_listed, lists_item, part_sought
from engine.program.spelling import SHORTEST, edits_allowed, near_spellings
from engine.sheet.compiler import PART_MARK
from engine.sheet.values import parse_number
from engine.sheet.names import AXIS_FLAG, AXIS_TOTALLED, F_DATE, F_PERCENT, PEER, RECORD, ROW_TOTAL, V_NUMBER, V_TEXT

# A low-cardinality number column's values are values too, up to this many (design/program_language.txt, section 3).
NUMBER_VALUES = 30
WORD = re.compile(r"[^\W_]+")       # a word of any script: letters and digits, case folded before
_LINE_GROUP = -2
_SECTION_GROUP = -3


def question_words(question: str) -> list[str]:
    """A question's words, whose one- to three-word phrases the stock reading encodes (engine/program/stock.py)."""
    return WORD.findall(question.casefold())


def words_of(text: str) -> tuple[str, ...]:
    """A text's words, in any script: folded, letters and digits. No language's word endings are cut; a near spelling reads through spelled_as."""
    return tuple(WORD.findall(fold(text)))

WORDS_FOR_NONE = 8         # a number column's different texts in place of a number, at most


@dataclass(frozen=True, slots=True)
class Atom:
    """One possible condition. group says which conditions cannot combine: two on one column, or two on a line's label, keep the policy's distinct-column rule. run: of a run of a column's values (Decoder run_atoms), which is scored as the value it is read from, the values the question names it is read from, each way it can be; empty of any other condition."""
    condition: Condition
    group: int
    names: tuple[str, ...]
    run: tuple[frozenset[str], ...] = ()


class _LazyArrays(dict):
    """Each column's numbers as an array with NaN for a blank, built when first read."""

    def __init__(self, numbers):
        super().__init__()
        self.numbers = numbers

    def __reduce__(self):
        return type(self), (self.numbers,)     # stored with the numbers alone: a stored workbook takes no array

    def __missing__(self, position: int) -> np.ndarray:
        self[position] = np.array([np.nan if number is None else number for number in self.numbers[position]], dtype=float)
        return self[position]


COMPARE_ARRAYS = {EQ: np.equal, GE: np.greater_equal, GT: np.greater, LE: np.less_equal, LT: np.less, NE: np.not_equal}


def _as_mask(flags: np.ndarray) -> int:
    return int.from_bytes(np.packbits(flags, bitorder="little").tobytes(), "little")


def bitmask(indices: list[int], size: int) -> int:
    bits = bytearray(size // 8 + 1)
    for i in indices:
        bits[i >> 3] |= 1 << (i & 7)
    return int.from_bytes(bits, "little")


def index_of(table: CatalogTable) -> "TableIndex":
    """A catalog table's one index, built when first read and kept with it; a table shown by its tabs' own names
    (CatalogTable.titled) reads the index of the table it shows, whose lines are its own."""
    table = table.of or table
    held = table.__dict__.get("index")
    if held is None:
        held = table.__dict__["index"] = TableIndex(table)
    return held


def names_its_lines(column: Col, catalog: Catalog) -> bool:
    """Does a column name each line of its table (TableIndex.names_lines): the ticket of a list of tickets?"""
    return column.position >= 0 and index_of(catalog.table(column.table)).names_lines(column.position)


SAID_ONCE = 0.9       # a number says something of the thing a line names where this share of the things on several lines hold one (said_again)
SAID_ODDS = 1000      # ... and so many repeats would come by chance less than once in this many
_RUN_OF_CODES = re.compile(r"\d+\s*[-–—]\s*\d+$")     # a cell that writes several codes as their first and their last ("31-33", "44-45")
NAMES_LINES = 0.9     # a column names its table's lines where this share of them hold a text of their own (names_lines)
LABEL_FIGURES = 5     # a text column's figures are names of its own only where fewer than one filled cell in five holds one


QUOTIENT_DIGITS = 4.0  # digits the lines' figures agree in beyond what it takes to tell a pair of columns from every other (TableIndex.quotients)
QUOTIENT_TRIED = 8       # the lines a pair of columns is first tried on, those of the most digits
QUOTIENT_LOOKED = 200  # cells read for how many decimals a column writes
SHARED_LINES = 0.95    # of the lines that hold the three figures


def _places_written(text: str) -> int:
    """How many decimals a cell writes: "20.4%" one."""
    text = text.rstrip("% ")
    return len(text) - max(text.rfind("."), text.rfind(",")) - 1 if "." in text or "," in text else 0


class TableIndex:
    """The atoms and word index of one catalog table."""

    def __init__(self, table: CatalogTable):
        self.table = table
        self._masks: dict[Condition, int] = {}
        self._lengths: dict[tuple[int, bool], np.ndarray] = {}
        self._filled: dict[int, int] = {}
        self._lone_groups: dict[tuple[int, int], bool] = {}
        self._said_again: dict[tuple[tuple[int, ...], int], bool] = {}
        self._listed_values: dict[int, frozenset[str]] = {}
        self._item_marks: dict[tuple[int, str], str | None] = {}
        self._item_lines: dict[int, dict[str, list[int]]] = {}

    def __getstate__(self) -> dict:
        return {**as_stored(self.__dict__), "_lengths": {}}     # arrays, which a stored workbook does not take

    def period_held(self, condition: InPeriod) -> PeriodSpan | None:
        """The dated stretch a period stands for on this sheet: a dated one as it is, a month of any year the one of the only
        year whose days of it the column holds. None where those are of several years, or of none."""
        if condition.span.start is not None:
            return condition.span
        months, first = condition.span.months, condition.span.month
        years = {int(day[:4]) - (int(day[5:7]) < first) for day in self.table.days[condition.column.position] if day is not None and int(day[5:7]) in months}     # a run over the new year, by the year it begins in
        return in_year(condition.span, next(iter(years))) if len(years) == 1 else None

    def groups_of_one(self, position: int, mask: int) -> bool:
        """Whether no value of a column, or no section (position SECTION), stands on two of the lines a mask keeps:
        grouped by it, every group is one line."""
        key = (position, mask)
        if key not in self._lone_groups:
            folds = self.table.section_folds if position == SECTION else self.table.folds[position]
            lone = 0 < mask.bit_count() <= len(set(folds)) + 1     # more lines than values: some value holds two
            rest, seen = mask, set()
            while lone and rest:
                low = rest & -rest
                value = folds[low.bit_length() - 1]
                lone = value not in seen
                seen.add(value)
                rest ^= low
            self._lone_groups[key] = lone
        return self._lone_groups[key]

    def said_again(self, columns: tuple[int, ...], measure: int) -> bool:
        """Whether a number column says something of the thing the columns' cells name, written again on each of its
        lines, and nothing of the line: a product's unit price on every order of it, an employee's hourly rate on every
        week. Of the things that stand on two data lines or more, SAID_ONCE hold one number each, and so many repeats
        would come by chance less than once in SAID_ODDS (that two lines of the table hold one number, once for each
        repeat): three nations with 1 and 1, 2 and 2, 1 and 1 medals show no such habit, six products over 43 orders do."""
        key = (tuple(sorted(columns)), measure)
        if key not in self._said_again:
            folds, numbers = [self.table.folds[position] for position in key[0]], self.table.numbers[measure]
            things: dict[tuple, list[float]] = {}
            for i, data in enumerate(self.table.is_data):
                if data and numbers[i] is not None and None not in (named := tuple(held[i] for held in folds)):
                    things.setdefault(named, []).append(numbers[i])
            several = [held for held in things.values() if len(held) >= 2]
            repeats = sum(len(held) - 1 for held in several if len(set(held)) == 1)
            lines = sum(map(len, things.values()))
            alike = sum(count * count for count in Counter(number for held in things.values() for number in held).values()) / (lines * lines) if lines else 1.0
            self._said_again[key] = (len(several) >= 2 and sum(len(set(held)) == 1 for held in several) >= SAID_ONCE * len(several)
                                     and repeats * math.log(alike) <= -math.log(SAID_ODDS))
        return self._said_again[key]

    @cached_property
    def value_lines(self) -> dict[int, dict[str, list[int]]]:
        """Per column, fold -> the lines holding it. A cell read as a month in its heading's year is no value
        (CatalogTable.month_cells): the period questions read it. Every column's lists hold the table's one object for
        each line number: counted per column, they held an object a cell (4.8 million for DataBench test's
        068_WorldBank_Awards, 2026-12-21)."""
        out: dict[int, dict[str, list[int]]] = {}
        months = self.table.month_cells
        numbers = list(range(max((len(folds) for folds in self.table.folds), default=0)))
        for position, folds in enumerate(self.table.folds):
            lines: dict[str, list[int]] = {}
            for i, folded in enumerate(folds):
                if folded is not None and (position, i) not in months:
                    lines.setdefault(folded, []).append(numbers[i])
            out[position] = lines
        return out

    @cached_property
    def calendars(self) -> frozenset[str]:
        """The twelve months every day of some column of days lies in, so that a month written alone is one of them: the
        one year they are ("2024"), or the first of them where they run over the new year ("2023-09": a season's matches,
        a school year's fees, whose "before December" was asked by nothing, 2026-12-25). A column the file types as dates,
        or one most of whose filled cells write a day (a word among them, "pending")."""
        out: set[str] = set()
        for position, days in enumerate(self.table.days):
            held = [day for day in days if day]
            written = self.table.columns[position].kind != V_NUMBER and len(held) * 2 > sum(cell is not None for cell in self.table.folds[position])
            if held and (written or self.table.is_date_column(position)):
                first, last = min(held), max(held)
                if first[:4] == last[:4]:
                    out.add(first[:4])
                elif (int(last[:4]) - int(first[:4])) * 12 + int(last[5:7]) - int(first[5:7]) < 12:
                    out.add(first[:7])
        return frozenset(out)

    @cached_property
    def year_spans(self) -> tuple[tuple[str, str], ...]:
        """The first and the last year each date column's days lie in, as they are written ("1790", "1795")."""
        years = [{day[:4] for day in self.table.days[position] if day} for position in self.date_columns]
        return tuple((min(held), max(held)) for held in years if held)

    @cached_property
    def bare_years(self) -> frozenset[int]:
        """The columns holding a day some of whose cells write a year alone, every figure of theirs a whole year (1600 to 2199)."""
        held = set()
        for position, days in enumerate(self.table.days):
            if any(days):
                figures = self.number_arrays[position]
                figures = figures[~np.isnan(figures)]
                if figures.size and bool(np.all((figures >= 1600) & (figures <= 2199) & (figures == np.floor(figures)))):
                    held.add(position)
        return frozenset(held)

    def listed_values(self, position: int) -> frozenset[str]:
        """The values of a column that a longer cell of it lists as an item ("python" of "python, r"). Read once a column:
        a question can name one of thousands of its values."""
        if position not in self._listed_values:
            cells = self.value_lines.get(position, {})
            self._listed_values[position] = frozenset(item for cell in cells for item in items_listed(cell) if item in cells and item != cell)
        return self._listed_values[position]

    def item_lines(self, position: int) -> dict[str, list[int]]:
        """{folded item: the lines whose cell lists it} of a column of lists (CatalogTable.items)."""
        if position not in self._item_lines:
            held: dict[str, list[int]] = {}
            for i, items in enumerate(self.table.items(position)):
                for item in dict.fromkeys(map(fold, items or ())):
                    held.setdefault(item, []).append(i)
            self._item_lines[position] = held
        return self._item_lines[position]

    def item_mark(self, position: int, text: str) -> str | None:
        """The mark by which a column lists a folded text as an item of its cells, or None: a column of lists lists each
        of its items by the column's own mark (CatalogTable.list_forms), with a "(" where a bracket may follow it, and an
        item a word joins to the others in some cell ("..., and Cy Fox") by none; any other text by what the cells
        holding its rarest word (value_words) show (semantics.item_mark), each text of a column read once."""
        key = (position, text)
        form = self.table.list_forms.get(position)
        if form is not None and key not in self._item_marks and text in self.item_lines(position):
            mark = form.mark + ("(" if form.bare else "")
            by_mark = not form.joint or all(lists_item(fold(self.table.texts[position][i]), text, mark) for i in self.item_lines(position)[text])
            self._item_marks[key] = mark if by_mark else None
        if key not in self._item_marks:
            held = () if text in self.value_lines.get(position, ()) and text not in self.listed_values(position) else min((self.value_words.get(word, ()) for word in words_of(text)), key=len, default=())
            self._item_marks[key] = item_mark(text, [cell for at, cell in held if at == position])
        return self._item_marks[key]

    @cached_property
    def figure_columns(self) -> tuple[int, ...]:
        """The columns holding a figure, a text column's among them."""
        return tuple(position for position, numbers in enumerate(self.table.numbers) if any(number is not None for number in numbers))

    def names_each(self, position: int, kept: int) -> bool:
        """Does a column name each of the lines of a mask, nearly each a thing of its own: the states of one year of a table
        of years and states?"""
        said = self._named_each.get((position, kept))
        if said is None:
            held = [folded for i, folded in enumerate(self.table.folds[position]) if kept >> i & 1 and folded is not None]
            said = self._named_each[(position, kept)] = len(held) >= 3 and len(set(held)) >= NAMES_LINES * len(held)
        return said

    @cached_property
    def _named_each(self) -> dict[tuple[int, int], bool]:
        return {}

    def names_lines(self, position: int) -> bool:
        """Does a column name the table's lines, nearly each a thing of its own (the states of a list of states)?"""
        held = [folded for folded, data in zip(self.table.folds[position], self.table.is_data) if data and folded is not None]
        return len(held) >= 3 and len(set(held)) >= NAMES_LINES * len(held)

    @cached_property
    def number_columns(self) -> tuple[int, ...]:
        """The columns whose figures are numbers: a measure, a bound or a side of a comparison. Not a column the sheet
        types as text (its texts at least half of its cells, engine/sheet/compiler.py _type_column) holding more kinds
        of text than figures, whose figures are among its names or labels, a track named "2084": read as numbers,
        "how many characters long is the longest name" was the highest name, 2,084, likely correct, where 274 is right
        (DataBench train 045_Predict, 22 figures among 20,999 names), and "how many names are used by only one track"
        the names equal to 1. A column of figures whose missing ones the sheet writes as a few codes keeps them: "ND"
        and "IN" beside the 205 figures of PM10 (fresh dev FD-0183, "which three statistical areas recorded the highest
        24-hour PM10 concentrations", right only so), and one figure beside its "suppressed" cells. A column of times
        keeps their seconds (CatalogTable.durations)."""
        table = self.table
        out = []
        for position in self.figure_columns:
            if table.columns[position].kind == V_TEXT and position not in table.durations:
                numbers = table.numbers[position]
                texts = {folded for folded, number in zip(table.folds[position], numbers) if number is None and folded is not None}
                figures = sum(number is not None for number in numbers)
                filled = sum(folded is not None for folded in table.folds[position])
                if len(texts) > figures and figures * LABEL_FIGURES < filled:
                    continue
            out.append(position)
        return tuple(out)

    @cached_property
    def money_of(self) -> dict[int, int]:
        """{a conversion's position -> the money column it reads in another currency}: the column the request's links add
        as "amount → GBP" (engine/program/connected.py Conversion), named by its money column's name and the target,
        which is its unit. The two hold one money in two currencies, so no figure takes both: their sum, difference or
        ratio line by line, or a peer set holding both, reads one amount twice ("the total of amount plus amount → GBP",
        1,620 for the 810 of the GBP orders in Europe, the Chrome gate's existing conversation, 2026-12-11)."""
        columns = self.table.columns
        numbers = set(self.number_columns)
        own: dict[str, list[int]] = {}
        for column in columns:
            if column.col >= 0 and column.position in numbers:
                own.setdefault(column.name, []).append(column.position)
        out = {}
        for column in columns:
            if column.col < 0 and column.unit and len(column.path) == 2 and column.path[1] == column.unit and len(own.get(column.path[0], ())) == 1:
                out[column.position] = own[column.path[0]][0]
        return out

    def one_money(self, positions) -> bool:
        """Whether two of these columns hold one money: a money column and its conversion (money_of)."""
        held = [self.money_of.get(position, position) for position in positions]
        return len(set(held)) < len(held)

    @cached_property
    def year_columns(self) -> tuple[int, ...]:
        """Number columns of plain year numbers: at least two figures, every one a whole number 1000 to 2999. They hold
        no day a period could test, so a period of whole years tests their numbers (InYears). A time is no year, though
        "33:20" is 2,000 seconds."""
        out = []
        for position in self.number_columns:
            if position in self.date_columns or position in self.table.durations:
                continue
            figures = [number for number in self.table.numbers[position] if number is not None]
            if len(figures) >= 2 and all(float(number).is_integer() and 1000 <= number <= 2999 for number in figures):
                out.append(position)
        return tuple(out)

    @cached_property
    def running_columns(self) -> frozenset[int]:
        """Number columns that number their lines: whole numbers, no two alike, that run on from one another with fewer
        gaps than numbers ("Order No" 10248, 10249, 10251). Such a number says which line, never how much."""
        out = set()
        for position in self.number_columns:
            figures = [number for number in self.table.numbers[position] if number is not None]
            if len(figures) >= 3 and len(set(figures)) == len(figures) and all(float(number).is_integer() for number in figures) and max(figures) - min(figures) < 2 * len(figures):
                out.add(position)
        return frozenset(out)

    @cached_property
    def few_numbers(self) -> dict[int, list[float]]:
        """Number columns holding at most NUMBER_VALUES distinct numbers (a year, a rating, a count of acts), each with
        its numbers in order: their values are conditions ("cars from 2020") and words a question names."""
        out = {}
        for position, column in enumerate(self.table.columns):
            if column.kind == V_NUMBER:
                numbers = sorted({number for number in self.table.numbers[position] if number is not None})
                if len(numbers) <= NUMBER_VALUES:
                    out[position] = numbers
        return out

    @cached_property
    def quantity_columns(self) -> frozenset[int]:
        """Number columns the sheet writes with a unit ("12 months"): at least 4 in 5 of their texts are not plain numbers.
        Their texts are values a question names too ("products that give 12 months")."""
        out = set()
        for position in self.number_columns:
            texts = [text for text in self.table.texts[position] if text is not None]
            if texts and sum(parse_number(text) is None for text in texts) * 5 >= len(texts) * 4:
                out.add(position)
        return frozenset(out)

    @cached_property
    def currency_column(self) -> int | None:
        """The first text column whose every filled cell is an ISO 4217 code, holding at least two: it names the currency
        of its line's amounts, and a figure over lines in different currencies is given per currency. Only the sheet
        states that: a currency the knowledgebase holds of a place a cell names (CatalogTable.knowledgebase: "Loc → country
        → currency") is that country's, not its line's. Read as the line's, it gave a roster's average salary and an order
        export's average total per currency where the sheets hold one (messy, served at 66348847: 109 -> 105 right)."""
        for position in self.text_columns:
            if position in self.table.knowledgebase:
                continue
            codes = set(self.value_lines.get(position, {}))
            if len(codes) >= 2 and codes <= CURRENCY_CODES:
                return position
        return None

    @cached_property
    def rate_columns(self) -> frozenset[int]:
        """Number columns that can be read as a percent rate: every filled figure within 0 to 100, at least one above 0
        and at least one not a whole number or at most 30, so a column of years or large counts is no rate. The rate's
        meaning is the reading's to choose: the decoder offers a measure times it as it is and as a percent."""
        out = set()
        joined = {position for figures in self.table.joined.values() for position in figures}     # the goals of "3–1", no rate
        for position in self.number_columns:
            figures = [number for number in self.table.numbers[position] if number is not None]
            if (position not in joined and figures and all(0 <= number <= 100 for number in figures) and any(number > 0 for number in figures)
                    and any(not float(number).is_integer() or number <= 30 for number in figures)):
                out.add(position)
        return frozenset(out)

    @property
    def a_hundredfold(self) -> frozenset[int]:
        """Of the quotients, those the cells write a hundredfold: 75.0 of 90 in 120."""
        return self._quotients[1]

    def shows_percent(self, measure) -> bool:
        """Whether a quotient column (``quotients``) is read in percent: its cells are written so, or in points of a hundred."""
        held = getattr(measure, "held", None)
        return held is not None and (held.position in self.a_hundredfold or self.table.columns[held.position].format_kind == F_PERCENT)

    @property
    def quotients(self) -> dict[int, RowArithmetic]:
        """The number columns whose every figure is one column's over another's on its line, as the cells write it: a
        conversion rate the conversions over the visits, a pass rate, a margin the profit over the revenue, or the
        revenue less the cost over it where no column holds the profit, a change since last year. {its position: the one
        over the other}. Over several lines together such a figure is the total of the one over the total of the other,
        and the average of the lines' own is another: of a desk's teams "which has the best same-day solve rate" had its
        average of percentages alone to answer by, and "which channel converts best" was the channel of one small
        campaign (made-up sheets, 2026-12-27).

        The arithmetic says so and no name: at least nineteen of twenty lines that hold all three agree within half the
        last digit the column writes, and their digits together are QUOTIENT_DIGITS more than it takes to tell one pair of
        columns from every other. Not where a figure above one, written in no percent, is the exact product's side on every
        line: the price that times the units sold makes the takings is no quotient of theirs, and not where one
        figure in place of the other does as well: the shares of one whole add up, and a price index of 97.0 is what 104.2
        two years later is more than 3.1 over the 104.2 only as both indexes stand near a hundred on every line. Nor is it
        one of a percentage. Of two columns that each read as the quotient of the other, small counts beside a rate, the one
        that writes more decimals is it, or the one further right."""
        return self._quotients[0]

    @cached_property
    def _quotients(self) -> tuple[dict[int, RowArithmetic], frozenset[int]]:
        positions = [position for position in self.number_columns if position not in self.year_columns]
        size = len(self.table.lines)
        if size < 3 or len(positions) < 3:
            return {}, frozenset()
        held = np.array([self.number_arrays[position] for position in positions])
        filled = np.isfinite(held)
        parts = np.array([self.table.columns[position].unit != "%" and self.table.columns[position].format_kind != F_PERCENT for position in positions])
        out: dict[int, RowArithmetic] = {}
        written_to: dict[int, tuple[int, int]] = {}
        in_points: set[int] = set()
        for at, position in enumerate(positions):
            own, lines = held[at], np.flatnonzero(filled[at] & (held[at] != 0))
            if len(lines) < 3 or len(np.unique(own[lines])) < 3:
                continue
            written = [str(self.table.written[position][i]).strip() for i in lines[:QUOTIENT_LOOKED]]
            places = max(_places_written(text) for text in written)
            percent = any("%" in text for text in written)
            for whole in (1.0,) if percent else (1.0, 100.0):
                share = own / whole
                half = 0.51 * 10.0 ** -(places + (2 if whole == 100.0 or percent else 0)) + 1e-12
                found = self._quotient(at, share, half, held, filled, parts, lines, changes=whole == 100.0 or percent or self.own_scale(position) == 1,
                                       priced=not percent and self.table.columns[position].unit != "%")
                if found is not None:
                    of, form, by = found
                    one, other = Col(self.table.id, positions[of]), Col(self.table.id, positions[by])
                    left = one if form == 0 else RowArithmetic(one, MINUS, other) if form > 0 else RowArithmetic(other, MINUS, one)
                    out[position] = RowArithmetic(left, OVER, other, held=Col(self.table.id, position))
                    written_to[position] = (places + (2 if percent else 0), position)
                    if whole == 100.0:
                        in_points.add(position)
                    break
        out = {position: measure for position, measure in out.items()
               if not ((other := measure.right.position) in out and out[other].right.position == position and written_to[other] > written_to[position])}
        return out, frozenset(in_points & set(out))

    def _quotient(self, at: int, share: np.ndarray, half: float, held: np.ndarray, filled: np.ndarray, parts: np.ndarray, lines: np.ndarray, changes: bool, priced: bool) -> tuple[int, int, int] | None:
        """The columns (by their row in ``held``) a column's shares are one over the other of: (the one, 0, the other),
        (the one, 1, the other) where they are what the one is more than the other over the other, and (the one, -1, the
        other) where they are what it is less, of a column that can hold a change (``changes``): an index of 95.2 is none.
        A column that can hold a price (``priced``: one not written in percent) is none that times another makes the third.
        Both are among ``parts``, the columns that hold no percentages.
        The pair most lines speak for, the nearest to the column of as many."""
        told = lines[np.argsort(-np.abs(share[lines]), kind="stable")]     # the line whose figure has the most digits first
        first, best = told[0], None
        line = held[:, first]
        order = np.argsort(line, kind="stable")
        ranked = line[order]
        needed = QUOTIENT_DIGITS + 2 * math.log10(len(held))
        for form, factor in ((0, share), *(((1, 1.0 + share), (-1, 1.0 - share)) if changes else ())):
            low, high = (np.where(filled[:, first], line * factor[first] + side * half * np.abs(line), np.nan) for side in (-1, 1))
            starts, ends = np.searchsorted(ranked, low, "left"), np.searchsorted(ranked, high, "right")
            for of, by in self._that_agree(starts, np.where(filled[:, first] & parts & (line != 0), ends - starts, 0), order, held, filled, factor, half, told, parts, at):
                both = filled[at] & filled[of] & filled[by] & (held[by] != 0)
                count = int(both.sum())
                if count < 3 or count < SHARED_LINES * filled[at].sum():
                    continue
                one, other = held[of][both], held[by][both]

                def agreeing(other, within=half):
                    return np.abs((one if form == 0 else one - other if form > 0 else other - one) / other - share[both]) <= within
                agree = agreeing(other)
                if agree.mean() < SHARED_LINES or agree.sum() < 3 or agreeing(np.median(other), half * (10 if form else 1)).mean() >= SHARED_LINES:
                    continue     # one figure in the other's place does as well: of a margin or a change, to a digit less
                whole = one if form == 0 else one - other if form > 0 else other - one
                digits = float(np.log10(np.maximum(np.abs(share[both][agree]), half) / half).sum())
                exact = np.abs(share[both] * other - whole) <= 1e-9 * np.maximum(1.0, np.abs(whole))
                if digits < needed or priced and exact.all() and np.abs(share[both]).max() > 1:
                    continue
                rank = (int(agree.sum()), form == 0, -abs(of - at) - abs(by - at))
                if best is None or rank > best[0]:
                    best = (rank, (int(of), form, int(by)))
        return best[1] if best is not None else None

    @staticmethod
    def _that_agree(starts: np.ndarray, counts: np.ndarray, order: np.ndarray, held: np.ndarray, filled: np.ndarray, factor: np.ndarray, half: float, told: np.ndarray, parts: np.ndarray, at: int) -> list[tuple[int, int]]:
        """Of the pairs of columns (the one, the other) that agree on the first line ``told`` names, ``counts`` of them for
        each other from ``starts`` on in the ``order`` of the line's figures, those that agree on one of the next two too
        and on most of the QUOTIENT_TRIED first: of a sheet of 1,200 columns two thousand pairs agree on one line by
        chance, and hardly one on three."""
        if not counts.any():
            return []
        by = np.repeat(np.arange(len(counts)), counts)
        of = order[np.arange(len(by)) - np.repeat(np.cumsum(counts) - counts, counts) + np.repeat(starts, counts)]
        kept = (of != at) & (by != at) & (of != by) & parts[of] & filled[of, told[0]]
        of, by = of[kept], by[kept]

        def misses(lines):
            figures = held[:, lines]
            one, other = figures[of], figures[by]
            apart = np.abs(one - other * factor[lines]) > half * np.abs(other) + 1e-12
            return (apart & np.isfinite(one) & np.isfinite(other) & (other != 0)).sum(axis=1)
        for lines, most in ((told[1:3], 1), (told[1:QUOTIENT_TRIED], (QUOTIENT_TRIED - 1) // 2)):
            if len(of) > 1 and len(lines) > most:
                stand = misses(lines) <= most
                of, by = of[stand], by[stand]
        return list(zip(of.tolist(), by.tolist()))

    def span(self, position: int) -> tuple[float, float]:
        """The lowest and the highest figure of a number column, its printed lines' among them."""
        if position not in self._spans:
            figures = [number for number in self.table.numbers[position] if number is not None]
            self._spans[position] = (min(figures), max(figures)) if figures else (math.inf, -math.inf)
        return self._spans[position]

    @cached_property
    def _spans(self) -> dict[int, tuple[float, float]]:
        return {}

    def share_scale(self, position: int) -> int | None:
        """What a whole is in a number column that can hold shares (own_scale), 100 of one whose every figure is one column's
        over another's a hundredfold (a_hundredfold), whatever the figures' size: "how many Texas-based insurers had a loss
        ratio under 50% in 2018" had no such bound at all beside one ratio of 1143, and counted all thirteen for eight (the
        generated sweep, 2026-12-28)."""
        return 100 if position in self.a_hundredfold else self.own_scale(position)

    def own_scale(self, position: int) -> int | None:
        """What a whole is in a number column that can hold shares: 100 where every figure stands within 100 of zero and
        one more than 1 from it, 1 where every figure stands within 1; None of any other column, whose figures are no
        shares. A change is a share too, below zero where it is a fall ("which counties shrank by at least 20 percent" of
        -22.9 held no bound, 2026-12-25), and a column written in percents holds shares whatever their size, small ones too:
        a fee of 0.25 under "Fee (%)" is a quarter of a percent, and was replied as 25% (the review of 2026-12-26)."""
        if position not in self._share_scales:
            column = self.table.columns[position]
            most = max((abs(number) for number in self.table.numbers[position] if number is not None), default=None)
            self._share_scales[position] = (None if most is None else 1 if column.format_kind == F_PERCENT else 100 if column.unit == "%" else 1 if most <= 1 else 100 if most <= 100 else None)
        return self._share_scales[position]

    @cached_property
    def _share_scales(self) -> dict[int, int | None]:
        return {}

    def states_currency(self, position: int) -> bool:
        """A column whose unit is an ISO 4217 code (a header such as "Amount (USD)"; an amount a knowledgebase rate converts
        to one currency) holds that currency on every line: a figure over it adds no currencies together, whatever the
        currency each line names."""
        return fold(self.table.columns[position].unit or "") in CURRENCY_CODES

    def stated_currency(self, measure) -> str | None:
        """The one currency a measure's figures are in, when its columns state it (states_currency): a column's own; a
        share of an amount (PercentOf) or its size is in the amount's; a sum or difference of two figures in one
        currency stays in it, and so does what a line's units come to at a price (LineAmount), less a cost in it. None
        otherwise, a product or a ratio included."""
        if isinstance(measure, Col):
            return fold(self.table.columns[measure.position].unit) if self.states_currency(measure.position) else None
        if isinstance(measure, (PercentOf, Size)):
            return self.stated_currency(measure.measure)
        if isinstance(measure, LineAmount):
            price = self.stated_currency(measure.price)
            return price if measure.cost is None or price == self.stated_currency(measure.cost) else None
        if isinstance(measure, RowArithmetic) and measure.op in (PLUS, MINUS):
            left = self.stated_currency(measure.left)
            return left if left is not None and left == self.stated_currency(measure.right) else None
        return None

    @cached_property
    def text_columns(self) -> tuple[int, ...]:
        return tuple(column.position for column in self.table.columns if column.kind != V_NUMBER and column.filled and not self.table.is_date_column(column.position))

    @cached_property
    def date_columns(self) -> tuple[int, ...]:
        return tuple(column.position for column in self.table.columns if self.table.is_date_column(column.position))

    @cached_property
    def untyped_days(self) -> tuple[int, ...]:
        """The columns holding days that the sheet does not type as dates, read as days only where the reading itself
        names one: a column of text with a day among its cells ("n/a" beside the due dates), and a column of numbers only
        where each of them is a whole serial day. A figure between 20,000 and 60,000 is a day too where a condition reads
        it as one, and "Vehicle-Miles (Millions) 2025" holds a few such totals: "how many million miles were driven in
        Texas in September 2025" filled 49 of its list's 50 places with lines whose miles "fall in 2025-09", which are
        none (the generated sweep, 2026-12-25)."""
        out = []
        for position, days in enumerate(self.table.days):
            if position in self.date_columns or not any(days):
                continue
            if self.table.columns[position].kind != V_NUMBER or all(day is not None for day, number in zip(days, self.table.numbers[position]) if number is not None):
                out.append(position)
        return tuple(out)

    @cached_property
    def mixed_columns(self) -> tuple[int, ...]:
        """Columns holding figures and other cells too, where "is a number" is a real condition, a text column's figures
        among them. Not a column of codes that writes some of them as a run: manufacturing is "31-33" beside the 11 and 21
        of the other sectors, and "which three sectors had the highest payroll" of the sectors whose code is a number left
        it out, unwarned (fresh dev FD-0357, 2026-12-27)."""
        out = []
        for position in self.figure_columns:
            others = {folded for number, folded in zip(self.table.numbers[position], self.table.folds[position]) if number is None and folded is not None}
            if others and not any(_RUN_OF_CODES.match(text) for text in others):
                out.append(position)
        return tuple(out)

    @cached_property
    def blank_columns(self) -> tuple[int, ...]:
        """Columns filled on some data lines and blank on others, where "is blank" is a real condition."""
        out = []
        for position, folds in enumerate(self.table.folds):
            data = [folded is None for folded, is_data in zip(folds, self.table.is_data) if is_data]
            if any(data) and not all(data):
                out.append(position)
        return tuple(out)

    @cached_property
    def atoms(self) -> tuple[Atom, ...]:
        """Every condition the sheet alone can state: a cell's value on its column, a band, a printed line's label, a mixed column's numbers. In a stable order."""
        table = self.table
        out: list[Atom] = []
        for position in self.mixed_columns:                 # what a column's shape can say comes before its many values, so a slot's top k keeps it at equal scores
            out.append(self._atom(IsNumber(Col(table.id, position)), position))
        for position in self.blank_columns:
            out.append(self._atom(IsBlank(Col(table.id, position)), position))
        for position in range(len(table.columns)):
            column = table.columns[position]
            col = Col(table.id, position)
            lines = self.value_lines[position]
            if column.kind == V_NUMBER:
                codes = table.codes.get(position, frozenset())
                apart = {number for folded, number in zip(table.folds[position], table.numbers[position]) if folded in codes}
                out.extend(self._atom(Equals(col, number), position) for number in self.few_numbers.get(position, ()) if number not in apart)
                if position in self.few_numbers:
                    out.extend(self._atom(Equals(col, folded), position) for folded in sorted(codes))
                continue
            if table.is_date_column(position) or column.format_kind == F_DATE:
                continue
            for folded in sorted(lines):
                out.append(self._atom(Equals(col, folded), position))
        seen_bands = set()
        for line in table.lines:
            for band in line.section:
                folded = fold(band)
                if folded and folded not in seen_bands:
                    seen_bands.add(folded)
                    out.append(self._atom(InSection(table.id, folded), _SECTION_GROUP))
        seen_labels = set()
        for line, data, label in zip(table.lines, table.reads_as_record, table.label_folds):     # a stated line as a record
            if data and label:
                continue
            key = label or line.role
            if key not in seen_labels:
                seen_labels.add(key)
                out.append(self._atom(OnLine(table.id, label) if label else OnLine(table.id, "", line.role if not data else None), _LINE_GROUP))
        return tuple(out)

    def words_for_none(self, position: int) -> tuple[str, ...]:
        """The texts, folded and in their order, that a number column's data lines write in place of a number ("TBD", "absent",
        "-"), of no digit each: such a line holds no figure, whatever it says. None of a column with more than
        WORDS_FOR_NONE of them, whose texts are names of another kind."""
        if position not in self.number_columns or position < 0:
            return ()
        table = self.table
        held = {table.folds[position][i] for i, number in enumerate(table.numbers[position]) if number is None and table.folds[position][i] and table.is_data[i]}
        return () if len(held) > WORDS_FOR_NONE or any(letter.isdigit() for text in held for letter in text) else tuple(sorted(held))

    @cached_property
    def structural_atoms(self) -> tuple[Atom, ...]:
        """The conditions no word can reach and a question can still mean: what a column's shape says, and a printed line the sheet leaves unlabelled. Everything else comes through the reading's own coordinates."""
        table = self.table
        out = [self._atom(IsNumber(Col(table.id, position)), position) for position in self.mixed_columns]
        out.extend(self._atom(IsBlank(Col(table.id, position)), position) for position in self.blank_columns)
        roles: dict[str, None] = {}
        for line, data, label in zip(table.lines, table.reads_as_record, table.label_folds):
            if not data and not label:
                roles.setdefault(line.role, None)
        out.extend(self._atom(OnLine(table.id, "", role), _LINE_GROUP) for role in roles)
        return tuple(out)

    def warm(self) -> None:
        """Every word index and shape a question reads."""
        _ = (self.name_counts, self.sheet_words, self.value_lines, self.number_columns, self.text_columns, self.date_columns, self.structural_atoms, self.value_words, self.sorted_words, self.name_words, self.title_words, self.printed_labels, self.bands, self.peer_sets, self.peer_marks, self.table.column_rank, self.day_lines)

    def atom_of(self, condition: Condition, group: int) -> Atom:
        return self._atom(condition, group)

    def _atom(self, condition: Condition, group: int) -> Atom:
        condition = self.stated(condition)
        return Atom(condition, group, condition_coordinates(condition))

    def stated(self, condition: Condition) -> Condition:
        """The condition as it reads this table: a value of a key column the table states as a summary of its others,
        on lines set apart (CatalogTable.stated_mask), keeps those lines (Equals.stated); a line a value names, where the
        one line holding it is such a line or a printed one, is that line (CompareLine.stated). Any other condition as
        it is."""
        table = self.table
        if isinstance(condition, CompareLine):
            held = bitmask(self.value_lines[condition.key.position].get(fold(condition.value), []), len(table.lines))
            for within in condition.within:
                held &= self.mask(within)
            return replace(condition, stated=True) if held.bit_count() == 1 and not held & table.data_mask else condition
        if not table.stated_mask:
            return condition
        if isinstance(condition, Equals) and isinstance(condition.value, str) and table.stated_lines(condition.column.position, condition.value):
            return replace(condition, stated=True)
        if isinstance(condition, OneOf) and not condition.numbers and any(table.stated_lines(condition.column.position, value) for value in condition.values):
            return replace(condition, stated=True)
        return condition

    def summary_lines(self, program: Agg) -> int:
        """The printed lines a figure reads beside its data lines when read with its summary lines
        (language.Agg summaries): on a table whose key column states some of its values as summaries of the others
        (CatalogTable.stated_mask), the printed lines its conditions keep. 0 on any other table, for any other figure, and
        where the figure reads every line already (a condition on a printed line, a column only printed lines fill)."""
        table = self.table
        if (not table.stated_mask or program.function not in SUMMED_IN or program.cells or program.taken is not None or addresses_printed(program.where)
                or (isinstance(program.measure, Col) and program.measure.position in table.printed_only_columns)):
            return 0
        kept = table.all_mask & ~table.data_mask
        for condition in program.where:
            kept &= self.mask(condition)
            if not kept:
                break
        return kept

    def filled_mask(self, position: int) -> int:
        """The lines whose cell of a column holds something."""
        held = self._filled.get(position)
        if held is None:
            held = self._filled[position] = _as_mask(np.array([text is not None for text in self.table.folds[position]], dtype=bool))
        return held

    @cached_property
    def label_mask(self) -> int:
        """The lines that hold nothing but their label: a heading a flat sheet keeps as a line of its own, 2024 over its
        "January" to "December" (engine/sheet/compiler.py heading_years)."""
        once = twice = 0
        for column in self.table.columns:
            if column.col >= 0:
                filled = self.filled_mask(column.position)
                twice |= once & filled
                once |= filled
        return once & ~twice

    def reads_labels(self, columns: Iterable[int], where: Iterable[Condition]) -> bool:
        """Whether figures of these columns are read of lines that hold nothing but their label (label_mask), so of none."""
        kept = self.table.all_mask
        for condition in where:
            kept &= self.mask(condition)
        return bool(kept) and not any(kept & self.filled_mask(position) for position in columns) and not kept & ~self.label_mask

    def measured(self, measure) -> int:
        """The lines a measure may read a figure on (CatalogTable.line_value): those that fill its columns; of two sides
        added or taken from each other those that fill either, one that is itself worked out aside, and of columns added
        across any."""
        filled = lambda column: self.mask(IsBlank(column, filled=True)) if column.position >= 0 else self.table.all_mask     # noqa: E731
        if measure is None:
            return self.table.all_mask
        if isinstance(measure, Size):
            return self.measured(measure.measure)
        if isinstance(measure, RowArithmetic):
            left, right = self.measured(measure.left), self.measured(measure.right)
            if measure.op not in (PLUS, MINUS) or measure.both:
                return left & right & (filled(measure.left.right) if part_of_itself(measure) else self.table.all_mask)
            worked = [held for side, held in ((measure.left, left), (measure.right, right)) if isinstance(side, RowArithmetic)]
            return reduce(operator.and_, worked, left | right)
        if isinstance(measure, Across):
            return reduce(operator.or_, map(filled, measure.columns), 0)
        read = tuple(column for column in (measure.units, measure.price) if column is not None) if isinstance(measure, LineAmount) else measure_columns(measure)
        return reduce(operator.and_, map(filled, read), self.table.all_mask)

    def mask(self, condition: Condition) -> int:
        """The lines a condition keeps. The same answer as CatalogTable.condition_mask, by way of each column's distinct values: tests hold the two together."""
        held = self._masks.get(condition)
        if held is None:
            held = self._read_mask(condition)
            self._masks[condition] = held
        return held

    def _read_mask(self, condition: Condition) -> int:
        size = len(self.table.lines)
        if isinstance(condition, Either):
            return self.mask(condition.first) | self.mask(condition.second)
        if isinstance(condition, InPeriods):
            kept = 0
            for each in condition.each:
                kept |= self.mask(each)
            return kept
        if isinstance(condition, Both):
            return self.mask(condition.first) & self.mask(condition.second)
        if isinstance(condition, (Equals, Contains)) and condition.column.position >= 0:
            position = condition.column.position
            if isinstance(condition, Equals):
                if isinstance(condition.value, str):
                    return bitmask(self.value_lines[position].get(fold(condition.value), []), size)
                return _as_mask(self.number_arrays[position] == condition.value)
            want, anchor = part_sought(condition.text, condition.anchor)
            found = (lists_item(text, want, ITEMS[anchor]) if anchor in ITEMS
                     else text.startswith(want) if anchor == STARTS else text.endswith(want) if anchor == ENDS else want in text for text in self.value_lines[position])
            lines = [line for text, hit in zip(self.value_lines[position], found) if hit != condition.negated for line in self.value_lines[position][text]]
            return bitmask(lines, size)
        if isinstance(condition, OneOf) and condition.column.position >= 0:
            if condition.numbers:
                return _as_mask(np.isin(self.number_arrays[condition.column.position], condition.values))
            lines = self.value_lines[condition.column.position]
            return bitmask([line for value in condition.values for line in lines.get(fold(value), [])], size)
        if isinstance(condition, Compare):
            numbers = self.number_arrays[condition.column.position]
            return _as_mask(np.logical_and.reduce([COMPARE_ARRAYS[op](numbers, number) for op, number in condition.bounds]) & ~np.isnan(numbers))
        if isinstance(condition, CompareLength):
            lengths = self._length_array(condition.column.position, condition.measure.characters)
            return _as_mask(COMPARE_ARRAYS[condition.op](lengths, condition.number) & ~np.isnan(lengths))
        if isinstance(condition, CompareTogether):     # what its columns come to together, of the cells that hold a number, less the limit
            total, filled = self._together(condition.columns)
            limit = self.table.own_total(condition) if condition.own is not None else self.number_arrays[condition.other.position] if condition.other is not None else condition.number
            above = total - (0.0 if limit is None else limit) * (filled if condition.how == AVG else 1)
            return _as_mask(COMPARE_ARRAYS[condition.compared](np.round(above, SUM_PLACES), 0.0) & ~np.isnan(above))
        if isinstance(condition, CompareFigure):
            figures = self._figure_array(condition.measure)
            return _as_mask(COMPARE_ARRAYS[condition.op](figures, condition.number) & ~np.isnan(figures))
        if isinstance(condition, CompareEach):     # a blank is nan, which meets no limit
            met = sum((COMPARE_ARRAYS[condition.op](numbers, condition.number) & ~np.isnan(numbers)).astype(int) for numbers in (self.number_arrays[column.position] for column in condition.columns))
            return _as_mask((met >= condition.low) & (met <= condition.high))
        if isinstance(condition, CompareOwn) and condition.grain is not None:     # line by line, the days being no numbers
            return self.table.condition_mask(condition)
        if isinstance(condition, CompareOwn) and condition.within is not None:     # line by line, a band of two ends
            return self.table.condition_mask(condition)
        if isinstance(condition, CompareOwn):
            figure = self.table.own_bound(condition)
            if figure is None:
                return 0
            return _as_mask(COMPARE_ARRAYS[condition.op](self.number_arrays[condition.column.position], figure) & ~np.isnan(self.number_arrays[condition.column.position]))
        if isinstance(condition, InYears):
            years = self.number_arrays[condition.column.position]
            return _as_mask((years >= condition.first) & (years <= condition.last) & ~np.isnan(years))
        if isinstance(condition, Between):
            numbers = self.number_arrays[condition.column.position]
            return _as_mask(((numbers > condition.low) if condition.open_low else (numbers >= condition.low)) & ((numbers < condition.high) if condition.open_high else (numbers <= condition.high)) & ~np.isnan(numbers))
        if isinstance(condition, IsNumber):
            return _as_mask(~np.isnan(self.number_arrays[condition.column.position]))
        if isinstance(condition, CompareLine) and condition.dated is None:
            anchor = self.table.line_number(condition)
            if anchor is None:
                return 0
            numbers = np.arange(size, dtype=float) if isinstance(condition.column, LineOrder) else self.number_arrays[condition.column.position]
            named = bitmask(self.value_lines[condition.key.position].get(fold(condition.value), []), size)
            return _as_mask(COMPARE_ARRAYS[condition.op](numbers, anchor) & ~np.isnan(numbers)) & ~named
        if isinstance(condition, InPeriod):
            return self._period_mask(condition)
        return self.table.condition_mask(condition)

    def _together(self, columns: Sequence[Col]) -> tuple[np.ndarray, np.ndarray]:
        """What several columns come to together line by line, nan on a line with a number in none, and how many hold one."""
        held = np.array([self.number_arrays[column.position] for column in columns])
        filled = (~np.isnan(held)).sum(axis=0)
        return np.where(filled > 0, np.nansum(held, axis=0), np.nan), filled

    def _figure_array(self, measure) -> np.ndarray:
        """A figure worked out from a line's number columns, line by line (language.CompareFigure); nan on a line with no
        number in one it needs (language.figures_filled), and where it divides by 0."""
        if isinstance(measure, Col):
            return self.number_arrays[measure.position]
        if isinstance(measure, Size):
            return np.abs(self._figure_array(measure.measure))
        if isinstance(measure, Across):
            return sum(self._figure_array(column) for column in measure.columns)
        if isinstance(measure, PercentOf):
            return self._figure_array(measure.measure) * self.number_arrays[measure.rate.position] / measure.whole
        if isinstance(measure, LineAmount):     # a blank share or cost takes nothing off
            units, amount, share, cost = (None if column is None else self.number_arrays[column.position] for column in (measure.units, measure.price, measure.share, measure.cost))
            if share is not None:
                share = share / (100.0 if measure.percent else 1.0)
                amount = amount * (share if measure.amount == AMOUNT_SHARE else 1.0 + np.nan_to_num(share) if measure.amount == AMOUNT_PLUS else 1.0 - np.nan_to_num(share))
            if cost is not None:
                amount = amount - np.nan_to_num(cost)
            return amount if units is None else units * amount
        added = measure.op in (PLUS, MINUS)     # a share at a blank rate adds and takes nothing, nor does a blank cell among several added together
        sides = (self._figure_array(side.measure) * np.nan_to_num(self.number_arrays[side.rate.position]) / side.whole if added and isinstance(side, PercentOf)
                 else self._together(side.columns)[0] if isinstance(side, Across) else self._figure_array(side) for side in (measure.left, measure.right))
        left, right = (side * 10 ** power if power else side for side, power in zip(sides, measure.powers))
        if measure.op == OVER:
            return np.divide(left, right, out=np.full(len(left), np.nan), where=right != 0)
        return left + right if measure.op == PLUS else left - right if measure.op == MINUS else left * right

    def _length_array(self, position: int, characters: bool) -> np.ndarray:
        """A text column's number of characters, or of words, line by line (CatalogTable.counted); nan for a blank, and for a figure's words in a prose column (CatalogTable.word_counts)."""
        held = self._lengths.get((position, characters))
        if held is None:
            held = self._lengths[(position, characters)] = np.array([np.nan if length is None else length for length in self.table.counted(position, characters)], dtype=float)
        return held

    def _period_mask(self, condition: InPeriod) -> int:
        span = condition.span
        lines = []
        for day, held in self.day_lines[condition.column.position].items():
            if span.keeps(day):
                lines.extend(held)
        return bitmask(lines, len(self.table.lines))

    @cached_property
    def number_arrays(self) -> dict[int, np.ndarray]:
        return _LazyArrays(self.table.numbers)

    @cached_property
    def day_lines(self) -> dict[int, dict[str, list[int]]]:
        out: dict[int, dict[str, list[int]]] = {}
        for position, days in enumerate(self.table.days):
            lines: dict[str, list[int]] = {}
            for i, day in enumerate(days):
                if day is not None:
                    lines.setdefault(day, []).append(i)
            out[position] = lines
        return out

    # ------------------------------------------------------------------------------------ the word index
    @cached_property
    def name_words(self) -> dict[int, frozenset[str]]:
        return {column.position: frozenset(words_of(column.name)) for column in self.table.columns}

    @cached_property
    def name_counts(self) -> dict[str, int]:
        """How many of this table's columns hold a word in their names."""
        out: dict[str, int] = {}
        for words in self.name_words.values():
            for word in words:
                out[word] = out.get(word, 0) + 1
        return out

    @cached_property
    def sheet_words(self) -> dict[int, tuple[str, ...]]:
        """The words a question's misspelling may mean, by length: the table's names, then its text values."""
        by_length: dict[int, set[str]] = {}
        for word in (*self.name_counts, *self.value_words):
            if len(word) >= SHORTEST - 1:
                by_length.setdefault(len(word), set()).add(word)
        return {length: tuple(sorted(words)) for length, words in by_length.items()}

    def spelled_as(self, word: str) -> str | None:
        """The one word of this table a misspelled word means: one edit away, two from a long word, the first letter kept. None when none is, or when two are equally near."""
        most = edits_allowed(word)
        if not most:
            return None
        found: list[tuple[int, str]] = []
        for length in range(len(word) - most, len(word) + most + 1):
            found.extend(near_spellings(word, self.sheet_words.get(length, ()), most))
        if not found:
            return None
        nearest = min(distance for distance, _ in found)
        held = [word for distance, word in found if distance == nearest]
        return held[0] if len(held) == 1 else None

    @cached_property
    def title_words(self) -> frozenset[str]:
        words = set(words_of(self.table.tab)) | set(words_of(self.table.table.name))
        for _, text in self.table.table.context.titles:
            words.update(words_of(text))
        return frozenset(words)

    @cached_property
    def value_words(self) -> dict[str, list[tuple[int, str]]]:
        """A word -> the (column, fold) of the text values holding it: one (column, fold) a value, shared by the lists of
        all its words (a pair a word held one a word of every value)."""
        out: dict[str, list[tuple[int, str]]] = {}
        for position, lines in self.value_lines.items():
            if self.table.columns[position].kind == V_NUMBER and position not in self.quantity_columns and position not in self.few_numbers:
                continue
            for folded in lines:
                value = (position, folded)
                for word in set(words_of(folded)):
                    out.setdefault(word, []).append(value)
        return out

    @cached_property
    def sorted_words(self) -> list[str]:
        return sorted(self.value_words)

    def words_with_prefix(self, prefix: str) -> list[str]:
        at = bisect.bisect_left(self.sorted_words, prefix)
        out = []
        while at < len(self.sorted_words) and self.sorted_words[at].startswith(prefix):
            out.append(self.sorted_words[at])
            at += 1
        return out

    @cached_property
    def printed_labels(self) -> dict[str, list[int]]:
        """A printed line's label -> its lines; the empty label is a printed line the sheet leaves unlabelled."""
        out: dict[str, list[int]] = {}
        for i, (data, label) in enumerate(zip(self.table.reads_as_record, self.table.label_folds)):     # no stated line: its value names it
            if not data:
                out.setdefault(label, []).append(i)
        return out

    @cached_property
    def bands(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for line in self.table.lines:
            for band in line.section:
                seen.setdefault(fold(band), None)
        return tuple(seen)

    @cached_property
    def year_bands(self) -> frozenset[int]:
        """The years the bands write as plain year numbers (1000 to 2999): a band a year over its months or quarters."""
        return frozenset(int(band) for band in self.bands if len(band) == 4 and band.isdigit() and 1000 <= int(band) <= 2999)

    @cached_property
    def nested_bands(self) -> frozenset[str]:
        """The sections (folded) with a level of subtotals under them: a band of regions each printed over its divisions,
        or a total over subtotals, where the lines one level under it (InSection direct) are not every line under it. A
        total with a line set apart directly under it is one too: "under" reads the data lines alone, "directly under"
        every part of it ("What areas make up the Interior region?" over "Interior Region Total" > "Illinois Basin", a
        data line, and "Other Interior", set apart as standing for several states, 2026-12-25). Bands nested in bands
        ("Table 5b" over its years) are no such level: the lines directly under the outer band are its odd lines, not
        its peers."""
        out: set[str] = set()
        for line in self.table.lines:
            summed = int(line.summed)
            if not summed:
                continue
            bands, named = line.section[:len(line.section) - summed], line.section[len(line.section) - summed:]
            out.update(fold(text) for text in (*bands[-1:], *named[:-1]))
            if line.role != RECORD:
                out.add(fold(named[-1]))
        return frozenset(out)

    @cached_property
    def peer_sets(self) -> tuple[tuple[int, ...], ...]:
        """The peer column sets a number is read across, stated ones first: each axis of figures; the columns one cell of their headers tells apart (header_sets); the number columns that are not row totals; each run of adjacent number columns, row totals and columns named total left out; and columns sharing a word of their names. An axis named only by a total beside it is read when a question asks for it (totalled_sets), and a flag axis counts marks (flag_sets)."""
        return self._peer_sets[0]

    @cached_property
    def header_pairs(self) -> frozenset[tuple[int, ...]]:
        """The header sets of two that no other reading of the sheet makes a set: a pair a question compares ("senior
        women or senior men") or reads side by side. No figure is taken across one: a run of adjacent columns and a
        shared word make a set from three, the sum of two columns is row arithmetic's, and an average across
        "Industrial > Year 2025" and "Industrial > Year 2024" is no reading of "the average industrial sales in 2025"
        (fresh dev FD-0217, 2026-12-04: five such pairs put thirty figures over the right reading, which left the
        fifty the choice reads)."""
        return self._peer_sets[1]

    @cached_property
    def _peer_sets(self) -> tuple[tuple[tuple[int, ...], ...], frozenset[tuple[int, ...]]]:
        columns = self.table.columns
        axes = [tuple(axis.positions) for axis in self.table.table.axes if axis.kind not in (AXIS_FLAG, AXIS_TOTALLED)]
        out: list[tuple[int, ...]] = []
        rest = tuple(position for position in self.number_columns if columns[position].role != ROW_TOTAL)
        if len(rest) >= 2:
            out.append(rest)
        peers = tuple(column.position for column in columns if column.role == PEER)
        if len(peers) >= 2:
            out.append(peers)
        run: list[int] = []
        for position in range(len(columns) + 1):
            if position < len(columns) and position in self.number_columns and columns[position].role != ROW_TOTAL:
                run.append(position)
                continue
            if len(run) >= 3:
                out.append(tuple(run))
            run = []
        sharing: dict[str, list[int]] = {}
        for position in self.number_columns:
            for word in self.name_words[position]:
                sharing.setdefault(word, []).append(position)
        for word in sorted(sharing):
            if len(sharing[word]) >= 3:
                out.append(tuple(sharing[word]))
        apart = {tuple(axis.positions) for axis in self.table.table.axes if axis.kind in (AXIS_FLAG, AXIS_TOTALLED)}
        apart.update(held for held in out if self.one_money(held))      # amount beside its conversion, as "amount" names both
        pairs = frozenset(held for held in self.header_sets if len(held) == 2 and held not in axes and held not in out)
        return tuple(held for held in dict.fromkeys([*axes, *self.header_sets, *out]) if held not in apart), pairs

    @cached_property
    def header_sets(self) -> tuple[tuple[int, ...], ...]:
        """The number columns one cell of their headers tells apart (CatalogTable.header_level), row totals left out:
        "women > percent", "men > percent" under two groups, or "65 to 74 years > women", "65 to 74 years > men" under
        one. Two are a set: a question asks which of the two holds more, and the answer names the cell that tells them
        apart. In sheet order, by their first column and then the level."""
        columns = self.table.columns
        held: dict[tuple, list[int]] = {}
        for position in self.number_columns:
            column = columns[position]
            if column.col < 0 or column.role == ROW_TOTAL or len(column.path) < 2:
                continue
            for level in range(len(column.path)):
                held.setdefault((len(column.path), level, tuple(fold(cell) for at, cell in enumerate(column.path) if at != level)), []).append(position)
        return tuple(tuple(positions) for positions in held.values() if self.table.header_level(positions) is not None)

    @cached_property
    def signed_columns(self) -> frozenset[int]:
        """The number columns with a figure below zero: a change, a balance, a difference, whose falls and shortfalls a
        question states by their size (language.Compare below)."""
        return frozenset(position for position in self.number_columns if any(number is not None and number < 0 for number in self.table.numbers[position]))

    @cached_property
    def cell_figures(self) -> dict[int, tuple[int, ...]]:
        """{a column's position -> the columns of the figures its cells set side by side}, where they are two or more, in
        the order the cells write them (engine/sheet/compiler.py _part_columns): "97-43" is a record's two and "10-6-1"
        its three, which make one thing together, the games played."""
        at = {column.name: column.position for column in self.table.columns if column.col >= 0}
        out: dict[int, list[int]] = {}
        for column in self.table.columns:
            name, _, place = column.name.rpartition(f" {PART_MARK}")
            if column.col < 0 and place.isdigit() and column.path[-1] == f"{PART_MARK}{place}" and name in at:
                out.setdefault(at[name], []).append(column.position)
        return {position: tuple(held) for position, held in out.items() if len(held) > 1}

    @cached_property
    def added_sets(self) -> dict[int, tuple[int, ...]]:
        """{a row total's position -> the number columns it adds up}, where the sheet's figures show which (Column.adds)
        and they are two or more: the peers a question reads across when it names their total."""
        numbers = set(self.number_columns)
        out = {}
        for column in self.table.columns:
            members = tuple(position for position in column.adds if position in numbers)
            if column.role == ROW_TOTAL and len(members) >= 2:
                out[column.position] = members
        return out

    @cached_property
    def stated_sets(self) -> frozenset[tuple[int, ...]]:
        """The peer sets an axis states, whatever its kind: a tie among peer sets goes to these."""
        return frozenset(tuple(axis.positions) for axis in self.table.table.axes)

    @cached_property
    def totalled_sets(self) -> tuple[tuple[int, ...], ...]:
        """Columns a column named total stands beside. That name is no proof they add up, so these are peers only where a question asks for them."""
        return tuple(tuple(axis.positions) for axis in self.table.table.axes if axis.kind == AXIS_TOTALLED)

    @cached_property
    def flag_sets(self) -> tuple[tuple[int, ...], ...]:
        """Text columns marking the same few values across: what a "most marked" rank counts over."""
        return tuple(tuple(axis.positions) for axis in self.table.table.axes if axis.kind == AXIS_FLAG)

    def mark_columns(self, mark: str) -> tuple[int, ...]:
        """The text columns holding a mark: the peers a "most marked" rank reads across."""
        return tuple(position for position, lines in self.value_lines.items() if mark in lines and self.table.columns[position].kind != V_NUMBER)

    @cached_property
    def peer_marks(self) -> tuple[str, ...]:
        """Short marks repeated across a table's text columns (Y, N, X): what a "most marked" column counts."""
        counts: dict[str, int] = {}
        for position, lines in self.value_lines.items():
            if self.table.columns[position].kind == V_NUMBER:
                continue
            for folded, held in lines.items():
                if len(folded) <= 3 and len(held) >= 2:
                    counts[folded] = counts.get(folded, 0) + len(held)
        return tuple(sorted(counts, key=lambda mark: (-counts[mark], mark))[:5])


def stated_probability(program, catalog) -> float:
    """The probability of the sheet's reading a program rests on: where its conditions keep lines a long table's key
    column states as summaries of the others (CatalogTable.stated_mask) and it reads the lines without them, what it
    returns rests on the loading's group question, no sum showing it (2026-12-16: a near-even reading moved
    "Statewide" out of a total with nothing shown and no effect on the mark). The product of that reading's probability
    over the tables it reads (CatalogTable.stated_probability); 1.0 for a program reading every line its conditions
    keep (Agg summaries, a condition naming a stated or printed line) and on a table stating none. A calculation or a
    check whose two sides leave out lines holding one value rests on its reading once (the eleventh outside review,
    2026-12-17: "the total less the largest" read 0.9 twice, 0.81, and lost a choice it won at 0.9): each table's
    left-out lines are joined first, and each value they hold is read once."""
    left_out: dict[str, int] = {}
    _left_out_lines(program, catalog, left_out)
    probability = 1.0
    for table_id in sorted(left_out):
        probability *= catalog.table(table_id).stated_probability(left_out[table_id])
    return probability


def _left_out_lines(program, catalog, left_out: dict[str, int]) -> None:
    """The stated lines each figure of a program keeps by its conditions and reads without (stated_probability), joined
    per table into ``left_out``."""
    if isinstance(program, Stated):
        _left_out_lines(program.figure, catalog, left_out)
        return
    if isinstance(program, (Calc, Check)):
        _left_out_lines(program.left, catalog, left_out)
        if program.right is not None:
            _left_out_lines(program.right, catalog, left_out)
        return
    table = catalog.table(program.table)
    if not table.stated_mask or (isinstance(program, Agg) and program.summaries):
        return
    index = index_of(table)
    kept = table.stated_mask & ~table.lines_read(program.where)
    for condition in program.where:
        kept &= index.mask(condition)
        if not kept:
            return
    left_out[program.table] = left_out.get(program.table, 0) | kept

