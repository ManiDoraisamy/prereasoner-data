"""What a catalog table can be asked about, computed once per table: its conditions (atoms) and the lines each keeps, and a word index over names, values, labels and bands.

An atom is one possible condition with the coordinates that score it. A cell value, a printed label and a band are atoms from the sheet alone; a contained phrase, a period and a stated number come from a reading's coordinates at question time (decoder.py). Lines kept are
Python integers used as bitmasks, so "these two conditions sit together on a line" is one AND.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import combinations

import numpy as np

from engine.program.catalog import CatalogTable
from engine.program.language import SECTION, SUMMED_IN, Agg, Between, Calc, Check, Col, Compare, CompareLine, Condition, LineOrder, Contains, Equals, InPeriod, InYears, InSection, IsBlank, IsNumber, OnLine, OneOf, PercentOf, RowArithmetic, Size, Stated, addresses_printed, condition_coordinates
from engine.program.names import COUNT, SUM, ENDS, EQ, GE, GT, LE, LT, MINUS, NE, PLUS, STARTS
from engine.program.semantics import CURRENCY_CODES, fold, integer_bin
from engine.program.spelling import SHORTEST, edits_allowed, near_spellings
from engine.sheet.values import parse_number
from engine.sheet.names import AXIS_FLAG, AXIS_TOTALLED, F_DATE, PEER, ROW_TOTAL, SUBTOTAL, V_NUMBER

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


@dataclass(frozen=True, slots=True)
class Atom:
    """One possible condition. group says which conditions cannot combine: two on one column, or two on a line's label, keep the policy's distinct-column rule. run: a run of a column's values read from one the reading names (Decoder run_atoms), scored as that value."""
    condition: Condition
    group: int
    names: tuple[str, ...]
    run: bool = False


class _LazyArrays(dict):
    """Each column's numbers as an array with NaN for a blank, built when first read."""

    def __init__(self, numbers):
        super().__init__()
        self.numbers = numbers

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
    """A catalog table's one index, built when first read and kept with it."""
    held = table.__dict__.get("index")
    if held is None:
        held = table.__dict__["index"] = TableIndex(table)
    return held


