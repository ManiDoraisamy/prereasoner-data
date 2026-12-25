"""A compiled workbook as programs see it: every table (the compiler's tables, its families, each tab's notes as a one-line-per-note table) under a stable id, each column read once.

A catalog table holds its lines in sheet order, data and printed together, and per column the one reading of each cell (semantics.py): text, fold, number, day. The store loads those into SQLite and the decoder's index reads them,
so no second reading of a cell exists. Everything here is computed once per workbook at index time; nothing depends on a question.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import statistics
from dataclasses import replace
from functools import cached_property

from engine.program.language import (Between, Col, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn, Condition, LineOrder, Contains, Either, Equals, InPeriod, InYears, InSection, IsBlank, IsNumber, NotEquals, OnLine, OneOf, SECTION)
from engine.program.language import Both
from engine.program.names import ANYWHERE, AVG, ENDS, EQ, FIRST, GE, GRAIN_YEAR, GT, LE, LT, MAX, MEDIAN, MIN, NE, STARTS
from engine.program.names import HIGHEST
from engine.program.names import DEVIATION
from engine.program.language import CompareDays
from engine.sql_ast import day_number
from engine.program.semantics import cell_day, cell_number, cell_text, cell_written, duration_numbers, fold, is_filled
from engine.program.language import InHours
from engine.program.semantics import cell_time
from engine.program.semantics import cell_seconds
from engine.sheet.compiler import SECTION_MARK
from engine.sheet.model import Cell, Column, Context, Line, SheetModel, Table
from engine.sheet.names import F_PERCENT, LABEL, NOTE, PRINTED_ROLES, RECORD, S_KEY_STATED, TAB_NAME, V_DATE, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import parse_number

KIND_TABLE = "table"
KIND_FAMILY = "family"
KIND_NOTES = "notes"
SECTION_NAME = SECTION_MARK      # the band column's shown name: a sign, not a word a question could hold
PROSE_WORDS = 5         # a text column of prose: half its cells hold at least this many words
PROSE_LINES = 5         # ... over at least this many filled text cells
LIST_SHARE = 0.1        # a column written as lists: at least this share of its filled text cells, and PROSE_LINES of them, are lists
TAB_HEADERS = ("Sheet", "Sheet tab")     # what an answer heads the column naming each line's tab, the first no column of the sheet is headed by


def list_items(text: str) -> tuple[str, ...] | None:
    """The items of a cell written as a list of names or numbers ("['Politics', 'Economy']", '["a"]', "[]": none), as
    Python or JSON writes one, each as its text; None for any other text (an interval "[4-6]" is no list)."""
    if len(text) < 2 or text[0] != "[" or text[-1] != "]":
        return None
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    if not isinstance(value, list) or not all(isinstance(item, (str, int, float)) and not isinstance(item, bool) for item in value):
        return None
    return tuple(" ".join(str(item).split()) for item in value)


class CatalogTable:
    """One table a program can read. id is stable for a workbook: "t3" by compiled order, "f1" a family, "n2" a tab's notes.
    knowledgebase: the positions of the columns a request's link added from the knowledgebase, itself or through a key
    (engine/program/connected.py connect): facts of the entity a cell names (a city's country, that country's
    currency), never a statement the sheet makes of its lines."""

    __slots__ = ("id", "table", "kind", "adds_twice", "knowledgebase", "lines", "folds", "numbers", "days", "texts", "written", "__dict__")

    def __init__(self, table_id: str, table: Table, kind: str, adds_twice: bool = False, knowledgebase: frozenset[int] = frozenset(),
                 read: CatalogTable | None = None):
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
        order = {}
        for line in (*table.lines, *table.printed):
            order.setdefault(line.tab, len(order))
        self.lines: list[Line] = sorted((*table.lines, *table.printed), key=lambda line: (order[line.tab], line.row))
        self.texts: list[list[str | None]] = []
        self.written: list[list[str | None]] = []      # each cell as an answer prints it: as the sheet wrote it (cell_written)
        self.folds: list[list[str | None]] = []
        self.numbers: list[list[float | None]] = []
        self.days: list[list[str | None]] = []
        self.durations: set[int] = set()      # the columns of times ("3:36", "2:05:31"), their numbers in seconds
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
            if table.columns[position].kind != V_NUMBER and not any(number is not None for number in numbers):
                times = duration_numbers(self.texts[-1])     # "35:00", "2:05:31": times read as numbers too
                if times is not None:
                    numbers = times
                    self.durations.add(position)
            self.numbers.append(numbers)
            self.days.append([cell_day(cell) for cell in cells])

    def __repr__(self) -> str:
        return f"CatalogTable({self.id}, {self.table.tab!r}, {len(self.table.columns)} columns, {len(self.lines)} lines)"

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
        of it (index.index_of), so a program of the one is a program of the other."""
        at = self.tab_position
        if at is None and names.get(self.table.tab, self.table.tab) == self.table.tab:
            return self
        shown = copy.copy(self)
        shown.of, shown.names = self, names
        for held in ("tabs", "spelling", "written_spelling"):     # what a tab's name stands in
            shown.__dict__.pop(held, None)
        if at is not None and not self.table.columns[at].name:
            held = {column.name.casefold() for column in self.table.columns}
            header = next((name for name in TAB_HEADERS if name.casefold() not in held), "")
            shown.table = replace(self.table, columns=[replace(column, name=header) if column.position == at else column for column in self.table.columns])
        return shown

    def _tabs_named(self, spelling: dict[int, dict[str, str]]) -> dict[int, dict[str, str]]:
        """The spellings of the table this one shows, its tabs by their names."""
        at = self.tab_position
        return spelling if at is None else {**spelling, at: {folded: self.tab_name(at, text) for folded, text in spelling[at].items()}}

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
        read = parse_number(text) if text else None
        return text if read is not None and read.percent and read.value == value else None

    def column_name(self, position: int) -> str:
        return SECTION_NAME if position == SECTION else self.table.columns[position].name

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
    def list_columns(self) -> tuple[int, ...]:
        """Text columns written as lists: at least PROSE_LINES of their filled text cells, and LIST_SHARE of them, a list
        (list_items: "['Politics', 'Economy']", "[]"). A cell's number is its items, not its words: "the highest number
        of keywords associated with a single article" read the words of NYTimes' keyword lists (DataBench's find set,
        2026-12-14). A cell written otherwise in such a column is one item: a list of one is exported as its item, so a
        column of mostly single values holds few written lists ("[]" in 37% of Professionals' General Segments and no
        other list; two names or more in 18% of Predict's artists)."""
        out = []
        for position, column in enumerate(self.table.columns):
            if column.kind == V_NUMBER:
                continue
            cells = [text for text, number in zip(self.texts[position], self.numbers[position]) if text is not None and number is None]
            lists = sum(list_items(text) is not None for text in cells)
            if lists >= PROSE_LINES and lists >= LIST_SHARE * len(cells):
                out.append(position)
        return tuple(out)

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
        """The columns of days whose cells write a time of day: a column of days where some cell stands past midnight
        (semantics.cell_time). A column where every time is midnight or absent writes none: a day typed as a
        date-time shows 00:00:00 and says nothing of the hour. Until 2026-12-23 a cell's day was read and its time
        dropped: "how many respondents have a submitted at before 6 am" counted every line (the generated sweep over
        DataBench's training tables, 2026-12-23: 2 of 25 questions of the time of day right)."""
        return frozenset(position for position in range(len(self.table.columns)) if self.is_date_column(position)
                         and any(cell_time(line.cells.get(position)) for line in self.lines))

    @cached_property
    def _time_cells(self) -> dict[int, list[int | None]]:
        return {}

    def times(self, position: int) -> list[int | None]:
        """Each line's time of day in a column of time_columns, in minutes after midnight (a cell at 17:23 is 1043, one
        written at 00:00 is 0); None where the cell writes no time (a day alone), for a blank cell, one that is no day
        and one whose time is not read (semantics.cell_time). Read when a time condition or the hour groups ask, as
        characters are (the store holds the hour only where a query reads it: store.hour_column); KeyError for a
        column that writes no time."""
        if position not in self.time_columns:
            raise KeyError(position)
        held = self._time_cells.get(position)
        if held is None:
            held = self._time_cells[position] = [cell_time(line.cells.get(position)) for line in self.lines]
        return held

    @cached_property
    def _own_figures(self) -> dict[tuple[int, str], float | None]:
        return {}

    def own_figure(self, position: int, function: str) -> float | None:
        """A figure of a column over its number cells on the data lines (CompareOwn): its average, median, highest or
        lowest; None where no data line holds a number."""
        key = (position, function)
        if key not in self._own_figures:
            held = [number for number, data in zip(self.numbers[position], self.is_data) if data and number is not None]
            self._own_figures[key] = None if not held else {AVG: lambda: sum(held) / len(held), MEDIAN: lambda: statistics.median(held), MAX: lambda: max(held), MIN: lambda: min(held),
                                                            DEVIATION: lambda: statistics.stdev(held) if len(held) > 1 else None}[function]()
        return self._own_figures[key]

    def own_bound(self, condition: CompareOwn) -> float | None:
        """The number a column's cells are held against (CompareOwn): the column's own figure, that figure times the
        condition's factor ("more than twice the average"), or the average and that many standard deviations above or
        below it ("more than two standard deviations above the average"); None where no data line holds a number, or,
        of standard deviations, fewer than two do."""
        figure = self.own_figure(condition.column.position, condition.function)
        if figure is not None and condition.deviations is not None:
            spread = self.own_figure(condition.column.position, DEVIATION)
            return None if spread is None else figure + condition.deviations * spread if condition.op in (GT, GE) else figure - condition.deviations * spread
        return figure if figure is None or condition.factor is None else condition.factor * figure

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

    def items(self, position: int) -> list[tuple[str, ...] | None]:
        """A list column's cells as their items (list_items), a cell written otherwise one item, its text; None for a
        blank or a figure. Each item is a value a question can count lines by ("the most mentioned user", Rank.items) or
        count apart ("how many unique speakers", Agg.items)."""
        if position not in self._item_cells:
            self._item_cells[position] = [None if text is None or number is not None else (listed if (listed := list_items(text)) is not None else (text,))
                                          for text, number in zip(self.texts[position], self.numbers[position])]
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

    def is_date_column(self, position: int) -> bool:
        """A column conditions read as days: the dates and periods the file types as such (a date format, a written
        date). A column of plain numbers is not read as days by its header's words."""
        return self.table.columns[position].kind in (V_DATE, V_PERIOD)

    def condition_mask(self, condition: Condition) -> int:
        """The lines a condition keeps, as a bitmask over self.lines. The same reading the SQL makes: tests hold the two together."""
        return _mask(i for i in range(len(self.lines)) if self._holds(condition, i))

    def _holds(self, condition: Condition, i: int) -> bool:
        if isinstance(condition, Either):
            return self._holds(condition.first, i) or self._holds(condition.second, i)
        if isinstance(condition, Both):     # the cell holds the first part, and the second too or not, as that side says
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
            text = self._fold_of(condition.column.position, i)
            return text is not None and all(text != fold(value) for value in condition.values)
        if isinstance(condition, Contains):
            text = self._fold_of(condition.column.position, i)
            if text is None:
                return False
            want = fold(condition.text)
            held = want in text if condition.anchor == ANYWHERE else text.startswith(want) if condition.anchor == STARTS else text.endswith(want) if condition.anchor == ENDS else False
            return held != condition.negated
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
            return number is not None and _compared(number, condition.op, condition.number)
        if isinstance(condition, CompareOwn) and condition.grain is not None:     # a day in the column's latest or earliest year or month
            day, end = self.days[condition.column.position][i], self.own_period(condition.column.position, condition.function, condition.grain)
            return day is not None and end is not None and day.startswith(end)
        if isinstance(condition, CompareOwn) and condition.within is not None:     # between the average less and plus the percent of it, both ends kept
            number, figure = self.numbers[condition.column.position][i], self.own_figure(condition.column.position, condition.function)
            ends = None if figure is None else (figure - condition.within / 100 * figure, figure + condition.within / 100 * figure)
            return number is not None and ends is not None and min(ends) <= number <= max(ends)
        if isinstance(condition, CompareOwn):
            number, figure = self.numbers[condition.column.position][i], self.own_bound(condition)
            return number is not None and figure is not None and _compared(number, condition.op, figure)
        if isinstance(condition, CompareColumns):
            a, b = self.numbers[condition.column.position][i], self.numbers[condition.other.position][i]
            return a is not None and b is not None and _compared(a, condition.op, b if condition.factor is None else condition.factor * b)
        if isinstance(condition, CompareLength):
            length = self.counted(condition.column.position, condition.measure.characters)[i]
            return length is not None and _compared(length, condition.op, condition.number)
        if isinstance(condition, CompareDays):
            days = self.days_between(condition.measure.start.position, condition.measure.end.position, i)
            return days is not None and _compared(days, condition.op, condition.number)
        if isinstance(condition, CompareLine):
            number = float(i) if isinstance(condition.column, LineOrder) else self.numbers[condition.column.position][i]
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
        mask = self.data_mask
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
        nothing is cut. The lines are the data lines, or every line of a column only printed lines fill, as the query
        reads them (engine/program/lowering.py), which holds each line against the bound; the cells an answer cites are
        read the same way (output.kept_lines)."""
        mask = self.all_mask if position in self.printed_only_columns else self.data_mask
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
        data lines, or every line where only printed lines fill the figure's column, as the query reads them
        (engine/program/lowering.py _order_cut); the cells an answer cites are read the same way (output.kept_lines)."""
        mask = self.all_mask if position in self.printed_only_columns else self.data_mask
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

    def line_number(self, condition: CompareLine) -> float | None:
        """The number a CompareLine compares with: its column's cell on the first data line whose key is its value, or the
        one line holding a stated value (CompareLine.stated); for a line's place, that line's place among the lines."""
        want = fold(condition.value)
        for i, data in enumerate(self.is_data):
            if (data or condition.stated) and self._fold_of(condition.key.position, i) == want:
                return float(i) if isinstance(condition.column, LineOrder) else self.numbers[condition.column.position][i]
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


class Catalog:
    """Every table of one compiled workbook, in a stable order: compiled tables, then families, then notes.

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
                 conversions: dict | None = None, parents: dict | None = None, restated: dict | None = None, held: dict | None = None):
        self.name = name
        self.tables = tables
        self.by_id = {table.id: table for table in tables}
        self.identities: dict[tuple[str, int], tuple[str, int]] = dict(identities or {})
        self.starts: dict[tuple[str, int], tuple[int, str, int]] = dict(starts or {})
        self.conversions: dict = dict(conversions or {})
        self.parents: dict[tuple[str, int], tuple[str, int, tuple]] = dict(parents or {})
        self.restated: dict[tuple[str, int, str], tuple[int, int]] = dict(restated or {})
        self.held: dict[tuple[str, int], tuple[int, str, int]] = dict(held or {})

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

    def restates(self, table_id: str, position: int, part: str) -> tuple[int, int] | None:
        """(the key's position, the other table's column) where, on the side of request table ``part`` (store.py
        trail_table), that table's own column stands for ``table_id``'s column at ``position`` (``restated``); None on
        every other side, where the column is itself: customers' Level restating the Tier a key reaches took Tier's
        place and its folded column on the customers' side, and reps' Grade restating it took it on the customers'
        (the Accuracy review of 40f606bb, finding 1)."""
        return self.restated.get((table_id, position, part))

    @classmethod
    def from_model(cls, model: SheetModel) -> "Catalog":
        tables: list[CatalogTable] = []
        count = 0
        for tab in model.tabs:
            for table in tab.tables:
                tables.append(CatalogTable(f"t{count}", table, KIND_TABLE))
                count += 1
        for at, family in enumerate(model.families):
            tables.append(CatalogTable(f"f{at}", family.table, KIND_FAMILY, bool(getattr(family, "adds_twice", False))))
        for at, tab in enumerate(model.tabs):
            notes = _notes_table(tab.name, tab.notes, 0)
            if notes is not None:
                tables.append(CatalogTable(f"n{at}", notes, KIND_NOTES))
        return cls(tables, model.name)

    def table(self, table_id: str) -> CatalogTable:
        return self.by_id[table_id]

    def titled(self, names: dict[str, str]) -> "Catalog":
        """This workbook as an answer shows it, its tabs by the names their person gave them (``names``: a tab -> its
        name, CatalogTable.titled): what the read-as line, the answer's cells and columns and the steps' sheets are
        worded from, once a program is chosen. The workbook the question is read on, which the readings and the choice
        state, is this one. Itself where no table of it reads otherwise."""
        tables = [table.titled(names) for table in self.tables]
        if all(shown is table for shown, table in zip(tables, self.tables)):
            return self
        return Catalog(tables, self.name, self.identities, self.starts, self.conversions, self.parents, self.restated, self.held)

    def column_kind(self, column: Col) -> str:
        if column.position == SECTION:
            return V_TEXT
        return self.table(column.table).columns[column.position].kind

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

    def reached(self, column: Col) -> bool:
        """Whether ``column`` is one the request's links reach in the knowledgebase ("city → country", "amount →
        USD"; engine/program/connected.py connect), itself or through a key ("customer → city → country"): its
        values are no cell of the upload. A column a key holds from another request table is that table's own."""
        if column.position == SECTION:
            return False
        table_id, position = self.identities.get((column.table, column.position), (column.table, column.position))
        held = self.table(table_id).columns[position]
        return held.col == -1 and bool(held.path) and (table_id, position) not in self.identities


__all__ = ["Catalog", "CatalogTable", "KIND_FAMILY", "KIND_NOTES", "KIND_TABLE"]