class TableIndex:
    """The atoms and word index of one catalog table."""

    def __init__(self, table: CatalogTable):
        self.table = table
        self._masks: dict[Condition, int] = {}
        self._lone_groups: dict[tuple[int, int], bool] = {}
        self._variants: dict[int, tuple[list[int], ...]] = {}

    def has_spellings(self, position: int, where: tuple[Condition, ...]) -> bool:
        """Only offer the extra reading when two kept cells compare equal but print differently."""
        table = self.table
        written = table.written[position]
        if position not in self._variants:
            self._variants[position] = tuple(
                lines for lines in self.value_lines[position].values()
                if len(lines) > 1 and any(written[i] != written[lines[0]] for i in lines))
        variants = self._variants[position]
        if not variants:
            return False
        mask = table.all_mask if addresses_printed(where) or position in table.printed_only_columns else table.data_mask
        for condition in where:
            mask &= self.mask(condition)
        bits = mask.to_bytes(len(written) // 8 + 1, "little")
        for group in variants:
            kept = (written[i] for i in group if bits[i >> 3] & (1 << (i & 7)))
            first = next(kept, None)
            if any(value != first for value in kept):
                return True
        return False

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

    @cached_property
    def value_lines(self) -> dict[int, dict[str, list[int]]]:
        """Per column, fold -> the lines holding it. A cell read as a month in its heading's year is no value
        (CatalogTable.month_cells): the period questions read it."""
        out: dict[int, dict[str, list[int]]] = {}
        months = self.table.month_cells
        for position, folds in enumerate(self.table.folds):
            lines: dict[str, list[int]] = {}
            for i, folded in enumerate(folds):
                if folded is not None and (position, i) not in months:
                    lines.setdefault(folded, []).append(i)
            out[position] = lines
        return out

    @cached_property
    def number_columns(self) -> tuple[int, ...]:
        return tuple(position for position, numbers in enumerate(self.table.numbers) if any(number is not None for number in numbers))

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
        no day a period could test, so a period of whole years tests their numbers (InYears)."""
        out = []
        for position in self.number_columns:
            if position in self.date_columns:
                continue
            figures = [number for number in self.table.numbers[position] if number is not None]
            if len(figures) >= 2 and all(float(number).is_integer() and 1000 <= number <= 2999 for number in figures):
                out.append(position)
        return tuple(out)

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
        for position in self.number_columns:
            figures = [number for number in self.table.numbers[position] if number is not None]
            if (figures and all(0 <= number <= 100 for number in figures) and any(number > 0 for number in figures)
                    and any(not float(number).is_integer() or number <= 30 for number in figures)):
                out.add(position)
        return frozenset(out)

    def states_currency(self, position: int) -> bool:
        """A column whose unit is an ISO 4217 code (a header such as "Amount (USD)"; an amount a knowledgebase rate converts
        to one currency) holds that currency on every line: a figure over it adds no currencies together, whatever the
        currency each line names."""
        return fold(self.table.columns[position].unit or "") in CURRENCY_CODES

    def stated_currency(self, measure) -> str | None:
        """The one currency a measure's figures are in, when its columns state it (states_currency): a column's own; a
        share of an amount (PercentOf) or its size is in the amount's; a sum or difference of two figures in one
        currency stays in it. None otherwise, a product or a ratio included."""
        if isinstance(measure, Col):
            return fold(self.table.columns[measure.position].unit) if self.states_currency(measure.position) else None
        if isinstance(measure, (PercentOf, Size)):
            return self.stated_currency(measure.measure)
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
    def mixed_columns(self) -> tuple[int, ...]:
        """Columns holding numbers and other cells too, where "is a number" is a real condition."""
        out = []
        for position in self.number_columns:
            if any(number is None and folded is not None for number, folded in zip(self.table.numbers[position], self.table.folds[position])):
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
                out.extend(self._atom(Equals(col, number), position) for number in self.few_numbers.get(position, ()))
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
        # A named set can select a subtotal by its own label. A generated run of bins (decoder.run_atoms)
        # does not name its members individually and goes through stated() alone.
        if isinstance(condition, OneOf) and not condition.numbers and self._names_subtotal(condition):
            condition = replace(condition, stated=True)
        return self._atom(condition, group)

    def _names_subtotal(self, condition: OneOf) -> bool:
        """A choice of unique sibling labels can name a printed member beside ordinary records. Require
        the compiler's evidence of children under that label. Never include a parent alongside its parts."""
        table = self.table
        position = condition.column.position
        if position < 0 or not table.table.printed:
            return False
        lines = []
        printed = []
        for value in condition.values:
            name = fold(value)
            matches = self.value_lines[position].get(name, ())
            if len(matches) != 1:
                return False
            i, = matches
            line = table.lines[i]
            if not table.is_data[i]:
                if line.role != SUBTOTAL or table.label_folds[i] != name or self.printed_labels.get(name) != [i]:
                    return False
                printed.append(line)
            lines.append(line)
        if not printed or len({(line.tab, line.section) for line in lines}) != 1:
            return False
        for parent in printed:
            if parent.scope and any(parent.scope[0] <= line.row <= parent.scope[1] for line in lines if line is not parent):
                return False
            path = (*parent.section, parent.label)
            if not any(child.tab == parent.tab and child.summed and child.section == path for child in table.lines):
                return False
        return True

    def _atom(self, condition: Condition, group: int) -> Atom:
        condition = self.stated(condition)
        return Atom(condition, group, condition_coordinates(condition))

    def stated(self, condition: Condition) -> Condition:
        """The condition as it reads this table: a value of a key column the table states as a summary of its others,
        on lines set apart (CatalogTable.stated_mask), keeps those lines (Equals.stated); a line a value names, where the
        one line holding it is such a line, is that line (CompareLine.stated). Any other condition as it is."""
        table = self.table
        if not table.stated_mask:
            return condition
        if isinstance(condition, Equals) and isinstance(condition.value, str) and table.stated_lines(condition.column.position, condition.value):
            return replace(condition, stated=True)
        if isinstance(condition, OneOf) and not condition.numbers and any(table.stated_lines(condition.column.position, value) for value in condition.values):
            return replace(condition, stated=True)
        if isinstance(condition, CompareLine):
            held = self.value_lines[condition.key.position].get(fold(condition.value), [])
            if len(held) == 1 and table.stated_mask >> held[0] & 1:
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

    def mask(self, condition: Condition) -> int:
        """The lines a condition keeps. The same answer as CatalogTable.condition_mask, by way of each column's distinct values: tests hold the two together."""
        held = self._masks.get(condition)
        if held is None:
            held = self._read_mask(condition)
            self._masks[condition] = held
        return held

    def _read_mask(self, condition: Condition) -> int:
        size = len(self.table.lines)
        if isinstance(condition, (Equals, Contains)) and condition.column.position >= 0:
            position = condition.column.position
            if isinstance(condition, Equals):
                if isinstance(condition.value, str):
                    return bitmask(self.value_lines[position].get(fold(condition.value), []), size)
                return _as_mask(self.number_arrays[position] == condition.value)
            want = fold(condition.text)
            found = (text.startswith(want) if condition.anchor == STARTS else text.endswith(want) if condition.anchor == ENDS else want in text for text in self.value_lines[position])
            lines = [line for text, hit in zip(self.value_lines[position], found) if hit for line in self.value_lines[position][text]]
            return bitmask(lines, size)
        if isinstance(condition, OneOf) and condition.column.position >= 0:
            if condition.numbers:
                return _as_mask(np.isin(self.number_arrays[condition.column.position], condition.values))
            lines = self.value_lines[condition.column.position]
            return bitmask([line for value in condition.values for line in lines.get(fold(value), [])], size)
        if isinstance(condition, Compare):
            return _as_mask(COMPARE_ARRAYS[condition.op](self.number_arrays[condition.column.position], condition.number) & ~np.isnan(self.number_arrays[condition.column.position]))
        if isinstance(condition, InYears):
            years = self.number_arrays[condition.column.position]
            return _as_mask((years >= condition.first) & (years <= condition.last) & ~np.isnan(years))
        if isinstance(condition, Between):
            numbers = self.number_arrays[condition.column.position]
            return _as_mask((numbers >= condition.low) & (numbers <= condition.high) & ~np.isnan(numbers))
        if isinstance(condition, IsNumber):
            return _as_mask(~np.isnan(self.number_arrays[condition.column.position]))
        if isinstance(condition, CompareLine):
            anchor = self.table.line_number(condition)
            if anchor is None:
                return 0
            numbers = np.arange(size, dtype=float) if isinstance(condition.column, LineOrder) else self.number_arrays[condition.column.position]
            named = bitmask(self.value_lines[condition.key.position].get(fold(condition.value), []), size)
            return _as_mask(COMPARE_ARRAYS[condition.op](numbers, anchor) & ~np.isnan(numbers)) & ~named
        if isinstance(condition, InPeriod):
            return self._period_mask(condition)
        return self.table.condition_mask(condition)

    def _period_mask(self, condition: InPeriod) -> int:
        span = condition.span
        lines = []
        for day, held in self.day_lines[condition.column.position].items():
            if int(day[5:7]) == span.month if span.start is None else span.start <= day <= (span.end or span.start):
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
        """A word -> the (column, fold) of the text values holding it."""
        out: dict[str, list[tuple[int, str]]] = {}
        for position, lines in self.value_lines.items():
            if self.table.columns[position].kind == V_NUMBER and position not in self.quantity_columns and position not in self.few_numbers:
                continue
            for folded in lines:
                for word in set(words_of(folded)):
                    out.setdefault(word, []).append((position, folded))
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
        or a total over subtotals, where the lines one level under it (InSection direct) are not every line under it.
        Bands nested in bands ("Table 5b" over its years) are no such level: the lines directly under the outer band are
        its odd lines, not its peers."""
        out: set[str] = set()
        for line in self.table.lines:
            summed = int(line.summed)
            if not summed:
                continue
            bands, named = line.section[:len(line.section) - summed], line.section[len(line.section) - summed:]
            out.update(fold(text) for text in (*bands[-1:], *named[:-1]))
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

    def covering_group(self, key: Col, measure: Col, where) -> str | None:
        """A unique whole among disjoint ranked members at one grain.
        Require repeated exact additive identities in independent source columns.
        A name, a large number, or a duplicate key alone proves nothing."""
        table = self.table
        if key.table != table.id or measure.table != table.id or not where or key.position < 0:
            return None
        mask = table.all_mask if addresses_printed(where) else table.data_mask
        for atom in where:
            mask &= self.mask(atom)
        if not 4 <= mask.bit_count() <= 4096:
            return None
        indices = []
        while mask:
            indices.append((mask & -mask).bit_length() - 1)
            mask &= mask - 1
        labels = [table.folds[key.position][at] for at in indices]
        if not all(labels) or len(set(labels)) != len(indices):
            return None

        def covers(p):
            values = [table.numbers[p][at] for at in indices]
            if any(v is None or v < 0 or v >= 2**53 or not float(v).is_integer() for v in values):
                return None
            if sum(v > 0 for v in values) < 4:
                return None
            peak = max(values)
            if sum(map(int, values)) != 2 * int(peak):
                return None
            return values.index(peak), values

        primary = covers(measure.position)
        if primary is None:
            return None
        first, amounts = primary
        # The whole must be explicitly identified in the other dimension
        # too (e.g. a coded summary level). Equal sums do not label a row.
        if not any(isinstance(c, Equals) and isinstance(c.value, str)
                   and c.column != key and fold(c.value.rsplit(":", 1)[-1]) == labels[first] for c in where):
            return None
        for p in self.number_columns:
            if p in (key.position, measure.position):
                continue
            other = covers(p)
            if other and other[0] == first and any(int(x) * int(other[1][first]) != int(y) * int(amounts[first])
                                                   for x, y in zip(amounts, other[1])):
                return labels[first]
        return None

    def population(self, aggregate: Agg) -> int | None:
        """Source rows that contribute to an additive scalar, in this table's row space.
        Distinct counts, nested summaries, magnitude, window and cross-column measures
        are different populations. Refuse to infer their footprints from a row count."""
        if (aggregate.table != self.table.id or aggregate.function not in (SUM, COUNT)
                or aggregate.magnitude or aggregate.taken is not None or aggregate.cells
                or aggregate.summaries or addresses_printed(aggregate.where) or self.table.adds_twice):
            return None
        mask = self.table.data_mask
        if aggregate.function == SUM:
            column = aggregate.measure
            if not isinstance(column, Col) or column.position < 0 or column.table != aggregate.table:
                return None
            mask &= self.mask(IsNumber(column))
        for condition in aggregate.where:
            mask &= self.mask(condition)
        return mask

    def additive_scopes(self, program: Calc) -> tuple[int, int] | None:
        """Compare like measures at the same grain. A shared row in two different
        columns or opposite sides of a ratio is not evidence of double-counting."""
        a, b = program.left, program.right
        if (program.op != PLUS or program.magnitude or not isinstance(a, Agg) or not isinstance(b, Agg)
                or a.table != b.table or a.function != b.function or a.measure != b.measure):
            return None
        left, right = self.population(a), self.population(b)
        if not left or not right:
            return None
        return left, right

    def partition(self, position: int, section: InSection) -> tuple[tuple[int | None, int | None, str], ...]:
        """Only a complete set of adjacent, non-overlapping bins in one section can prove a threshold.
        Leave mixed levels, repeated labels and point observations to the ordinary conditions."""
        table = self.table
        mask = self.mask(section) & table.data_mask
        if not 3 <= mask.bit_count() <= 64:
            return ()
        bins = []
        paths = set()
        symbols = set()
        while mask:
            i = (mask & -mask).bit_length() - 1
            mask &= mask - 1
            label = table.folds[position][i]
            edges = integer_bin(label) if label else None
            if edges is None:
                return ()
            paths.add((table.lines[i].tab, table.lines[i].section))
            symbols.update(ch for ch in label if ch in "$£€")
            bins.append((*edges, label))
        if len(paths) != 1 or len(symbols) > 1:
            return ()
        bins.sort(key=lambda b: (b[0] is not None, b[0] or 0))
        if any(a[1] is None or a[1] != b[0] for a, b in zip(bins, bins[1:])):
            return ()
        if all(lo is not None and hi == lo + 1 for lo, hi, _ in bins):
            return ()
        return tuple(bins)

    def covering_count(self, positions: tuple[int, ...]) -> int | None:
        """Among equally named count columns, a unique column covering its siblings and exactly adding two.
        This resolves an omitted header tie only. No cells are imputed and no column is retyped. Exclude
        ambiguous, fractional and negative figures. Bound the pair search on wide repetitive schemas."""
        if not 3 <= len(positions) <= 16:
            return None
        numbers = self.table.numbers
        possible = set(positions)
        records = 0
        for row, data in enumerate(self.table.is_data):
            if not data:
                continue
            records += 1
            figures = {p: numbers[p][row] for p in positions if numbers[p][row] is not None}
            if not figures or any(v < 0 or v >= 2**53 or not float(v).is_integer() for v in figures.values()):
                return None
            largest = max(figures.values())
            possible.intersection_update(p for p, v in figures.items() if v == largest)
            if not possible:
                return None
        if len(possible) != 1:
            return None
        total, = possible
        for left, right in combinations((p for p in positions if p != total), 2):
            complete = 0
            examples = set()
            for data, whole, a, b in zip(self.table.is_data, numbers[total], numbers[left], numbers[right]):
                if not data or a is None or b is None:
                    continue
                if int(a) + int(b) != whole:
                    break
                complete += 1
                if a and b and len(examples) < 3:
                    examples.add((a, b))
            else:
                if complete * 2 > records and len(examples) >= 3:
                    return total
        return None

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
    if not table.stated_mask or (isinstance(program, Agg) and program.summaries) or addresses_printed(program.where):
        return
    index = index_of(table)
    kept = table.stated_mask
    for condition in program.where:
        kept &= index.mask(condition)
        if not kept:
            return
    left_out[program.table] = left_out.get(program.table, 0) | kept

