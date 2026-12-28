"""The typed k-best over programs: scores come in as data on named coordinates, programs come out best first, each with the named contributions that scored it. No learned part: an encoder fills the same names and nothing here changes.

A frame is one program shape on one table: its fixed coordinates, then slots, each a list of options sorted by score. A program is one option from each slot, so a frame's score is additive and its programs enumerate best first by the lazy product search: pop the best tuple, push its
successors. All frames share one heap, ties break by frame order then slot positions, and a slot's options tie by what they read (CatalogTable.column_rank, an atom's own words), never by where a column stands: so the result depends neither on hashing nor on the sheet's column order. Fewer conditions come first among equals, because their frames come first.

What is kept is design/program_language.txt's policy (Policy below): every table; every column of a slot's type, the top 50 of each type on a table over 50 columns; all values with one condition for show, agg and count, the top 50 per column for rank forms, the top 50 per column with two
conditions, the top 20 with three, on occurring combinations only; periods and numbers from the reading's own coordinates; calc as a contrast in one slot, never all pairs of programs. A condition beyond the third needs a strong score.
Pruned on links, for the worst case: a question reads the tables its links reach best (linked_tables), and a value is a condition only where the reading reaches it. A program resting on a value no name and no word reaches would be asked about anyway.
"""
from __future__ import annotations

import heapq
import math
import re
from collections import Counter
from dataclasses import dataclass, field, fields, replace
from functools import cached_property
from itertools import combinations, permutations, product
from typing import Callable, Collection, Hashable, Iterable, Mapping, Sequence

from engine.numeric import hundredth
from engine.program.catalog import Catalog, CatalogTable
from engine.sql_schema import spaced_name
from engine.program.index import Atom, TableIndex, bitmask, index_of, words_of
from engine.program.semantics import IN_PERCENT_OF_ONE, band_numbers, bands_named, fold
from engine.program.names import BELOW_ZERO, SLOT_BANDS, GE, LE
from engine.program.names import (EITHER_OR, GRAIN_WEEKDAY, KEPT_AVERAGE, KEPT_BY_MEASURE, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, KEPT_STATED, LENGTH_CHARACTERS, LENGTH_WORDS, PLACE_HELD, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE)
from engine.program.names import KEPT_STANDS, LISTED, SLOT_LISTED, SLOT_STANDS, STANDS_EVERY, STANDS_NAMED
from engine.program.names import MARK_WITH, MARK_WITHOUT, SLOT_MARKED
from engine.program.names import CHANGE_SHARE, EXTENT_DAYS, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS, SLOT_PER
from engine.program.names import CORRELATION, PERCENTILE, PERCENTILE_LEVELS, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import SLOT_TAKEN
from engine.program.names import ACROSS_OP
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT
from engine.program.names import FIGURE_BELOW, PAIR_BY_DAY, PAIR_HIGHER, PAIR_OPS, SIZE_BELOW, SLOT_PAIR, SLOT_RATE_PER, SLOT_STATED_SHARE
from engine.program.names import MULTIPLES, SLOT_MULTIPLE
from engine.program.names import DEVIATION_COUNTS, SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.semantics import clock_times, digits_stated, lists_item, number_text, numbers_whole, part_sought, stands_whole, times_stated
from engine.sql_dates import MONTHS, QUARTERS
from engine.program.names import ITEMS
from engine.program.language import Either, Groups, Named
from engine.program.language import PeriodSpan, rest_of
from engine.program.language import InHours
from engine.program.names import SLOT_SIZED, SLOT_TIME_UNIT, SLOT_TIMED, TIMED_AM, TIMED_NONE, TIMED_PM, TIME_UNITS
from engine.program.semantics import times_written, written_whole
from engine.program.language import IN_PERCENT
from engine.program.names import ANSWER_TYPES
from engine.program.units import read_in_percent
from engine.sheet.names import OF_DAY
from engine.sheet.values import DAY_SECONDS, HOUR_SECONDS
from engine.program.names import GRAIN_DECADE, GRAIN_HOUR, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM, STORED_GRAINS
from engine.program.language import Both
from engine.program.names import ANYWHERE, BOTH_AND, BOTH_WITHOUT, ENDS, SLOT_BOTH, STARTS
from engine.program.language import BY_DAY, BY_MOMENT, CompareDays, DaysBetween, YearsBetween
from engine.program.language import TURNED, turned
from engine.program.language import CompareEach, CompareFigure, CompareTogether, addresses_labels, compares_with
from engine.program.names import LIMIT_ANY, LIMIT_EVERY, LIMIT_FEWER, LIMIT_HALF, LIMIT_JUST, LIMIT_LEAST, LIMIT_MORE, LIMIT_MOST, LIMIT_NONE, LIMITS, SLOT_ADDED, SLOT_COMES_TO, SLOT_HELD_TO, SLOT_LIMIT, SLOT_LIMITED
from engine.program.names import MEDIAN, SEVERAL_EACH, SEVERAL_ENDS, SEVERAL_FIGURES, SLOT_OF_SEVERAL, SLOT_SEVERAL
from engine.program.language import one_by_one
from engine.program.language import coordinates
from engine.program.names import FIGURES_APART, FIGURES_LINES, FIGURES_ONE, FIGURES_PART, SLOT_FIGURES
from engine.program.names import APART_FIGURE, APART_LINES, APART_RANKED, APART_ROWS, DAY_UNITS, SLOT_APART
from engine.program.names import OWN_DAYS, SLOT_OWN_DAY
from engine.program.names import GAP_OPS, HIGHEST, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import SLOT_ABSENT, SLOT_LEFTOVER, SLOT_WHOLE
from engine.program.language import LineAmount, amount_named, same_but_column
from engine.program.language import added_name, one_over_another, part_of_itself, worked_named
from engine.program.names import KIND_SLOTS, RATIO, SLOT_LINE_AMOUNT, SLOT_MEANT, SLOT_WORKED, meant_parts
from engine.program.names import COLUMN_COUNT, SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET, SLOT_SORTED
from engine.program.catalog import KIND_TABLE, SAID, SAID_OF, STATES
from engine.sheet.arranged import BY_ITEM, BY_PAIR
from engine.sheet.names import F_PERCENT, V_DATE, V_NUMBER
from engine.sheet.values import parse_number, parse_period
from engine.program.language import (columns_of, condition_coordinates, conditions_of, filled_again, SUMMED_IN, Absent, Between, Words, Across, Agg, Taken, addresses_printed, shows_its_choice, Breakdown, Calc, Check, Col, OneOf, Compare, CompareLength, CompareOwn, OWN_BOUNDS, OWN_ENDS, CompareColumns, CompareLine, Condition, Contains, DateOf, Equals, InPeriod, InPeriods, InYears, InSection, IsBlank, IsNumber, LineOrder, NotEquals, OnLine, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, answer_type_of, is_sound, measure_columns, measure_coordinates, peers_name, period_from_name, shown_together, states_ranges, Stated, STATED_POWERS)
from engine.program.names import SLOT_STEP, STEP_FALLS, STEP_RISES
from engine.program.names import (SLOT_STATES, STATES_COUNT, STATES_OPS, STATES_OTHER, STATES_RANGE, STATES_TIME, STATES_VALUE, SLOT_WORDED, SLOT_SETTLED, SLOT_BOUNDS, EACH_BOUND, AGGREGATES, BETWEEN, CELL_AGGREGATES, FIRST, LAST, ORDER_ENDS, LONGEST_RUN, LOWEST, RUN, SERIES_AGGREGATES, SLOT_ORDER, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, ANY, BREAKDOWN, CHECK, CHECK_OPS, COMPARE_OPS, EQ, EVERY, EVERY_COLUMN, GT, IS, LT, NEIGHBOURS, NO, SAID_ABOVE, SAID_BELOW, SAME, SLOT_NEIGHBOUR, SLOT_QUANTIFIER, SLOT_SAID, VERSUS, AGG, AVG, BY_SIZE, CALC, CALC_OPS, COUNT, COUNT_DISTINCT, DIRECTIONS, EACH_BY_SIZE, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, MAX, MIN, MINUS, NE, NUMBER_AGGREGATES, OVER, PLUS, RANK, ROW_OPS, SHOW, SLOT_AGGREGATE,
                                  SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_LEFT, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_KEY, SLOT_LINE, SLOT_LISTING, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SECTION,
                                  SLOT_SHOWN, SLOT_SIZE, SLOT_TABLE, SLOT_VALUE, STATED_BY_SIZE, SUM, TIMES, BREAKDOWN_GRAINS, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_YEAR, PERCENT_OP, contains_parts, coordinate, slot_of, SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_NAMED, MANY_NAMED, SLOT_TIE)
from engine.program.scoring import DEFAULT_WEIGHTS, Reading, ScoredProgram, Weights, read_names, score_program
from engine.sheet.names import P_DAY, P_MONTH, P_QUARTER, P_RANGE, P_YEAR, PRINTED_ROLES

_LINE_GROUP = -2
_SECTION_GROUP = -3
_PLACE_GROUP = -4     # a line listed before or after the line a value names
_WEEKDAY_GROUP = -1000     # a date column's days of the week, from here down by its position: a group beside the column's own
_LENGTH_GROUP = -20000     # a text column's length against a stated number, from here down by its position: a group beside the column's own
_OWN_GROUP = -40000        # a number column against a figure of its own, from here down by its position: a group beside the column's own
_EITHER_GROUP = -100000    # either of two conditions, from here down by its place among those built: each a group of its own
_HOUR_GROUP = -60000       # a time column's part of the day, from here down by its position: a group beside the column's own (a day and an hour)
HOURS_READ_MOST = 2        # the likeliest hours the kinds call reads a part of the day as starting at, and as ending before
_APART_GROUP = -59999      # a line's days between two of its date columns against a stated number: one such condition, a group beside the columns' own and the first column's hours
_LIMIT_GROUP = -70000      # several numbers of a line, each in a column of its own, held to one limit: one such condition, a group beside the columns' own
_MONTHDAY_GROUP = -80000   # a date column's day of the month, from here down by its position: a group beside the column's own period
_TOGETHER_GROUP = -90010   # what several columns of a line come to together against a stated number: one bound from below and one from above, a group each beside the columns'
_FIGURE_GROUP = -90000     # a figure worked out from a line's number columns against a stated number: one bound from below (or a number itself) and one from above, a group each beside the columns' own
EITHER_SIDES_MOST = 3       # a column's likeliest conditions that may be a side of an either
EITHER_OWN_SIDES_MOST = 8   # the same, where both sides are that one column's
EITHER_COLUMNS_MOST = 3     # the likeliest columns an either's two sides are of
EITHER_PAIRS_MOST = 6       # the likeliest pairs built as an either
_BOTH_GROUP = -200000      # two parts of one column's cells, both held or one without the other, from here down by its place among those built: each a group of its own
BOTH_PAIRS_MOST = 6         # the likeliest pairs of one column's parts built so
STATED_GROUPS_MOST = 2     # the stated numbers groups are tried as kept against, the likeliest
REPEATED_COLUMNS_MOST = 3  # the likeliest columns whether any value is on more than one line is asked of


@dataclass(frozen=True, slots=True)
class Policy:
    """How much of each slot is kept. Numbers from design/program_language.txt, section 3."""
    rank_values: int = 50          # per column, one condition on a rank form
    two_values: int = 50           # per column, two conditions
    three_values: int = 20         # per column, three conditions
    calc_values: int = 50          # per column, the contrast slot of a calc
    wide_table: int = 50           # over this many columns a slot keeps its top...
    wide_columns: int = 50         # ...this many of each type
    arithmetic_columns: int = 20   # number columns tried as the two sides of row arithmetic, by score
    strong_condition: float = 1.0  # past the policy's count of conditions, only conditions the reading scores this high
    compared_columns: int = 5      # columns tried against each other, by score, when a reading asks for a comparison
    linked_tables: int = 8         # a question reads the tables its links reach best
    shown_together: float = 0.5    # a column joins another shown only where the reading says so this firmly
    max_pops: int = 4_000_000      # a hard stop, deterministic, on the search
    condition_checks: int = 2_000_000   # a hard stop, deterministic, on one question's search for condition sets that occur: every slot draws on it


POLICY = Policy()


class _Checks:
    """What is left of one question's condition checks. Every condition slot of the question draws on it, so a question whose
    conditions never occur together stops at the same check on every run instead of searching their combinations without end."""

    __slots__ = ("left", "lend", "pair")

    def __init__(self, left: int, lend: bool = False, pair: bool = False):
        self.left = left
        self.lend = lend or pair     # the question compares two or more numbers (bounds:each): two conditions may read one comparison word (_lent)
        self.pair = pair             # or a number and two columns of a line, each by a word of its own (pair:higher beside a bound)


@dataclass(frozen=True, slots=True)
class _Option:
    score: float
    payload: object


def _stated(atom: Atom, asked: "_Asked | None" = None) -> frozenset[str]:
    """What one condition uses up: a number the question states, its comparison word, its asking for a blank, or a part
    of a text it states, fills one condition, not two. Which of a line's two days is the later is said in words of its own:
    "finished late and also went over budget", "invoices above 1,000 paid after they were due" each state two
    comparisons. A period may fill two: a start date and an end date in one month
    (98.2). A text's part is the part and where it sits, whichever column holds it: the part call puts "begins with C"
    on every column of text whose cells begin so, and the late list was the conjunctions of three such columns, above
    the one condition the question asks (Airbnb, London: the generated sweep, 2026-12-24). A number read at several
    sizes is one stated number (_sizes_of)."""
    sizes = asked.sizes if asked is not None else {}
    dated = isinstance(atom.condition, CompareColumns) and atom.condition.dated is not None
    once = {sizes.get(name, name) for name in atom.names if name.startswith(f"{SLOT_PAIR}:" if dated else _ONCE)}
    for name in atom.names:
        parts = contains_parts(name)
        if parts is not None:
            once.add(f"{SLOT_CONTAINS}={parts[1]}={parts[2]}")
    return frozenset(once)


def _lent(atom: Atom, pair: bool = False) -> frozenset[str]:
    """The comparison word of a condition that compares a number the question states: a second such condition, on
    another number, may read the same word ("patients over 60 with cholesterol above 240" says "above" of both; until
    2026-12-22 the one comparison filled one condition and the other number was read as a value, Age is 60). A
    condition without a stated number shares no word, and a number is still one condition's. Read only where the
    compared call reads two or more numbers as bounds (closed.compared_scores: bounds:each; _Checks.lend).
    ``pair``: or where it reads one as a bound and the lines call two columns of a line held against each other: "more
    assists than goals and over 20 games" was no reading on any list, "above" being said once of the two (1 for 4, a
    made-up sheet, 2026-12-26)."""
    if pair and isinstance(atom.condition, CompareColumns) and atom.condition.dated is None:
        return frozenset(name for name in atom.names if name.startswith(_COMPARISON))
    if not any(name.startswith(_NUMBER) for name in atom.names):
        return frozenset()
    return frozenset(name for name in atom.names if name.startswith(_COMPARISON))


def _periods(atom: Atom) -> frozenset[str]:
    return frozenset(name for name in atom.names if name.startswith(_PERIOD))


_WHOLE_SURE = 2.0 * math.log(4.0)     # the whole call's term (closed.whole_scores) from which one of its two answers stands alone: four to one
_ONCE = (f"{SLOT_NUMBER}:", f"{SLOT_BLANK}:", f"{SLOT_COMPARISON}:", f"{SLOT_STEP}:")
_PERIOD = f"{SLOT_PERIOD}:"
_NUMBER = f"{SLOT_NUMBER}:"
_COMPARISON = f"{SLOT_COMPARISON}:"
_OTHER_THAN = coordinate(SLOT_COMPARISON, NE)
RANK_COUNT_MOST = 50           # a rank keeps at most this many when the question states how many
# A calc's readings: each operator with its sign, and a difference stated by its size ("the difference between the Malabar
# class and the UT507 class" is how far apart the two are, whichever is larger: 60, not -60), built once per pair.
_CALC_READINGS = (*((op, False) for op in CALC_OPS), (MINUS, True))
_ROUND = 9                     # scores compare at this many places, so a float's last bits, which follow the order terms were added in, never break a tie
_CLOSE = 1e-8
NAMED_VALUES_MOST = 6          # as many values as a question names together, and the reading's set question offers (closed.value_set_question):
                               # "coal, petroleum liquids, petroleum coke, natural gas, and other fossil gas" beside a facility type (FD-0209)
NAMED_LISTED_MOST = 200        # and as many as it lists one after the other, typed or pasted, the longer lists offered whole ("the sales of Ann, Bo, Cy, Di, Ed, Fay and Gil")
RUN_ANCHORS = 3                # a run of a column's values is read from its three likeliest values the reading names
PAIR_SIDES_MOST = 4            # a column's likeliest conditions that may be a side of a pair no line meets (met_by_none)
THREE_SIDES_MOST = 2           # and of three conditions no line meets together
NOTHING_MOST = 3               # the readings a late list holds that no line meets: "who earns more than 200k" is nobody
PAIR_COLUMNS = 3               # the pairs two columns make are read among a slot's three likeliest columns
RUN_PRIOR = -0.1               # a run scores as the value it is read from, just under it: the value alone is listed first
_LINK_SLOTS = {SLOT_MEASURE: 0, SLOT_KEY: 0, SLOT_SHOWN: 0, SLOT_VALUE: 1, SLOT_CONTAINS: 1, SLOT_LINE: 1, SLOT_SECTION: 1, SLOT_TABLE: 2}
_ATOM_KINDS = {IsNumber: 0, IsBlank: 1, InSection: 3, OnLine: 4}


def table_reach(reading: Reading) -> dict[str, float]:
    """How far a reading's links reach each table: its best column, its best value and the table's own score, added."""
    best: dict[str, list[float]] = {}
    for name, score in reading.scores.items():
        at = _LINK_SLOTS.get(slot_of(name))
        if at is None or score <= 0:
            continue
        table_id = name.split(":", 1)[1].split("=", 1)[0].split(".", 1)[0]
        parts = best.setdefault(table_id, [0.0, 0.0, 0.0])
        parts[at] = max(parts[at], score)
    return {table_id: round(sum(parts), _ROUND) for table_id, parts in best.items()}


def _atom_order(table: CatalogTable, atom: Atom) -> tuple:
    """Where an atom stands among equals, read from what it says: what a column's shape says first, so a slot's top k keeps it; then by column, read from the column's words and cells; then its own words."""
    condition = atom.condition
    columns = [held for held in (getattr(condition, "column", None), getattr(condition, "other", None)) if isinstance(held, Col)]     # a line's place is no column
    return (_ATOM_KINDS.get(type(condition), 2), tuple(table.column_rank[column.position] for column in columns), type(condition).__name__, tuple(repr(getattr(condition, field)) for field in condition.__slots__ if field not in ("column", "other", "table")))


def _measure_order(table: CatalogTable, measure) -> tuple:
    """Where a measure stands among equals, read from the columns it reads."""
    rank = table.column_rank
    if isinstance(measure, Col):
        return (0, "", (rank[measure.position],))
    if isinstance(measure, Size):
        return (1, "", _measure_order(table, measure.measure)[2])
    if isinstance(measure, RowArithmetic) and isinstance(measure.left, Col) and isinstance(measure.right, Col):
        sides = [rank[side.position] for side in (measure.left, measure.right)]
        return (2, measure.op, tuple(sorted(sides) if measure.op in (PLUS, TIMES) else sides))
    if isinstance(measure, LineAmount):     # what a line comes to, of three columns or more
        return (2, f"~{measure.amount}", tuple(rank[column.position] for column in measure.columns))
    if isinstance(measure, (RowArithmetic, PercentOf)):     # a share of a measure, or a measure less or plus its share: after plain arithmetic
        return (2, f"~{measure.op if isinstance(measure, RowArithmetic) else TIMES}", tuple(rank[column.position] for column in measure_columns(measure)))
    if isinstance(measure, DateOf):
        return (3, "", (rank[measure.column.position],))
    if isinstance(measure, Words):
        return (5, "c" if measure.characters else "", (rank[measure.column.position],))
    if isinstance(measure, LineOrder):
        return (6, "", ())
    return (4, "", tuple(sorted(rank[column.position] for column in measure.columns)))


class _Node:
    """Some conditions already chosen, and the lines they keep."""

    __slots__ = ("chosen", "score", "mask", "groups", "stated", "periods", "full", "lent")

    def __init__(self, chosen: tuple[int, ...], score: float, mask: int | None, groups: frozenset[int], stated: frozenset[str], periods: frozenset[str] = frozenset(), full: frozenset[str] = frozenset(), lent: frozenset[str] = frozenset()):
        self.chosen, self.score, self.mask, self.groups, self.stated, self.periods, self.full, self.lent = chosen, score, mask, groups, stated, periods, full, lent


class _Lazy:
    """A slot whose options are found best first as the search reaches them: ``found`` so far, ``_next`` the next one."""

    found: list[_Option]

    def _next(self) -> bool:
        """The next option found, or False where none is left."""
        raise NotImplementedError

    def bound(self) -> float | None:
        """An upper bound on every option not yet found, or None when none is left."""
        raise NotImplementedError

    def size(self) -> int:
        """How many options its parts allow, whether or not they hold."""
        raise NotImplementedError

    def has(self, i: int) -> bool:
        while len(self.found) <= i:
            if not self._next():
                return False
        return True

    def __getitem__(self, i: int) -> _Option:
        self.has(i)
        return self.found[i]

    def place(self, i: int) -> tuple[int, ...]:
        """Where an option stands among all its slot is made of: programs that score the same are taken in that order (_best)."""
        return (i,)


class _Conditions(_Lazy):
    """Sets of k conditions on k distinct columns, best first, generated on demand from combinations that occur: "enumerate occurring combinations from the data, not from a cross product" (design/program_language.txt). Used as a slot: option i is the i-th best such set.

    A prefix tree over the conditions in score order. A node's next conditions are those later in the order, on another column, that keep a line with it, computed only when the node is reached, so a prefix that keeps few lines costs one AND per condition and rules most of them out at once. A heap holds each node's next child at an upper bound of its best completion. Bitmasks make the check one AND."""

    def __init__(self, atoms: list[_Option], count: int, index: TableIndex, table: CatalogTable, score_of: Callable[[tuple[Atom, ...]], float], checks: _Checks, *, any_line: bool = False, asked: "_Asked | None" = None, late: bool = False, numbers: frozenset[float] = frozenset()):
        self.atoms = atoms
        self.numbers = numbers if late else frozenset()     # the numbers the question states (_leaves_a_number)
        self.asked, self.late = asked or _Asked(), late     # the columns the reading asks conditions of: one stated part (late: number, blank too) may fill one on each
        self.checks = checks
        self.any_line = any_line
        self.scores = [option.score for option in atoms]
        self.facts: list[tuple | None] = [None] * len(atoms)
        self.twice: dict[tuple[int, int], bool] = {}
        self.total: int | None = None
        self.count = count
        self.index = index
        self.table = table
        self.score_of = score_of
        self.found: list[_Option] = []
        self.heap: list[tuple] = []
        self.sequence = 0
        self.groups = len({option.payload.group for option in atoms})
        if self.groups >= count:
            self._offer(_Node((), 0.0, None, frozenset(), frozenset()))

    def _completion(self, node: _Node, at: int) -> float | None:
        """The best any set through position at under node can score, or None when too few conditions follow it."""
        needed = self.count - len(node.chosen)
        if at + needed > len(self.scores):
            return None
        return node.score + sum(self.scores[at:at + needed])

    def _offer(self, node: _Node, at: int | None = None) -> None:
        """A node's next condition, from position at on: pushed at the best its position allows, and read only when it comes up, so a prefix reached late costs nothing."""
        if at is None:
            at = node.chosen[-1] + 1 if node.chosen else 0
        bound = self._completion(node, at)
        if bound is not None:
            self.sequence += 1
            heapq.heappush(self.heap, (round(-bound, _ROUND), self.sequence, node, at))

    def _facts(self, at: int) -> tuple:
        """A condition's column, what it uses up, its period and its lines, read once."""
        held = self.facts[at]
        if held is None:
            atom = self.atoms[at].payload
            held = self.facts[at] = (atom.group, _stated(atom, self.asked), _periods(atom), self.index.mask(atom.condition), _lent(atom, self.checks.pair) if self.checks.lend else frozenset())
        return held

    def _fits(self, node: _Node, at: int) -> bool:
        group, stated, periods, mask, lent = self._facts(at)
        if group in node.groups or (node.full and periods and not node.full.isdisjoint(periods)):
            return False
        if any(self._twice(other, at) for other in node.chosen):
            return False
        if node.stated and stated:
            # a comparison word two conditions share is one both lend: each compares its own stated number (_lent)
            shared = node.stated & stated
            if shared and not (shared <= lent and shared <= node.lent):
                # each over the columns it is spent on: "won 3 to 5 games, lost at most 5 and drew fewer than 3" writes its 3 and its 5 twice, for two columns each
                for one in ({name} for name in shared if not name.startswith(_COMPARISON)) if any(not name.startswith(_COMPARISON) for name in shared) else (shared,):
                    held = {self.atoms[other].payload.group for other in node.chosen if self._facts(other)[1] & one}
                    if not _asked_of_each(frozenset(one), held | {group}, self.asked, self.late):
                        return False
        return node.mask is None or bool(node.mask & mask)

    def _twice(self, first: int, second: int) -> bool:
        held = self.twice.get((first, second))
        if held is None:
            held = self.twice[(first, second)] = _said_twice(self.atoms[first].payload, self.atoms[second].payload, self.asked)
        return held

    def _next(self) -> bool:
        while self.heap:
            if self.checks.left <= 0:
                self.heap.clear()                          # the question's checks are spent: no further set, at the same check on every run
                return False
            negative, _, node, at = heapq.heappop(self.heap)
            self.checks.left -= 1
            if isinstance(node, tuple):
                self.found.append(_Option(-negative, node))
                return True
            limit = len(self.atoms)
            start = at
            while at < limit and not self._fits(node, at):
                at += 1
            self.checks.left -= at - start
            if at >= limit:
                continue
            if at != start:
                self._offer(node, at)                      # the first that fits sits lower: it waits its turn at its own bound
                continue
            before = len(self.found)
            self._take(node, at, -negative)
            if len(self.found) > before:
                return True
        return False

    def _take(self, node: _Node, at: int, bound: float) -> None:
        self._offer(node, at + 1)
        option = self.atoms[at]
        chosen = node.chosen + (at,)
        if len(chosen) == self.count:
            atoms = tuple(self.atoms[held].payload for held in chosen)
            if not _occurring(self.index, self.table, atoms, self.any_line) or _leaves_a_number(atoms, self.numbers, self.asked.sizes):
                return
            exact = self.score_of(atoms)
            if exact < bound - _CLOSE:
                self.sequence += 1
                heapq.heappush(self.heap, (round(-exact, _ROUND), self.sequence, atoms, 0))     # a coordinate two conditions share counts once: it goes back at its true score
                return
            self.found.append(_Option(exact, atoms))
            return
        group, stated, periods, lines, lent = self._facts(at)
        mask = lines if node.mask is None else node.mask & lines
        if mask:
            self._offer(_Node(chosen, node.score + option.score, mask, node.groups | {group}, node.stated | stated, node.periods | periods, node.full | (node.periods & periods), node.lent | lent))

    def bound(self) -> float | None:
        """An upper bound on every set not yet found, or None when none is left."""
        return -self.heap[0][0] if self.heap else None

    def size(self) -> int:
        """How many sets the columns allow, occurring or not: the elementary symmetric polynomial of the column sizes."""
        if self.total is None:
            self.total = self._count()
        return self.total

    def _count(self) -> int:
        sizes: dict[int, int] = {}
        for option in self.atoms:
            sizes[option.payload.group] = sizes.get(option.payload.group, 0) + 1
        totals = [1] + [0] * self.count
        for size in sizes.values():
            for k in range(self.count, 0, -1):
                totals[k] += totals[k - 1] * size
        return totals[self.count]


class _Sides(_Lazy):
    """The pairs of two lists of one column's conditions that can be the two sides of a contrast (``apart``), best first,
    each pair read once for all the frames that set the lists against each other (_Search.sides). A pair that can be none
    is none of any figure, under no comparison and whatever else the two share, and the search built each of those again:
    "sum of positive 2024 price changes across beef and veal, pork, other meats, poultry, and fish and seafood" set two
    sets that share a named food against each other 3,945,000 times, reached the search's hard stop after two minutes and
    listed 20 programs of 50, over a sheet of 28 lines (fresh dev FD-0551, 2026-12-27)."""

    def __init__(self, held: list[_Option], other: list[_Option], apart: Callable[[Atom, Atom], bool]):
        self.held, self.other, self.apart = held, other, apart
        self.group = held[0].payload.group if held else None     # the column both sides are conditions of
        self.found: list[_Option] = []
        self.places: list[tuple[int, int]] = []
        self.heap: list[tuple[float, int, int]] = []
        self.shared: dict[int, _Elsewhere] = {}
        if held and other:
            self._offer(0, 0)

    def _offer(self, first: int, second: int) -> None:
        if first < len(self.held) and second < len(self.other):
            heapq.heappush(self.heap, (round(-self.held[first].score - self.other[second].score, _ROUND), first, second))

    def _next(self) -> bool:
        while self.heap:
            _, first, second = heapq.heappop(self.heap)
            self._offer(first, second + 1)
            if second == 0:
                self._offer(first + 1, 0)
            left, right = self.held[first], self.other[second]
            if self.apart(left.payload, right.payload):
                self.found.append(_Option(left.score + right.score, (left.payload, right.payload)))
                self.places.append((first, second))
                return True
        return False

    def bound(self) -> float | None:
        return 10 ** -_ROUND - self.heap[0][0] if self.heap else None     # a pair waits at its score rounded, which can be less than it is

    def size(self) -> int:
        return len(self.held) * len(self.other)

    def place(self, i: int) -> tuple[int, ...]:
        return self.places[i]

    def sharing(self, slot: "list[_Option] | _Lazy") -> "_Elsewhere":
        """The sets of conditions of a slot both sides can share: those of other columns than theirs."""
        held = self.shared.get(id(slot))
        if held is None:
            held = self.shared[id(slot)] = _Elsewhere(slot, self.group)
        return held


class _Elsewhere(_Lazy):
    """The sets of conditions of a slot that hold none of one column, in the slot's order."""

    def __init__(self, slot: "list[_Option] | _Lazy", group: int | None):
        self.slot, self.group = slot, group
        self.at = 0     # how many of the slot's sets were read
        self.found: list[_Option] = []
        self.places: list[int] = []

    def _next(self) -> bool:
        while self.slot.has(self.at) if isinstance(self.slot, _Lazy) else self.at < len(self.slot):
            option, at = self.slot[self.at], self.at
            self.at += 1
            if all(atom.group != self.group for atom in option.payload):
                self.found.append(option)
                self.places.append(at)
                return True
        return False

    def bound(self) -> float | None:
        reached = self.slot.found if isinstance(self.slot, _Lazy) else self.slot
        if self.at < len(reached):
            return reached[self.at].score
        return self.slot.bound() if isinstance(self.slot, _Lazy) else None

    def size(self) -> int:
        return _size(self.slot)

    def place(self, i: int) -> tuple[int, ...]:
        return (self.places[i],)


def _two_sided(base: float, before: tuple, sides: _Sides, build: "Callable[[tuple], Program | None]", shared: "list[_Option] | _Lazy | None" = None) -> "_Frame":
    """A frame whose programs set two sides against each other: what is said before them, the pair of them in one slot
    and, where they share conditions, those. ``build`` takes the two one after the other."""
    at = len(before)
    return _Frame(base, (*before, sides, *(() if shared is None else (sides.sharing(shared),))), lambda options: build((*options[:at], *options[at], *options[at + 1:])))


def _without_choices(atoms: list) -> list:
    """The atoms that are not a choice among named values (OneOf): only a rank's frames take those. A run of a column's
    values (Decoder.run_atoms) is no choice: it keeps lines as one value does."""
    return [option for option in atoms if not isinstance(option.payload.condition, OneOf) or option.payload.run]


def _digits(text: str) -> bool:
    return any(character.isdigit() for character in text)


def _is_text(rank: Rank | Show, text: str) -> "Check | None":
    """Is the top one's (or the kept line's) cell this text; a lookup's conditions name its line, never the cell it checks."""
    if isinstance(rank, Show) and any(getattr(condition, "column", None) == rank.shown[0] for condition in rank.where):
        return None
    try:
        return Check(IS, rank, op=EQ, text=text) if is_sound(rank) else None
    except ValueError:
        return None


def _is_number(rank: Rank, op: str, number: float) -> "Check | None":
    try:
        return Check(IS, rank, op=op, number=number) if is_sound(rank) else None
    except ValueError:
        return None


def _every(table_id: str, where: tuple, at: int) -> "Check | None":
    """Every line the other conditions keep also meets where[at]: two counts of one table, equal."""
    if at >= len(where):
        return None
    base = tuple(condition for i, condition in enumerate(where) if i != at)
    return Check(EVERY, Agg(COUNT, None, table_id, where), right=Agg(COUNT, None, table_id, base))


@dataclass(slots=True)
class _Frame:
    base: float
    slots: tuple
    build: Callable[[tuple], Program | None]


@dataclass(frozen=True, slots=True)
class Decoded:
    """The top programs, and what it took: the size of the space the policy kept, frames, and tuples popped."""
    programs: tuple[ScoredProgram, ...]
    candidates: int
    frames: int
    pops: int


class Decoder:
    """Decodes questions over one catalog. The index of each table is built once, at index time."""

    def __init__(self, catalog: Catalog, *, policy: Policy = POLICY):
        self.catalog = catalog
        self.policy = policy
        self.indexes = {table.id: index_of(table) for table in catalog.tables}

    @cached_property
    def once_each(self) -> frozenset[Col]:
        """The columns each of whose values is on one line alone of its own table, and which another table's lines refer to
        by a key (Catalog.identities): the suppliers' names beside the products that name a supplier. So does the column
        that names the table's lines (CatalogTable.named_by), two customers of one name on it or none. A count of that
        table's lines by such a column is one of each (_Search.counts_ones)."""
        out = set()
        for (other, _at), (owner, position) in self.catalog.identities.items():
            if owner == other or position < 0 or owner not in self.indexes:
                continue
            table = self.indexes[owner].table
            held = [folded for folded, data in zip(table.folds[position], table.is_data) if data and folded is not None]
            if len(held) > 1 and (len(set(held)) == len(held) or position == table.named_by):
                out.add(Col(owner, position))
        return frozenset(out)

    @cached_property
    def identifiers(self) -> frozenset[Col]:
        """The columns a key links one table's lines to another's by, on either side (Catalog.parents), and their copies: a
        customer's number, an office's code. They say which line, and no amount of anything."""
        keys = {(table_id, position) for table_id, position in self.catalog.parents} | {(other, key) for other, key, _lines in self.catalog.parents.values()}
        return frozenset(Col(table.id, column.position) for table in self.catalog.tables for column in table.columns
                         if (table.id, column.position) in keys or self.catalog.owner(table.id, column.position) in keys)

    def warm(self) -> None:
        """Everything a question would otherwise build on first touch, at index time."""
        for index in self.indexes.values():
            index.warm()

    def decode(self, reading: Reading, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS, late: bool = False, kinds: bool = False) -> Decoded:
        """The top k programs, best first, each scored and its contributions named. late: the late forms are built too
        (the late list, engine/program/answer.py); without them the list is the stock list, which no late form and no
        late evidence changes by a program, a score or a place. kinds: the forms of the kinds list are built too, those
        the kinds call reads (_Search.kind) and those built on the late reading since the late list was kept; without
        them the late list is the one no such form changes."""
        programs, candidates, frames, pops = self.enumerate(reading, k=k, weights=weights, late=late, kinds=kinds)
        scored = [score_program(program, reading, self.catalog, weights) for program in programs]
        return Decoded(_one_of_each_twin(_best_first(scored)), candidates, frames, pops)

    def decode_kinds(self, reading: Reading, late: Decoded, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS, places: int = 25,
                     note: tuple[str, int] | None = None) -> Decoded | None:
        """The kinds list's programs: the late list's with the forms of the kinds list among them. ``reading`` is the
        late reading with what the kinds call reads, ``late`` the late list's decode. The list's own forms are the
        programs this reading's decode with them (decode kinds) holds that ``late`` does not: they take at most
        ``places`` of the k places, best first, and the late list's programs the others, each scored by this reading,
        all in the decoder's order. A kind's term put fifty kept-groups forms on one list and left on it no plain
        filter, which the late list had answered by (fresh dev, 2026-12-23): a list's own forms never crowd out the
        forms the list before it held. None where the decode holds no such form: the kinds list is the late list.
        ``note``: the line of what the sheet's titles and notes state that the note call names (closed.note_record); it is
        one of the list's own forms, and stands first, so it is run however many lines the others read (verifier.verify)."""
        decoded = self.decode(reading, k=k, weights=weights, late=True, kinds=True)
        held = {scored.program for scored in late.programs}
        noted = () if note is None else (score_program(_noted(self.catalog.table(note[0]), note[1]), reading, self.catalog, weights),)
        own = [scored for scored in decoded.programs if scored.program not in held][:places - len(noted)]
        if not own and not noted:
            return None
        kept = [score_program(scored.program, reading, self.catalog, weights) for scored in late.programs[:k - len(own) - len(noted)]]
        return Decoded((*noted, *_one_of_each_twin(_best_first([*own, *kept]))), decoded.candidates, decoded.frames, decoded.pops)

    def enumerate(self, reading: Reading, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS, late: bool = False, kinds: bool = False) -> tuple[list[Program], int, int, int]:
        """The search alone: programs in the order the frames give them, the size of the kept space, the frames, the tuples popped."""
        search = _Search(self, reading, weights, late, kinds)
        frames: list[_Frame] = []
        for table in search.linked_tables():
            frames.extend(search.table_frames(table))
        frames.extend(search.cross_table_frames())
        # a figure the question asks stated in a unit, rounded or as a rate per so many: each frame again, its one-number
        # programs stated so, scored by the coordinates that ask it; only where the order call's questions, the written
        # call's for a rate or the clock call's for a unit of time read one
        plain = list(frames)
        percent = search.type_score(A_PERCENT) > 0 and search.type_score(A_PERCENT) == max(map(search.type_score, ANSWER_TYPES))
        frames.extend(_Frame(frame.base + score, frame.slots, lambda options, b=frame.build, w=way: _stated_figure(b(options), self.catalog, percent, **w))
                      for way, score in search.stated_ways() for frame in plain)
        # the one line or group at a place of a ranking below its top ("the second highest"): each frame again, its
        # ranks of one answering that place; only where the order call's question reads a place
        frames.extend(_Frame(frame.base + score, frame.slots, lambda options, b=frame.build, n=nth: _nth_ranked(b(options), n))
                      for nth, score in search.nth_ways() for frame in plain)
        # an order the question states for ties ("if there is a tie use alphabetical order"): every ranking of lines or
        # groups breaks its ties by it (_tie_broken); only where the order call's question reads one
        tie = search.tie_order()
        if tie is not None:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build, t=tie: _tie_broken(b(options), t)) for frame in frames]
        # a figure of hours and minutes held against a stated time or number ("more than 90 minutes in all"), the number
        # in hours (figure_in_hours); only where the question states a time
        if search.written_times or search.timed:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: search.figure_in_hours(b(options))) for frame in frames]
        # a fall asked by its size: where the reading holds it above zero (the order call's question, closed.SIZE_QUESTION),
        # every program of one number states it by its size, in place of the figure as written (_by_its_size)
        if search.s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) > 0:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: _by_its_size(b(options), self.indexes)) for frame in frames]
        # on the sheet of the changes, a stretch of years the question names starts at the figure of its first
        periods = {table.id: position for table in self.catalog.tables if (position := table.stepped_by) is not None}
        if periods:
            named = lambda year: times_stated(reading.question, year) > 0     # noqa: E731
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: _from_its_start(b(options), periods, named)) for frame in frames]
        # a question that says nothing of a column's parts is of its whole: every program that says nothing of it is read
        # on the total's lines, or where the whole call is not sure listed both ways
        whole, doubtful = search.wholes
        if whole:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: _of_the_whole(b(options), whole, self.indexes)) for frame in frames]
        # a question of the things a column names is not of its line for what is left over beside them, listed both ways
        # where the leftover call is not sure
        left_out, unsure = search.leftovers
        if left_out:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: _less_leftover(b(options), left_out, self.indexes)) for frame in frames]
        return _best(frames, k, self.policy, lambda program: _as_named(_without_held_places(program, self.indexes, _said_places(search.said) if late else None)), kinds, search.stated_twice,
                     search.stands, search.once, lambda program: _beside(program, self.indexes, doubtful, unsure),
                     (lambda program: _what_it_reads(program, self.indexes)) if late else None, self.reads_no_line if late else None)

    def without_unasked_lines(self, program: Program, unasked: Callable[[str], bool]) -> Program:
        """The program without each printed line its other conditions keep alone already (_without_held_places) and the
        question does not ask for: ``unasked`` says it of the line's coordinate. What it keeps, and so its answer, is
        the same."""
        plain = _without_held_places(program, self.indexes, lambda condition: isinstance(condition, OnLine) and all(map(unasked, condition_coordinates(condition))))
        return plain if is_sound(plain, own_length=True) else program

    def reads_no_line(self, program: Program) -> bool:
        """Whether a program can only answer with nothing: no line it may read meets its conditions, or none that does fills
        the column it measures. A list, a rank, a split, or a figure other than how many (none is 0). It was run, found
        empty and left off the list, and its place stood unfilled: 40 of the 50 for "which community lost the most people
        from 2011 to 2012" were the communities of a column with no blank where that column is blank, and one list in
        eight lost five places or more so (2026-12-25). Nothing is an answer too: "which departments went over budget"
        where none did listed the ones under it, "who earns more than 200k" everyone who earns above 200, and of 35 such
        questions on three sheets no build had one right (2026-12-26). So the late lists hold the NOTHING_MOST likeliest
        of them, and the choice is told that no line is so; the stock list holds none."""
        if isinstance(program, Stated):
            return self.reads_no_line(program.figure)
        if isinstance(program, (Calc, Check)):
            return any(self.reads_no_line(side) for side in (program.left, program.right) if side is not None)
        counts = isinstance(program, Agg) and program.function in (COUNT, COUNT_DISTINCT) or isinstance(program, Groups) and not program.listing
        if counts or getattr(program, "absent", None) is not None or program.table not in self.indexes:
            return False
        index = self.indexes[program.table]
        # a line shown or ranked may be a printed one, which a label names; a figure over lines reads what lines_read says,
        # unless it takes the summary lines too
        some = isinstance(program, Breakdown) or isinstance(program, Agg) and not program.summaries
        kept = (index.table.lines_read(program.where) if some else index.table.all_mask) & index.measured(getattr(program, "measure", None))
        key = getattr(program, "key", None)
        for column in getattr(program, "keys", ()) or (key,):     # a line without the group's name is in no group
            if isinstance(column, Col) and column.position >= 0:
                kept &= index.mask(IsBlank(column, filled=True))
        for condition in program.where:
            kept &= index.mask(condition)
        return not kept


def _noted(table: CatalogTable, line: int) -> Show:
    """What a title or a note says, as a program: the words of ``line`` of a tab's statements (Catalog.said), after the
    date, the figure or the words of it the line holds apart, or after what the note is said of where it holds that."""
    held = [position for position in (STATES, SAID) if table.texts[position][line] is not None]
    thing = SAID_OF if table.texts[STATES][line] == table.texts[SAID_OF][line] else STATES
    return Show(table.id, tuple(table.col(thing if position == STATES else position) for position in held),
                tuple(Equals(table.col(position), table.texts[position][line]) for position in held))


def _beside(program: Program, indexes: Mapping[str, TableIndex], doubtful: Mapping[str, tuple[Equals, ...]],
            unsure: Mapping[str, tuple[NotEquals, ...]]) -> tuple[Program, ...]:
    """What a program is as well read as, by what the cells it reads say: a number said again on every line as that number
    (_said_once), a list, a count of different values, a ranking or a split of names without the cells that name
    none (_of_named), and, where the question may ask either, a figure over a column's parts on the line of them all
    (``doubtful``, _of_the_whole) and the things a column names without its line for what is left over beside them
    (``unsure``, _less_leftover)."""
    whole = _of_the_whole(program, doubtful, indexes) if doubtful else program
    less = _less_leftover(program, unsure, indexes) if unsure else program
    return tuple(other for other in (_said_once(program, indexes), _of_named(program, indexes), whole if whole != program else None, less if less != program else None)
                 if other is not None)


def _less_leftover(program: Program | None, leftovers: Mapping[str, tuple[NotEquals, ...]], indexes: Mapping[str, TableIndex]) -> Program | None:
    """The program without its table's lines for what is left over beside the things a column names (``leftovers``, by the
    leftover call), where it lists, counts, ranks or splits by those things, or reads lines that are one of them each:
    "which state leans on companies the most" was "Undistributed", fifteen states had over 20,000 pilots with "Outside
    United States", and "US" stood among the states ranked by their price of 2020, a table of twenty years that holds
    each state once that year (the generated sweep, 2026-12-25). A program that says something else of the column
    itself, or keeps no such line, is left as it is; one that leaves out some of those lines leaves out them all. A split
    by those things shows that line as a group beside them: "headcount by office" gave four offices, and said nothing of
    the 53 people at "remote" (the messy questions, 2026-12-27)."""
    if isinstance(program, Stated):
        figure = _less_leftover(program.figure, leftovers, indexes)
        return program if figure == program.figure else replace(program, figure=figure)
    if isinstance(program, (Calc, Check)):
        left = _less_leftover(program.left, leftovers, indexes)
        right = _less_leftover(program.right, leftovers, indexes) if program.right is not None else None
        if left == program.left and right == program.right:
            return program
        try:
            return replace(program, left=left, right=right)
        except ValueError:
            return program
    if program is None or program.table not in leftovers:
        return program
    index, about, texts = indexes[program.table], _names_of(program), {left.column: {left.value, *left.others} for left in leftovers[program.table]}
    where = tuple(condition for condition in program.where
                  if not (isinstance(condition, NotEquals) and {condition.value, *condition.others} < texts.get(condition.column, set())))
    asked = {column.position for condition in where if isinstance(column := getattr(condition, "column", None), Col)}
    asked |= {column.position for column in program.groups if isinstance(column, Col)} if isinstance(program, Breakdown) else set()
    kept = index.table.lines_read(program.where)
    for condition in program.where:
        kept &= index.mask(condition)
    added = tuple(left for left in leftovers[program.table] if left.column.position not in asked and (left.column in about or index.names_each(left.column.position, kept))
                  and kept & index.mask(OneOf(left.column, (left.value, *left.others)) if left.others else Equals(left.column, left.value)))
    if not added:
        return program
    try:
        out = replace(program, where=(*(condition for condition in program.where if condition in where or condition.column not in {left.column for left in added}), *added))
    except ValueError:
        return program
    return out if is_sound(out) else program


def _from_its_start(program: Program | None, periods: Mapping[str, int], named: Callable[[float], bool]) -> Program | None:
    """The program on the sheet of the changes (``periods``, each such table's column of years) without the change into the
    year a stretch starts at, where the question names that year: "has commercial construction fallen every year since
    2023" is of the changes from 2023 on, 2023 to 2024 the first, and the change into 2023, a rise, made it No (the
    generated sweep, 2026-12-25). One year alone keeps its change ("did it fall in 2023"), and so does a start the
    question does not name: "after 2005" is every line from 2006, the change from 2005 its first."""
    if isinstance(program, Stated):
        figure = _from_its_start(program.figure, periods, named)
        return program if figure == program.figure else replace(program, figure=figure)
    if isinstance(program, (Calc, Check)):
        left = _from_its_start(program.left, periods, named)
        right = _from_its_start(program.right, periods, named) if program.right is not None else None
        if left == program.left and right == program.right:
            return program
        try:
            return replace(program, left=left, right=right)
        except ValueError:
            return program
    if program is None or program.table not in periods:
        return program
    years = Col(program.table, periods[program.table])

    def started(condition: Condition) -> Condition:
        if getattr(condition, "column", None) != years:
            return condition
        if isinstance(condition, Compare) and condition.op == GE and named(condition.number):
            return replace(condition, op=GT)
        if isinstance(condition, Between) and not condition.open_low and condition.low < condition.high and named(condition.low):
            return replace(condition, open_low=True)
        if isinstance(condition, (InYears, InPeriod)) and condition.span.kind == P_RANGE and condition.span.start[5:] == "01-01":
            year = int(condition.span.start[:4])
            if named(float(year)) and condition.span.end[:4] > condition.span.start[:4]:
                return replace(condition, span=replace(condition.span, start=f"{year + 1:04d}-01-01"))
        return condition
    where = tuple(started(condition) for condition in program.where)
    if where == program.where:
        return program
    if isinstance(program, Rank) and program.kept is not None:     # the groups it keeps are those of its own lines
        return replace(program, where=where, kept=replace(program.kept, where=where))
    return replace(program, where=where)


def _names_of(program: Program) -> tuple[Col, ...]:
    """The columns whose names a program lists or shows, counts the different values of, ranks or splits by."""
    if isinstance(program, Agg):
        named = (program.measure,) if program.function == COUNT_DISTINCT else ()
    elif isinstance(program, Rank):
        named = (program.key,) if program.entity == ENTITY_GROUP and program.key is not None else program.shown
    elif isinstance(program, Breakdown):
        named = program.keys
    elif isinstance(program, Groups):
        named = (program.key,)
    else:
        named = program.shown if isinstance(program, Show) else ()
    return tuple(column for column in named if isinstance(column, Col))


def _of_the_whole(program: Program | None, wholes: Mapping[str, tuple[Equals, ...]], indexes: Mapping[str, TableIndex]) -> Program | None:
    """The program on the lines of its table's totals: a figure of a table that breaks it down by a column the program says
    nothing of (``wholes``, each table's columns the whole call holds so) is the figure of the whole, which the sheet
    writes on a line of its own (Equals.whole). A total over the parts that add up to it is that figure already, and a
    program that reads no figure (how many states there are), names a printed line by its label or finds no line of
    the total is left as it is."""
    if isinstance(program, Stated):
        figure = _of_the_whole(program.figure, wholes, indexes)
        return program if figure == program.figure else replace(program, figure=figure)
    if isinstance(program, (Calc, Check)):
        left = _of_the_whole(program.left, wholes, indexes)
        right = _of_the_whole(program.right, wholes, indexes) if program.right is not None else None
        if left == program.left and right == program.right:
            return program
        try:
            return replace(program, left=left, right=right)
        except ValueError:
            return program
    if program is None or program.table not in wholes or addresses_labels(program.where) or not _reads_a_whole(program):
        return program
    index, said = indexes[program.table], {column.position for column in columns_of(_without_wholes(program)) if column.table == program.table}
    if not any(position in index.number_columns and position not in index.year_columns for position in said):
        return program
    added: list[Equals] = []
    for whole in wholes[program.table]:
        position = whole.column.position
        if position in said or getattr(program, "function", None) == SUM and position in index.table.table.totals:
            continue
        held = -1
        for condition in (*program.where, *added):
            held &= index.mask(condition)
        kept = held & index.mask(whole)
        if kept and held & index.table.all_mask & ~kept:     # "All" of a state's name says "All" of its code too
            added.append(whole)
    if not added:
        return program
    # a line held against another is held against that one's figure of the whole: each state's price for all providers
    # against the nation's price for all of them
    held_against = tuple(replace(condition, within=tuple(dict.fromkeys((*condition.within, *added))), stated=True)
                         if isinstance(condition, CompareLine) and not isinstance(condition.column, LineOrder) else condition for condition in program.where)
    if any(isinstance(condition, CompareLine) and condition != was and index.table.line_number(condition) is None for condition, was in zip(held_against, program.where)):
        return program
    try:
        return replace(program, where=(*held_against, *added))
    except ValueError:
        return program


def _without_wholes(program: Program) -> Program:
    """The program with no line it is held against said to be one of a column's total (one_line_within)."""
    if not any(isinstance(condition, CompareLine) and condition.within for condition in program.where):
        return program
    return replace(program, where=tuple(replace(condition, within=tuple(held for held in condition.within if not (isinstance(held, Equals) and held.whole)))
                                        if isinstance(condition, CompareLine) and condition.within else condition for condition in program.where))


def _reads_a_whole(program: Program) -> bool:
    """Can a program be read on the lines of a column's total (_of_the_whole)? Not one that keeps lines by what another
    table lacks, takes the line beside a named one or the first lines the sheet lists and counts among them, or holds a
    cell against a figure of its whole column (CompareOwn, KEPT_OVERALL), which is one of the parts' lines."""
    if getattr(program, "absent", None) is not None or getattr(program, "step", None) is not None or getattr(program, "summaries", False):
        return False
    if getattr(program, "kept", None) == KEPT_OVERALL or getattr(program, "function", None) == COUNT and getattr(program, "taken", None) is not None:
        return False
    return not any(isinstance(condition, CompareOwn) for condition in program.where)


def _as_named(program: Program) -> Program:
    """The program with each column's total as one the question names (Equals.whole): the two are one reading."""
    if isinstance(program, Stated):
        return replace(program, figure=_as_named(program.figure))
    if isinstance(program, (Calc, Check)):
        return replace(program, left=_as_named(program.left), right=None if program.right is None else _as_named(program.right))
    if not any(isinstance(condition, Equals) and condition.whole for condition in program.where):
        return program
    def named(condition: Condition) -> Condition:
        if isinstance(condition, Equals) and condition.whole:
            return replace(condition, whole=False)
        return replace(condition, within=tuple(map(named, condition.within))) if isinstance(condition, CompareLine) and condition.within else condition
    return replace(program, where=tuple(map(named, program.where)))


def _of_named(program: Program, indexes: Mapping[str, TableIndex]) -> Program | None:
    """The program less the lines that hold, in the column it lists, counts the different values of or ranks by, a text
    that says there is none (CatalogTable.none_texts), where it keeps such a line and has no condition on that column;
    None for any other program. "Which cable network showed the games in the most seasons" is no network, "None", on five
    of twelve seasons, and a list of the counties held "unknown". The sheet writes them as it writes a name, and a
    question may ask of them too ("how many are unknown"), so both readings stand on the list. A split by the column
    shows them as a group beside the others, as it shows what is left over (_less_leftover): "headcount by office" gave
    four offices and said nothing of the 53 people at "remote" (the messy questions, 2026-12-27). So too a count of the
    cells a sheet is laid out by, less the lines that have none (CatalogTable.cells_at), and there every program less
    the cells that say so in words (CatalogTable.gaps)."""
    if isinstance(program, Stated):
        figure = _of_named(program.figure, indexes)
        return None if figure is None else replace(program, figure=figure)
    if isinstance(program, (Calc, Check)):
        left = _of_named(program.left, indexes)
        right = _of_named(program.right, indexes) if program.right is not None else None
        if left is None and right is None:
            return None
        if isinstance(program, Check) and program.quantifier == EVERY and right is not None:     # what every line kept also has is asked of the same lines
            left = replace(program.left, where=(*program.left.where, *(condition for condition in right.where if condition not in program.left.where)))
        try:
            return replace(program, left=left or program.left, right=right or program.right)
        except ValueError:
            return None
    index, columns = indexes[program.table], () if isinstance(program, Breakdown) else _names_of(program)
    if index.table.gaps:
        columns = tuple(dict.fromkeys((*columns, Col(program.table, index.table.cell_column))))
    cells = index.table.cells_at if isinstance(program, (Agg, Rank, Breakdown)) and program.function == COUNT else None
    if (not columns or not index.table.none_texts) and cells is None:
        return None
    asked = {column.position for condition in program.where if isinstance(column := getattr(condition, "column", None), Col)}
    kept = index.table.lines_read(program.where)
    for condition in program.where:
        kept &= index.mask(condition)
    named = []
    for column in columns:
        texts = index.table.none_texts.get(column.position, ()) if column.position not in asked else ()
        if texts and any(kept & index.mask(Equals(column, text)) for text in texts):
            named.append(NotEquals(column, texts[0], texts[1:]))
    if cells is not None and cells not in asked and kept & index.mask(IsBlank(Col(program.table, cells))):
        named.append(IsBlank(Col(program.table, cells), filled=True))
    if not named:
        return None
    try:
        out = replace(program, where=(*program.where, *named))
    except ValueError:
        return None
    return out if is_sound(out) else None


def _said_once(program: Program, indexes: Mapping[str, TableIndex]) -> Program | None:
    """The program with each total whose lines all hold one number read as that number: the average over the same lines,
    the one figure they hold. None where none of its totals adds one number to itself. An order sheet writes a product's unit
    price on each order of it, and "is the office chair pricier than the bar stool" held four times 120 against nine
    times 80; "how much more do nonresidents pay than residents" was 432, twice the 216 two filings of one fire
    department each state, with no warning (the generated sweep, 2026-12-25). Both readings stand on the list, since a
    sheet may as well repeat what does add up (the rent of each month): which of them the question asks is the choice's
    to say. A ranking or a split by the thing itself reads its totals so too, where the sheet says the number again on
    every line of its thing (TableIndex.said_again): the product of the highest price is not the one ordered most often."""
    figure, again = _one_figure(program, indexes)
    return figure if again else None


def _one_figure(program: Program, indexes: Mapping[str, TableIndex]) -> tuple[Program | None, bool]:
    """(the program with each total of one number read as that number, whether any of them adds it to itself); (None,
    False) where a total adds up different numbers, so beside it no figure stands alone."""
    if isinstance(program, Stated):
        figure, again = _one_figure(program.figure, indexes)
        return (replace(program, figure=figure), True) if again else (program, False)
    if isinstance(program, (Calc, Check)):
        left, again = _one_figure(program.left, indexes)
        right, also = _one_figure(program.right, indexes) if program.right is not None else (None, False)
        if left is None or (right is None and program.right is not None) or not (again or also):
            return None, False
        try:
            return replace(program, left=left, right=right), True
        except ValueError:
            return None, False
    if not isinstance(program, (Agg, Rank, Breakdown)) or program.function != SUM or not isinstance(program.measure, Col) or program.measure.position < 0:
        return program, False
    index, measure = indexes[program.table], program.measure.position
    if measure not in index.number_columns:
        return program, False
    if isinstance(program, Agg):
        if not program.where or program.taken is not None or program.summaries or program.magnitude or program.cells:
            return None, False
        kept, numbers, held, lines = index.table.lines_read(program.where), index.table.numbers[measure], None, 0
        for condition in program.where:
            kept &= index.mask(condition)
        while kept:
            low = kept & -kept
            kept ^= low
            number = numbers[low.bit_length() - 1]
            if number is None:
                continue
            if held is not None and number != held:
                return None, False
            held, lines = number, lines + 1
        return (replace(program, function=AVG), lines > 1 and held != 0) if lines else (None, False)
    keys = (program.key,) if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.key is not None else program.keys if isinstance(program, Breakdown) else ()
    if not keys or program.grain is not None or any(key.position < 0 for key in keys):
        return program, False
    named = {key.position for key in keys} | {condition.column.position for condition in program.where if isinstance(condition, (Equals, Contains)) and condition.column.position >= 0}
    if measure in named or not index.said_again(tuple(sorted(named)), measure):
        return program, False
    try:
        return replace(program, function=AVG), True
    except ValueError:
        return program, False


def _said_places(said: Collection[str]) -> Callable[[Condition], bool]:
    """Which places the late lists leave out where a program's other conditions hold them (_without_held_places): a
    section, and a line the question writes a word of (``said``: its words). Of any other line both readings are listed: a
    reader shown a small sheet whole works the answer out and names its line, and "which students scored above 90 in more
    than half of the subjects" was offered with "and on the line "cat"" alone, which no choice took for what was asked
    (made-up sheets, 2026-12-26)."""
    return lambda condition: not isinstance(condition, OnLine) or any(word in said for word in words_of(condition.text))


def _without_held_places(program: Program, indexes: Mapping[str, TableIndex], only: Callable[[Condition], bool] | None = None) -> Program:
    """The program without the sections and lines its other conditions hold already: a section or a line that keeps
    every line a program's other conditions keep says nothing they do not ("on the line hunting and fishing and under
    license taxes" keeps the line "on the line hunting and fishing" keeps; "Data_item is Milk production and on the line
    oct-dec quarter 4 milk production" keeps what the item and the quarter keep). Two programs equal but for such
    places are one reading, and the k best list it once, by the higher of the two: listed twice, the fifty held
    twenty-five readings of the Census Bureau's state tax collections and the right one fell out (fresh dev FD-0107,
    2026-11-29), and a line beside the values that name it held the place a year's condition needed (FD-0430,
    2026-12-01). Both are still built, so the reading's own count of conditions scores each as it stands (a year's
    panel and its period, "under Year 2023 and the period falls in 2023", is the higher of its pair). ``only``: such
    places alone (_said_places; Decoder.without_unasked_lines)."""
    try:
        if isinstance(program, Stated):
            return replace(program, figure=_without_held_places(program.figure, indexes, only))
        if isinstance(program, Calc):
            return replace(program, left=_without_held_places(program.left, indexes, only), right=_without_held_places(program.right, indexes, only))
        if isinstance(program, Check):
            return replace(program, left=_without_held_places(program.left, indexes, only),
                           right=None if program.right is None else _without_held_places(program.right, indexes, only))
        where = program.where
        if len(where) < 2 or not any(isinstance(condition, (InSection, OnLine)) for condition in where):
            return program
        index = indexes[program.table]
        masks = {condition: index.mask(condition) for condition in where}
        kept = list(where)
        for condition in where:
            if not isinstance(condition, (InSection, OnLine)) or len(kept) < 2 or (only is not None and not only(condition)):
                continue
            others = -1
            for other in kept:
                if other is not condition:
                    others &= masks[other]
            if others & masks[condition] == others:
                kept.remove(condition)
        return program if len(kept) == len(where) else replace(program, where=tuple(kept))
    except (ValueError, KeyError):        # a form that cannot stand without the section is its own reading
        return program


def _ranked(options: Sequence[_Option]) -> list[_Option]:
    """A slot's options best first, equal ones in the order given."""
    return sorted(options, key=lambda option: round(-option.score, _ROUND))


def _best_first(scored: Sequence[ScoredProgram]) -> tuple[ScoredProgram, ...]:
    """Scored programs in the decoder's order: by rounded score, then the fewer contributions, then the order given."""
    order = sorted(range(len(scored)), key=lambda at: (round(-scored[at].score, _ROUND), len(scored[at].contributions), at))
    return tuple(scored[at] for at in order)


def _one_of_each_twin(scored: tuple) -> tuple:
    """The decoded programs, best first, without the lower of each pair of checks that say one thing in opposite words:
    "whether there is any line where ..." and "whether there is no line where ..." over the same lines (or the same
    total) always answer Yes and No between them. Which of the two the question asks is the reading's quantifier, read
    once; listed together, the answer's word was chosen among readings that differ in nothing else ("did Oregon report
    any cases" answered Yes by "whether the total is 0", 2026-11-28). An equal score keeps the first. Whether every
    line stands on a line of another table is a third word of the lines absent from it (language.Check).

    Nor the lower of two ways to work out one rate: the calc of two totals, which the reading's own calc names, and the
    one figure over the other, which the worked call names (names.RATIO), read the same and shared what the choice gave
    them."""
    kept, seen = [], set()
    for item in scored:
        program = item.program
        if isinstance(program, Check) and (program.quantifier in (ANY, NO) or (program.quantifier == EVERY and program.right is None)):
            said = program.left
        elif (said := _as_one_rate(program)) is None:
            kept.append(item)
            continue
        if said not in seen:
            seen.add(said)
            kept.append(item)
    return tuple(kept)


def _as_one_rate(program: Program):
    """What tells a program of a rate from another: the total of one column over the total of another of the same lines,
    as the one figure they are (names.RATIO), in whatever states, compares or works on it. None of a program that holds
    no such rate. No program is made of it: a rate per 1,000 people is a calc alone (language.Stated)."""
    if isinstance(program, (Stated, Calc, Check)):
        read = {name: _as_one_rate(side) for name in ("figure", "left", "right") if (side := getattr(program, name, None)) is not None}
        if any(rate is not None for rate in read.values()):
            return type(program), *(read.get(held.name) or getattr(program, held.name) for held in fields(program))
    if isinstance(program, Calc):
        one, other = program.left, program.right
        totals = program.op == OVER and not program.magnitude and all(isinstance(side, Agg) and side.function == SUM and side == Agg(SUM, side.measure, side.table, side.where) for side in (one, other))
        if not totals or one.where != other.where or one.table != other.table or not isinstance(one.measure, Col) or not isinstance(other.measure, Col):
            return None
        return Agg(RATIO, RowArithmetic(one.measure, OVER, other.measure, powers=program.powers), one.table, one.where)
    return program if isinstance(program, Agg) and program.function == RATIO else None


def _size(slot) -> int:
    return slot.size() if isinstance(slot, _Lazy) else len(slot)


def _per_unit(program: Agg | Breakdown, unit: Col | None, index: TableIndex) -> Agg | Breakdown:
    """Amounts in different currencies do not add: where a table names each line's currency (TableIndex.currency_column),
    a sum, average, lowest or highest is given per currency, unless a condition fixes one currency or the measure column
    states its own (TableIndex.stated_currency: "Amount (USD)", an amount converted to one currency, a share of it)."""
    if unit is None or any(isinstance(condition, Equals) and condition.column == unit for condition in program.where):
        return program
    if program.measure is not None and index.stated_currency(program.measure) is not None:
        return program
    if isinstance(program, Agg):
        return Breakdown(program.function, program.measure, program.table, (), program.where, unit=unit)
    return replace(program, unit=unit)


def _bound(frame: _Frame, indices: tuple[int, ...]) -> float | None:
    """A tuple's score, or an upper bound on it while a lazy slot has not reached that far; None when a slot cannot hold it."""
    total = frame.base
    for slot, i in zip(frame.slots, indices):
        if isinstance(slot, _Lazy):
            if i < len(slot.found):
                total += slot.found[i].score
            else:
                bound = slot.bound()
                if bound is None:
                    return None
                total += bound
        elif i < len(slot):
            total += slot[i].score
        else:
            return None
    return total


def _standing(frame: _Frame, indices: tuple[int, ...]) -> tuple[int, ...]:
    """Where a tuple stands among those of its frame that score the same: the places of its options in what their slots
    are made of; nowhere yet, before all of them, while one of its options is not found."""
    places: list[int] = []
    for slot, i in zip(frame.slots, indices):
        if not isinstance(slot, _Lazy):
            places.append(i)
        elif i < len(slot.found):
            places.extend(slot.place(i))
        else:
            return ()
    return tuple(places)


def _best(frames: list[_Frame], k: int, policy: Policy, reading_of: Callable[[Program], Program] | None = None, kinds: bool = False, twice: Callable[..., bool] = lambda number, times=1: False,
          stands: Callable[[Program], bool] | None = None, once: Callable[[Program, float], float] | None = None,
          beside: Callable[[Program], tuple[Program, ...]] | None = None, reads: Callable[[Program], Hashable] | None = None,
          nothing: Callable[[Program], bool] | None = None) -> tuple[list[Program], int, int, int]:
    """The k best programs of the frames, best first. ``reading_of`` gives the one reading two programs may both state
    (_without_held_places): only the first of them is listed. ``kinds``: a line shown by the text its own length ranks
    ("which name is the longest") is sound, a form of the kinds list (language.is_sound own_length). ``stands``: whether a
    program the late reading holds stands (_Search.number_stands).

    ``once``: a program's score by its frame with each thing it states counted once (_Search.once). A frame adds up its slots, so a
    program that spends a word on both its sides stood above its own score, and fifty such filled the list: "did state 2
    experience an overall net job loss in 1978" listed whether the change of the years below 0 is below the change of the
    years below the state's number, and 425 more before the plain "is the total of 2 in 1978 below 0", which its own score
    puts first (fresh dev FD-0190, 2026-12-25). Such a program waits for its own score's turn. ``beside``: the programs
    a program is as well read as, listed after it (_beside). ``reads``: what a program reads, whatever conditions keep its
    lines (_what_it_reads), of which the late lists hold a few wordings (_list): one place in five went to the same figure of
    the same lines again, "where Column A is blank and under the taxes" beside "under the taxes", and the reading asked
    for stood 54th (the generated sweep, 2026-12-25). ``nothing``: whether no line meets a program's conditions
    (Decoder.reads_no_line), of which the list holds the NOTHING_MOST likeliest.

    Tuples come by their score, then by their frame, then by where they stand in it (_standing)."""
    heap: list[tuple[float, int, tuple[int, ...], tuple[int, ...]]] = []
    placed = [any(isinstance(slot, (_Sides, _Elsewhere)) for slot in frame.slots) for frame in frames]     # the others' tuples stand where their indices say
    waiting: dict[tuple[int, tuple[int, ...]], Program] = {}
    candidates = 0
    for at, frame in enumerate(frames):
        count = 1
        for slot in frame.slots:
            count *= _size(slot)
        candidates += count
        if count:
            root = (0,) * len(frame.slots)
            bound = _bound(frame, root)
            if bound is not None:
                heapq.heappush(heap, (round(-bound, _ROUND), at, _standing(frame, root) if placed[at] else root, root))
    visited: set[tuple[int, tuple[int, ...]]] = set()
    seen: set[Program] = set()
    worded: dict[Hashable, list[int]] = {}
    out: list[Program] = []
    empty = 0
    pops = 0
    while heap and len(out) < k and pops < policy.max_pops:
        negative, at, standing, indices = heapq.heappop(heap)
        pops += 1
        program = waiting.pop((at, indices), None)
        if program is not None:
            if nothing is not None and program not in seen and nothing(program):
                empty += 1
            if empty <= NOTHING_MOST or nothing is None or not nothing(program):
                _list(program, seen, out, reading_of, beside, reads, worded)
            continue
        frame = frames[at]
        if not all(slot.has(i) for slot, i in zip(frame.slots, indices) if isinstance(slot, _Lazy)):
            continue
        real, stands_at = _score(frame, indices), _standing(frame, indices) if placed[at] else indices
        if real < -negative - _CLOSE or stands_at != standing:
            heapq.heappush(heap, (round(-real, _ROUND), at, stands_at, indices))
            continue
        for j in range(len(indices)):
            following = indices[:j] + (indices[j] + 1,) + indices[j + 1:]
            if (at, following) not in visited:
                bound = _bound(frame, following)
                if bound is not None:
                    visited.add((at, following))
                    heapq.heappush(heap, (round(-bound, _ROUND), at, _standing(frame, following) if placed[at] else following, following))
        program = frame.build(tuple(frame.slots[j][i].payload for j, i in enumerate(indices)))
        if program is None or program in seen or not is_sound(program, own_length=kinds, twice=twice) or stands is not None and not stands(program):
            continue
        if once is not None and (own := once(program, real)) < real - _CLOSE:
            waiting[(at, indices)] = program
            heapq.heappush(heap, (round(-own, _ROUND), at, standing, indices))
            continue
        if nothing is not None and nothing(program):
            empty += 1
            if empty > NOTHING_MOST:
                continue
        _list(program, seen, out, reading_of, beside, reads, worded)
    return out[:k], candidates, len(frames), pops


def _list(program: Program, seen: set[Program], out: list[Program], reading_of: Callable[[Program], Program] | None,
          beside: Callable[[Program], tuple[Program, ...]] | None = None, reads: Callable[[Program], Hashable] | None = None, worded: dict[Hashable, list[int]] | None = None) -> None:
    """The program at the end of the list, unless it, or the one reading it and another both state, is listed; and after
    it those it stands ``beside``, where it has any. Of the programs that read the same (``reads``, their places in
    ``worded``) the list holds the ALIKE_MOST likeliest and the one with the fewest conditions. Two figures compared are
    said once, from the side the reading holds likelier: the 2016 share above the 2018 one is the 2018 one below it."""
    if program in seen or isinstance(program, Check) and turned(program) in seen:
        return
    seen.add(program)
    if reading_of is not None:
        reading = reading_of(program)
        if reading != program and reading in seen:
            return
        seen.add(reading)
    if reads is not None:
        places = worded.setdefault(reads(program), [])
        if len(places) >= ALIKE_MOST:
            said = len(conditions_of(program))
            if any(len(conditions_of(out[place])) <= said for place in places):
                return
            if len(places) > ALIKE_MOST:     # a plainer one still takes the place of the plainest
                out[places[-1]] = program
                return
        places.append(len(out))
    out.append(program)
    for other in beside(program) if beside is not None else ():
        _list(other, seen, out, reading_of, None, reads, worded)


ALIKE_MOST = 2     # the likeliest wordings a late list holds of one reading (the same form over the same lines, kept by other conditions), beside the plainest


def _what_it_reads(program: Program, indexes: Mapping[str, TableIndex]) -> Hashable:
    """What a program reads, whatever conditions keep its lines: itself without them, and the lines they keep of all the
    sheet's and of those a figure reads (CatalogTable.lines_read). A program that keeps no line is a reading of its own:
    none in June and none over 100 are both 0, of different questions."""
    if isinstance(program, Stated):
        return Stated, program.power, program.places, program.per, _what_it_reads(program.figure, indexes)
    if isinstance(program, (Calc, Check)):
        said = tuple(getattr(program, field.name) for field in fields(program) if field.name not in ("left", "right"))
        return type(program), said, _what_it_reads(program.left, indexes), None if program.right is None else _what_it_reads(program.right, indexes)
    try:
        bare = replace(program, where=())
    except ValueError:     # a form that says nothing without its conditions
        return program
    index = indexes[program.table]
    kept = index.table.all_mask
    for condition in program.where:
        kept &= index.mask(condition)
    return (bare, kept, kept & index.table.lines_read(program.where)) if kept else program


def _score(frame: _Frame, indices: tuple[int, ...]) -> float:
    return frame.base + sum(frame.slots[j][i].score for j, i in enumerate(indices))


def _absent_listing(table_id: str, shown: Col, key: Col, by: Col, where: tuple[Condition, ...]) -> Show | None:
    """A listing of shown whose key no line holding where holds; none where a condition reads a band or a printed line."""
    if any(isinstance(condition, (InSection, OnLine, Either)) or condition.column.table != by.table for condition in where):
        return None
    return Show(table_id, (shown,), (), listing=True, absent=Absent(key, by, where))


@dataclass(frozen=True, slots=True)
class _AbsentKey:
    """How a table's lines can be missing from a table (_Search.absent_keys): their key, the column holding its values,
    the columns a list of the missing lines may show (the key alone where it is no name of a line), and whether each key
    stands on one line."""
    key: Col
    by: Col
    shows: tuple[int, ...]
    lone: bool


def _said_words(atom: Atom) -> frozenset[str]:
    """The words of the values and the parts of texts a condition takes from the question."""
    texts = (contains_parts(name)[1] if contains_parts(name) is not None else name.partition("=")[2] for name in atom.names if slot_of(name) in (SLOT_VALUE, SLOT_CONTAINS))
    return frozenset(word for text in texts for word in words_of(text))


ABSENCE_CONDITIONS_MOST = 2     # the conditions an absence takes on each of its sides: its own lines', and the missing ones'
BAND_KEYS_MOST = 3     # the number columns stated ranges are tried as the groups of, the likeliest keys
FIGURES_APART_MOST = 4     # the measures of each of two tables whose figures are held against each other, the likeliest


# the powers of ten between two sizes of one number: its digits, its magnitude (closed.MAGNITUDES), a table's unit
_SIZES_APART = tuple(sorted({sign * power for power in (0, 2, 3, 5, 6, 9, 12) for sign in (1, -1)}))


class _Search:
    """One question's frames."""

    def __init__(self, decoder: Decoder, reading: Reading, weights: Weights, late: bool = False, kinds: bool = False):
        self.decoder = decoder
        self.late = late     # the late forms are built too (Decoder.decode)
        self.kinds = kinds   # and the kinds list's (Decoder.decode)
        self.reading = reading
        self.weights = weights
        self.policy = decoder.policy
        self.checks = _Checks(self.policy.condition_checks, reading.scores.get(coordinate(SLOT_BOUNDS, EACH_BOUND), 0.0) > 0,
                              kinds and reading.scores.get(coordinate(SLOT_PAIR, PAIR_HIGHER), 0.0) > 0 and any(name.startswith(f"{SLOT_BOUNDS}:") and "=" in name and score > 0 for name, score in reading.scores.items()))
        self.slots: dict[tuple, object] = {}
        self.paired: dict[tuple, _Sides] = {}
        self.asked_of: dict[str, _Asked] = {}
        self.numbers = frozenset(float(name.split(":", 1)[1]) for name in reading.scores if name.startswith(_NUMBER) and reading.scores[name] > 0)
        self.written_as = _sizes_of(self.numbers, reading.question, [tuple(map(float, name.split(":", 1)[1].split("="))) for name in reading.scores if name.startswith(f"{SLOT_SIZED}:")] if late else None)     # a number read at another size than the question writes -> the one it writes
        self.size_of = self.written_as if late else {}
        self.sizes = {coordinate(SLOT_NUMBER, number_text(size)): coordinate(SLOT_NUMBER, number_text(number)) for size, number in self.size_of.items()}
        self.numbers -= self.size_of.keys()
        self.says = self._what_numbers_say()
        self.numbers -= {number for number, says in self.says.items() if says <= {STATES_COUNT, STATES_TIME}}     # how many are asked for, or a day, is no condition left out
        self.shares = tuple(float(name.split(":", 1)[1]) for name in reading.scores if name.startswith(f"{SLOT_STATED_SHARE}:"))     # the shares it states, in percent
        self.said = Counter(words_of(reading.question))     # how often the question writes each of its words
        self.sequences: dict[tuple, int] = {}                       # a sequence of conditions -> its number
        self.none_kept: dict[tuple, list[tuple[int, list[_Option]]]] = {}      # (table, a list's sequence) -> its sets of conditions no line meets (kept_by_none)
        self.lists: dict[int, tuple[list, int]] = {}                # a list of conditions seen (by identity, held) -> its sequence's number
        self.plain: dict[int, tuple[list, list]] = {}               # a list of conditions seen -> itself without choices
        self.by_slot: dict[str, list[str]] = {}
        for name in sorted(reading.scores):
            if not late or (slot_of(name) != SLOT_VALUE or reading.scores[name] <= 0 or self._day_written(name)) and self._items_named(name):
                self.by_slot.setdefault(slot_of(name), []).append(name)
        self.wholes = self._wholes()
        self.leftovers = self._leftovers()
        self.years = self._years_of_stretches()
        self.numbers_in_names = self._numbers_in_names()
        self.of_ranges = self._numbers_of_ranges()
        self.written_times = times_written(reading.question)
        self.timed: dict[float, frozenset[str]] = {}                # what a stated number says as a time (timed:<number>=<what>)
        for stated, _, what in (name.split(":", 1)[1].partition("=") for name in self.positive(SLOT_TIMED)):
            self.timed[float(stated)] = self.timed.get(float(stated), frozenset()) | {what}
        self.given: dict[Condition, tuple[str, ...]] = {}           # a condition scored by other names than its own -> those (atoms_of)

    def s(self, name: str) -> float:
        return self.weights.of(slot_of(name)) * self.reading.score(name)

    def once(self, program: Program, score: float) -> float:
        """A program's score by its frame (``score``) with each thing it states counted once: less what a second part of it
        reads again (language.filled_again), down to the program's own score. A frame that scores a program by other
        names than its own keeps them: a condition's as its atom was given them ("the 90s" of approval years is the ten
        the question writes, held as 1990 to 1999), a comparison the reading holds no higher than zero left out, as a
        check built each way alike leaves it out (check_frames), and lines taken by their place read as a list."""
        again = sum(parts * held for name, parts in filled_again(program).items() if (held := self.s(name)) > 0)
        if again <= 0:
            return score
        names = dict.fromkeys(read_names(program, self.reading, self.decoder.catalog.column_kind))
        if self.given:
            for condition in conditions_of(program):
                names.update(dict.fromkeys(self.given.get(condition, ())))
        own = sum(held for name in names if (held := self.s(name)) > 0 or slot_of(name) != SLOT_COMPARISON)
        return max(score - again, min(score, own))

    def _numbers_of_ranges(self) -> frozenset[str]:
        """The coordinates that read as something else a number the question writes only in the three ranges or more it states
        as groups: "which age group has the most people: under 18, 18-30, 30-50 or over 50" filled its list with "Age is
        between 18 and 30" and "the 18 values of Age", and the four ranges stood nowhere on it (made-up sheets,
        2026-12-25). Two ranges may be two figures set against each other, and stay both."""
        bands = next((bands for bands, _ in self.stated_bands()), ())
        if len(bands) < 3:
            return frozenset()
        written = Counter(number for band in bands for number in digits_stated(band))
        texts = {number_text(number) for number, times in written.items() if times_stated(self.reading.question, number) <= times}
        return frozenset(name for name in self.reading.scores if slot_of(name) == SLOT_NUMBER and name.split(":", 1)[1] in texts
                         or slot_of(name) == SLOT_VALUE and name.partition("=")[2] in texts)

    def _wholes(self) -> tuple[dict[str, tuple[Equals, ...]], dict[str, tuple[Equals, ...]]]:
        """The total's lines of each column the question says nothing of, by table: (those the whole call is sure of, those
        it may ask of either way: _WHOLE_SURE). Both empty where the reading holds no such column."""
        sure: dict[str, list[Equals]] = {}
        doubtful: dict[str, list[Equals]] = {}
        for table in self.decoder.catalog.tables:
            for position, total in table.wholes.items():
                column = Col(table.id, position)
                read = self.reading.scores.get(coordinate(SLOT_WHOLE, column.name))
                if read is not None and read > -_WHOLE_SURE:
                    (sure if read >= _WHOLE_SURE else doubtful).setdefault(table.id, []).append(Equals(column, total, stated=True, whole=True))
        return {name: tuple(held) for name, held in sure.items()}, {name: tuple(held) for name, held in doubtful.items()}

    def _leftovers(self) -> tuple[dict[str, tuple[NotEquals, ...]], dict[str, tuple[NotEquals, ...]]]:
        """The lines for what is left over beside the things a column names which the question does not ask of, each as the
        condition that leaves them out, by table: (those the leftover call is sure of, those it may ask of either way), as
        _wholes tells a column's total."""
        sure: dict[str, list[NotEquals]] = {}
        unsure: dict[str, list[NotEquals]] = {}
        for table in self.decoder.catalog.tables:
            for position, texts in table.leftovers.items():
                column = Col(table.id, position)
                read = {text: self.reading.scores.get(coordinate(SLOT_LEFTOVER, column.name, text), -math.inf) for text in texts}
                out = tuple(text for text in texts if read[text] >= _WHOLE_SURE)
                either = tuple(text for text in texts if -_WHOLE_SURE < read[text] < _WHOLE_SURE)
                if out:
                    sure.setdefault(table.id, []).append(NotEquals(column, out[0], out[1:]))
                if either:
                    held = tuple(sorted((*out, *either)))
                    unsure.setdefault(table.id, []).append(NotEquals(column, held[0], held[1:]))
        return {name: tuple(held) for name, held in sure.items()}, {name: tuple(held) for name, held in unsure.items()}

    def _day_written(self, name: str) -> bool:
        """Is a stated value no date, or a date whose day the question writes? "Were there more orders in march than in
        may" names two months, and each order of March and of May stood on its list as a value it names, above the
        months: two days were compared, yes for no."""
        where, _, text = name.split(":", 1)[1].partition("=")
        table_id, _, position = where.rpartition(".")
        table = next((table for table in self.decoder.catalog.tables if table.id == table_id), None)
        if table is None or not position.isdigit() or int(position) >= len(table.columns) or not table.is_date_column(int(position)):
            return True
        day = re.fullmatch(r"\d{4}-\d\d-(\d\d).*", text)
        return day is None or not self.reading.question or any(int(run) == int(day[1]) for run in re.findall(r"\d+", self.reading.question))

    def _items_named(self, name: str) -> bool:
        """Is a stated value or line no cell that lists several items, or one each of whose items the question has a word
        of? "How many more of Ann Lee's cases were shared than done alone?" names one item, and every cell that lists
        her beside others stood on its lists as a value it names: the cases of "Ann Lee, Bo Day" were taken from hers
        (2026-12-25). An item of such cells is a condition of its own (item_anchor)."""
        slot = slot_of(name)
        if slot not in (SLOT_VALUE, SLOT_LINE):
            return True
        where, _, text = name.split(":", 1)[1].partition("=")
        table_id, _, position = where.rpartition(".") if slot == SLOT_VALUE else (where, "", "")
        table = next((table for table in self.decoder.catalog.tables if table.id == table_id), None)
        if table is None:
            return True
        words = set(words_of(self.reading.question))
        held = [items for at, cells in table.listings.items() if slot == SLOT_LINE or str(at) == position for items in (cells.get(text),) if items]
        return all(words & set(words_of(item)) for items in held for item in items)

    def positive(self, slot: str) -> list[str]:
        return [name for name in self.by_slot.get(slot, ()) if self.reading.score(name) > 0]

    def comparisons(self) -> list[str]:
        """The comparisons of a figure with a number the reading names (SLOT_COMPARISON), a size's ("above@size") by its comparison alone."""
        return [op for op in dict.fromkeys(name.split(":", 1)[1].split("@", 1)[0] for name in self.positive(SLOT_COMPARISON)) if op in COMPARE_OPS]

    def _years_of_stretches(self) -> frozenset[float]:
        """The years the question writes, once, to say where a stretch of whole years it asks about begins or ends: the
        stretch's own first or last year ("since 2008", "through 2010"), or the one beside it ("after 2005", "before
        1990"). Such a year is spent on the time and bounds no figure (bounds_column): "has the fertility rate gone down
        every single year since 2008" was asked of the lines whose change is below 2008, and "did obligations go down
        every year after 2005" served by them, right by luck (the generated sweep, 2026-12-25). A year alone ("in
        2005") may be a number its words write ("more than 2000 cars"), and one written twice may be both."""
        beside: set[int] = set()
        for name in self.positive(SLOT_PERIOD):
            span = period_from_name(name.split(":", 1)[1])
            if span.kind != P_RANGE or not span.start or not span.end:
                continue
            first, last = int(span.start[:4]), int(span.end[:4])
            beside |= {first, first - 1} if span.start[4:] == "-01-01" and first > 1 else set()
            beside |= {last, last + 1} if span.end[4:] == "-12-31" and last < 9999 else set()
        return frozenset(float(year) for year in beside if times_stated(self.reading.question, year) == 1)

    def _what_numbers_say(self) -> dict[float, frozenset[str]]:
        """What each stated number says in the question (states:<number>=<what>), on every list."""
        out: dict[float, set[str]] = {}
        for name, score in self.reading.scores.items():
            if slot_of(name) == SLOT_STATES and score > 0:
                stated, _, what = name.split(":", 1)[1].partition("=")
                out.setdefault(float(stated), set()).add(what)
        return {number: frozenset(says) for number, says in out.items()}

    def ops_of(self, number: float, asked: Sequence[str], counted: bool = False) -> list[str]:
        """The comparisons a figure is held against a stated number under: of those ``asked``, the ones what the number says
        there may read (names.STATES_OPS), all of them where the compared call read nothing of it. Where none of them is
        among those asked, which name another number's ("people over 60 with a score of 240"), its own. ``counted``: the
        figure is a count of lines or of different values, which a stated number of things is equal to or is not
        ("customers with 2 orders"). A number that is one bound of several keeps its own comparison (own_bounds): "above 90
        in at least two subjects" is no "more than two"."""
        if number in self.own_bounds:
            asked = [op for op in asked if op in self.own_bounds[number]]
        says = self.says.get(self.written_as.get(number, number))
        if says is None:
            return list(asked)
        reads = [op for what in sorted(says) for op in (*STATES_OPS[what], *((EQ, NE) if counted and what == STATES_COUNT else ()))]
        own = [STATES_OPS[what][0] for what in sorted(says) if what not in (STATES_COUNT, STATES_TIME, STATES_RANGE, STATES_OTHER)]
        return [op for op in asked if op in reads] or (own + [EQ] if counted and STATES_COUNT in says else own)     # "customers over 60 with 2 orders": the 2 is no "over"

    def stated_twice(self, number: float, times: int = 1) -> bool:
        """Whether the question states a number more than once, or more than ``times``: in digits, or once in digits and
        once as a word."""
        return times_stated(self.reading.question, number) + (self.s(coordinate(SLOT_WORDED, number_text(number))) > 0) > times

    def stated_ways(self) -> list[tuple[dict, float]]:
        """How the reading asks a figure stated: (the fields of its Stated, score). The likeliest unit and the likeliest
        rounding it scores above zero, together and, since a sheet may already hold its figures in the unit asked, the
        rounding alone; the likeliest number a rate is per ("per 1,000 people") and the likeliest unit of time ("in
        hours"), each with the rounding."""
        def best(slot: str) -> tuple[str, float] | None:
            names = sorted(self.positive(slot), key=lambda name: (round(-self.s(name), _ROUND), name))
            return (names[0].split(":", 1)[1], self.s(names[0])) if names else None
        unit, places, per, time = best(SLOT_UNIT), best(SLOT_PLACES), best(SLOT_RATE_PER), best(SLOT_TIME_UNIT)
        rounded, score = ({"places": int(places[0])}, places[1]) if places is not None else ({}, 0.0)
        ways = []
        if unit is not None and int(unit[0]) in STATED_POWERS:
            ways.append(({"power": int(unit[0]), **rounded}, unit[1] + score))
        if per is not None:
            ways.append(({"per": int(per[0]), **rounded}, per[1] + score))
        if time is not None:
            ways.append(({"time": time[0], **rounded}, time[1] + score))
        if places is not None:
            ways.append((rounded, score))
        return ways

    def nth_ways(self) -> list[tuple[int, float]]:
        """The place of a ranking the reading asks for, below its top: (place, score) of the likeliest it scores above
        zero, or nothing."""
        names = sorted(self.positive(SLOT_NTH), key=lambda name: (round(-self.s(name), _ROUND), name))
        return [(int(names[0].split(":", 1)[1]), self.s(names[0]))] if names else []

    def tie_order(self) -> str | None:
        """The order the question states for ties of its ranking (closed.TIE_QUESTION): the likeliest the reading
        scores above zero, up or down, or None."""
        names = sorted(self.positive(SLOT_TIE), key=lambda name: (round(-self.s(name), _ROUND), name))
        return names[0].split(":", 1)[1] if names else None

    def says_time(self, number: float) -> bool:
        """Whether a stated number says a year, a day, a time of day or a part of one by the compared call."""
        return STATES_TIME in self.says.get(self.written_as.get(number, number), ())

    def numbers_times(self, table: CatalogTable, position: int) -> bool:
        """Whether a number column is what a time the question states is held against: it asks a condition of the column,
        and of none of the table's that holds days or hours, which have conditions of their own. A column that numbers its
        weeks, days or hours is so: "from week 3 to week 5" was the lines of weeks 3 and 5 (290 for 370), "after day 05"
        every line there is (1,380 for 790), "between hour 9 and hour 11" two hours of three (the review of 2026-12-26)."""
        asked = lambda at: self.s(coordinate(SLOT_FILTER, Col(table.id, at).name)) > 0     # noqa: E731
        return asked(position) and not table.in_hours(position) and not any(asked(at) for at, column in enumerate(table.columns) if at != position and (column.kind == V_DATE or table.in_hours(at)))

    def ranges_stated(self, timed: bool = False) -> list[tuple[float, float]]:
        """The range at each size the reading holds its two ends at, the largest first. The ends are the two likeliest
        numbers the question writes: "between 400k and 700k" writes two, each read at its digits and at its thousands
        (closed.magnitude_scores), and the two likeliest of those four were 400 and 400,000, one number's two sizes. The
        two are figures of one column, so in one unit: "400k to 1 million" is 400,000 to 1,000,000, or 400 to 1,000 in a
        column of thousands. Digits the question writes twice are its two ends ("between 1k and 1 million"). Where two or
        more of the numbers are read as a range's end (states:range), those are the ends, each with the one the question
        writes next: "how many people aged between 18 and 35 have more than 2 children" states 18 to 35 and a bound of 2,
        and of the three, alike likely, 2 and 18 were taken by their spelling (made-up sheets, 2026-12-25). An end the
        question writes twice ends two of them, unless it says something else once ("won 3 to 5 games, lost at most 5").
        ``timed``: the stretches of time too, a week to a week or an hour to an hour, which a column that numbers them holds
        (numbers_times): "leave between 6 and 9 and arrive between 9 and 12" was between 6 and 12 (the review of 2026-12-26)."""
        if self.s(coordinate(SLOT_COMPARISON, BETWEEN)) <= 0:
            return []
        ordered = [float(name.split(":", 1)[1]) for name in sorted(self.positive(SLOT_NUMBER), key=lambda name: (round(-self.s(name), _ROUND), name))]
        # a number that says something else is no end of a range: a count, a day, a cell's value
        ordered = [number for number in ordered if timed and self.says_time(number)
                   or any(GE in STATES_OPS[what] or LE in STATES_OPS[what] and what != STATES_COUNT for what in self.says.get(self.written_as.get(number, number), (STATES_RANGE,)))]
        clocks = clock_times(self.reading.question)     # a time's hour and its minutes after midnight are one number the question writes
        digits = digits_stated(self.reading.question)

        def one_number(number: float, held: float) -> bool:
            """Are the two one number at two of its sizes, and not two the question writes ("between 1 and 1000")?"""
            sized = (self.written_as.get(number, number) == self.written_as.get(held, held) if self.late
                     else any(abs(number - held * 10.0 ** power) <= 1e-9 * max(1.0, abs(number)) for power in _SIZES_APART))
            timed = any({number, held} <= {float(form) for form in time} for time in clocks)
            return (sized or timed) and not (number != held and number in digits and held in digits)
        written: list[list[float]] = []     # each number the question writes, at the sizes the reading holds it at
        for number in ordered:
            same = next((held for held in written if any(one_number(number, size) for size in held)), None)
            (same.append(number) if same is not None else written.append([number]))
        if len(written) == 1 and max(digits.count(number) for number in written[0]) > 1:
            return [tuple(sorted(sorted(written[0], reverse=True)[:2]))] if len(written[0]) > 1 else []
        if len(written) < 2:
            return []
        said = [frozenset().union(*(self.says.get(self.written_as.get(number, number), ()) for number in held)) for held in written]
        for what in (STATES_RANGE, STATES_TIME) if timed else (STATES_RANGE,):
            ends = [at for at, says in enumerate(said) if what in says]
            if len(ends) >= 2:     # in the question's order, one written again an end again where it says nothing else
                stands = [at for number in digits for at in ends if number in written[at]]
                ends = [written[at] for place, at in enumerate(stands) if at not in stands[:place] or len(said[at]) == 1] + [written[at] for at in ends if at not in stands]
                break
        else:
            ends = written[:2]
        out = []
        for one, other in zip(ends[::2], ends[1::2]) if len(ends) % 2 == 0 else zip(ends, ends[1:]):
            first, second = sorted(one, reverse=True), sorted(other, reverse=True)
            pairs = [(a, b) for a in first for b in second]
            if len(first) == len(second):
                pairs = list(zip(first, second))
            elif min(len(first), len(second)) > 1:
                pairs = [(a, b) for a, b in pairs if abs(first[0] * b - second[0] * a) <= 1e-9 * abs(first[0] * second[0])]
            out.extend(pairs)
        return [pair for pair in dict.fromkeys(tuple(sorted(pair)) for pair in out) if pair[0] < pair[1]]

    def stated_ranges(self) -> set[tuple[float, float]]:
        """The ranges the reading reads, each as its two ends, low first: the range between two stated numbers
        (ranges_stated) and each period it scores that spans whole years, from one year to a later one ("from 2018 through
        2026", the period 2018-01-01..2026-12-31)."""
        out = {*self.ranges_stated(), *self.ranges_stated(timed=True)}
        for name in self.positive(SLOT_PERIOD):
            span = period_from_name(name.split(":", 1)[1])
            if span.kind == P_RANGE and span.start and span.end and span.start[4:] == "-01-01" and span.end[4:] == "-12-31" and span.start[:4] < span.end[:4]:
                out.add((float(span.start[:4]), float(span.end[:4])))
        return out

    def one_of_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """"Germany or France", "1994 or 2009": a column whose values the reading scores positively, two or more of them,
        kept as one condition; each pair of its three likeliest values, and, where it holds three or more, all of them
        together, up to NAMED_VALUES_MOST or as many as a longer list names ("the Senate's salaries across Collin, Dallas and Denton counties", "coal,
        petroleum liquids, petroleum coke and natural gas": the reading's set question reads them as named together, and
        pairs alone built no reading of three; fresh dev, 2026-11-29. Of seven people listed by name six were kept, and
        "how much did Ann, Bo, Cy, Di, Ed, Fay and Gil sell all together" was answered 1,285 for 2,955; made-up orders,
        2026-12-27: the reading's set of them says how many, named:<n>), and only where the reading's count of the values
        the question names is three or more (named:many, closed.named_count_scores, closed.listed_scores): without it a third
        value that scored beside a named pair made a set of three ("Greene and New York counties" took New York City's
        region too), as did kinds a question only means ("networks that do not air sports"). Not in a column of dates or of
        figures: "April through June of 2024" is a period, and its three months named as values took every year's;
        "a finish time under 46:58" is a comparison, and four of the times under it named as values counted four
        (WikiTableQuestions dev nt-8956). For the late lists the numbers of a number column are a set too: "how many
        riders do routes 4, 7 and 15 carry" was answered with two of the three; and where the reading holds a negation,
        the lines of none of the values are kept beside those of any: "the total amount for all vendors except Acme,
        Birch and Cole" was answered with the three's own total (made-up sheets, 2026-12-25). A value is read as Equals
        reads it: a number in a number column as a number, any other as its text. A number is chosen among only where the
        question writes it (a number it states, or a year): "more than 1 existing loan" names no "2 or 3". Two values that are the
        ends of a range the reading reads (stated_ranges: "from 2018 through 2026") are that range, no choice of the two:
        an average over the years 2018 and 2026 crowded out the one over the years from 2018 to 2026 (fresh dev FD-0582)."""
        prefix = f"{table.id}."
        ranges = self.stated_ranges()
        written = {float(name.split(":", 1)[1]) for name in self.positive(SLOT_NUMBER)}
        written |= {float(body) for body in (name.split(":", 1)[1] for name in self.positive(SLOT_PERIOD)) if body.isdigit()}
        stated: dict[int, list[str | float]] = {}
        known: dict[tuple[int, bool], set] = {}      # (column, whether numbers) -> the values stated so far, as they are compared
        spelled: dict[tuple[int, float], str] = {}      # (column, a number) -> as its cell writes it
        many = self.s(coordinate(SLOT_NAMED, MANY_NAMED)) > 0
        most = max((int(held) for _slot, _, held in (name.partition(":") for name in self.positive(SLOT_NAMED)) if held.isdigit()), default=NAMED_VALUES_MOST)
        for name in sorted(self.positive(SLOT_VALUE), key=lambda name: (round(-self.s(name), _ROUND), name)):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            if not 0 <= position < len(table.columns):
                continue
            number = _number_or_none(value)
            held = number if number is not None and position in index.number_columns and table.columns[position].kind == "number" and fold(value) not in table.codes.get(position, ()) else value
            if number is not None and number not in written:
                continue
            compared = held if isinstance(held, float) else fold(held)
            seen = known.setdefault((position, isinstance(held, float)), set())
            if not isinstance(held, float) and number is not None and compared not in seen and times_stated(self.reading.question, number) <= sum(_number_or_none(str(other)) == number for other in seen):
                continue       # codes of one number ("1E2" beside "100"): as many of them as the question writes it
            if compared not in seen:
                seen.add(compared)
                stated.setdefault(position, []).append(held)
                if isinstance(held, float):
                    spelled[position, held] = value
        for position, values in stated.items():      # a code and a plain number are both as their cells write them: "zips 02139 and 10001" (made-up orders, 2026-12-26)
            if len({isinstance(value, str) for value in values}) > 1:
                stated[position] = [value if isinstance(value, str) else spelled[position, value] for value in values]
        out = []
        outside = self.late and self.reading.score(coordinate(SLOT_COMPARISON, NE)) > 0

        def together(position: int, values: tuple) -> None:
            """The lines of any of the values and, where the reading holds a negation, of none of them ("outside Manhattan and Brooklyn")."""
            column = Col(table.id, position)
            out.append(index.atom_of(OneOf(column, values), position))
            if outside:
                out.append(index.atom_of(NotEquals(column, values[0], values[1:]), position))

        for position, values in sorted(stated.items()):
            for kind in (str, float):
                named = [value for value in values if isinstance(value, kind)]
                # the numbers the question names as what a cell holds (states:<number>=value), three or more of one column's,
                # are named together: "among state FIPS codes 48, 49, 50 and 51" offered each two of them and no four
                valued = [value for value in named if STATES_VALUE in self.says.get(_number_or_none(str(value)), ())]
                if len(valued) >= 3:
                    together(position, tuple(sorted(valued[:NAMED_LISTED_MOST], key=fold if kind is str else None)))
                    named = [value for value in named if value not in valued]
                top = named[:3]
                for i in range(len(top)):
                    for j in range(i + 1, len(top)):
                        pair = tuple(sorted((top[i], top[j]), key=fold if kind is str else None))
                        numbers = [_number_or_none(str(value)) for value in pair]
                        if None not in numbers and tuple(sorted(numbers)) in ranges:
                            continue
                        together(position, pair)
                # not a column of dates or of figures: "April through June" is a period and "under 46:58" a comparison,
                # each read by its own condition; their values named one by one are examples, NAMED_VALUES_MOST at most
                # or as many as the reading holds a longer list to name (named:<n>),
                # and only where the reading's count of the values the question names is three or more (named:many):
                # the count opens the set and scores nothing, so the set stands by its values' scores as a pair does
                # Whole days of a date column written one by one are no period: "the orders dated 2025-03-02, 2025-03-05 and
                # 2025-03-09" had each two of the three and no set of them (made-up orders, 2026-12-27); for the late lists.
                if len(named) >= 3 and many and (position not in index.date_columns or self.late and all((day := parse_period(str(value))) is not None and day.kind == P_DAY and day.start for value in named)) \
                        and (position not in index.number_columns or self.late and kind is float):
                    together(position, tuple(sorted(named[:most], key=fold if kind is str else None)))
        return out

    def run_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """"30 and older", "500 or more employees", "built before 1970", "aged 30 to 39": lines kept by a run of a
        column's values, each a bin of numbers ("30-34", "35-39" ... "45+"; "Before 1950", "1950 to 1959" ...), no
        one of which the question names (regress/sets/fresh_dev, 2026-11-30: each answered one bin). From each of a
        text column's RUN_ANCHORS likeliest values the reading scores (a value; a number the question states that a
        column of bins holds as a value, "3" among "1", "2", "3", "4", "5 or more"; a phrase only one value holds, "30" of
        "30-34"), over the values its section holds in the
        sheet's order, as far as each beside it holds a digit: the value and every one after it, those after it, the
        value and every one before it, those before it; and from two such values of one list, both and every one
        between. Each is one condition (OneOf) scored as the value it is read from, just under it (RUN_PRIOR): which
        run, if any, the question means is the choice's among the listed answers. By the digits alone: a list of
        names holds no run. A value whose numbers the question writes, each of them, is itself what it names (_written_out),
        and no run is read from it alone; nor from either of two whose run is the range the question states
        (_range_between)."""
        prefix = f"{table.id}."
        candidates: list[tuple[float, str, int, str]] = []     # (score, coordinate, column, the value it names)

        def runs_in(position: int) -> bool:
            return 0 <= position < len(table.columns) and position not in index.date_columns and table.columns[position].kind != "number" and not table.in_hours(position)

        for name in self.positive(SLOT_VALUE):
            body = name.split(":", 1)[1]
            if body.startswith(prefix):
                position, _, value = body[len(prefix):].partition("=")
                if runs_in(int(position)):
                    candidates.append((self.s(name), name, int(position), value))
        # a number the question states that a column of bins holds as a value ("three or more bedrooms": "3" among
        # "1", "2", "3", "4", "5 or more") names that value
        for name in self.positive(SLOT_NUMBER):
            number = float(name.split(":", 1)[1])
            if number.is_integer():
                text = str(int(number))
                for position in range(len(table.columns)):
                    if runs_in(position) and text in table.folds[position]:       # a cell's fold is kept (CatalogTable.folds): never folded again per question
                        candidates.append((self.s(name), name, position, text))
        # a phrase only one of a column's values holds ("30" of "30-34") names that value
        for name in self.positive(SLOT_CONTAINS):
            column, text, _anchor = contains_parts(name)
            if column.startswith(prefix):
                position = int(column[len(prefix):])
                text = fold(text)
                if runs_in(position):
                    holding = {folded: cell for cell, folded in zip(table.texts[position], table.folds[position]) if folded is not None and text in folded}
                    if len(holding) == 1:
                        candidates.append((self.s(name), name, position, next(iter(holding.values()))))
        anchors: dict[int, list[tuple[str, str]]] = {}
        for _, name, position, value in sorted(candidates, key=lambda item: (round(-item[0], _ROUND), item[1], item[2])):
            held = anchors.setdefault(position, [])
            if _digits(value) and len(held) < RUN_ANCHORS and all(fold(other) != fold(value) for other, _ in held):
                held.append((value, name))
        out: list[Atom] = []
        for position, held in sorted(anchors.items()):
            column = Col(table.id, position)
            filtered = coordinate(SLOT_FILTER, column.name)
            runs: dict[tuple[str, ...], tuple[str, ...]] = {}
            read: dict[tuple[str, ...], list[frozenset[str]]] = {}      # the values each is read from, each way it can be
            placed = [(ordered, at, name) for value, name in held for ordered, at in self._run_lists(table, position, value)]
            ranged = {(ordered, end) for ordered, a, _name in placed for other, b, _other in placed if other == ordered and a < b and self._range_between(ordered[a], ordered[b]) for end in (a, b)}
            for ordered, at, name in placed:
                named = _written_out(ordered[at], self.reading.question) or (ordered, at) in ranged
                for run in () if named else (ordered[at:], ordered[at + 1:], ordered[:at + 1], ordered[:at]):
                    if len(run) >= 2:
                        values = tuple(sorted(run, key=fold))
                        runs.setdefault(values, (filtered, name))
                        read.setdefault(values, []).append(frozenset((fold(ordered[at]),)))
            for (first, a, name_a), (second, b, name_b) in combinations(placed, 2):
                if first == second and a != b:
                    values = tuple(sorted(first[min(a, b):max(a, b) + 1], key=fold))
                    runs.setdefault(values, (filtered, name_a, name_b))
                    read.setdefault(values, []).append(frozenset((fold(first[a]), fold(first[b]))))
            for values, names in runs.items():
                out.append(Atom(index.stated(OneOf(column, values)), position, names, run=tuple(dict.fromkeys(read[values]))))
        return out

    def _range_between(self, first: str, last: str) -> bool:
        """Is the run from one bin to a later one the range the question states? The reading reads a range, and the
        question writes the number the first begins with and, next, the one the last ends with, each once: "do the ages
        of 50 to 59 have a higher catholic percentage than the ages of 45 to 49" means "50 to 54" and "55 to 59", and
        was answered by every bin from "50 to 54" on (WikiTableQuestions training, 2026-12-25)."""
        ends, written = (digits_stated(first)[:1], digits_stated(last)[-1:]), digits_stated(self.reading.question)
        if not all(ends) or self.s(coordinate(SLOT_COMPARISON, BETWEEN)) <= 0:
            return False
        low, high = ends[0][0], ends[1][0]
        return (low, high) in zip(written, written[1:]) and written.count(low) == written.count(high) == 1

    def _run_lists(self, table: CatalogTable, position: int, value: str) -> list[tuple[tuple[str, ...], int]]:
        """The values of a column around one, as a run reads them, in each section that holds it ("3" among the rooms
        and among the bedrooms): those the section's lines hold, each once, in the sheet's order, as far on each side
        as each holds a digit; and where the value stands among them."""
        texts, folds = table.texts[position], table.folds[position]      # each cell's fold is kept: never folded again per question
        want = fold(value)
        sections = list(dict.fromkeys(line.section for line, folded in zip(table.lines, folds) if folded == want))
        out = []
        for section in sections:
            ordered: list[str] = []
            seen: dict[str, int] = {}
            for line, text, folded in zip(table.lines, texts, folds):
                if folded is not None and line.section == section and folded not in seen:
                    seen[folded] = len(ordered)
                    ordered.append(text)
            at = seen[want]
            low, high = at, at
            while low > 0 and _digits(ordered[low - 1]):
                low -= 1
            while high + 1 < len(ordered) and _digits(ordered[high + 1]):
                high += 1
            if high > low:
                out.append((tuple(ordered[low:high + 1]), at - low))
        return out

    def said_words(self) -> tuple[tuple[str, str], float] | None:
        """The question's own two words for a versus's outcomes ("more or less than 2126"): the likeliest word the reading
        scores positively for the left number above the other, and the likeliest different one for it below, with the two
        words' score; None unless the reading names both."""
        def likeliest(side: str, other: str | None = None) -> tuple[str, str] | None:
            prefix = f"{SLOT_SAID}:{side}="
            held = sorted((name for name in self.positive(SLOT_SAID) if name.startswith(prefix) and name[len(prefix):] != other), key=lambda name: (round(-self.s(name), _ROUND), name))
            return (held[0][len(prefix):], held[0]) if held else None
        above = likeliest(SAID_ABOVE)
        below = likeliest(SAID_BELOW, above[0] if above else None)
        if above is None or below is None:
            return None
        return (above[0], below[0]), self.s(above[1]) + self.s(below[1])

    def rank_counts(self, apart: tuple[float, ...] = ()) -> list[tuple[int, str]]:
        """The whole numbers the question states that could say how many a rank keeps (2 to RANK_COUNT_MOST), each with
        the coordinate that states it; at most two, the likeliest first. apart: numbers that state something else (the
        edges of stated ranges), which say how many of nothing."""
        out = []
        says = lambda name: self.says.get(float(name.split(":", 1)[1]))     # noqa: E731 (how many the question asks for first, then what may be that, then the rest)
        for name in sorted(self.positive(SLOT_NUMBER), key=lambda name: (0 if STATES_COUNT in (says(name) or ()) else 1 if says(name) is None else 2, round(-self.s(name), _ROUND), name)):
            value = float(name.split(":", 1)[1])
            if value.is_integer() and 2 <= value <= RANK_COUNT_MOST and value not in apart and int(value) not in {n for n, _ in out}:
                out.append((int(value), name))
        return out[:2]

    def stated_bands(self) -> list[tuple[tuple[str, ...], str]]:
        """The ranges the question states for a number column's groups (words.py reads them), with the coordinate that
        states them; the likeliest."""
        names = sorted(self.positive(SLOT_BANDS), key=lambda name: (round(-self.s(name), _ROUND), name))
        return [(bands_named(name.split(":", 1)[1]), name) for name in names[:1]]

    def band_options(self, table: CatalogTable, index: TableIndex, keys: Sequence[_Option], bands: tuple[str, ...]) -> list[_Option]:
        """The number columns the ranges a question states may part, likeliest first, each with what its figures are counted
        in there (ranges_on)."""
        held = [option for option in keys if option.payload.position in index.number_columns][:BAND_KEYS_MOST]
        return [replace(option, payload=(option.payload, self.ranges_on(table, index, option.payload.position, bands))) for option in held]

    def ranges_on(self, table: CatalogTable, index: TableIndex, position: int, bands: tuple[str, ...]) -> str:
        """What a number column's figures are counted in where the ranges a question states part them (language.Rank.band_unit),
        on the late lists. "How many products have a margin of 0-25%, 25-50% and 50-75%" put all five margins, each held out
        of one, in the first range; "earn under 50k, 50k-100k and over 100k" all six salaries in thousands; "are under 3
        minutes, 3 to 5 minutes and over 5" all five lengths, held in seconds, in the last (the review of 2026-12-26). A
        column of shares in percent where a range ends above one; of times, in the unit the clock call reads, else in the one
        by which most ends stand among its lengths; any other at the size its stated numbers are held against it at
        (numbers_on), by which most ends stand among its figures, and as it is where none does better."""
        ends = [number for number in sorted(band_numbers(bands)) if number] if self.late else []
        if not ends:
            return ""
        low, high = index.span(position)

        def standing(figures) -> int:
            return sum(low <= figure <= high for figure in figures)
        if position in table.durations:
            hours = table.in_hours(position)
            said = {unit for end in ends for unit in self.timed.get(end, ()) if unit in TIME_UNITS}
            ways = {"h": TIME_UNITS["hours"], "min": TIME_UNITS["minutes"], "s": TIME_UNITS["seconds"]}
            asked = [way for way, unit in (("h", "hours"), ("min", "minutes"), ("s", "seconds")) if unit in said]
            if hours and not asked:     # times of day and lengths in hours are held in hours
                return ""
            way = max(asked or ("min", "h", "s"), key=lambda way: standing(end * ways[way] / (HOUR_SECONDS if hours else 1) for end in ends))     # the first of those that do alike
            return "" if hours and way == "h" else way
        if index.share_scale(position) == 1 and ends[-1] > 1:
            return IN_PERCENT_OF_ONE
        powers = {0} | {power for end in ends for form in self.numbers_on(table, index, position, (self.size_of.get(end, end),))
                        if form and end / form > 0 and _same(form * 10.0 ** (power := round(math.log10(end / form))), end)}
        power = max(sorted(powers, key=lambda power: (abs(power), power)), key=lambda power: standing(end / 10.0 ** power for end in ends))
        return f"e{power}" if power else ""

    def type_score(self, kind: str) -> float:
        return self.s(coordinate(SLOT_ANSWER_TYPE, kind))

    def linked_tables(self) -> list[CatalogTable]:
        """The tables this question reads: those its links reach best, then the larger, then workbook order."""
        tables = [table for table in self.decoder.catalog.tables if table.lines]
        if len(tables) <= self.policy.linked_tables:
            return tables
        reach = table_reach(self.reading)
        order = sorted(range(len(tables)), key=lambda at: (-reach.get(tables[at].id, 0.0), -len(tables[at].lines), at))
        return [tables[at] for at in sorted(order[:self.policy.linked_tables])]

    # ------------------------------------------------------------------------------------------- conditions
    def atoms_of(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """Every condition for this table and reading, best first: what the reading's own coordinates state, and what the sheet's shape says. A value no word reaches is no condition."""
        out: dict[Condition, Atom] = {}
        for atom in index.structural_atoms:
            out[atom.condition] = atom
        for atom in self.reading_atoms(table, index):
            held = out.setdefault(atom.condition, atom)
            # reached by two of the reading's names ("filled", and "other than" a cell's "N/A"), it is scored by the likelier
            if held is not atom and (self.late or atom.group in table.none_texts) and self.atom_score(atom) > self.atom_score(held):
                out[atom.condition] = atom
        for atom in self.either_atoms(table, index, list(out.values())):
            out.setdefault(atom.condition, atom)
        for atom in self.named_items(table, index):     # by the item it names, not by the whole cell its text could be
            out[atom.condition] = atom
        for atom in self.both_atoms(table, index, list(out.values())):
            out.setdefault(atom.condition, atom)
        for condition in [condition for condition in out if isinstance(condition, Compare) and condition.stepped]:
            out.pop(replace(condition, stepped=False), None)     # a change below zero is read once, by what the question says of the figure
        if self.late:     # 2002 written as a number beside "1994 \\3" is one value of its column, read as a number and as a text
            twins = [condition for condition in out if isinstance(condition, Equals) and isinstance(condition.value, float)
                     and (text := replace(condition, value=number_text(condition.value))) in out and index.mask(text) == index.mask(condition)]
            out = {condition: atom for condition, atom in out.items() if condition not in twins}
        self.given.update((condition, atom.names) for condition, atom in out.items() if atom.names != condition_coordinates(condition))
        held = [(_Option(self.atom_score(atom), atom), _atom_order(table, atom)) for atom in out.values()]
        held.sort(key=lambda item: (round(-item[0].score, _ROUND), item[1]))
        return [option for option, _ in held]

    def atom_score(self, atom: Atom) -> float:
        return sum(self.s(name) for name in atom.names) + (RUN_PRIOR if atom.run else 0.0)

    def kind(self, slot: str, *value: str) -> float:
        """What the kinds call reads of one kind of question (closed.kinds_scores), for the kinds list alone
        (engine/program/answer.py): a kind's forms are built for no stock list and no late list, whatever its reading
        holds."""
        return self.s(coordinate(slot, *value)) if self.kinds else 0.0

    @cached_property
    def own_bounds(self) -> dict[float, set[str]]:
        """Each number the compared call reads as a bound, with the comparison it reads for it (bounds:<number>=<comparison>),
        where it reads two or more numbers so (bounds:each); empty otherwise."""
        own: dict[float, set[str]] = {}
        for name in self.positive(SLOT_BOUNDS) if self.checks.lend else ():
            stated, _, op = name.split(":", 1)[1].partition("=")
            if op:
                own.setdefault(float(stated), set()).add(op)
        return own

    def written_alike(self, low: float, high: float) -> bool:
        """Whether two stated numbers stand at sizes of one kind: both as the question writes them, both in full, or both in
        a table's unit. "Under $100 billion, $100-200 billion, over $200 billion" is no range from 200 to 100 billion:
        its 200 is 200 billion too. One figure under two magnitudes ("between 1 lakh and 1 crore") and a figure beside one
        with none ("over 500 but under 2 thousand") stand as they are."""
        stated = [self.size_of.get(end, end) for end in (low, high)]
        ways = [sorted({number, *(size for size, said in self.size_of.items() if said == number)}) for number in stated]
        return stated[0] == stated[1] or len(ways[0]) != len(ways[1]) or ways[0].index(low) == ways[1].index(high)

    def numbers_on(self, table: CatalogTable, index: TableIndex, position: int, numbers: Collection[float]) -> list[float]:
        """The stated numbers at the sizes one number column is held against, of a late list; a stock list's as they are.
        An amount under a magnitude stands at the unit the table writes its figures in ("over $500 billion" is 500,000 of
        a table in millions: CatalogTable.scale_of), in full where nothing says one, and at another of its sizes too only where that one is beyond every
        figure of the column and the other is not: a column may be written in a unit its table's title does not say. An amount
        written in full stands at the table's unit too where as written it is beyond every figure ("more than 5,000,000
        people" of a table in thousands). A percent is one number, 60 of figures out of a hundred and 0.6 of figures out
        of one. Held at three sizes, each under a loss's sign and without it, one amount made nine conditions, and the
        list of fifty held none of them beside the year and its total ("in how many years was the total deficit more
        than $500 billion": the generated sweep, 2026-12-25)."""
        if not self.late:
            return list(numbers)
        low, high = index.span(position)
        below = self.s(coordinate(SLOT_BOUNDS, BELOW_ZERO)) > 0
        whole, scale, out = index.share_scale(position), table.scale_of(position), []
        unit = 10.0 ** scale

        def within(number: float) -> bool:
            return low <= number <= high or below and low <= -number <= high
        for number in numbers:
            if number in self.size_of:
                continue
            sizes = [size for size, stated in self.size_of.items() if stated == number]
            share = next((size for size in sizes if _same(size * 100, number)), None)
            larger = [size for size in sizes if size != share]
            if larger:
                fit = _plain(max(larger) / unit)
                out.append(fit)
                out.extend(() if within(fit) else (size for size in (number, *sorted(larger)) if not _same(size, fit) and within(size)))
            elif share is not None:
                out.extend((number,) if whole == 100 else (share,) if whole == 1 else (number, share))
            elif whole == 1 and number > 1 and not within(number) and table.columns[position].format_kind == F_PERCENT:     # "a margin above 40" of cells written "45%"
                out.append(hundredth(number))
                self.sizes.setdefault(coordinate(SLOT_NUMBER, number_text(out[-1])), coordinate(SLOT_NUMBER, number_text(number)))
            else:
                out.append(number)
                if scale and not within(number) and within(number / unit) and _plain(number / unit) not in self.numbers:
                    out.append(_plain(number / unit))
                    self.sizes.setdefault(coordinate(SLOT_NUMBER, number_text(out[-1])), coordinate(SLOT_NUMBER, number_text(number)))
        return out

    def hours_stated(self, table: CatalogTable, index: TableIndex, position: int, numbers: Collection[float], figure: bool = False) -> list[tuple[float, float]]:
        """(the hours a column of hours and minutes (CatalogTable.in_hours) is held against, the number the reading holds
        them as) of each time the question states. A time as written: "8:15" is 8.25, "8 pm" 20. A number by what the
        clock call reads of it (SLOT_TIMED): 90 minutes are 1.5, "after 5" of an afternoon 17, a count none. Where nothing
        reads it, by the column: a number is its hours, or its minutes where those alone are among the column's lengths
        of time; and a time of day before noon, none of the column's, is the one twelve hours later that is ("after 5" of
        shifts that end from 15:00 to 18:30). ``figure``: held against a figure of the column and not its cells.

        Of a column of minutes and seconds, the seconds of each number the clock call reads as a length of time ("over 4
        minutes" is 240 and no 4 seconds), and of no other: numbers_on and _in_seconds hold those."""
        if not table.in_hours(position):
            return [(number * seconds, number) for number in numbers if position in table.durations and number not in self.written_times
                    for unit, seconds in TIME_UNITS.items() if unit in self.timed.get(number, ())]
        low, high = index.span(position)
        of_day = table.columns[position].times == OF_DAY
        out: dict[float, float] = {}

        def within(hours: float) -> bool:
            return low <= hours <= high

        def half(hours: float, later: bool) -> float:      # the same time before noon, or after it: in whole seconds, the hours its cell holds
            return (round(hours * HOUR_SECONDS) % (DAY_SECONDS // 2) + later * DAY_SECONDS // 2) / HOUR_SECONDS
        for number in numbers:
            said = self.timed.get(number, frozenset())
            _text, hours, marked = self.written_times.get(number, ("", number, number >= 13))
            if of_day and (marked or not said):
                later = half(hours, True)
                held = [later if not marked and not within(hours) and within(later) else hours] if hours <= 24 else []
            elif of_day:
                held = [read for what, read in ((TIMED_AM, half(hours, False)), (TIMED_PM, half(hours, True) if hours < 13 else hours)) if what in said]
            elif number in self.written_times:
                held = [hours]
            elif said:
                held = [number * seconds / HOUR_SECONDS for unit, seconds in TIME_UNITS.items() if unit in said]
            else:
                held = [number / 60 if within(number / 60) and not within(number) and not figure else number]
            for hours in held:
                out.setdefault(hours, number)
        return list(out.items())

    def figure_in_hours(self, program):
        """A program that holds a figure of times against a stated number, the number as their column counts it
        (hours_stated): "did anyone work more than 90 minutes of overtime" is held against 1.5. Any other program as it is."""
        if isinstance(program, Check) and program.quantifier == VERSUS and program.number is not None:
            held = self.decoder.catalog.figure_times(program.left)
        elif isinstance(program, Groups) and program.number is not None and not program.share:
            held = self.decoder.catalog.figure_times(Agg(program.function, program.measure, program.table)) if program.measure is not None else None
        elif isinstance(program, Rank) and program.kept is not None:
            kept = self.figure_in_hours(program.kept)
            return program if kept is program.kept else replace(program, kept=kept)
        else:
            return program
        if held is None:
            return program
        table = self.decoder.catalog.table(held[0].table)
        hours = self.hours_stated(table, self.decoder.indexes[table.id], held[0].position, (program.number,), figure=True)
        return program if not hours or hours[0][0] == program.number else replace(program, number=hours[0][0])

    def stated_on(self, table: CatalogTable) -> list[tuple[str, float, float]]:
        """The stated numbers a figure of the whole table is held against, likeliest first as the reading holds them:
        (the number's coordinate, the number a total or an average of its columns is held against, the one a count is). A
        count is no figure in the table's unit ("regions with more than 2 thousand orders"), a total is one (numbers_on)."""
        names = [(name, float(name.split(":", 1)[1])) for name in self.positive(SLOT_NUMBER)]
        if not self.late:
            return [(name, number, number) for name, number in names]
        powers, out = sorted({table.scale, *table.units.values()} - {0}), []     # the units its figures stand in
        for name, number in names:
            if number in self.size_of:
                continue
            sizes = sorted((size for size, stated in self.size_of.items() if stated == number), reverse=True)
            larger = [size for size in sizes if not _same(size * 100, number)]
            if larger:
                full = larger[0]
                out.extend((name, held, full) for held in ([_plain(full / 10.0 ** power) for power in powers] or (*larger, number)))
            else:
                out.extend((name, held, number) for held in dict.fromkeys((number, *sizes, *(_plain(number / 10.0 ** power) for power in powers))))
        return out

    def range_atoms(self, table: CatalogTable, index: TableIndex, low: float, high: float, open_low: bool = False, open_high: bool = False, columns: Collection[int] | None = None) -> list[Atom]:
        """A range between two stated numbers on each number column, or on ``columns`` of them, its ends at the sizes the
        column is held against (numbers_on), and as amounts below zero where the question states them so ("a deficit of 50
        to 60 billion")."""
        out = []
        for position in index.number_columns if columns is None else columns:
            if self.only_a_year(index, position, low) or self.only_a_year(index, position, high):
                continue
            column = Col(table.id, position)
            hours = [self.hours_stated(table, index, position, (end,)) for end in (low, high)]
            if all(hours):
                (first, one), (last, other) = sorted((hours[0][0], hours[1][0]))
                if first < last:
                    out.append(_stated_as(index.atom_of(Between(column, first, last, open_low, open_high), position), {first: one, last: other}))
            if table.in_hours(position) or all(hours):
                continue
            ends = [(low, high)]
            if self.late:
                lows, highs = (self.numbers_on(table, index, position, (self.size_of.get(end, end),)) for end in (low, high))
                ends = [(low, high)] if low in lows and high in highs else []
                if low in self.size_of and self.size_of[low] == self.size_of.get(high):     # one figure written twice, each time under its own magnitude: "between 1 lakh and 1 crore"
                    ends = [tuple(_plain(end / 10.0 ** table.scale_of(position)) for end in (low, high))]
                if table.scale_of(position) and len(lows) == len(highs) == 2 and _same(lows[0] * highs[1], lows[1] * highs[0]):     # both beyond every figure as written in full
                    ends.append((lows[1], highs[1]))
            for first, last in ends:
                if not first < last:
                    continue
                out.append(index.atom_of(Between(column, first, last, open_low, open_high), position))
                if first > 0 and self.below_bound(index, position, GT, first) is not None:
                    out.append(index.atom_of(Between(column, -last, -first, open_high, open_low, below=SIZE_BELOW), position))
        return out

    def signed_ranges(self, table: CatalogTable, index: TableIndex, numbers: Sequence[float], asked: Sequence[str]) -> list[Atom]:
        """A sign and a bound the question says of one figure, as the range they are: "still show growth, but of fewer than
        100,000 people" is a change above 0 and below 100 (thousand), and one column holding one condition the growth was
        read on another, the percent change, which is 0.0 in 2080 (the generated sweep, 2026-12-25). By size below zero
        where the amount is stated so: "fell, but by less than 5%" lies above -5 and below 0."""
        out = []
        for number in numbers:
            for op in self.ops_of(number, asked):
                if op not in (LT, LE):
                    continue
                for position in index.number_columns:
                    column = Col(table.id, position)
                    for end in self.numbers_on(table, index, position, (number,)):
                        if GT in asked and end > 0:
                            out.append(index.atom_of(Between(column, 0.0, end, True, op == LT), position))
                        if LT in asked and end > 0 and self.below_bound(index, position, op, end) is not None:
                            out.append(index.atom_of(Between(column, -end, 0.0, op == LT, True, below=SIZE_BELOW), position))
        return out

    def below_bound(self, index: TableIndex, position: int, op: str, number: float) -> tuple[str, float] | None:
        """The bound a stated amount is on a column of signed figures, where the question states it as how far below zero
        the figure lies (bounds:below): the amount with a minus sign under the turned comparison, "a deficit over $60
        billion" below -60,000 in a column of balances (language.stated_bound). None on a column no line of which is
        below zero."""
        if number <= 0 or op == NE or self.s(coordinate(SLOT_BOUNDS, BELOW_ZERO)) <= 0 or position not in index.signed_columns:
            return None
        return TURNED.get(op, op), -number

    def below_figure(self, index: TableIndex, op: str, number: float) -> tuple[str, float] | None:
        """The same bound of a total or an average, where some column of the table is of signed figures."""
        return self.below_bound(index, min(index.signed_columns), op, number) if index.signed_columns else None

    def either_atoms(self, table: CatalogTable, index: TableIndex, atoms: list[Atom]) -> list[Atom]:
        """Either of two conditions as one condition ("patients with hypertension or heart disease", language.Either),
        only where the kinds call reads the question so (either:or above zero): the likeliest pairs
        (EITHER_PAIRS_MOST) of the conditions the reading scores above zero, one of each of two different columns of the
        table, the earlier column first; each column's likeliest conditions (EITHER_SIDES_MOST) of the likeliest
        columns (EITHER_COLUMNS_MOST). One condition of the sets a frame takes, in a group of its own, so it stands
        beside the others a question states; its two sides need share no line, as two conditions that both hold must.

        Where the compared call reads two or more numbers as bounds, a comparison is a side only by one of them, and
        two comparisons are sides by two different ones: a question states each bound once, and a number it holds to
        bound nothing is none ("either a unit price over 55 or a tax 5% over 12.1" over a column headed "Tax 5%":
        the header's 5 and 0.05 filled one column's sides, the likeliest four all its own, and no either was built;
        the generated sweep, 2026-12-23). The pairs are ranked whole: the likeliest sides of all may be one column's.

        Two sides of one column too, where they are the lines outside a range ("an age below 21 or above 38"), those in
        either of two ranges ("aged 25-34 or 45-54") or the
        texts holding either of two parts ("names that mention james or thomas"), as language.Either takes them: the
        first was answered with one of its two bounds, or with the second bound moved to another column, and the
        second with one of its two words (the generated sweep, 2026-12-23: none of seven right).

        Where the question is not read so, one name it writes, whole or a word of it, and two columns hold, on the kinds
        list alone: "how many tickets was Ann involved in" of a list that says who opened and who closed each was counted
        where she did both, 2 for 5, no other reading of the two columns being on the list (made-up tickets, 2026-12-26).
        The "yes" under two headings a question names is no such name."""
        asked = self.kind(SLOT_EITHER, EITHER_OR) > 0
        if not asked and not self.kinds:
            return []
        own = self.own_bounds
        bounded = lambda condition: isinstance(condition, Compare) and isinstance(condition.number, (int, float))     # noqa: E731
        by_column: dict[Col, list[Atom]] = {}
        sides = [atom for atom in atoms if isinstance(atom.condition, (Equals, NotEquals, Contains, InPeriod, InYears, Compare, Between, IsBlank))
                 and atom.condition.column.position >= 0 and not getattr(atom.condition, "stated", False) and not atom.run and self.atom_score(atom) > 0
                 and not (own and bounded(atom.condition) and float(atom.condition.number) not in own)]
        if not asked:
            written = fold(self.reading.question)
            sides = [atom for atom in sides if isinstance(atom.condition, Equals) and isinstance(atom.condition.value, str) and any(stands_whole(written, word) for word in atom.condition.value.split())]
            under = Counter(atom.condition.value for atom in sides)
            sides = [atom for atom in sides if under[atom.condition.value] > 1]
        for atom in sorted(sides, key=lambda atom: (round(-self.atom_score(atom), _ROUND), _atom_order(table, atom))):
            by_column.setdefault(atom.condition.column, []).append(atom)
        columns = sorted(by_column, key=lambda column: (round(-self.atom_score(by_column[column][0]), _ROUND), column.position))[:EITHER_COLUMNS_MOST]
        pairs = []
        ordered = sorted(columns, key=lambda column: column.position)
        for a, b in (*combinations(ordered, 2), *((column, column) for column in ordered)):
            # one column's own two sides are few of the pairs its conditions make (language.Either takes a range's
            # outside and two parts of a text alone), so more of them are tried
            most = EITHER_SIDES_MOST if a != b else EITHER_OWN_SIDES_MOST
            for at, first in enumerate(by_column[a][:most]):
                for second in by_column[b][:most] if a != b else by_column[a][at + 1:most]:
                    if own and bounded(first.condition) and bounded(second.condition) and first.condition.number == second.condition.number:
                        continue
                    if not asked and first.condition.value != second.condition.value or not _read_alike(index, first.condition, second.condition):
                        continue
                    either = _either_of(first.condition, second.condition)
                    if either is not None:
                        pairs.append((round(-(self.atom_score(first) + self.atom_score(second)), _ROUND), _atom_order(table, first), _atom_order(table, second), either))
        pairs.sort(key=lambda pair: pair[:3])
        return [index.atom_of(either, _EITHER_GROUP - at) for at, (_score, _a, _b, either) in enumerate(pairs[:EITHER_PAIRS_MOST])]

    def both_atoms(self, table: CatalogTable, index: TableIndex, atoms: list[Atom]) -> list[Atom]:
        """Two parts of one column's cells as one condition (language.Both), only where the kinds call reads the
        question so: both held (both:and above zero: "job titles containing both analyst and associate", "talks that
        list both en and es", a list's items being parts of its cell) or one held and the other not (both:without:
        "talks that have en but not es"). Two parts of one column were two conditions of one group, which no set of
        conditions takes together: the first counted the titles holding "analyst", where 7 hold both, and "how many
        posts list test 1 without test 2" was served 0 for 420 (the generated sweep, 2026-12-23: 2 of 17 such
        questions right). The pairs are the likeliest
        (BOTH_PAIRS_MOST) of the parts the reading scores above zero that some cell holds, each column's likeliest
        parts (EITHER_OWN_SIDES_MOST) of the likeliest columns (EITHER_COLUMNS_MOST), ranked whole as an either's
        own-column pairs are; each is one condition in a group of its own, so it stands beside the others a question
        states. A pair that says no more than one of its parts makes none (_both_of).

        Which of two parts is the one not held, the reading does not say: the not it reads (comparison:!=) is the whole
        condition's, and a part scores the same on either side. Both orders are built, alike in score, and the choice
        reads which the question means."""
        kinds = [value for value in (BOTH_AND, BOTH_WITHOUT) if self.kind(SLOT_BOTH, value) > 0]
        if not kinds:
            return []
        by_column: dict[Col, list[Atom]] = {}
        parts = [atom for atom in atoms if isinstance(atom.condition, Contains) and not atom.condition.negated and atom.condition.column.position >= 0
                 and not atom.run and self.atom_score(atom) > 0 and index.mask(atom.condition)]
        for atom in sorted(parts, key=lambda atom: (round(-self.atom_score(atom), _ROUND), _atom_order(table, atom))):
            by_column.setdefault(atom.condition.column, []).append(atom)
        columns = sorted(by_column, key=lambda column: (round(-self.atom_score(by_column[column][0]), _ROUND), column.position))[:EITHER_COLUMNS_MOST]
        pairs = []
        for column in sorted(columns, key=lambda column: column.position):
            likeliest = by_column[column][:EITHER_OWN_SIDES_MOST]
            for at, first in enumerate(likeliest):
                for second in likeliest[at + 1:]:
                    if _read_alike(index, first.condition, second.condition):
                        pairs.append((round(-(self.atom_score(first) + self.atom_score(second)), _ROUND), _atom_order(table, first), _atom_order(table, second), first.condition, second.condition))
        pairs.sort(key=lambda pair: pair[:3])
        built: dict[Both, None] = {}
        for _score, _a, _b, first, second in pairs[:BOTH_PAIRS_MOST]:
            for value in kinds:
                for held, other in ((first, second), (second, first)):
                    both = _both_of(held, other, without=value == BOTH_WITHOUT)
                    if both is not None:
                        built.setdefault(both)
        return [index.atom_of(both, _BOTH_GROUP - at) for at, both in enumerate(built)]

    def met_by_none(self, table: CatalogTable, index: TableIndex, atoms: list[_Option]) -> list[_Option]:
        """Two conditions the question states of two columns that no line meets together: "how many hotels with 5 stars
        cost less than 100" is 0 where none do, and "is there one" is no. The sets of conditions are generated from the
        lines that occur (_Conditions), so no list held such a pair, and the count of one condition alone was served (3).
        The likeliest condition of each column the reading asks one of (asked), each held by some line or a bound past
        every figure, and only pairs the reading scores above every pair that some line meets, or that hold each column's
        very likeliest condition ("how many people joined and left in 2020", where nobody did both, and three joined that
        year whose leaving date is blank), or that hold two stretches of time the other way round than the likeliest pair
        that is met (_turned_dates: "how many of the orders placed in 2022 arrived in June", where none did and three
        were placed in June): as the one set of a count or of a check that any line or no line holds it (calc_frames,
        check_frames), whose answers are 0, no and yes.
        How many items a cell lists is a thing of its own beside one it lists: "did Bo Day ever share a case" is no where
        no cell lists him with another, and only that he has cases was listed (2026-12-25). Of a sheet laid out by its
        cells a question restricts the heading and the cell, and the reading's one question of the column names one of
        them: a column is asked of there where one of its values is read, or "was anybody absent on 6 March" of a register
        with no absence on that day had no program that says no (2026-12-25)."""
        return next((sets for count, sets in self.kept_by_none(table, index, atoms) if count == 2), [])

    def kept_by_none(self, table: CatalogTable, index: TableIndex, atoms: list[_Option]) -> list[tuple[int, list[_Option]]]:
        """[(how many conditions, the sets of so many that no line meets together)]: a year the question states that no line
        holds (unheld_options), the pairs of met_by_none, and three conditions of three columns of which every line fails
        one, where the reading holds that many likelier than none ("open orders from Leeds above 5,000"): each column's
        THREE_SIDES_MOST likeliest, the likeliest set alone and only where no line meets the likeliest of each."""
        key = (table.id, self.sequence(atoms))
        held = self.none_kept.get(key)
        if held is None:
            years = [_Option(option.score, (index.atom_of(option.payload, option.payload.column.position),)) for option in self.unheld_options(table, index)]
            pairs, likeliest = self._pairs_met_by_none(table, index, atoms)
            held = self.none_kept[key] = [(count, sets) for count, sets in ((1, years), (2, pairs), (3, self._three_met_by_none(table, index, likeliest))) if sets]
        return held

    def _three_met_by_none(self, table: CatalogTable, index: TableIndex, likeliest: Mapping[int, list[_Option]]) -> list[_Option]:
        if self.s(coordinate(SLOT_CONDITIONS, table.id, 3)) <= 0:
            return []
        asked, out = self.asked(table), []
        for groups in combinations(sorted(group for group, held in likeliest.items() if held), 3):
            for three in product(*(likeliest[group][:THREE_SIDES_MOST] for group in groups)):
                stated = [_stated(option.payload, asked) for option in three]
                if any(one & other for one, other in combinations(stated, 2)):
                    continue
                chosen = tuple(option.payload for option in three)
                if _leaves_a_number(chosen, self.numbers, self.sizes):
                    continue
                met = table.data_mask
                for atom in chosen:
                    met &= index.mask(atom.condition)
                out.append((_Option(self.set_score(chosen), chosen), bool(met)))
        best = min(out, key=lambda held: (round(-held[0].score, _ROUND), repr(held[0].payload)), default=None)
        return [best[0]] if best is not None and not best[1] else []

    def _pairs_met_by_none(self, table: CatalogTable, index: TableIndex, atoms: list[_Option]) -> tuple[list[_Option], dict[int, list[_Option]]]:
        """met_by_none's pairs, and each column's likeliest conditions they are made of."""
        asked, lend, pair_read = self.asked(table), self.checks.lend, self.checks.pair
        listed = {_LENGTH_GROUP - column.position for column in self.lists_meant(table)} if any(self.kind(SLOT_LISTED, how) > 0 for how in LISTED) else set()
        likeliest: dict[int, list[_Option]] = {}
        for option in sorted(atoms, key=lambda option: round(-option.score, _ROUND)):
            held, group = likeliest.setdefault(option.payload.group, []), option.payload.group
            of_it = group in asked.columns or listed and group in table.list_columns or table.first and option.score > 0
            if len(held) < PAIR_SIDES_MOST and (group in listed or of_it and _stated_thing(option.payload)):
                held.append(option)
        pairs = []
        for a, b in combinations(sorted(group for group, held in likeliest.items() if held), 2):
            for first in likeliest[a]:
                for second in likeliest[b]:
                    shared = _stated(first.payload, asked) & _stated(second.payload, asked)
                    if shared and not (lend and shared <= _lent(first.payload, pair_read) & _lent(second.payload, pair_read)) and not _asked_of_each(shared, (a, b), asked, True):
                        continue
                    pair = (first.payload, second.payload)
                    if _leaves_a_number(pair, self.numbers, self.sizes):
                        continue
                    pairs.append((_Option(self.set_score(pair), pair), bool(index.mask(pair[0].condition) & index.mask(pair[1].condition) & table.data_mask),
                                  first is likeliest[a][0] and second is likeliest[b][0]))
        ordered = lambda options: sorted(options, key=lambda option: (round(-option.score, _ROUND), repr(option.payload)))     # noqa: E731
        met_most = next(iter(ordered(option for option, met, _likeliest_two in pairs if met)), None)
        dates_turned = _turned_dates(met_most.payload) if met_most is not None else None
        kept = ordered(option for option, met, likeliest_two in pairs if not met and (likeliest_two or met_most is None or option.score > met_most.score))[:2]
        kept += [option for option, met, _likeliest_two in pairs if not met and option not in kept and dates_turned == tuple(atom.condition for atom in option.payload)]
        return kept + self._broad_pair_met_by_none(table, index, atoms, {group: held[0] for group, held in likeliest.items() if held}), likeliest

    def _broad_pair_met_by_none(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], single: Mapping[int, _Option]) -> list[_Option]:
        """The one likeliest pair that no line meets of a condition that is no one cell against one stated thing
        (_broad_thing: "in Leeds or York", "anywhere but Leeds", "more goals than assists") with the likeliest of another
        column, that or a single thing (``single``); none where a pair some line meets is as likely. "How many players have
        more goals than assists and over 35 games" is 0 where none do, and no list held it (made-up players, 2026-12-26)."""
        broad: dict[int, dict[tuple, _Option]] = {}      # a column -> the likeliest of each kind, two columns by their comparison: one word is one condition's
        for option in sorted(atoms, key=lambda option: (round(-option.score, _ROUND), repr(option.payload))):
            if option.score > 0 and _broad_thing(option.payload):
                broad.setdefault(option.payload.group, {}).setdefault((type(option.payload.condition).__name__, getattr(option.payload.condition, "op", None)), option)
        sides = lambda group: [*broad.get(group, {}).values(), *([single[group]] if group in single and single[group].score > 0 else [])]     # noqa: E731
        asked, pair_read, best = self.asked(table), self.checks.pair, None
        for group in sorted(broad):
            for other in sorted({*single, *broad} - {group}):
                for first, second in product(broad[group].values(), sides(other)):
                    shared = _stated(first.payload, asked) & _stated(second.payload, asked)
                    if shared and not (self.checks.lend and shared <= _lent(first.payload, pair_read) & _lent(second.payload, pair_read)):
                        continue
                    pair = tuple(sorted((first.payload, second.payload), key=lambda atom: atom.group))
                    if _leaves_a_number(pair, self.numbers, self.sizes):
                        continue
                    held = (round(-self.set_score(pair), _ROUND), not bool(index.mask(pair[0].condition) & index.mask(pair[1].condition) & table.data_mask), repr(pair), pair)
                    best = held if best is None or held[:3] < best[:3] else best
        return [_Option(-best[0], best[3])] if best is not None and best[1] else []

    def unheld_options(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """A whole year the question states, as the value of a column of year numbers that holds no such year: "were any
        loans approved in 2011" over approval years 1990 to 2010. No line holds it, so no condition was built of it
        and the count was read of the nearest year the column does hold (2010: "yes" where the answer is no, the
        natural-question sweep, 2026-12-23). It is the one condition of a count or of a check that any line or no line
        holds it (calc_frames, check_frames), whose answers are 0, no and yes; with another condition, or under any
        other figure, a value no line holds says nothing. Scored as the column filtered by that year. Only a year no
        cell of the table writes: where a text ("2011-12", "FY 2011"), a date or another number holds it, the year is
        that column's to read, and a confident 0 answered a table whose seasons were written in words."""
        single = sorted({span for span in (period_from_name(name.split(":", 1)[1]) for name in self.positive(SLOT_PERIOD))
                         if span.start is not None and span.end is not None and span.start[5:] == "01-01" and span.end[5:] == "12-31" and span.end[:4] == span.start[:4]})
        out = []
        for position in index.year_columns:
            held = {number for number in table.numbers[position] if number is not None}
            column = Col(table.id, position)
            for span in single:
                year = float(span.start[:4])
                if year not in held and not self._written(table, index, span.start[:4]):
                    names = (coordinate(SLOT_FILTER, column.name), coordinate(SLOT_PERIOD, span.name))
                    out.append(_Option(sum(self.s(name) for name in names), Equals(column, year)))
        return sorted(out, key=lambda option: (round(-option.score, _ROUND), option.payload.column.position, option.payload.value))

    @staticmethod
    def _written(table: CatalogTable, index: TableIndex, year: str) -> bool:
        """Whether any cell of the table writes the year: in a text, as a date's year or as a number."""
        number = float(year)
        return (any(year in cell for cells in index.value_lines.values() for cell in cells)
                or any(day is not None and str(day)[:4] == year for days in table.days for day in days or ())
                or any(held == number for position in index.number_columns for held in table.numbers[position] if held is not None))

    def without_shared(self, held: list[_Option]) -> list[_Option]:
        """A column's conditions for the second side of a contrast: the coordinate both sides fill, the column's own, counts once."""
        shared = set(held[0].payload.names)
        for option in held:
            shared &= set(option.payload.names)
        taken = sum(self.s(name) for name in sorted(shared))
        return [_Option(option.score - taken, option.payload) for option in held]

    def names_side(self, index: TableIndex, option: _Option) -> bool:
        """Whether the reading itself names one side of a contrast: its condition scores above zero. For the kinds
        list, a whole year the reading holds as a period is named too where the side is that year of a column of plain
        year numbers: the condition is the column's value (reading_atoms), a coordinate no reading scores for a column
        of many years, so the second side of two such years, which the column's own coordinate counts once
        (without_shared), scored nothing. "The difference in average tmin between 2020 and 2019" was answered with one
        cell less another, and "by what percentage did the number of tornadoes change from 2020 to 2021" with a share
        of all the lines (the generated sweep, 2026-12-23: 1 of 6 and none of 14 right)."""
        if option.score > 0:
            return True
        condition = option.payload.condition
        return (self.kinds and isinstance(condition, Equals) and isinstance(condition.value, float) and condition.value == int(condition.value)
                and condition.column.position in index.year_columns and self.s(coordinate(SLOT_PERIOD, str(int(condition.value)))) > 0)

    def left_atoms(self, held: list[_Option], *, shared_only: bool = False) -> list[_Option]:
        """Conditions as a calc's left side reads them: what only that side fills is named as the left's, since a - b is not b - a."""
        if not self.positive(SLOT_CALC_LEFT):
            return held
        shared: set[str] = set()
        if shared_only:
            shared = set(held[0].payload.names)
            for option in held:
                shared &= set(option.payload.names)
        options = [_Option(option.score + sum(self.s(coordinate(SLOT_CALC_LEFT, name)) for name in option.payload.names if name not in shared), option.payload) for option in held]
        order = sorted(range(len(options)), key=lambda at: (round(-options[at].score, _ROUND), at))
        return [options[at] for at in order]

    def left_columns(self, held: list[_Option], slot: str) -> list[_Option]:
        """Columns or measures as a calc's left side reads them."""
        if not self.positive(SLOT_CALC_LEFT):
            return held
        options = []
        for option in held:
            names = measure_coordinates(option.payload) if slot == SLOT_MEASURE else [coordinate(slot, option.payload.name)]
            options.append(_Option(option.score + sum(self.s(coordinate(SLOT_CALC_LEFT, name)) for name in names), option.payload))
        order = sorted(range(len(options)), key=lambda at: (round(-options[at].score, _ROUND), at))
        return [options[at] for at in order]

    def asked(self, table: CatalogTable) -> "_Asked":
        """The columns of a table the reading asks a condition of (_Asked)."""
        held = self.asked_of.get(table.id)
        if held is None:
            columns = frozenset(column.position for column in table.columns if self.s(coordinate(SLOT_FILTER, Col(table.id, column.position).name)) > 0)
            question = set(words_of(self.reading.question))
            named = frozenset(position for position in columns if question & {*words_of(table.columns[position].name), *words_of(spaced_name(table.columns[position].name))})
            held = self.asked_of[table.id] = _Asked(columns, named, self.reading.question, self.sizes) if len(columns) > 1 else _Asked(question=self.reading.question, sizes=self.sizes)
        return held

    def set_score(self, atoms: tuple[Atom, ...]) -> float:
        return sum(self.s(name) for name in sorted({name for atom in atoms for name in atom.names}))

    def reading_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """Conditions a reading states: a value, a phrase, a label or a band it holds a score for, however low, since it writes one only where a word reaches it; a period, a stated number, a blank where it scores them."""
        out: list[Atom] = []
        prefix = f"{table.id}."
        not_equal = self.reading.score(coordinate(SLOT_COMPARISON, NE)) > 0
        for name in self.by_slot.get(SLOT_CONTAINS, ()):
            column, text, anchor = contains_parts(name)
            if not column.startswith(prefix):
                continue
            position = int(column[len(prefix):])
            if table.table.columns[position].kind == V_DATE and parse_number(text) is not None:
                # a number stated against a day is one of its parts, a year or a day of a month, which a period states
                # (InPeriod): "talks recorded on day 15 of any month" counted the dates whose text holds 15, the year
                # 2015's among them (the generated sweep, 2026-12-24: 525 of Ted's talks where 229 fall on a 15th)
                continue
            item = self.item_anchor(index, position, text) if anchor == ANYWHERE else None
            for way in (anchor, item) if item else (anchor,):     # beside the part: "mention parking" is the cells that hold it, "use r" those that list it
                out.append(index.atom_of(Contains(Col(table.id, position), text, way), position))
                if not_equal and self.kinds:     # "names that do not mention james": the text cells that do not hold it
                    out.append(index.atom_of(Contains(Col(table.id, position), text, way, negated=True), position))
        for name in self.by_slot.get(SLOT_VALUE, ()):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            if position < 0 or position >= len(table.columns):
                continue
            number = _number_or_none(value)
            if number is not None and self.year_of_a_day(table, index, position, number):
                continue
            if number is not None and position in index.number_columns and table.columns[position].kind == "number" and fold(value) not in table.codes.get(position, ()):
                out.append(index.atom_of(Equals(Col(table.id, position), number), position))
                if not_equal and self.late:
                    # "not in third class" over classes 1 to 3: the lines of any other number, scored as the value the
                    # reading names (the question writes no number for the comparison's own coordinates to score)
                    column = Col(table.id, position)
                    out.append(Atom(Compare(column, NE, number), position, (coordinate(SLOT_FILTER, column.name), coordinate(SLOT_COMPARISON, NE), name)))
            else:
                atom = index.atom_of(Equals(Col(table.id, position), value), position)
                out.append(atom)
                if not_equal:
                    out.append(index.atom_of(NotEquals(Col(table.id, position), value), position))
                anchor = self.item_anchor(index, position, fold(value))
                if anchor:     # "how many use python": the cells that list it beside others, with those that hold it alone
                    out.append(Atom(Contains(atom.condition.column, value, anchor), position, atom.names))
                    if not_equal:
                        out.append(Atom(Contains(atom.condition.column, value, anchor, negated=True), position, (atom.names[0], coordinate(SLOT_COMPARISON, NE), *atom.names[1:])))
        out.extend(self.one_of_atoms(table, index))
        out.extend(self.run_atoms(table, index))
        for name in self.positive(SLOT_MEANT) if self.late else ():     # the values the question keeps by what they are
            column, values, left_out = meant_parts(name)
            if column.startswith(prefix):
                position = int(column[len(prefix):])
                held = Col(table.id, position)
                condition = NotEquals(held, values[0], values[1:], meant=True) if left_out else OneOf(held, values, meant=True)
                out.append(replace(index.atom_of(condition, position), run=(frozenset(values),)))
        for name in self.by_slot.get(SLOT_LINE, ()):
            body = name.split(":", 1)[1]
            owner, _, rest = body.partition("=")
            if owner != table.id:
                continue
            text, role = rest, None
            head, _, tail = rest.rpartition("=")
            if tail in PRINTED_ROLES and "=" in rest:
                text, role = head, tail
            out.append(index.atom_of(OnLine(table.id, text, role), _LINE_GROUP))
        for name in self.by_slot.get(SLOT_SECTION, ()):
            owner, _, text = name.split(":", 1)[1].partition("=")
            if owner == table.id:
                out.append(index.atom_of(InSection(table.id, text, text not in index.bands), _SECTION_GROUP))
                if text in index.nested_bands:      # the lines one level under it ("the census regions" under its band)
                    out.append(index.atom_of(InSection(table.id, text, direct=True), _SECTION_GROUP))
        periods = [period_from_name(name.split(":", 1)[1]) for name in self.positive(SLOT_PERIOD)]
        # a day of any month of any year ("on day 15 of any month"), which only the kinds call writes (closed.KINDS
        # month_day): a condition of its own beside the column's other period ("on the 15th of a month in 2020" holds
        # both), of written dates alone, as a day of the week is, and on the kinds list alone
        monthdays = [span for span in periods if span.monthday is not None] if self.kinds else []
        periods = [span for span in periods if span.monthday is None]
        if monthdays:
            dated = [position for position in index.untyped_days if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0]
            for position in (*index.date_columns, *dated):
                if table.table.columns[position].kind != V_NUMBER:
                    out.extend(index.atom_of(InPeriod(Col(table.id, position), span), _MONTHDAY_GROUP - position) for span in monthdays)
        if periods:
            # a column the sheet types as dates; or one holding days that the reading itself asks to filter
            named = [position for position in index.untyped_days if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0]
            for position in (*index.date_columns, *named):
                col = Col(table.id, position)
                # days of the week are a condition of their own beside the column's period ("weekend sales in March")
                # a day of the week is read of written dates, never of a number column's serial days (a salary of 45,000)
                out.extend(self.with_the_year_alone(index, index.atom_of(InPeriod(col, span), position if span.weekdays is None else _WEEKDAY_GROUP - position)) for span in periods
                           if (span.weekdays is None or table.table.columns[position].kind != V_NUMBER) and table.tells_period(position, span))
            # periods named one by one ("in March, June and October"), all of one kind, those the reading holds at least
            # half as strongly as the strongest: any of them, on the later lists
            for kind in dict.fromkeys((span.kind, span.start is None, span.through is None) for span in periods if span.weekdays is None) if self.late else ():
                alike = [span for span in periods if (span.kind, span.start is None, span.through is None) == kind]
                strongest = max(self.s(coordinate(SLOT_PERIOD, span.name)) for span in alike)
                several = tuple(sorted((span for span in alike if self.s(coordinate(SLOT_PERIOD, span.name)) * 2 >= strongest), key=lambda span: span.name))
                if len(several) >= 2 and len({span.name for span in several}) == len(several):
                    out.extend(index.atom_of(InPeriods(Col(table.id, position), several), position) for position in (*index.date_columns, *named)
                               if table.table.columns[position].kind != V_NUMBER)
            # a span of two or more whole years over a column of year numbers ("between 2015 and 2020"): the years it holds.
            # One year is a value of such a column, which its few numbers already name (TableIndex.few_numbers, Equals).
            years = [span for span in periods if span.start is not None and span.end is not None and span.start[5:] == "01-01" and span.end[5:] == "12-31" and span.end[:4] > span.start[:4]]
            for position in index.year_columns:
                out.extend(index.atom_of(InYears(Col(table.id, position), span), position) for span in years)
            # the same span over a table whose bands are years ("the fourth quarters from 2020 to 2024" under a band a
            # year over its quarters): the bands of the years it spans, where it spans two or more of them
            for span in years:
                if sum(int(span.start[:4]) <= year <= int(span.end[:4]) for year in index.year_bands) >= 2:
                    out.append(index.atom_of(InSection(table.id, "", years=span), _SECTION_GROUP))
            # One whole year over a column of year numbers is that column's value. A few-valued column names its numbers
            # as values already; a longer one (a line a year since 1966) held no condition for "in calendar year 2020".
            single = sorted({int(span.start[:4]) for span in periods if span.start is not None and span.end is not None
                             and span.start[5:] == "01-01" and span.end[5:] == "12-31" and span.end[:4] == span.start[:4]})
            for position in index.year_columns:
                if position in index.few_numbers:
                    continue
                held = {number for number in table.numbers[position] if number is not None}
                out.extend(index.atom_of(Equals(Col(table.id, position), float(year)), position) for year in single if float(year) in held)
        numbers = [float(name.split(":", 1)[1]) for name in self.positive(SLOT_NUMBER)]
        if numbers:
            # the comparisons the reading names, a range aside (it has its own atoms below); any of them when it names none
            named = [op for op in dict.fromkeys(name.split(":", 1)[1].split("@", 1)[0] for name in self.positive(SLOT_COMPARISON)) if op != BETWEEN]
            asked = named or COMPARE_OPS
            # where the compared call reads two or more numbers as bounds (bounds:each), each is built under its own
            # comparison alone (bounds:<number>=<comparison>): "distance above 1.59 and fare below 12.1" is no distance
            # below 1.59. One bound keeps every comparison the reading names, as before the call: the list a question of
            # one number is chosen from is the one the mark was fitted on.
            own = self.own_bounds
            for position in index.number_columns:
                col = Col(table.id, position)
                stated_as_values = position in index.few_numbers     # a few-valued column states its values as Equals
                hours = self.hours_stated(table, index, position, numbers)
                out.extend(_stated_as(index.atom_of(Compare(col, op, held), position), {held: number}) for held, number in hours
                           for op in self.ops_of(number, [op for op in asked if op in COMPARE_OPS]))
                if table.in_hours(position):
                    continue
                unread = [number for number in numbers if number not in {number for _held, number in hours}]
                held = self.numbers_on(table, index, position, [number for number in unread if not self.only_a_year(index, position, number)])
                for number in (*held, *_in_seconds(unread, table, position)):
                    if not self.on_scale(index.share_scale(position), number):
                        continue
                    under = [op for op in self.ops_of(number, [op for op in asked if op in COMPARE_OPS]) if not (op == EQ and stated_as_values)]
                    # a time the question states ("week 12", "after day 05") is a number of a column that numbers its
                    # weeks, days or hours: a bound under the comparison the reading names, else what a cell holds
                    if not under and self.says_time(number) and self.numbers_times(table, position):
                        under = [op for op in named if op in COMPARE_OPS and op != EQ] or ([EQ] if not stated_as_values and number in table.numbers[position] else [])
                    for op in under:
                        out.append(index.atom_of(Compare(col, op, number), position))
                        if (bound := self.below_bound(index, position, op, number)) is not None:
                            out.append(index.atom_of(Compare(col, *bound, below=SIZE_BELOW), position))
                            # words that compare the figure and not its size: "lower by a dollar or more", at most -1
                            if op in (LT, LE) and TURNED[op] not in under:
                                out.append(index.atom_of(Compare(col, op, -number, below=FIGURE_BELOW), position))
            # two bounds of one column ("at least 50 but under 70 mph"): a number the compared call reads from below and
            # a higher one it reads from above are one column's range, each end open or kept as its comparison says
            lows = sorted((number, op) for number, held in own.items() for op in held if op in (GT, GE))
            highs = sorted((number, op) for number, held in own.items() for op in held if op in (LT, LE))
            for low, low_op in lows:
                for high, high_op in highs:
                    if low < high and self.written_alike(low, high) and (low_op == GT or high_op == LT):     # both ends kept is the range the range question reads (Between)
                        out.extend(self.range_atoms(table, index, low, high, low_op == GT, high_op == LT))
            if self.late and not own and 0.0 in numbers:
                out.extend(self.signed_ranges(table, index, [number for number in numbers if number > 0], [op for op in asked if op in COMPARE_OPS]))
            # a text's length against a stated number ("names of more than 29 characters", "reviews under 50 words"):
            # only where the kinds call reads the question as measuring a text by its length, of the columns it can mean,
            # and under the comparisons the reading names; a length stated with none is that length ("titles of 3
            # words"), so the number a rank counts its lines by ("the 3 longest posts") fills no list with comparisons
            counted = [number for number in numbers if number not in self.years]
            for column, characters, _asked in self.lengths_asked(table):
                measure = Words(column, characters=characters)
                out.extend(index.atom_of(CompareLength(measure, op, number), _LENGTH_GROUP - column.position)
                           for op in (named or (EQ,)) if op in COMPARE_OPS for number in counted if number not in own or op in own[number])
            # a line's days between two of its date columns against a stated number ("how many talks took more than 104
            # days from recorded date to published date"): only where the kinds call reads the lines kept so
            # (apart:lines above zero), of the date columns the reading likeliest filters by, in each order, under the
            # comparisons the reading names; a number of days stated with none is that number. A number is of the unit
            # the clock call reads it in ("ran for more than 6 months"), of days where it reads none
            for option in self.lengths_apart(table, index, SLOT_FILTER) if self.kind(SLOT_APART, APART_LINES) > 0 else ():
                out.extend(index.atom_of(CompareDays(option.payload, op, number, unit), _APART_GROUP)
                           for op in (named or (EQ,)) if op in COMPARE_OPS for number in counted if number not in own or op in own[number] for unit in self.length_units(option.payload, number))
            # a figure worked out from two of a line's columns against a stated number ("won by three points or less",
            # "sold at least 100 above its target"): only where the figures call or the lines call reads the lines kept so,
            # under the comparisons the reading names, a number stated with none being that number
            out.extend(index.atom_of(CompareFigure(figure, op, number), _FIGURE_GROUP - (op in (LT, LE))) for figure, ops, whole in self.figures_compared(table, index)
                       for op in (named or (EQ,)) if op in ops for number in numbers if (number not in own or op in own[number]) and self.on_scale(whole, number))
            out.extend(index.atom_of(condition, _LIMIT_GROUP) for condition in self.limits_of_several(table, index, numbers, [op for op in asked if op in COMPARE_OPS]))
        out.extend(index.atom_of(condition, _TOGETHER_GROUP - (condition.op in (LT, LE))) for condition in self.limits_together(table, index, numbers))
        # the lines whose two figures of one cell are one apart ("decided by a single run"), which the figures call reads
        # and no number need state
        if self.kind(SLOT_FIGURES, FIGURES_ONE) > 0:
            for figures in table.joined.values():
                one, other = (Col(table.id, position) for position in figures[:2])
                if min(self.s(coordinate(SLOT_FILTER, column.name)) for column in (one, other)) > 0:
                    condition = CompareFigure(Size(RowArithmetic(one, MINUS, other)), EQ, 1.0)
                    out.append(Atom(condition, _FIGURE_GROUP, tuple(name for name in condition_coordinates(condition) if slot_of(name) not in (SLOT_COMPARISON, SLOT_NUMBER))))
        # the lines whose cell lists one item alone, or several ("handled alone", "shared by two counties"): only where the
        # lists call reads the question so, which states no number
        for how, (op, number) in LISTED.items():
            if self.kind(SLOT_LISTED, how) > 0:
                out.extend(Atom(CompareLength(Words(column), op, number), _LENGTH_GROUP - column.position, (coordinate(SLOT_FILTER, column.name), coordinate(SLOT_LISTED, how)))
                           for column in self.lists_meant(table))
        # the lines whose cell has a mark its column tells its cells apart by ("@ Elm" among "Elm" and "Oak"), or has not:
        # only where the marks call reads the question so, which names no mark ("the games on the road")
        for position, marks in table.marks.items():
            column = Col(table.id, position)
            out.extend(index.atom_of(Contains(column, mark, anchor, negated=how == MARK_WITHOUT), position)
                       for mark, anchor in marks for how in (MARK_WITH, MARK_WITHOUT) if self.kind(SLOT_MARKED, column.name, how, fold(mark)) > 0)
        # a range between the two likeliest numbers the question states, both ends kept ("a score between 300 and 310"):
        # only where the order call's range question reads one; a stretch of weeks, days or hours of the columns that number them
        ranges, stretches = self.ranges_stated(), self.ranges_stated(timed=True)
        for low, high in ranges:
            out.extend(self.range_atoms(table, index, low, high))
        timed = [position for position in index.number_columns if self.numbers_times(table, position)]
        for low, high in stretches if timed else ():
            if (low, high) not in ranges:
                out.extend(self.range_atoms(table, index, low, high, columns=timed))
        if self.late and self.s(_OTHER_THAN) > 0:     # "how many are not between 30 and 50", "a temperature outside -5 to 10"
            out.extend([Atom(_outside(atom.condition), atom.group, (*atom.names, _OTHER_THAN)) for atom in out if isinstance(atom.condition, Between) and not atom.condition.below])
        ends = next(iter((*ranges, *stretches)), None)
        if ends is not None:
            # the ten a question writes with two digits ("in the 90s": 90 to 99) over a column of year numbers is that
            # ten of each century the column holds a year of (1990 to 1999): no year is 90, and the range kept no line.
            # Scored as the range the reading states.
            if self.late and 10 <= ends[0] < 100 and ends[0] % 10 == 0 and ends[1] == ends[0] + 9:
                for position in index.year_columns:
                    held = {number for number in table.numbers[position] if number is not None}
                    for century in sorted({int(number) // 100 * 100 for number in held if ends[0] <= number % 100 <= ends[1]}):
                        column = Col(table.id, position)
                        out.append(Atom(Between(column, century + ends[0], century + ends[1]), position, condition_coordinates(Between(column, ends[0], ends[1]))))
        # a column against a figure of its own ("an age above the average", "how many have the highest fare"): only
        # where the kinds call reads the question so, of the number columns the reading names. A bound is read under
        # the comparison the reading names, from above and from below where it names none; an end is the lines that
        # hold it.
        bounds = [op for op in dict.fromkeys(name.split(":", 1)[1].split("@", 1)[0] for name in self.positive(SLOT_COMPARISON)) if op in (GT, GE, LT, LE)] or [GT, LT]
        for function in (*OWN_BOUNDS, *OWN_ENDS):
            if self.kind(SLOT_OWN, function) <= 0:
                continue
            for position in sorted(index.number_columns):
                column = Col(table.id, position)
                if table.is_measured(position) and self.named_column(column) > 0:
                    out.extend(index.atom_of(CompareOwn(column, op, function), _OWN_GROUP - position) for op in ((EQ,) if function in OWN_ENDS else bounds))
            # a date column's lines in the latest or the earliest year, or month, its days hold ("published in the last
            # year of the data"): the same end, of a date the reading names; which grain is the choice's to read
            for position in sorted(index.date_columns) if function in OWN_ENDS else ():
                column = Col(table.id, position)
                if self.named_column(column) > 0:
                    out.extend(index.atom_of(CompareOwn(column, EQ, function, grain), _OWN_GROUP - position) for grain in BREAKDOWN_GRAINS if table.tells_grain(position, grain))
        # a bound that is a multiple of the column's own figure ("an age more than twice the average", "at least half
        # the highest age"): only where the kinds call reads a multiple, of each figure it reads of a column's own, for
        # the number columns the reading names and under the comparisons a bound is read under above. A multiple of
        # the highest or the lowest is a bound as the average's is. Read as the number it states, "half" gave 'Age is
        # at least 0.5', and with no number to hold every line was counted (the generated sweep, 2026-12-23).
        multiples = [factor for factor in MULTIPLES if self.kind(SLOT_MULTIPLE, number_text(factor)) > 0]
        # the figures a multiple is of: those the kinds call reads of a column's own, or each of them where it reads
        # none, for the choice to read. The own figure's options are a bound by the average or the median and the rows
        # that hold the highest or the lowest, and "how many players have an age that is half the maximum age or more"
        # read none of them: it was answered 'Age is at least 0.5' (the generated sweep's second round, 2026-12-24: 1
        # of 12 such questions right)
        figures = [function for function in (*OWN_BOUNDS, *OWN_ENDS) if self.kind(SLOT_OWN, function) > 0] or [*OWN_BOUNDS, *OWN_ENDS]
        for factor in multiples:
            for function in figures:
                for position in sorted(index.number_columns):
                    column = Col(table.id, position)
                    if table.is_measured(position) and self.named_column(column) > 0:
                        out.extend(index.atom_of(CompareOwn(column, op, function, factor=factor), _OWN_GROUP - position) for op in bounds)
        # standard deviations above or below the column's average ("an age more than two standard deviations above the
        # average"): only where the kinds call reads a number of them, for the number columns the reading names and
        # under the comparisons a bound is read under above, each from the other side too ("more than 2 standard
        # deviations below the mean" names "more than" and "below"). Read as the number it states, "over 2 standard
        # deviations above the mean age" gave 'Age is above 2', and with no number every line was counted (the
        # generated sweep, 2026-12-23).
        sides = list(dict.fromkeys((*bounds, *({GT: LT, GE: LE, LT: GT, LE: GE}[op] for op in bounds))))
        for deviations in DEVIATION_COUNTS:
            if self.kind(SLOT_DEVIATIONS, deviations) <= 0:
                continue
            for position in sorted(index.number_columns):
                column = Col(table.id, position)
                if table.is_measured(position) and self.named_column(column) > 0:
                    out.extend(index.atom_of(CompareOwn(column, op, AVG, deviations=deviations), _OWN_GROUP - position) for op in sides)
        # within a percent of the column's average on either side ("an age within 10% of the average"): only where the
        # kinds call reads the question so, of each number the reading states, a percent as stated ("10 percent") or
        # as the share a percent sign states (10% is 0.1), for the number columns the reading names. Read as the
        # number it states, it gave 'Age is at least 0.1' and 'dy is equal to 10' (the generated sweep, 2026-12-23).
        if self.kind(SLOT_WITHIN, WITHIN_SHARE) > 0:
            for stated in self.positive(SLOT_NUMBER):
                number = float(stated.split(":", 1)[1])
                percent = round(number * 100, 9) if 0 < number < 1 else number
                for position in sorted(index.number_columns) if 0 < percent < 100 else ():
                    column = Col(table.id, position)
                    if table.is_measured(position) and self.named_column(column) > 0:
                        out.append(index.atom_of(CompareOwn(column, BETWEEN, AVG, within=percent), _OWN_GROUP - position))
        for comparison in self.positive(SLOT_COMPARISON):
            op = comparison.split(":", 1)[1]
            if "@" in op or op == BETWEEN:
                continue
            if op in (EQ, NE) and any(self.kind(SLOT_PAIR, held) > 0 for held, way in PAIR_OPS.items() if way == op):
                out.extend(self.same_text_atoms(table, index, op))
                # the two figures a column's cells set side by side: "what percentage of the matches finished as a draw"
                # of results 1–1, 0–0 and 2–2 counted the 1–1 alone, 17.4% for 28.3% (the generated sweep, 2026-12-25)
                out.extend(index.atom_of(CompareColumns(Col(table.id, held[0]), op, Col(table.id, held[1])), held[0]) for held in index.cell_figures.values() if len(held) == 2)
            # a word said of the stated numbers holds no two columns against each other, unless the lines call reads it so
            if self.late and any(op in held for held in self.own_bounds.values()) and self.kind(SLOT_PAIR, PAIR_HIGHER) <= 0:
                continue
            scored = sorted((position for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0), key=lambda position: (round(-self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)), _ROUND), table.column_rank[position]))[:self.policy.compared_columns]
            for a in scored:
                out.extend(index.atom_of(CompareColumns(Col(table.id, a), op, Col(table.id, b)), a) for b in scored if a != b)
                # a multiple of the other column's number on the line ("the age at least double the fare" was answered
                # 'Age is at least Fare', 593 for 412; the generated sweep, 2026-12-23): only where the kinds call reads
                # a multiple, under a comparison a bound is read under
                out.extend(index.atom_of(CompareColumns(Col(table.id, a), op, Col(table.id, b), factor=factor), a) for factor in multiples if op in (GT, GE, LT, LE) for b in scored if a != b)
        out.extend(self.dated_atoms(table, index))
        out.extend(self.line_compared_atoms(table, index, out))
        for word in self.blank_sides():
            if word == "number":
                out.extend(index.atom_of(IsNumber(Col(table.id, position)), position) for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0)
            else:
                out.extend(self._blank_atom(table, index, position, filled=word == "filled") for position in range(len(table.columns)))
                out.extend(self.empty_list_atoms(table, index, filled=word == "filled"))
                out.extend(self.zero_atoms(table, index, filled=word == "filled"))
        out.extend(self.step_atoms(table, index))
        # a part of the day a column of times falls in ("how many respondents have a submitted at before 6 am", "...
        # between 9 am and 5 pm"): only where the kinds call reads an hour the part starts at or ends before (the
        # generated sweep over DataBench's training tables, 2026-12-23: each was answered by every line or a day's)
        out.extend(index.atom_of(part, _HOUR_GROUP - part.column.position) for part in self.hours_asked(table))
        return out

    def item_anchor(self, index: TableIndex, position: int, text: str) -> str | None:
        """Where a stated text stands as an item of a longer cell of its column ("Python" in "Python, R, SQL"), on the
        late lists: the anchor that keeps the cells listing it. A text's letters keep others too ("R" stands in "Other"
        and "JavaScript"), and its whole cell keeps only those that list nothing else: "how many use both python and r"
        was served 1 by the cells and 6,524 by the letters, where 3,513 list both."""
        if not self.late or not text:
            return None
        mark = index.item_mark(position, text)
        return next((anchor for anchor, held in ITEMS.items() if held == mark), None) if mark else None

    def named_items(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """The items a question names of a column whose cells list several, where the kinds call reads two parts of one
        column's cells ("how many use both python and r"): the reading held cells that list both, each one combination,
        and neither item, since the question names no whole cell. On the columns it asks a condition of."""
        if not self.kinds or max(self.s(coordinate(SLOT_BOTH, held)) for held in (BOTH_AND, BOTH_WITHOUT)) <= 0:
            return []
        words = words_of(self.reading.question)
        spans = dict.fromkeys(" ".join(words[at:at + size]) for size in (4, 3, 2, 1) for at in range(len(words) - size + 1))
        out = []
        for column in table.columns:
            if self.s(coordinate(SLOT_FILTER, Col(table.id, column.position).name)) > 0:
                named = [(span, anchor) for span in spans if (anchor := self.item_anchor(index, column.position, span))]
                for span, anchor in named:
                    held = Contains(Col(table.id, column.position), span, anchor)
                    out.append(index.atom_of(held, column.position))
                    out.append(index.atom_of(replace(held, negated=True), column.position))
        return out

    @staticmethod
    def with_the_year_alone(index: TableIndex, atom: Atom) -> Atom:
        """A year's condition, or one of a run of whole years ("before 2017"), with the cells of its column that write
        such a year alone: "how many contracts run out in 2021" kept the 4,558 cells written 2021 and left out the 646 that
        write a day of it, and "how many films came out before 2017" kept the days and left out the cell that writes 2016.
        By the cells alone, where both keep some."""
        column, period = atom.condition.column, atom.condition.span
        if period.kind == P_YEAR:
            alone = Equals(column, period.start[:4])
        elif period.kind == P_RANGE and period.start is not None and period.start[5:] == "01-01" and (period.end or "")[5:] == "12-31" and column.position in index.bare_years:
            alone = InYears(column, period)
        else:
            return atom
        held = index.mask(atom.condition)
        return Atom(Either(atom.condition, alone), atom.group, atom.names) if held and index.mask(alone) & ~held else atom

    def blank_sides(self) -> list[str]:
        """What the question asks of a cell's being there: the sides of SLOT_BLANK read above zero, and on the late lists
        the other side of the one read. A yes or no can ask for either: "do we have a postal code on file for every
        single customer" was read blank at 0.56 and filled at 0.15, and only 'every line has PostalCode blank' and 'any
        line has' could be chosen, never 'every line has PostalCode filled' (the generated sweep, 2026-12-25). The side
        read less costs what the reading gives it."""
        read = [name.split(":", 1)[1] for name in self.positive(SLOT_BLANK)]
        other = {"blank": "filled", "filled": "blank"}
        return read + [other[word] for word in read if self.late and word in other and other[word] not in read]

    def step_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """A change below or above zero, on the sheet of the changes, of each figure the reading asks of, where the question says it falls
        or rises from line to line: "has the number of white students gone down every single year since 2020" is whether
        every line from 2021 on holds a change below zero. The comparison was read of the question's own words alone, and
        it was answered by whether the lowest change is below zero, yes, where one of the six years rose (the generated
        sweep, 2026-12-25)."""
        if not self.late or not table.steps:
            return []
        ways = [(op, moves) for op, moves in ((LT, STEP_FALLS), (GT, STEP_RISES)) if self.s(coordinate(SLOT_STEP, moves)) > 0]
        return [index.atom_of(Compare(Col(table.id, position), op, 0.0, stepped=True), position) for op, _moves in ways
                for position in sorted(table.steps) if self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name)) > 0]

    def zero_atoms(self, table: CatalogTable, index: TableIndex, filled: bool) -> list[Atom]:
        """An amount of zero beside a blank cell, for the late lists: "how many days had no sunshine at all" is the
        1,894 days whose hours of sun are 0, and the blank condition counted the 8,243 days with none recorded. Of a
        number column that holds both; one that holds zeros and no blank reads them as its blanks (_blank_atom)."""
        out = []
        for position in index.number_columns if self.late else ():
            column = Col(table.id, position)
            if index.mask(IsBlank(column)) and index.mask(Compare(column, EQ, 0.0)):
                out.append(Atom(Compare(column, GT if filled else EQ, 0.0), position, index.atom_of(IsBlank(column, filled=filled), position).names))
        return out

    def empty_list_atoms(self, table: CatalogTable, index: TableIndex, filled: bool) -> list[Atom]:
        """A list with no item, beside a blank cell, for the kinds list alone: "how many articles have nothing in
        keywords" is the 5,951 cells written "[]", each a filled cell, and the blank condition counted the cells left
        blank (the generated sweep, 2026-12-23: 2 of 4 such questions right). Of each column of lists the reading names
        that holds such a cell: the lines whose number of items is 0 or, where the reading reads filled, above 0 (a
        list that lists something), read from the same words as the blank condition, which stays beside it in the
        column's group. By the cells alone."""
        out = []
        for position in table.list_columns if self.kinds else ():
            column = Col(table.id, position)
            if self.named_column(column) > 0 and index.mask(CompareLength(Words(column), EQ, 0.0)):
                names = index.atom_of(IsBlank(column, filled=filled), position).names
                out.append(Atom(CompareLength(Words(column), GT if filled else EQ, 0.0), position, names))
        return out

    @staticmethod
    def _blank_atom(table: CatalogTable, index: TableIndex, position: int, filled: bool) -> Atom:
        """A cell blank or filled. "Plan types that have any SNP enrollees" over a number column no line leaves blank:
        filled keeps every line and says nothing there; where the column holds zeros, its filled lines are those not 0,
        read from the same words (regress/sets/fresh_dev FD-0524, 2026-12-01: the average of all nine plan types, zeros
        and all, answered). Blank is the same column's other side: "foods that contain no fat at all" over a number
        column no line leaves blank keeps no line; where the column holds zeros, its blank lines are those at 0
        (DataBench dev 056_Emoji/2, 2026-12-02: no such food, answered). By the cells alone. A column of names that says
        in words where there is none ("None", "N/A": CatalogTable.none_texts) is blank there too, and filled where a
        cell names one: "how many seasons had both a cable network and a radio station" (2026-12-25). So is a number column
        where a cell writes words in place of a number (TableIndex.words_for_none): "how many weeks have no visitor count"
        left out the week that says TBD, 2 for 3 (the outside review, 2026-12-26)."""
        column = Col(table.id, position)
        atom = index.atom_of(IsBlank(column, filled=filled), position)
        if nones := table.none_texts.get(position) or index.words_for_none(position):
            if filled:
                return Atom(NotEquals(column, nones[0], nones[1:]), position, atom.names)
            said = Equals(column, nones[0]) if len(nones) == 1 else OneOf(column, nones)
            return Atom(Either(IsBlank(column), said) if position in index.blank_columns else said, position, atom.names, (frozenset(nones),) if len(nones) > 1 else ())
        if position in index.number_columns:
            every = (1 << len(table.lines)) - 1
            if index.mask(IsBlank(column, filled=True)) == every and index.mask(Compare(column, EQ, 0.0)):
                return Atom(Compare(column, NE if filled else EQ, 0.0), position, atom.names)
        return atom

    def on_scale(self, whole: float | None, number: float) -> bool:
        """Whether a stated number can be held against figures of which a whole is ``whole`` (TableIndex.share_scale): any
        number but a share the question states, which stands in their own scale, 50 for "half" of a column out of a
        hundred and 0.5 of one out of one, and against no other figure ("more than half" is no bound of an amount). "How
        many of the listed characteristics apply to more than half of the people" was answered 'is above 0.5' over
        percents, 16 for 5 (the generated sweep, 2026-12-25)."""
        held = [share for share in self.shares if number in (share, hundredth(share))]
        return not held or whole is not None and any(number == (hundredth(share) if whole == 1 else share * whole / 100) for share in held)

    def bounds_column(self, index: TableIndex, position: int, number: float) -> bool:
        """Whether a stated number can be held against a column's figures: a share in the column's own scale (on_scale),
        a year a stretch of time is told by only against years (only_a_year)."""
        return self.on_scale(index.share_scale(position), number) and not self.only_a_year(index, position, number)

    def only_a_year(self, index: TableIndex, position: int, number: float) -> bool:
        """Whether a stated number is the year a stretch of time is told by (_years_of_stretches) and the column holds
        other figures than years."""
        return number in self.years and position not in index.year_columns

    def stands(self, program: Program) -> bool:
        """Whether a program can answer: no number a column's own name writes bounds what reads that column
        (names_a_number), none that only ranges it states as groups write is a bound or a count (of_ranges),
        and, on the late lists, no number it states is spent on what it cannot bound
        (number_stands), and no figure is read of headings alone. A year block's heading, "2024" over its months, is a
        line of a flat sheet and a value of its label column: "what share of our 2024 exports were services" named it,
        and all 50 programs of the list read the figures of a line that has none (the generated sweep, 2026-12-25). Nor,
        on the stock list, one that no line meets (Decoder.reads_no_line)."""
        if self.of_ranges and not states_ranges(program) and not self.of_ranges.isdisjoint(coordinates(program, self.decoder.catalog.column_kind)):
            return False
        if (self.names_a_number(program) or not self.counts_each_line_once(program) or self.counts_ones(program) or self.adds_identifiers(program)
                or self.takes_an_end_from_its_run(program) or self.works_out_a_printed_line(program)):
            return False
        figure = program.figure if isinstance(program, Stated) else program
        if self.decoder.reads_no_line(program) and (not self.late or isinstance(figure, (Calc, Check))):
            return False
        return (not self.late and not self.shares or self.number_stands(program)) and not (self.late and self.reads_headings(program))

    def counts_ones(self, program: Program) -> bool:
        """Whether a program counts a table's lines by a column that names each of them, where another table holds lines of
        those things (Decoder.once_each): "sort the suppliers by number of products" was each supplier's one line on the
        suppliers, likely wrong, and "list the shippers from most orders to fewest" the one line each shipper has there,
        with no warning (2026-12-25). How many things another table records of each, its lines count."""
        if isinstance(program, Stated):
            return self.counts_ones(program.figure)
        if isinstance(program, (Calc, Check)):
            return any(self.counts_ones(side) for side in (program.left, program.right) if side is not None)
        if isinstance(program, Rank):
            return program.function == COUNT and program.key in self.decoder.once_each and program.grain is None and program.also is None and program.kept is None and not (program.items or program.bands)
        if isinstance(program, Breakdown):
            return program.function == COUNT and len(program.keys) == 1 and program.keys[0] in self.decoder.once_each and program.grain is None and not program.bands
        return isinstance(program, Groups) and program.kept in (COUNT, KEPT_AVERAGE) and program.measure is None and program.grain is None and program.key in self.decoder.once_each

    def takes_an_end_from_its_run(self, program: Program) -> bool:
        """Whether a program takes from a run of columns added up one of its two ends, where the question names both: "how
        much did collections drop between July and September" named the three months by its two, and half of its list was
        the three added less the one or the other, the fall itself nowhere on it (the generated sweep, 2026-12-25). A run
        less a column that does not name it stays: "the year's total without December", "everything but basic research"."""
        if isinstance(program, Stated):
            return self.takes_an_end_from_its_run(program.figure)
        if not isinstance(program, Calc) or program.op != MINUS:
            return False
        for run, end in ((program.left, program.right), (program.right, program.left)):
            columns = run.measure.columns if isinstance(run, Agg) and isinstance(run.measure, Across) else ()
            if len(columns) > 2 and getattr(end, "measure", None) in (columns[0], columns[-1]) and all(self.s(coordinate(SLOT_MEASURE, column.name)) > 0 for column in (columns[0], columns[-1])):
                return True
        return False

    def works_out_a_printed_line(self, program: Program) -> bool:
        """Whether a program averages or adds up the lines of a range the sheet holds a line of its own for
        (CatalogTable.printed_spans): "what was the mean absolute revision for the 2016 to 2018 period?" of a sheet with
        a line a year and one "2016 to 2018 average" is that line's 0.07, and was answered 0.14, the average of the three
        years' figures (HiTab's find set, 2026-12-27). A count of the years, a year of them and a list of them stand."""
        if isinstance(program, Stated):
            return self.works_out_a_printed_line(program.figure)
        if isinstance(program, (Calc, Check)):
            return any(self.works_out_a_printed_line(side) for side in (program.left, program.right) if side is not None)
        if not isinstance(program, Agg) or program.function not in (AVG, SUM) or len(program.where) != 1 or not isinstance(program.measure, Col):
            return False
        within = program.where[0]
        ends = (within.first, within.last) if isinstance(within, InYears) else (within.low, within.high) if isinstance(within, Between) else None
        return ends is not None and program.measure.position in self.decoder.catalog.table(program.table).printed_spans(within.column.position, program.function).get(ends, ())

    def adds_identifiers(self, program: Program) -> bool:
        """Whether a program adds up, or takes the average, the median or the spread of, or works out a figure from a column
        that says which line (Decoder.identifiers) and that the reading does not name as what is measured: of "customers
        ranked by how many orders they placed" 25 of the list's 50 were every customer by the total, the average or the
        sum with a telephone number of their customer numbers (2026-12-25). Nor is one compared or calculated with as it
        is: "did Oxford beat Cambridge on the overall Times score in 2016" listed whether Cambridge's score is equal to
        its university_id, and served No by it (db_university, 2026-12-25)."""
        if isinstance(program, Stated):
            return self.adds_identifiers(program.figure)
        if isinstance(program, (Calc, Check)):
            sides = [side for side in (program.left, program.right) if side is not None]
            if any(self.adds_identifiers(side) for side in sides):
                return True
            read = [(side.measure,) if isinstance(side, Agg) and side.function in (MIN, MAX) else side.shown if isinstance(side, Show) else () for side in sides] if len(sides) == 2 else []
            return any(column in self.decoder.identifiers and max(self.s(coordinate(SLOT_MEASURE, column.name)), self.s(coordinate(SLOT_SHOWN, column.name))) <= 0
                       for side in read for measure in side for column in (columns_of(measure) if measure is not None else ()))
        measure = getattr(program, "measure", None)
        if measure is None or not self.decoder.identifiers:
            return False
        worked_out = not isinstance(measure, (Col, Size, DateOf, Words))
        if not worked_out and getattr(program, "function", None) in (None, COUNT, COUNT_DISTINCT, MIN, MAX):
            return False
        return any(column in self.decoder.identifiers and self.s(coordinate(SLOT_MEASURE, column.name)) <= 0 for column in columns_of(measure))

    def counts_each_line_once(self, program: Program) -> bool:
        """Whether every figure of a program on a sheet laid out by the items a column's cells list
        (engine/sheet/arranged.py BY_ITEM, BY_PAIR) counts each line of the sheet it lays out once at most. A line stands
        there once for each item it lists: "what percentage of the April investigations involved Building Services" was
        24 of all 203 names beside an investigation, 11.8%, and not 8 of April's 49 (the generated sweep, 2026-12-25).
        Of the lines of one item, a group's or a stated one's, each is another line of the sheet; of the pairs of one
        item, the lines of both. A figure of the number beside an item, the different values, an end of a column and a
        list say nothing of how many lines there are."""
        if isinstance(program, Stated):
            return self.counts_each_line_once(program.figure)
        if isinstance(program, (Calc, Check)):
            return all(self.counts_each_line_once(side) for side in (program.left, program.right) if side is not None)
        layout = None if program.table is None else self.decoder.catalog.table(program.table).layout
        if layout is None or not layout.item:
            return True
        table = self.decoder.catalog.table(program.table)
        figures = program.figures if isinstance(program, Breakdown) else ((getattr(program, "function", None), getattr(program, "measure", None)),)
        if all(function in (None, MIN, MAX, COUNT_DISTINCT) or layout.way == BY_ITEM and isinstance(measure, Col) and table.columns[measure.position].col == layout.beside
               for function, measure in figures):
            return True
        told_apart = {column.position for column in table.columns if column.col in ((layout.item, layout.beside) if layout.way == BY_PAIR else (layout.item,))}
        keys = program.groups if isinstance(program, Breakdown) else tuple(key for key in (getattr(program, "key", None), getattr(program, "also", None)) if key is not None)
        one = {key.position for key in keys} | {condition.column.position for condition in program.where if isinstance(condition, Equals)}
        return told_apart <= one

    def names_a_number(self, program: Program) -> bool:
        """Whether a program holds a figure against a number the question writes only in naming a column the program reads:
        "do immigrants make up more of the top 1% among women than among men" names two columns, "women top 1%" and "men
        top 1%", and was answered by whether the first is at most 1 (the generated sweep, 2026-12-25)."""
        written = self.numbers_in_names
        if not written:
            return False
        named = {number for column in columns_of(program) if column in written for number in written[column]}
        if not named:
            return False
        stated = {float(name.split(":", 1)[1]) for name in coordinates(program) if name.startswith(_NUMBER)}
        return any(number in named or any(number == hundredth(held) for held in named) or self.size_of.get(number) in named for number in stated)

    def _numbers_in_names(self) -> dict[Col, frozenset[float]]:
        """The numbers the question writes once, each with a word beside it as a column's name writes them: the 1 of "top
        1%" for "women top 1% percent", and no 100 of "more than 100 cases per 100,000" for "Cases per 100,000". And the
        numbers of a name that writes two or more, all of them in the question and none again (_written_out): "what kills
        the most 25 to 34 year olds" names "Rate Age 25-34", and was answered with the highest of that rate's figures
        between 25 and 34, with no warning (the generated sweep, 2026-12-26)."""
        said = words_of(numbers_whole(self.reading.question))
        beside = {(word, other) for word, other in zip(said, said[1:])}
        out = {}
        for table in self.decoder.catalog.tables:
            for column in table.columns:
                held = words_of(numbers_whole(column.name))
                pairs = [(first, second) for first, second in zip(held, held[1:]) if first.isdigit() != second.isdigit() and (first, second) in beside]
                numbers = frozenset(float(word) for pair in pairs for word in pair if word.isdigit())
                numbers = frozenset(number for number in numbers if times_stated(self.reading.question, number) == 1)
                if _written_out(column.name, self.reading.question):
                    numbers |= frozenset(digits_stated(column.name))
                if numbers:
                    out[Col(table.id, column.position)] = numbers
        return out

    def reads_headings(self, program: Program) -> bool:
        if isinstance(program, Stated):
            return self.reads_headings(program.figure)
        if isinstance(program, (Calc, Check)):
            return any(self.reads_headings(side) for side in (program.left, program.right) if side is not None)
        if isinstance(program, Agg) and program.measure is not None:
            columns = measure_columns(program.measure)
        elif isinstance(program, Show) and not program.listing:
            columns = program.shown
        else:
            return False
        return bool(program.where) and bool(columns) and self.decoder.indexes[program.table].reads_labels((column.position for column in columns if column.position >= 0), program.where)

    def number_stands(self, program: Program) -> bool:
        """Whether a check, or a key's groups, hold a number the question states against a figure it can bound: a share
        in that figure's scale, a column's own, every one's of several, or 1 of one figure over another, and a year a
        stretch of time is told by against a column of years alone (bounds_column); a count is no share, and no year. A
        share stated once is held against one thing, whatever scale each has it in (_share_held_again)."""
        if isinstance(program, Stated):
            return self.number_stands(program.figure)
        if isinstance(program, Groups):
            return program.kept not in KEPT_STATED or program.number not in self.years
        if not isinstance(program, Check):
            return True
        figure = program.left
        if program.number is None or program.right is not None:
            return self.number_stands(figure)
        if self._share_held_again(program):
            return False
        if isinstance(figure, Calc):
            return self.on_scale(1 if figure.op == OVER else None, program.number) and program.number not in self.years
        if isinstance(figure, Agg) and figure.function in (COUNT, COUNT_DISTINCT):
            return self.on_scale(None, program.number) and program.number not in self.years
        measured = figure.measure if isinstance(figure, Agg) else figure.shown[0] if isinstance(figure, (Rank, Show)) and figure.shown else None
        if isinstance(measured, (Col, Across)):
            return all(self.bounds_column(self.decoder.indexes[column.table], column.position, program.number) for column in measure_columns(measured))
        return program.number not in self.years

    def _share_held_again(self, program: Check) -> bool:
        """Whether a check holds its figure against a share the question states once, and its conditions a column against
        that share too, 0.5 of the one and 50 of the other: "do at least half the people live within 5 km of a store in
        every province" listed whether the lowest of five columns is at least 0.5 where one of them is at least 50, and no
        reading that holds the one column against 50 (the generated sweep, 2026-12-25). So does the share of the lines
        that are kept so: whether at least half of the provinces have at least half ("yes" where one of five has not)."""
        ways = {way for share in self.shares if program.number in (share, hundredth(share)) for way in (share, hundredth(share))}
        return bool(ways) and not any(map(self.stated_twice, ways)) and any(compares_with(condition, way) for condition in conditions_of(program.left) for way in ways)

    def year_of_a_day(self, table: CatalogTable, index: TableIndex, position: int, number: float) -> bool:
        """Whether a number is a year the question asks of the table's days, and the column one cut out of another's cells:
        "orders placed in 2016" are those of an order date in 2016, whatever year the order's number holds
        ("CA-2016-152156" of an order dated 2018: 27,651.60 for 60,361.71; the generated sweep, 2026-12-25)."""
        if table.table.columns[position].col >= 0 or not number.is_integer() or not 1000 <= number <= 9999:
            return False
        year = f"{int(number)}"
        asked = coordinate(SLOT_PERIOD, year)
        return self.s(asked) > 0 and any(index.mask(InPeriod(Col(table.id, at), period_from_name(year))) for at in index.date_columns)

    def same_text_atoms(self, table: CatalogTable, index: TableIndex, op: str) -> list[Atom]:
        """Two text columns that hold the same on a line, or not, of those the reading names as conditions' columns: only
        two that hold a value in common, since columns of different things are never the same."""
        named = sorted((position for position in index.text_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0),
                       key=lambda position: (round(-self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)), _ROUND), table.column_rank[position]))[:PAIR_COLUMNS]
        return [index.atom_of(CompareColumns(Col(table.id, one), op, Col(table.id, other), texts=True), one)
                for one, other in combinations(sorted(named), 2) if not index.value_lines[one].keys().isdisjoint(index.value_lines[other].keys())]

    def dated_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """Two of a line's days held against each other ("which invoices were paid after they were due"), on the late
        lists where the lines call reads two columns of a line so, of the likeliest columns of days the reading names: both
        on one day, or not; or one after the other, before it, or on its day too. Every one of those, the likelier column
        first, since the words that say them are no comparison's ("paid late", "delivered by the promised date"): the
        choice tells them apart. Days that both columns write a time beside are held by the moment, or by the day where the
        clock call reads that the hour does not count (closed.HELD_DAYS).
        A day written without a year is held against another such alone."""
        if not self.late:
            return []
        ops = [op for kind, op in PAIR_OPS.items() if self.kind(SLOT_PAIR, kind) > 0] + ([GT, LT, GE, LE] if self.kind(SLOT_PAIR, PAIR_HIGHER) > 0 else [])
        named = [option.payload.position for option in self.column_options(table, index.date_columns, SLOT_FILTER) if option.score > 0][:PAIR_COLUMNS] if ops else []
        return [index.atom_of(CompareColumns(Col(table.id, one), op, Col(table.id, other), dated=BY_DAY if self.kind(SLOT_PAIR, PAIR_BY_DAY) > 0 else self.held_by(table, op, one, other)), one)
                for one, other in combinations(named, 2) if table.columns[one].no_year == table.columns[other].no_year for op in ops]

    @staticmethod
    def held_by(table: CatalogTable, op: str, *positions: int) -> str:
        """What days are held against each other by: the day, or the moment where each column writes a time of day and the
        question is which is the later."""
        return BY_MOMENT if op not in (EQ, NE) and table.time_columns.issuperset(positions) else BY_DAY

    def line_compared_atoms(self, table: CatalogTable, index: TableIndex, atoms: list[Atom]) -> list[Atom]:
        """"More medals than Canada": a comparison the reading names, against a text value it names on this table that
        one data line holds (the line; "not much competition" names a category, not a line), for the number columns it
        reads likeliest as filter or measure; the two likeliest values, three columns; on the late lists the likeliest
        columns of days it filters by too ("who started before Ben"). Before or after it, the lines
        listed before or after that line too, by their place ("how many movies was she in before Vampire Family"), from a
        value that is no date. A day whose side the side call settled (closed.side_record) is a time and names no line:
        "how many orders have come in since December 14" kept the orders whose No. is above that of December 14's one
        order, the days after it again under another name (2026-12-26).

        On the late lists also against a printed line ("a higher robbery rate than Canada as a whole", the total of the
        provinces), against a line the reading names by its label alone ("than the overall figure"), and against one of
        several lines the value names, the one under the conditions (atoms) the question sets on other columns
        (one_line_within): none of the generated sweep's 4 questions that ask it was right (2026-12-25). A record is
        named by its label only where the question writes a word of it: the reading also names the line that answers,
        and "which county lost the fewest people" was served the county next below that one. A bound that is a multiple
        of the line's figure ("less than half of what Gita earns") only where the kinds call reads the multiple."""
        asked = [op for op in dict.fromkeys(name.split(":", 1)[1] for name in self.positive(SLOT_COMPARISON)) if op in COMPARE_OPS]
        if not asked:
            return []
        prefix = f"{table.id}."
        settled = [period_from_name(name.split(":", 1)[1]) for name in self.positive(SLOT_SETTLED)]
        its_day = lambda position, value: position in index.date_columns and any(     # noqa: E731
            span.start <= (table.days[position][i] or "") <= (span.end or span.start) for i in index.value_lines[position].get(fold(value), ()) for span in settled)
        named: dict[tuple[int, str], tuple[str, bool, tuple[Condition, ...], bool]] = {}     # by key and folded value, best named first: the value, whether a label names it, what its line stands within, whether it is one record
        names = (*self.positive(SLOT_VALUE), *(self.positive(SLOT_LINE) if self.late else ()))
        for name in sorted(names, key=lambda name: (round(-self.s(name), _ROUND), name)):
            slot, body = name.split(":", 1)
            if slot == SLOT_LINE:
                owner, _, label = body.partition("=")
                position = self.labelled_key(table, index, label) if owner == table.id else None
                written = not self.reading.question or not {*words_of(label)}.isdisjoint(words_of(self.reading.question))
                if position is not None and not its_day(position, label) and (written or not table.is_data[table.label_folds.index(label)]):
                    named.setdefault((position, label), (label, True, (), False))
                continue
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            if not 0 <= position < len(table.columns) or position in index.number_columns or _number_or_none(value) is not None or its_day(position, value):
                continue
            lines = index.value_lines[position].get(fold(value), ())
            record = sum(table.reads_as_record[i] for i in lines) == 1
            within = () if record else self.one_line_within(table, index, position, lines, atoms) if self.late and lines else None
            if within is not None:
                named.setdefault((position, fold(value)), (value, False, within, record))
        likeliest = [(Col(table.id, position), *way) for (position, _), way in named.items()][:2]
        if not likeliest:
            return []
        def read(position: int) -> float:
            col = Col(table.id, position).name
            return max(self.s(coordinate(SLOT_FILTER, col)), self.s(coordinate(SLOT_MEASURE, col)))
        columns = sorted(index.number_columns, key=lambda position: (round(-read(position), _ROUND), table.column_rank[position]))[:3]
        # never from a date: a date names a time, which a period before or after it reads (InPeriod)
        placed = [index.atom_of(CompareLine(LineOrder(table.id), op, key, value), _PLACE_GROUP)
                  for op in asked if op in (LT, GT) for key, value, _, _, record in likeliest if record and key.position not in index.date_columns]
        days = [option.payload.position for option in self.column_options(table, index.date_columns, SLOT_FILTER) if option.score > 0][:PAIR_COLUMNS] if self.late else []
        placed += [index.atom_of(CompareLine(Col(table.id, position), op, key, value, labelled=labelled, within=within, dated=self.held_by(table, op, position)), position)
                   for op in asked for key, value, labelled, within, _ in likeliest for position in days if position != key.position and key.position not in index.date_columns]
        multiples = [factor for factor in MULTIPLES if self.kind(SLOT_MULTIPLE, number_text(factor)) > 0]
        return [index.atom_of(CompareLine(Col(table.id, position), op, key, value, labelled=labelled, within=within, factor=factor), position)
                for op in asked for factor in (None, *(multiples if op in (GT, GE, LT, LE) else ())) for key, value, labelled, within, _ in likeliest for position in columns if position != key.position] + placed

    @staticmethod
    def labelled_key(table: CatalogTable, index: TableIndex, label: str) -> int | None:
        """The column that holds the label of the one line labelled so, and holds it on no other line: the column a
        CompareLine names that line by (labelled), a column of years too ("Average" under them). None where no one line
        is, or no cell of it holds the whole label."""
        lines = [i for i, held in enumerate(table.label_folds) if label and held == label]
        return next((column.position for column in table.columns if len(lines) == 1 and list(index.value_lines[column.position].get(label, ())) == lines), None)

    def one_line_within(self, table: CatalogTable, index: TableIndex, position: int, lines: Sequence[int], atoms: list[Atom]) -> tuple[Condition, ...] | None:
        """What leaves one of the lines a value names (CompareLine.within): of the values, periods and sections the
        reading names on the table's other columns, the likeliest first, each that leaves fewer of them. The lines are
        the records that hold the value, or the printed lines where no record does, and of several left the one of the
        whole of a column the question says nothing of ("the national average" of a sheet with a line for each kind of
        provider: _of_the_whole). Empty for a value one printed line holds; None where several lines are left."""
        kept = bitmask([i for i in lines if table.reads_as_record[i]] or lines, len(table.lines))
        within: list[Atom] = []
        others = [atom for atom in atoms if atom.group != position and isinstance(atom.condition, (Equals, InPeriod, InSection)) and self.atom_score(atom) > 0]
        for atom in sorted(others, key=lambda atom: (round(-self.atom_score(atom), _ROUND), _atom_order(table, atom))):
            left = kept & index.mask(atom.condition)
            if kept.bit_count() > 1 and left and left != kept:
                kept, within = left, [*within, atom]
        of_the_whole = []
        for whole in self.wholes[0].get(table.id, ()):
            left = kept & index.mask(whole)
            if kept.bit_count() > 1 and left and left != kept and whole.column.position != position:
                kept, of_the_whole = left, [*of_the_whole, whole]
        return (*(atom.condition for atom in sorted(within, key=lambda atom: atom.group)), *of_the_whole) if kept.bit_count() == 1 else None

    def per_column(self, atoms: list[_Option], keep: int) -> list[_Option]:
        """The top options of each column, in overall order."""
        counts: dict[int, int] = {}
        out = []
        for option in atoms:
            group = option.payload.group
            held = counts.get(group, 0)
            if held < keep:
                counts[group] = held + 1
                out.append(option)
        return out

    # ------------------------------------------------------------------------------------------------ slots
    def column_options(self, table: CatalogTable, positions: Sequence[int], slot: str, typed: bool = False) -> list[_Option]:
        """Columns of one type for one slot, best first; a wide table keeps its top ones."""
        options = []
        for position in positions:
            col = Col(table.id, position)
            score = self.s(coordinate(slot, col.name))
            if typed:
                score += self.type_score(answer_type_of(Show(table.id, (col,)), self.decoder.catalog.column_kind))
            options.append(_Option(score, col))
        order = sorted(range(len(options)), key=lambda at: (round(-options[at].score, _ROUND), table.column_rank[options[at].payload.position]))
        keep = self.policy.wide_columns if len(table.columns) > self.policy.wide_table else len(options)
        return [options[at] for at in order[:keep]]

    @staticmethod
    def dated(table: CatalogTable, index: TableIndex, options: Sequence[_Option], grain: str) -> list[_Option]:
        """The options that are date columns whose days say which year, month or day of the week they are in; of decades, the
        columns of years too."""
        return [option for option in options if option.payload.position in index.date_columns and table.tells_grain(option.payload.position, grain)
                or grain == GRAIN_DECADE and option.payload.position in index.year_columns]

    def stretches_read(self) -> list[tuple[str, float]]:
        """The stretches of the calendar the question takes as its groups beside months and years (names.STORED_GRAINS: weeks,
        quarters, half years, decades), each with the score of reading it: only where the sorted call reads one. "What were
        sales per quarter" was answered with one total, "which week had the most orders" with a day of each order, and
        neither build of the engine held a form for them (made-up orders, 2026-12-26)."""
        return [(grain, read) for grain in STORED_GRAINS if (read := self.kind(SLOT_GRAIN, grain)) > 0]

    def grained(self, table: CatalogTable, index: TableIndex, options: Sequence[_Option], weekday: float, hour: float) -> list[tuple[list[_Option], str, float]]:
        """The kinds of time a group key's days and times may be grouped by, each with the keys it is of and the score of
        reading it: the year and the month of any year always, the day of the week and the hour only where the kinds call
        reads them (``weekday``, ``hour`` above zero), and a week, a quarter, a half year or a decade where the sorted call
        does (stretches_read)."""
        held = [(self.dated(table, index, options, grain), grain, 0.0) for grain in (GRAIN_YEAR, GRAIN_CALENDAR_MONTH)]
        if weekday > 0:
            held.append((self.dated(table, index, options, GRAIN_WEEKDAY), GRAIN_WEEKDAY, weekday))
        if hour > 0:
            held.append(([option for option in options if option.payload.position in table.time_columns], GRAIN_HOUR, hour))
        held += [(self.dated(table, index, options, grain), grain, read) for grain, read in self.stretches_read()]
        return [(keys, grain, read) for keys, grain, read in held if keys]

    def own_days(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """The columns of days as what a group's earliest or latest day is of, the one the reading holds as the measure first,
        then the one it shows."""
        days = [Col(table.id, position) for position in index.date_columns]
        held = sorted(days, key=lambda day: (-self.s(coordinate(SLOT_MEASURE, day.name)), -self.s(coordinate(SLOT_SHOWN, day.name)), day.position))
        return [_Option(self.s(coordinate(SLOT_MEASURE, day.name)), DateOf(day)) for day in held]

    def pair_options(self, table: CatalogTable, columns: Sequence[_Option], slot: str, asked: str, typed: bool = False, read_by: str = SLOT_PAIRS) -> list[_Option]:
        """The pairs a slot's likeliest columns make, best first, each in sheet order and scored as its two columns
        together with what the kinds call reads is asked of pairs (``asked``: pairs:counted, pairs:ranked, pairs:each;
        of two number columns' correlation, relation:correlation, the relation slot ``read_by``):
        a question that names two columns for one group ("which pair of sex and chest pain type has the most patients",
        "how many different combinations of school and sex") reads both in the slot, and a pair with a column it does
        not name scores below the other column alone. None where the kinds call reads no such question."""
        read = self.kind(read_by, asked)
        if read <= 0:
            return []
        top = [option.payload for option in columns if isinstance(option.payload, Col) and option.payload.position >= 0][:PAIR_COLUMNS]
        options = []
        for one, other in combinations(top, 2):
            pair = tuple(sorted((one, other), key=lambda column: column.position))
            score = read + sum(self.s(coordinate(slot, column.name)) for column in pair)
            if typed:
                score += self.type_score(answer_type_of(Show(table.id, pair), self.decoder.catalog.column_kind))
            options.append(_Option(score, pair))
        return sorted(options, key=lambda option: (round(-option.score, _ROUND), tuple(table.column_rank[column.position] for column in option.payload)))

    def days_apart(self, table: CatalogTable, index: TableIndex, slot: str) -> list[_Option]:
        """The days between two of a line's date columns (language.DaysBetween), best first: each order of the slot's
        likeliest date columns, never a column with itself. A figure's start is the column the question names first
        where the reading says which (calc_left: "from A to B" is B less A, and "between A and B" names A first); a
        condition's two orders score alike ("the date more than 1600 days after the user created at" names its end
        first), and the choice tells them apart."""
        dates = self.column_options(table, index.date_columns, slot)[:PAIR_COLUMNS]
        options = []
        for start, end in permutations(dates, 2):
            if table.columns[start.payload.position].no_year != table.columns[end.payload.position].no_year:
                continue     # no day of a year is so many from a day of none
            sided = self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, start.payload.name))) if slot == SLOT_MEASURE else 0.0
            options.append(_Option(start.score + end.score + sided, DaysBetween(start.payload, end.payload)))
        rank = table.column_rank
        return sorted(options, key=lambda option: (round(-option.score, _ROUND), rank[option.payload.start.position], rank[option.payload.end.position]))

    def lengths_apart(self, table: CatalogTable, index: TableIndex, slot: str) -> list[_Option]:
        """How long each line's own dates lie apart, best first: the days between two of its date columns (days_apart), and the
        years between one of days and one of years (language.YearsBetween: "how old was the bridge when it was listed",
        Built 1925 and Listed 1988-11-16), from the one whose years come first on most lines to the other. Of the slot's
        likeliest columns of each; days written without a year are in none. A question that asks how long something took
        names no date of it ("how long did the Canal project take" stood on no list, its Started and Finished each read
        as no figure of the question): the lengths are weighed against each other alone, the likeliest at no less than 0."""
        dates, years = ([option for option in self.column_options(table, positions, slot) if not table.columns[option.payload.position].no_year][:PAIR_COLUMNS]
                        for positions in (index.date_columns, index.year_columns))
        options = self.days_apart(table, index, slot)
        for year, date in product(years, dates):
            measure = YearsBetween(year.payload, DateOf(date.payload))
            spans = [span for span in (table.line_value(measure, i) for i in range(len(table.lines))) if span is not None]
            if any(spans):     # a Year column beside its own Date is the date's year on every line, and no length
                turned = 2 * sum(span < 0 for span in spans) > len(spans)
                options.append(_Option(year.score + date.score, YearsBetween(measure.end, measure.start) if turned else measure))
        rank = table.column_rank
        lead = max(0.0, -max((option.score for option in options), default=0.0))
        return sorted((_Option(option.score + lead, option.payload) for option in options),
                      key=lambda option: (round(-option.score, _ROUND), *(rank[column.position] for column in measure_columns(option.payload))))

    def length_units(self, measure: DaysBetween | YearsBetween, number: float) -> tuple[str, ...]:
        """The units a number the question states can count how long a line's dates lie apart in: those the clock call reads
        it to say there (SLOT_TIMED), days where it reads no time of it, and none where it says another (5 hours)."""
        units = ("days", *DAY_UNITS) if isinstance(measure, DaysBetween) else ("years",)
        said = self.timed.get(number, frozenset()) - {TIMED_NONE}
        return tuple(unit for unit in units if unit in said) if said else units[:1]

    def ordered_pairs(self, table: CatalogTable, index: TableIndex, figures: Sequence[_Option]) -> list[_Option]:
        """The (figure, order) pairs a figure over the lines another column's values take reads (language.Taken.by),
        best first: each of the measure's likeliest number columns (``figures``, a date column none) with each of the
        likeliest date columns and the likeliest number columns the reading names (named_column: as the measure, or as
        what it shows, groups by or filters: "the 10 days with the latest fecha" read fecha as a condition's), never the
        figure's own column, each scored as its two columns."""
        rank, dates = table.column_rank, set(index.date_columns)
        top = [option for option in figures if isinstance(option.payload, Col) and option.payload.position not in dates][:PAIR_COLUMNS]

        def likeliest(positions):
            named = [_Option(self.named_column(Col(table.id, position)), Col(table.id, position)) for position in positions]
            return sorted(named, key=lambda option: (round(-option.score, _ROUND), rank[option.payload.position]))[:PAIR_COLUMNS]

        orders = likeliest(sorted(dates)) + likeliest([position for position in index.number_columns if position not in dates])
        options = [_Option(figure.score + order.score, (figure.payload, order.payload)) for figure in top for order in orders if order.payload != figure.payload]
        return sorted(options, key=lambda option: (round(-option.score, _ROUND), rank[option.payload[0].position], rank[option.payload[1].position]))

    @staticmethod
    def signed(index: TableIndex, columns: Sequence[_Option]) -> list[_Option]:
        """The number columns that hold a figure below zero, the ones whose size is another figure than their own."""
        return [option for option in columns if option.payload.position in index.signed_columns]

    def amounts(self, index: TableIndex, measures: Sequence[_Option]) -> list[_Option]:
        """Measures without the column of years no word of the question names: a total of years is no amount ("the total of
        Calendar Year over the total of Instrument Rated Pilots" stood on a list thirty times)."""
        years = {position for position in index.year_columns if self.s(coordinate(SLOT_MEASURE, Col(index.table.id, position).name)) <= 0}
        return [option for option in measures if not any(column.position in years for column in columns_of(option.payload))] if years else list(measures)

    def measure_options(self, table: CatalogTable, index: TableIndex, *, dates: bool = False, arithmetic: bool = True) -> list[_Option]:
        """Measures: a number column; two under an operator; peers added across; a size; for a rank, a date column read as its day."""
        key = (table.id, "measures", dates, arithmetic)
        held = self.slots.get(key)
        if held is not None:
            return held
        columns = self.column_options(table, index.number_columns, SLOT_MEASURE)
        options = list(columns)
        # each figure by its size, of a column with a figure below zero: of any other it is the column itself, and its twin
        # beside every sum, ranking and comparison took up to 20 of a list's 50 places ("the total of the size of
        # Number of establishments"; 2026-12-25)
        size = self.s(coordinate(SLOT_SIZE, EACH_BY_SIZE))
        options.extend(_Option(option.score + size, Size(option.payload)) for option in self.signed(index, columns))
        if arithmetic and len(columns) >= 2:
            top = [option for option in columns if option.score > 0][:self.policy.arithmetic_columns]     # the two sides of arithmetic are columns the reading names
            for op in ROW_OPS:
                if coordinate(SLOT_ROW_OP, op) not in self.reading.scores:
                    continue              # arithmetic is read only where the reading scores it: two named columns are not by themselves a sum of them
                weight = self.s(coordinate(SLOT_ROW_OP, op))
                for a in top:
                    for b in top:
                        if a.payload != b.payload and (op in (MINUS, OVER) or a.payload < b.payload) and not index.one_money((a.payload.position, b.payload.position)):
                            sided = self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, a.payload.name))) if op in (MINUS, OVER) else 0.0
                            options.append(_Option(a.score + b.score + weight + sided, RowArithmetic(a.payload, op, b.payload)))
                            # how far apart the two are, whichever is the higher ("the greatest score difference" of a team
                            # that lost 3–14 and won 11–2): only where a call reads a figure of the two so, and of the lines
                            # that hold both, where some line holds one alone
                            if op == MINUS and a.payload < b.payload and self.kind(SLOT_FIGURES, FIGURES_APART) > 0:
                                alone = (index.mask(IsNumber(a.payload)) ^ index.mask(IsNumber(b.payload))) & table.all_mask
                                options.append(_Option(a.score + b.score + weight + self.kind(SLOT_FIGURES, FIGURES_APART), Size(RowArithmetic(a.payload, op, b.payload, both=alone != 0))))
            options.extend(self.percent_options(top, [option for option in columns if option.payload.position in index.rate_columns], index))
            options.extend(_Option(score, RowArithmetic(part, OVER, whole)) for part, whole, score in self.shares_joined(table))
            if any(coordinate(SLOT_ROW_OP, op) in self.reading.scores for op in (PLUS, ACROSS_OP)):
                weight = self.s(coordinate(SLOT_ROW_OP, ACROSS_OP))     # peers added across are no formula of two columns
                for peers in self.across_options(table, index):
                    options.append(_Option(peers.score + weight, Across(tuple(Col(table.id, position) for position in peers.payload))))
            amounts = self.amount_options(table)
            worked = [option for option in self.worked_options(table) if option.payload not in {amount.payload for amount in amounts}]
            read = {option.payload for option in (*amounts, *worked)}     # two columns the reading multiplies are one option, with the amount's term
            options = [option for option in options if option.payload not in read] + amounts + worked
        if dates:
            # by the day alone on the stock list, whose lines and rows recorded calls hold; on the later ones by the moment a
            # cell writes, its day and time ("who made the very latest entry in the log": four lines of its last day tied)
            options.extend(_Option(self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position), timed=self.late and position in table.time_columns and not table.columns[position].no_year))
                           for position in index.date_columns)
        # a column of prose measured by its words ("the longest post") or, a list aside, its characters ("the lengths of
        # the longest headlines"), where the reading names it as the measure: the two are built alike and the choice reads
        # which the question means
        worded: dict[tuple[int, bool], float] = {}
        for position in table.prose_columns:
            named = self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name))
            if named > 0:
                worded[(position, False)] = named
                if position in table.character_columns:
                    worded[(position, True)] = named
        # and any text column by its characters ("which name is the longest", "the average length of a title"), prose
        # also by its words, where the kinds call reads the question as measuring a text by its length (length:<unit>):
        # the columns the reading names, as the measure or as what it shows, groups by or filters
        for column, characters, asked in self.lengths_asked(table):
            worded[(column.position, characters)] = max(worded.get((column.position, characters), 0.0), self.named_column(column)) + asked
        options.extend(_Option(score, Words(Col(table.id, position), characters=characters)) for (position, characters), score in worded.items())
        held = sorted(((option, _measure_order(table, option.payload)) for option in options), key=lambda item: (round(-item[0].score, _ROUND), item[1]))
        self.slots[key] = [option for option, _ in held]
        return self.slots[key]

    def figures_kept_by(self, table: CatalogTable, index: TableIndex) -> list[tuple[Col, ...]]:
        """The number columns a line can be kept by a figure of together (language.CompareFigure): the figures a cell
        joins by dashes (CatalogTable.joined) where the reading asks a condition of each, or else each two of the
        likeliest it asks one of, in the sheet's order."""
        def read(position: int) -> float:
            return self.s(coordinate(SLOT_FILTER, Col(table.id, position).name))

        joined = [figures for figures in table.joined.values() if all(read(position) > 0 for position in figures)]
        likeliest = sorted((position for position in index.number_columns if read(position) > 0), key=lambda position: (round(-read(position), _ROUND), table.column_rank[position]))[:PAIR_COLUMNS]
        return [tuple(Col(table.id, position) for position in held) for held in joined or combinations(sorted(likeliest), 2) if not index.one_money(held)]

    def figures_compared(self, table: CatalogTable, index: TableIndex) -> list[tuple[Size | RowArithmetic | Across | LineAmount, tuple[str, ...], float | None]]:
        """The figures worked out from a line's columns that a number the question states can be held against, each with
        the comparisons it is held under and what a whole is in it (on_scale): only of an operator the figures call or the
        lines call reads the lines kept by (figures:lines). How far apart two are is held under any; the one less the
        other above, at least or at a number alone, since "at most 3 more" of two teams' goals keeps every game lost too.
        One of the figures a cell joins is held as its share of them all (language.figures_share), never over the other."""
        reads = {op: self.kind(SLOT_FIGURES, FIGURES_LINES, op) > 0 for op in (MINUS, PLUS, OVER)}
        out: list[tuple[Size | RowArithmetic | Across | LineAmount, tuple[str, ...], float | None]] = []
        for columns in self.figures_kept_by(table, index) if any(reads.values()) else ():
            one, other, *more = columns
            in_a_cell = any(set(figures) == {column.position for column in columns} for figures in table.joined.values())
            if reads[MINUS]:
                out.append((Size(RowArithmetic(one, MINUS, other)), COMPARE_OPS, None))
                out.extend((RowArithmetic(first, MINUS, second), (GT, GE, EQ), None) for first, second in ((one, other), (other, one)))
            if reads[PLUS]:
                out.append((Across(columns) if more else RowArithmetic(one, PLUS, other), COMPARE_OPS, None))
            if reads[OVER]:
                out.extend((RowArithmetic(first, OVER, Across(columns) if in_a_cell else next(column for column in columns if column != first)), COMPARE_OPS, 1) for first in columns)
        # and those the worked calls read, whatever their columns ("which rooms are bigger than 10 square metres"), a
        # margin or a change held as the share it is
        held = {figure for figure, _ops, _whole in out}
        out.extend((option.payload, COMPARE_OPS, 1 if part_of_itself(option.payload) else None) for option in self.worked_options(table)
                   if option.payload not in held and isinstance(option.payload, (RowArithmetic, PercentOf, Across))
                   and not (isinstance(option.payload, Across) and self.reading.scores.get(added_name(option.payload.columns), 0.0) > 0))     # limits_together holds it
        out.extend((option.payload, COMPARE_OPS, None) for option in self.amount_options(table) if isinstance(option.payload, LineAmount))     # and what the line comes to
        return out

    def numbers_on_all(self, table: CatalogTable, index: TableIndex, columns: Sequence[Col], numbers: Collection[float]) -> list[float]:
        """The stated numbers, at their sizes, that stand on every one of several columns (numbers_on, on_scale)."""
        return sorted(set.intersection(*({number for number in self.numbers_on(table, index, column.position, numbers) if self.on_scale(index.share_scale(column.position), number)} for column in columns)))

    def limits_together(self, table: CatalogTable, index: TableIndex, numbers: Sequence[float]) -> list[CompareTogether]:
        """What several columns of a line come to together held to a limit (language.CompareTogether): "scored more than 300
        in total", "an average mark above 75", "worked more than their contract hours". Of the columns the added call names,
        their total or their average as it reads which: against each stated number that stands on all of them under the
        comparisons read of it, against the average or the median of every line's where the kinds call reads one, and
        against the column it names, either of the two first."""
        ways = [how for how in (SUM, AVG) if self.kind(SLOT_COMES_TO, how) > 0]
        asked = self.comparisons() or list(COMPARE_OPS)
        out: list[CompareTogether] = []
        for name in self.positive(SLOT_ADDED) if ways else ():
            owner, _, positions = name.split(":", 1)[1].partition("=")
            if owner != table.id:
                continue
            columns = tuple(Col(table.id, int(position)) for position in positions.split(","))
            out.extend(CompareTogether(columns, how, op, number) for number in self.numbers_on_all(table, index, columns, numbers) for op in self.ops_of(number, asked) for how in ways)
            filled = all(None not in line for line, data in zip(zip(*(table.numbers[column.position] for column in columns)), table.is_data) if data)
            out.extend(CompareTogether(columns, how, op, own=own) for own in OWN_BOUNDS if self.kind(SLOT_OWN, own) > 0
                       for op in ([op for op in asked if op in (GT, GE, LT, LE)] or (GT, LT)) for how in ways if how == SUM or filled)
            others = [column for column in (Col(table.id, position) for position in index.number_columns) if column not in columns and self.kind(SLOT_HELD_TO, column.name) > 0]
            out.extend(CompareTogether(columns, how, op, other=other, turned=turned) for other in others for op in asked for how in ways for turned in (False, True))
        return out

    def limits_of_several(self, table: CatalogTable, index: TableIndex, numbers: Sequence[float], asked: Sequence[str]) -> list[CompareEach]:
        """The limits several numbers of a line are held to, each in a column of its own ("above 80 in every subject"): of
        the columns the limited call names, under each stated number that stands on all of them and the comparisons read of
        it, in each way the sorted call reads how many of them must meet it. So many of them are a stated number that is not
        the limit's, or one where the question states none ("failed only one subject")."""
        out: list[CompareEach] = []
        ways = [how for how in LIMITS if self.kind(SLOT_LIMIT, how) > 0]
        for name in self.positive(SLOT_LIMITED) if ways else ():
            owner, _, positions = name.split(":", 1)[1].partition("=")
            if owner != table.id:
                continue
            columns = tuple(Col(table.id, int(position)) for position in positions.split(","))
            for number in self.numbers_on_all(table, index, columns, numbers):
                counts = sorted({int(held) for held in numbers if held != number and held == int(held) and 1 <= held <= len(columns)})
                alone = (1,) if number != 1 or self.stated_twice(1) else ()     # "in at most one subject": the one is the count, and no limit
                bounds = {LIMIT_EVERY: [(len(columns), len(columns))], LIMIT_ANY: [(1, len(columns))], LIMIT_NONE: [(0, 0)],
                          LIMIT_LEAST: [(held, len(columns)) for held in counts], LIMIT_JUST: [(held, held) for held in counts or alone],
                          LIMIT_MORE: [(held + 1, len(columns)) for held in counts or alone if held < len(columns)], LIMIT_MOST: [(0, held) for held in counts or alone if held < len(columns)],
                          LIMIT_FEWER: [(0, held - 1) for held in counts if held > 1], LIMIT_HALF: [(len(columns) // 2 + 1, len(columns))]}
                out.extend(CompareEach(columns, op, number, low, high, how if how in (LIMIT_MORE, LIMIT_MOST, LIMIT_FEWER, LIMIT_HALF) else None) for op in self.ops_of(number, asked) if op != NE
                           for how in ways for low, high in bounds[how])
        return list(dict.fromkeys(out))

    def named_column(self, column: Col) -> float:
        """How far the reading names a column a kind of question reads (a text its length is read of, a number compared
        with its own figure): as the measure, or as what the question shows, groups by or filters."""
        return max(self.s(coordinate(slot, column.name)) for slot in (SLOT_MEASURE, SLOT_SHOWN, SLOT_KEY, SLOT_FILTER))

    def lengths_asked(self, table: CatalogTable) -> list[tuple[Col, bool, float]]:
        """The text columns a question the kinds call reads as measuring a text by its length can mean, each with the
        unit read (characters or words, of any text column, lists aside: a list's number is its items) and the unit's
        score: the columns the reading names (named_column). None where the call reads no length."""
        out = []
        for characters, unit in ((True, LENGTH_CHARACTERS), (False, LENGTH_WORDS)):
            asked = self.kind(SLOT_LENGTH, unit)
            if asked <= 0:
                continue
            for position in sorted(table.character_columns):
                column = Col(table.id, position)
                if self.named_column(column) > 0:
                    out.append((column, characters, asked))
        # a list's number is its items ("talks with more than one available language", "articles that list at least
        # three keywords"): read under the words unit, as Words counts a list, of the list columns the reading names.
        # A list has no characters, so until 2026-12-23 no length was read of one.
        asked = self.kind(SLOT_LENGTH, LENGTH_WORDS)
        if asked > 0:
            out.extend((Col(table.id, position), False, asked) for position in table.list_columns if self.named_column(Col(table.id, position)) > 0)
        return out

    def lists_meant(self, table: CatalogTable) -> list[Col]:
        """The columns of lists a question about their items can mean: those the reading names, or where it names none
        of them ("how many more were shared than done alone" names no column), each."""
        columns = [Col(table.id, position) for position in table.list_columns]
        return [column for column in columns if self.named_column(column) > 0] or columns

    def hours_asked(self, table: CatalogTable) -> list[InHours]:
        """The parts of the day a question the kinds call reads as keeping rows by their time of day can mean: from
        each of the likeliest hours it reads the part as starting at (hour_from), up to each it reads it as ending
        before (hour_before), and each alone; of the columns of times (CatalogTable.time_columns) the reading names, or
        the table's one. None where the call reads no hour, and none of a column whose cells write no time."""
        if not self.kinds:
            return []

        def read(slot: str) -> list[int]:
            names = sorted(self.positive(slot), key=lambda name: (round(-self.s(name), _ROUND), name))[:HOURS_READ_MOST]
            return [int(name.split(":", 1)[1]) for name in names]

        starts, ends = read(SLOT_HOUR_FROM), read(SLOT_HOUR_BEFORE)
        if not starts and not ends:
            return []
        timed = sorted(table.time_columns)
        columns = timed if len(timed) == 1 else [position for position in timed if self.named_column(Col(table.id, position)) > 0]
        parts = [*((start, None) for start in starts), *((None, end) for end in ends), *((start, end) for start in starts for end in ends if start < end)]
        return [InHours(Col(table.id, position), start, end) for position in columns for start, end in parts]

    def percent_options(self, top: list[_Option], rates: list[_Option], index: TableIndex) -> list[_Option]:
        """A measure and a rate column (TableIndex.rate_columns): the rate's share of the measure (PercentOf) where the
        reading scores the percent operator (PERCENT_OP), and the measure less or plus that share where it also scores
        minus or plus ("the amount after a 2.9% commission"). A reading that does not score PERCENT_OP offers no percent:
        built from times alone, a percent beside every rate column crowded the pools of questions that ask for none."""
        options = []
        percent = coordinate(SLOT_ROW_OP, PERCENT_OP)
        if percent not in self.reading.scores:
            return options
        weight = self.s(percent)
        weights = {op: self.s(coordinate(SLOT_ROW_OP, op)) for op in (MINUS, PLUS) if coordinate(SLOT_ROW_OP, op) in self.reading.scores}
        for a in top:
            for b in rates:         # the rate is the second operand, which a reading of one measure need not name: every rate column, at its own score
                if a.payload == b.payload:
                    continue
                share = PercentOf(a.payload, b.payload, whole=index.share_scale(b.payload.position) or 100)
                options.append(_Option(a.score + b.score + weight, share))
                for op in (MINUS, PLUS):
                    if op in weights:
                        sided = self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, a.payload.name))) if op == MINUS else 0.0
                        options.append(_Option(a.score + b.score + weight + weights[op] + sided, RowArithmetic(a.payload, op, share)))
        return options

    def amount_options(self, table: CatalogTable) -> list[_Option]:
        """What this table's lines come to, worked out from the columns the amount call reads in their roles
        (closed.amount_scores): units times a price, with a share taken off it or added, less a cost
        (language.LineAmount, or two columns multiplied). For the kinds list alone; none where the call reads none."""
        return self._figures_named(table, SLOT_LINE_AMOUNT, amount_named)

    def worked_options(self, table: CatalogTable) -> list[_Option]:
        """The figures no column of this table holds, worked out on each line from the columns the worked calls say they
        are worked out from (closed.worked_scores, language.worked_name): the area of a room, a take-home pay, a margin.
        For the kinds list alone; none where the calls read none. A figure a column does hold (TableIndex.quotients) is
        read by that column: miles over gallons beside the sheet's MPG took a third of the probability of its average."""
        options = self._figures_named(table, SLOT_WORKED, worked_named)
        held = {replace(measure, held=None) for measure in index_of(table).quotients.values()} if options else ()
        return [option for option in options if option.payload not in held]

    def _figures_named(self, table: CatalogTable, slot: str, named: Callable[[str], object]) -> list[_Option]:
        options = []
        for name in self.positive(slot) if self.kinds else ():
            measure = named(name)
            if measure_columns(measure)[0].table == table.id:
                options.append(_Option(sum(self.s(held) for held in measure_coordinates(measure) if slot_of(held) not in KIND_SLOTS or self.s(held) > 0), measure))
        return options

    def quotients_read(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """The columns whose every figure is one column's over another's on its line (TableIndex.quotients), each as the one
        over the other at the score the reading gives the column: a rate of several lines together is that of their
        totals. "Which team has the best same-day solve rate" had each team's average of percentages alone, and what was
        the pass rate across three schools was their average, 74.6 for 68.3 (made-up sheets, 2026-12-27). For the kinds
        list alone, beside the average."""
        if not self.kinds or not index.quotients:
            return []
        return [_Option(option.score, index.quotients[option.payload.position]) for option in self.column_options(table, tuple(index.quotients), SLOT_MEASURE)]

    def ratio_options(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """The figures over another a frame of totals (names.RATIO) reads, best first: what the worked calls read, and the
        quotient columns (quotients_read), by the column's name or by
        the two columns the worked calls read, whichever is the likelier. Such a rate is what a question means by the
        average of one over several lines as well as their own average is, so an average it reads counts for both: without
        it "what gas mileage does the Civic get" had the average of four fill-ups alone, 32.2 for 33.2 (2026-12-28)."""
        read = {option.payload: option.score for option in self._figures_named(table, SLOT_WORKED, worked_named) if one_over_another(option.payload)}
        averaged, rates = max(0.0, self.s(coordinate(SLOT_AGGREGATE, AVG))), []
        for option in self.quotients_read(table, index):
            rates.append(_Option(max(option.score, read.pop(replace(option.payload, held=None), option.score)) + averaged, option.payload))
        return _ranked([*rates, *(_Option(score, measure) for measure, score in read.items())])

    def totalled_options(self, table: CatalogTable) -> list[_Option]:
        """The figures the worked calls read, each as the lines it is of come to (_totalled): added up, or the total of the
        one over the total of the other of a figure over another, which no aggregate the reading names reads."""
        summed = self.s(coordinate(SLOT_AGGREGATE, SUM))
        return [_Option(option.score + (0.0 if one_over_another(option.payload) else summed), option.payload) for option in self.worked_options(table)]

    def told_apart(self, table: CatalogTable, shown: tuple[Col, ...], where: tuple[Condition, ...]) -> Show | None:
        """On the late lists, what each of several lines the question names holds in one column or more, the column that
        names them beside it: "the 2002 unemployment rate for whites, blacks, Asians and Hispanics" was served as 4.2,
        7.7, 5 and 6.1 with no word of whose each is, two of one rate being one figure (the generated sweep, 2026-12-25),
        and "the population and GDP of Brazil, Chile, Japan and India" had no list of both figures at all (made-up
        countries, 2026-12-27). Or which of them meet another condition: "which of orders 2101, 2103, ... and 2126 are
        still open". None where the conditions hold no choice of values of one column, or that choice alone and nothing
        else is shown."""
        named = {condition.column for condition in where if isinstance(condition, OneOf)}
        if not self.late or len(named) != 1 or named >= set(shown) and len(where) < 2 or min(column.position for column in (*shown, *named)) < 0:
            return None
        return Show(table.id, tuple(sorted({*shown, *named}, key=lambda column: column.position)), where, listing=True)

    def shares_joined(self, table: CatalogTable) -> list[tuple[Col, Across, float]]:
        """One of the figures a cell joins by dashes and them all (language.figures_share: the games won of the games
        played, of "97-43"), each of them the one, with its score: only where the figures call reads such a share."""
        asked = self.kind(SLOT_FIGURES, FIGURES_PART)
        out = []
        for figures in table.joined.values() if asked > 0 else ():
            columns = tuple(Col(table.id, at) for at in figures)
            named = [self.s(coordinate(SLOT_MEASURE, column.name)) for column in columns]
            if min(named) > 0:
                out.extend((part, Across(columns), asked + sum(named) + self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, part.name)))) for part in columns)
        return out

    def shown_options(self, table: CatalogTable, positions: Sequence[int]) -> list[_Option]:
        """One shown column, or several when the reading names several: only columns it scores positively combine."""
        singles = self.column_options(table, positions, SLOT_SHOWN, typed=True)
        options = [_Option(option.score, (option.payload,)) for option in singles]
        named = [option for option in singles if self.reading.score(coordinate(SLOT_SHOWN, option.payload.name)) > self.policy.shown_together][:8]
        for size in (2, 3):
            for group in combinations(sorted(named, key=lambda option: option.payload.position), size):
                shown = tuple(option.payload for option in group)
                options.append(_Option(sum(self.s(coordinate(SLOT_SHOWN, column.name)) for column in shown) + sum(self.s(name) for name in shown_together(shown)) + self.type_score(answer_type_of(Show(table.id, shown), self.decoder.catalog.column_kind)), shown))
        order = sorted(range(len(options)), key=lambda at: (round(-options[at].score, _ROUND), len(options[at].payload), tuple(sorted(table.column_rank[column.position] for column in options[at].payload))))
        return [options[at] for at in order]

    # ------------------------------------------------------------------------------------------------ frames
    def sequence(self, atoms: list[_Option]) -> int:
        """The number of a list's sequence of conditions, one per distinct sequence, read once per list: the slots are
        kept by it. A key holding every condition was hashed whole at each of a question's several hundred reads of its
        slots: 7,500 conditions on 42,000 reviews, about 100,000 on 86,000 films' descriptions, where it was half a
        question's seconds and more. No list of conditions is changed once built."""
        held = self.lists.get(id(atoms))
        if held is None or held[0] is not atoms:
            held = (atoms, self.sequences.setdefault(tuple(option.payload for option in atoms), len(self.sequences)))
            self.lists[id(atoms)] = held
        return held[1]

    def without_choices(self, atoms: list[_Option]) -> list[_Option]:
        """_without_choices of a list, built once per list: the same list each time, so its sequence is read once."""
        held = self.plain.get(id(atoms))
        if held is None or held[0] is not atoms:
            held = (atoms, _without_choices(atoms))
            self.plain[id(atoms)] = held
        return held[1]

    def condition_slot(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], count: int, rank: bool, any_line: bool = False, choices: bool = False):
        """The sets of count conditions the policy keeps, or None: all values with one condition, the top 50 of a column for a rank form; the top 50 with two; the top 20 with three; beyond that only what the reading scores strongly. A choice among named values (OneOf) only where choices says so: a rank's "which of A or B". Kept per the atoms it is built from: a show or a rank reads a named line's neighbour, not the lines before or after it (table_frames), so its slot is not a figure's."""
        if not choices:
            atoms = self.without_choices(atoms)
        key = (table.id, count, rank and count == 1, any_line, self.sequence(atoms))
        held = self.slots.get(key, False)
        if held is not False:
            return held
        if count == 1:
            keep = self.per_column(atoms, self.policy.rank_values) if rank else atoms
            slot = [_Option(option.score, (option.payload,)) for option in keep]
        else:
            keep = self.per_column(atoms, self.policy.two_values if count == 2 else self.policy.three_values) if count <= 3 else [option for option in atoms if option.score >= self.policy.strong_condition]
            slot = _Conditions(keep, count, index, table, self.set_score, self.checks, any_line=any_line, asked=self.asked(table), late=self.late, numbers=self.numbers)
        self.slots[key] = slot
        return slot

    def condition_frames(self, base: float, slots: tuple, build, table: CatalogTable, index: TableIndex, atoms: list[_Option], *, min_conditions: int = 0, max_policy: int = 3, rank: bool = False, any_line: bool = False, choices: bool = False,
                         stated: int = 0) -> list[_Frame]:
        """One frame per number of conditions, fewest first. Past max_policy, only conditions the reading scores strongly.
        stated: the conditions the program states beside those it keeps lines by (language.stated_conditions): the number
        its groups are kept against. Scored without it, "the 2 states with the most tornadoes of those averaging above 3
        injuries" stood behind the rankings that keep lines by a condition as well, and off the list (2026-12-25)."""
        frames = []
        for count in range(min_conditions, 7):
            total = base + self.s(coordinate(SLOT_CONDITIONS, table.id, count + stated))
            if count == 0:
                frames.append(_Frame(total, slots, lambda options, b=build: b(options, ())))
                continue
            if count > max_policy and count <= 3:
                slot = _Conditions([option for option in (atoms if choices else self.without_choices(atoms)) if option.score >= self.policy.strong_condition], count, index, table, self.set_score, self.checks, any_line=any_line, asked=self.asked(table), late=self.late, numbers=self.numbers)
            else:
                slot = self.condition_slot(table, index, atoms, count, rank, any_line, choices)
            if isinstance(slot, _Conditions) and slot.groups < count:
                continue
            frames.append(_Frame(total, slots + (slot,), lambda options, b=build: b(options[:-1], tuple(atom.condition for atom in options[-1]))))
        return frames

    def absent_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], listed: float, columns: list[_Option]) -> list[_Frame]:
        """A list of the values whose key no line holding some conditions holds ("the product names no customer from
        Paris has bought"), only where the reading asks for a list: on each table holding a column the request's links
        connect to one of this table's (Catalog.identities), both columns the sheets' own and not reached through a
        link, that column holding the key, the link being what says a line of one table stands for a value of the other; and on the table's own lines, the shown column its own key,
        only where the reading also reads the quantifier "no", since no link says it there."""
        s = self.s
        if not (s(coordinate(SLOT_LISTING, "yes")) > 0 or self.type_score(A_LIST) > 0):
            return []
        no = listed + s(coordinate(SLOT_QUANTIFIER, NO))
        catalog = self.decoder.catalog
        frames = []
        if s(coordinate(SLOT_QUANTIFIER, NO)) > 0:
            frames += self.condition_frames(no, (columns,), lambda options, where: _absent_listing(table.id, options[0], options[0], options[0], where),
                                            table, index, atoms, min_conditions=1, max_policy=2)
        for (other_id, by), (held_id, key) in sorted(catalog.identities.items()):
            if held_id != table.id or other_id == table.id or other_id not in catalog.by_id or not catalog.table(other_id).lines:
                continue
            if catalog.table(other_id).columns[by].col < 0 or table.columns[key].col < 0:     # the link's own columns, none it reached
                continue
            other, other_index = catalog.table(other_id), self.decoder.indexes[other_id]
            frames += self.condition_frames(no + s(coordinate(SLOT_TABLE, other_id)), (columns,),
                                            lambda options, where, k=Col(table.id, key), b=Col(other_id, by): _absent_listing(table.id, options[0], k, b, where),
                                            other, other_index, self.atoms_of(other, other_index), min_conditions=1, max_policy=2)
        return frames

    def absent_keys(self, table: CatalogTable, index: TableIndex, other: CatalogTable) -> list[_AbsentKey]:
        """What a line of a table can be missing from another table by, in sheet order: a column of its own and one of
        the other's that hold the same things. Through the request's links (Catalog.identities), whichever of the two
        the link names and however many keys it passes; of the columns that each name one line, those the fewest keys
        reach, since the others say the same (a customer's id and its name). Or, with no link, two columns of text whose
        values meet under one header ("in which countries do we have suppliers but not a single customer"), or a column
        naming each line once and one that shares half its values. On its own lines, a column whose values stand on
        several, held against itself ("which cities don't have a single Thai restaurant"), or a name another column
        repeats ("who has nobody reporting to them")."""
        catalog, held = self.decoder.catalog, self.decoder.indexes[other.id]
        every = tuple(column.position for column in table.columns)
        own = [column.position for column in table.columns if column.col >= 0]
        alone = {position for position in every if index.groups_of_one(position, table.data_mask)}
        root = lambda table_id, position: catalog.identities.get((table_id, position), (table_id, position))     # noqa: E731

        def names_a_line(key: int) -> bool:
            table_id, position = root(table.id, key)
            return key in alone or self.decoder.indexes[table_id].groups_of_one(position, catalog.table(table_id).data_mask)

        def header(of: CatalogTable, position: int) -> str:
            column = of.columns[position]
            return fold(column.path[-1] if column.col < 0 and column.path else column.name)

        def shared(key: int, by: int) -> bool:
            values, others = index.value_lines.get(key, {}).keys(), held.value_lines.get(by, {}).keys()
            met = len(values & others)
            return met > 0 and (header(table, key) == header(other, by) if other.id != table.id else False) or key in alone and 2 * met >= min(len(values), len(others)) > 0

        pairs: list[tuple[int, int]] = []
        if other.id == table.id:
            pairs += [(key, key) for key in every if key not in alone]
        else:
            holding: dict[tuple[str, int], list[int]] = {}
            for position in range(len(other.columns)):
                holding.setdefault(root(other.id, position), []).append(position)
            linked = [(key, by) for key in own for by in holding.get(root(table.id, key), ())]
            nearest = min((len(catalog.hops(other.id, by)) for key, by in linked if key in alone), default=0)
            pairs += [(key, by) for key, by in linked if key not in alone or len(catalog.hops(other.id, by)) == nearest]
        pairs += [(key, by) for key in own for by in held.text_columns
                  if key in index.text_columns and (key != by or other.id != table.id) and root(table.id, key) != root(other.id, by) and shared(key, by)]
        return [_AbsentKey(Col(table.id, key), Col(other.id, by), every if key != by and names_a_line(key) or key in alone else (key,), key in alone) for key, by in pairs]

    def absence_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], shown: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """This table's lines whose key stands on no line of the table the absence call reads (absent:<table>), or on none
        that holds conditions of its own (absent_keys), for the kinds list alone: listed, counted by their lines or by
        their different keys, a figure of a number column over them where the reading holds that figure, and whether
        there is any, there is none, or every line stands on one. Each side takes up to two conditions, and one thing
        the question states is spent on one of them. "How many customers has never ordered anything from us" had no
        program: absent_frames lists alone, by a condition no line holds, on the lines of the table the key belongs to.
        What no line holds may be any of several named values: who has "no X in SQL, Excel or Welding" stands on no line
        of the three (a made-up skills matrix laid out by its cells, 2026-12-25), and all of those the question writes
        out of one column are one such choice (written_together)."""
        s, frames = self.s, []
        for other in self.decoder.catalog.tables:
            read = self.kind(SLOT_ABSENT, other.id)
            keys = self.absent_keys(table, index, other) if read > 0 and other.lines else []
            if not keys:
                continue
            own_table = other.id == table.id
            other_index = self.decoder.indexes[other.id]
            missing_atoms = [option for option in (atoms if own_table else self.atoms_of(other, other_index)) if not isinstance(option.payload.condition, (InSection, OnLine, Either))]
            missing_atoms = self.written_together(other, other_index, missing_atoms)
            base = read + s(coordinate(SLOT_QUANTIFIER, NO)) + s(coordinate(SLOT_TABLE, table.id)) + (0.0 if own_table else s(coordinate(SLOT_TABLE, other.id)))
            forms = self.absence_forms(table, index, keys, shown, plain, (ANY, NO, EVERY))
            for own in range(ABSENCE_CONDITIONS_MOST + 1):
                for missing in range(ABSENCE_CONDITIONS_MOST + 1):
                    slots = (*((self.condition_slot(table, index, atoms, own, False),) if own else ()), *((self.condition_slot(other, other_index, missing_atoms, missing, False, choices=True),) if missing else ()))
                    if any(isinstance(slot, _Conditions) and slot.groups < slot.count for slot in slots):
                        continue
                    counted = s(coordinate(SLOT_CONDITIONS, table.id, own)) + (0.0 if own_table else s(coordinate(SLOT_CONDITIONS, other.id, missing)))
                    frames += [_Frame(base + form + counted, heads + slots, lambda options, b=build, m=own, n=missing: self.absence(b, options, m, n))
                               for form, heads, build in forms if all(heads)]
        return frames

    def absence_forms(self, table: CatalogTable, index: TableIndex, keys: list[_AbsentKey], shown: list[_Option], plain: list[_Option], quantifiers: Sequence[str]) -> list[tuple[float, tuple, Callable]]:
        """What is asked of the lines an absence keeps, each with its score, the options it fills and the program it makes of
        them, their conditions and the absence: listed, counted by their lines or by their different keys, a figure of a
        number column over them where the reading holds that figure, and whether there is any."""
        s = self.s
        forms: list[tuple[float, tuple, Callable]] = []
        listed = sorted((_Option(option.score, (key, option.payload)) for key in keys for option in shown if set(column.position for column in option.payload) <= set(key.shows)),
                        key=lambda option: round(-option.score, _ROUND))
        forms.append((s(coordinate(SLOT_FORM, SHOW)) + s(coordinate(SLOT_LISTING, "yes")) + self.type_score(A_LIST), (listed,),
                      lambda options, where, absent: Show(table.id, options[0][1], where, listing=True, absent=absent)))
        agg = s(coordinate(SLOT_FORM, AGG))
        lines = [_Option(0.0, key) for key in keys if len(key.shows) == len(table.columns)]
        values = sorted((_Option(s(coordinate(SLOT_MEASURE, key.key.name)), key) for key in keys if not key.lone), key=lambda option: round(-option.score, _ROUND))
        forms.append((agg + s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT), (lines,), lambda options, where, absent: Agg(COUNT, None, table.id, where, absent=absent)))
        forms.append((agg + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)) + self.type_score(A_COUNT), (values,),
                      lambda options, where, absent: Agg(COUNT_DISTINCT, options[0].key, table.id, where, absent=absent)))
        for function in NUMBER_AGGREGATES if index.currency_column is None else ():
            if s(coordinate(SLOT_AGGREGATE, function)) > 0:
                forms.append((agg + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER), (lines, plain),
                              lambda options, where, absent, f=function: Agg(f, options[1], table.id, where, absent=absent)))
        if coordinate(SLOT_FORM, CHECK) in self.reading.scores:
            checked = s(coordinate(SLOT_FORM, CHECK)) + self.type_score(A_YES_NO) + s(coordinate(SLOT_AGGREGATE, COUNT))
            for quantifier in quantifiers:
                forms.append((checked + s(coordinate(SLOT_QUANTIFIER, quantifier)), ([_Option(0.0, key) for key in keys],),
                              lambda options, where, absent, q=quantifier: Check(q, Agg(COUNT, None, table.id, where, absent=absent))))
        return forms

    def own_day_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], shown: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """The things whose own first day, or their last, falls in a period, for the kinds list alone and only where the clock
        call reads that the question takes them by it: "customers who first ordered in 2025", "who has not ordered since
        March", whose last order is before it. Listed, counted by their different keys, and whether there is any, with
        at most one condition more. Each is a line of the period whose key stands on no line of an earlier day, or of a
        later one (language.own_day)."""
        s, frames = self.s, []
        ends = [(end, read) for end in OWN_DAYS if (read := self.kind(SLOT_OWN_DAY, end)) > 0]
        dated = [option for option in atoms if isinstance(option.payload.condition, InPeriod) and index.period_held(option.payload.condition) is not None] if ends else []
        keys = [key for key in self.absent_keys(table, index, table) if key.by == key.key] if dated else []
        if not keys:
            return []
        others = [option for option in atoms if not isinstance(option.payload.condition, (InPeriod, InSection, OnLine, Either))]
        forms = self.absence_forms(table, index, keys, shown, plain, (ANY, NO))
        for end, read in ends:
            base = read + s(coordinate(SLOT_TABLE, table.id))
            for slots in ((dated,), (dated, others)):
                counted = s(coordinate(SLOT_CONDITIONS, table.id, len(slots)))
                frames += [_Frame(base + form + counted, heads + slots, lambda options, b=build, e=end, n=len(slots): self.by_own_day_kept(b, index, options[:-n], options[-n:], e)) for form, heads, build in forms if all(heads + slots)]
        return frames

    @staticmethod
    def by_own_day_kept(build: Callable[[tuple, tuple, Absent], Program], index: TableIndex, options: tuple, atoms: tuple[Atom, ...], end: str) -> Program | None:
        """The program ``build`` makes of the things whose first or last day falls in the period of the first of these
        conditions; None where the calendar holds no other day, where the day is the thing itself, and where both
        conditions hold one stated thing."""
        key = options[0] if isinstance(options[0], _AbsentKey) else options[0][0]
        days = atoms[0].condition
        rest = rest_of(index.period_held(days), end)
        if rest is None or days.column == key.key or any(other.condition.column in (key.key, days.column) or _stated(other) & _stated(atoms[0]) for other in atoms[1:]):
            return None      # that day is the one the period holds: "where Ordered on is blank" beside it keeps no line
        try:
            return build(options, tuple(atom.condition for atom in atoms), Absent(key.key, key.by, (InPeriod(days.column, rest),)))
        except ValueError:
            return None

    def absence(self, build: Callable[[tuple, tuple, Absent], Program], options: tuple, own: int, missing: int) -> Program | None:
        """The program ``build`` makes of a frame's options, the conditions of its own lines (``own`` many, the option
        before the last) and its absence, of the lines missing (``missing`` many conditions, the last option). None where
        the two make no such program; where a missing line is held to its key's own cell or to what the key says of the
        thing itself (the rep of the customer an order names), which is a condition of the thing; or where one thing the
        question states is spent on both sides: a number, a comparison word, a part of a text, or a word it writes once,
        in two texts ("ale" kept the beers whose style holds it beside the states no "American Pale Ale" is brewed in)."""
        key = options[0] if isinstance(options[0], _AbsentKey) else options[0][0]
        kept = options[-2 if missing else -1] if own else ()
        absent = options[-1] if missing else ()
        held = self.decoder.catalog.held
        if any(key.by.position in (atom.condition.column.position, held.get((key.by.table, atom.condition.column.position), (None,))[0]) for atom in absent if isinstance(atom.condition.column, Col)):
            return None
        if any(_stated(one) & _stated(other) or any(self.said[word] < 2 for word in _said_words(one) & _said_words(other)) for one in kept for other in absent):
            return None
        try:
            return build(options, tuple(atom.condition for atom in kept), Absent(key.key, key.by, tuple(atom.condition for atom in absent)))
        except ValueError:
            return None

    def asked_late(self, table: CatalogTable) -> "_Asked | None":
        """What the question asks of each column (asked), for a contrast's rule that a stated thing is spent once
        (_spent_twice): the late lists', None on the stock list, whose contrasts keep no such rule."""
        return self.asked(table) if self.late else None

    def table_frames(self, table: CatalogTable) -> list[_Frame]:
        index = self.decoder.indexes[table.id]
        if not table.lines:
            return []
        placed = self.atoms_of(table, index)
        # the lines listed before or after a named line are read by a figure over them ("how many movies before X", "the
        # highest prize before X"); a shown line or a rank takes the one line next to the named one instead (a neighbour)
        atoms = [option for option in placed if not (isinstance(option.payload.condition, CompareLine) and isinstance(option.payload.condition.column, LineOrder))]
        frames: list[_Frame] = []
        table_score = self.s(coordinate(SLOT_TABLE, table.id))
        all_positions = [column.position for column in table.columns]
        s = self.s
        # show one line
        form = s(coordinate(SLOT_FORM, SHOW)) + table_score
        shown = self.shown_options(table, all_positions + ([SECTION] if any(table.section_texts) else []))
        frames += self.condition_frames(form, (shown,), lambda options, where: Show(table.id, options[0], where), table, index, atoms, min_conditions=1, any_line=True)
        # the columns of a peer set the reading names, side by side on the line the conditions keep: "the percentages
        # of those aged 55 to 64, 65 to 74 and 75 and over engaged in unpaid household work respectively" asks one
        # line's cell in each, and the columns shown one by one combine three at most, each only where the reading
        # names it firmly. As many as a question lists by name (NAMED_VALUES_MOST); the set's own score stands for it.
        across = [_Option(option.score + self.type_score(answer_type_of(Show(table.id, tuple(Col(table.id, position) for position in option.payload), across=True), self.decoder.catalog.column_kind)),
                          tuple(Col(table.id, position) for position in option.payload))
                  for option in self.peer_options(table, index) if option.score > 0 and 2 <= len(option.payload) <= NAMED_VALUES_MOST]
        if across:
            frames += self.condition_frames(form, (across,), lambda options, where: Show(table.id, options[0], where, across=True), table, index, atoms, min_conditions=1, any_line=True)
        # the line after or before the one the conditions keep ("who finished after Bo?"): spent only when a reading
        # names a neighbour, as CLEF's can and the small reader's cannot
        for step in NEIGHBOURS:
            if coordinate(SLOT_NEIGHBOUR, step) in self.reading.scores:
                frames += self.condition_frames(form + s(coordinate(SLOT_NEIGHBOUR, step)), (shown,), lambda options, where, st=step: Show(table.id, options[0], where, step=st), table, index, atoms, min_conditions=1, max_policy=2, any_line=True)
        # show a list
        listed = form + s(coordinate(SLOT_LISTING, "yes")) + self.type_score(A_LIST)
        columns = self.column_options(table, all_positions, SLOT_SHOWN)
        # the headings the kept lines stand under, listed too ("which characteristics show a fold-change of 2 or more" over
        # a sheet that prints each characteristic over its lines of yes and no): the heading of one line was offered and
        # no list of them, so the first of three was served (ht_1934, the generated sweep, 2026-12-25). For the late lists
        headed = columns if not self.late or not any(table.section_texts) else self.column_options(table, [*all_positions, SECTION], SLOT_SHOWN)
        frames += self.condition_frames(listed, (headed,), lambda options, where: None if self.told_apart(table, (options[0],), where) and options[0].position in index.number_columns
                                        else Show(table.id, (options[0],), where, listing=True), table, index, atoms, max_policy=2)
        # what no line meets: nobody ("which of the engineers work remotely" where none does). Each set of conditions a
        # list holds is generated from the lines that meet it, so the likeliest reading was on none and one that
        # dropped a condition was served; the late lists hold a few such readings (Decoder.reads_no_line)
        for count, sets in self.kept_by_none(table, index, atoms) if self.late else ():
            met = lambda atoms: tuple(atom.condition for atom in atoms)     # noqa: E731
            read = s(coordinate(SLOT_CONDITIONS, table.id, count))
            frames.append(_Frame(listed + read, (headed, sets), lambda options, m=met: Show(table.id, (options[0],), m(options[1]), listing=True)))
            frames.append(_Frame(form + read, (shown, sets), lambda options, m=met: Show(table.id, options[0], m(options[1]))))
        together = [option for option in shown if len(option.payload) > 1]     # columns the reading names together (shown_options)
        for size in (2, 3):     # and the table's top columns, as many as the reading says are shown together, however firmly each is named
            top = tuple(sorted((option.payload for option in columns[:size]), key=lambda column: column.position))
            if len(top) == size and self.reading.score(shown_together(top)[0]) > 0 and all(option.payload != top for option in together):
                together.append(_Option(sum(s(coordinate(SLOT_SHOWN, column.name)) for column in top) + sum(s(name) for name in shown_together(top)) + self.type_score(answer_type_of(Show(table.id, top), self.decoder.catalog.column_kind)), top))
        together.sort(key=lambda option: (round(-option.score, _ROUND), len(option.payload), tuple(sorted(table.column_rank[column.position] for column in option.payload))))
        if self.late and any(isinstance(option.payload.condition, OneOf) for option in atoms):     # what each of several named lines holds, whose it is beside it
            for held in ([_Option(option.score, (option.payload,)) for option in columns], together):
                frames += self.condition_frames(listed, (held,), lambda options, where: self.told_apart(table, options[0], where), table, index, atoms, max_policy=2, choices=True) if held else []
        if together and (s(coordinate(SLOT_LISTING, "yes")) > 0 or self.type_score(A_LIST) > 0):     # only where it asks for a list
            frames += self.condition_frames(listed, (together,), lambda options, where: Show(table.id, options[0], where, listing=True), table, index, atoms, max_policy=2)
        frames += self.absent_frames(table, index, atoms, listed, columns)
        frames += self.absence_frames(table, index, atoms, [_Option(option.score, (option.payload,)) for option in columns] + together, self.column_options(table, index.number_columns, SLOT_MEASURE))
        frames += self.own_day_frames(table, index, atoms, [_Option(option.score, (option.payload,)) for option in columns] + together, self.column_options(table, index.number_columns, SLOT_MEASURE))
        # every column ("show all rows"): every data line of the table's own columns, none a link reached, with no
        # condition; only where the reading's form is a show, it asks for a list, and it names no column of its shown
        # slot above the uniform share (listing:every above zero)
        every = s(coordinate(SLOT_LISTING, EVERY_COLUMN))
        own = tuple(Col(table.id, column.position) for column in table.columns if column.col >= 0)
        if every > 0 and len(own) > 1 and s(coordinate(SLOT_FORM, SHOW)) > 0 and (s(coordinate(SLOT_LISTING, "yes")) > 0 or self.type_score(A_LIST) > 0):
            frames.append(_Frame(listed + every + s(coordinate(SLOT_CONDITIONS, table.id, 0)), ([_Option(every, own)],),
                                 lambda options: Show(table.id, options[0], (), listing=True, every=True)))
        # agg
        agg = s(coordinate(SLOT_FORM, AGG)) + table_score
        measures = self.measure_options(table, index)
        unit = Col(table.id, index.currency_column) if index.currency_column is not None else None
        # a total or an average over a choice of named values is one figure over all of them ("the US and Jamaica
        # combined"; "the average annual percent change across beef and veal, pork and other meats", fresh dev FD-0552,
        # which only a total listed: 28.2 for 9.4); a lowest or a highest of a choice stays a rank's question
        for function in NUMBER_AGGREGATES:     # per currency where the lines name theirs (_per_unit)
            base = agg + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
            frames += self.condition_frames(base, (measures,), lambda options, where, f=function: _per_unit(Agg(f, options[0], table.id, where), unit, index), table, index, placed, choices=function in (SUM, AVG))
            if function in SUMMED_IN and table.stated_mask:     # and with the table's summary lines (Agg.summaries)
                frames += self.condition_frames(base, (measures,), lambda options, where, f=function: _with_summaries(_per_unit(Agg(f, options[0], table.id, where), unit, index), index), table, index, placed, choices=function in (SUM, AVG))
            for count, sets in self.kept_by_none(table, index, atoms) if self.late else ():     # over lines there are none of ("how much did Ann order in March")
                frames.append(_Frame(base + s(coordinate(SLOT_CONDITIONS, table.id, count)), (measures, sets), lambda options, f=function: Agg(f, options[0], table.id, tuple(atom.condition for atom in options[1]))))
        # the earliest or the latest day of a date column ("what is the earliest hire date", "when was the last order"):
        # the lowest or the highest of its days, answered as a date. Until 2026-12-23 a figure read number columns only,
        # so the reading's own lowest of a date column built nothing and the answer was every different date.
        # a column the sheet types as dates, or one holding days that the reading itself names as the measure (a date
        # column most of whose cells say "n/a" is typed as text: "the earliest due date" read another column's)
        named = [position for position in index.untyped_days if s(coordinate(SLOT_MEASURE, Col(table.id, position).name)) > 0]
        dated = [_Option(s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position))) for position in (*index.date_columns, *named)]
        # Only where the reading holds that end and types the answer as a date: beside every question over a sheet with a
        # date column the two figures stood in the list, and "which ... most" lost its group to the latest date.
        for function in (MIN, MAX) if self.late and dated and self.type_score(A_DATE) > 0 else ():
            if s(coordinate(SLOT_AGGREGATE, function)) <= 0:
                continue
            frames += self.condition_frames(agg + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_DATE), (dated,), lambda options, where, f=function: Agg(f, options[0], table.id, where), table, index, placed)
        # an average, a lowest or a highest of peer columns cell by cell ("the average across the ten years" of one line,
        # a tenth of their sum; Agg.cells): only where the reading holds that figure, over each peer set it offers, and
        # not where the lines name their currency, whose figures are given per currency
        cell_sets = [_Option(option.score, Across(tuple(Col(table.id, position) for position in option.payload))) for option in self.across_options(table, index)] if unit is None else []
        for function in CELL_AGGREGATES if cell_sets else ():
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(agg + read + self.type_score(A_NUMBER), (cell_sets,), lambda options, where, f=function: Agg(f, options[0], table.id, where, cells=True), table, index, placed)
        magnitude = agg + s(coordinate(SLOT_AGGREGATE, SUM)) + self.type_score(A_NUMBER) + s(coordinate(SLOT_SIZE, STATED_BY_SIZE))
        plain = self.column_options(table, index.number_columns, SLOT_MEASURE)
        frames += self.condition_frames(magnitude, (self.signed(index, plain),), lambda options, where: Agg(SUM, options[0], table.id, where, magnitude=True), table, index, placed)
        for function in SERIES_AGGREGATES:     # a median or a standard deviation of a number column: only where the order call's figure question reads one
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(agg + read + self.type_score(A_NUMBER), (plain,), lambda options, where, f=function: Agg(f, options[0], table.id, where), table, index, placed)
        # one figure over another, each worked out on the lines ("the profit margin of the shops in the North"): the total
        # of the one over the total of the other, per currency where the lines name theirs. Of two columns as they stand
        # the reading's own calc names it (_two_measures); where the reading names the sheet's own column of such figures,
        # "how much does a parcel cost us with Evri" of a Cost per parcel, the worked call alone does (made-up sheets,
        # 2026-12-28)
        ratios = _ranked([_Option(option.score + self.type_score(A_PERCENT if part_of_itself(option.payload) else A_NUMBER), option.payload) for option in self.ratio_options(table, index)])
        if ratios:
            frames += self.condition_frames(agg, (ratios,), lambda options, where: _per_unit(Agg(RATIO, options[0], table.id, where), unit, index), table, index, placed, choices=True)
        # a percentile of a number column ("the 95th percentile of delivery times"), at each percent the kinds call
        # reads (percentile:<percent> above zero), and the correlation of two number columns the reading names ("the
        # correlation between rainfall and crop yield"), the earlier column first, only where the kinds call reads one
        # (relation:correlation above zero): figures no aggregate of the reading names
        for level in PERCENTILE_LEVELS:
            read = self.kind(SLOT_PERCENTILE, level)
            if read > 0:
                frames += self.condition_frames(agg + read + self.type_score(A_NUMBER), (plain,), lambda options, where, at=level: Agg(PERCENTILE, options[0], table.id, where, level=at), table, index, placed)
        related = self.pair_options(table, plain, SLOT_MEASURE, RELATION_CORRELATION, read_by=SLOT_RELATION)
        if related:
            frames += self.condition_frames(agg + self.type_score(A_NUMBER), (related,), lambda options, where: Agg(CORRELATION, options[0][0], table.id, where, also=options[0][1]), table, index, placed, max_policy=2)
        # a figure of two number columns multiplied line by line ("the total of price times quantity"), of the pairs the
        # measure's likeliest columns make, the earlier column first, only where the kinds call reads one (product:lines
        # above zero). The reading's measure is one choice of one column: "what is the sum of age times resting bp across
        # all patients" named RestingBP alone, measure_options multiplies only two columns the reading both names, and
        # the answer was 'the total of RestingBP' (the generated sweep, 2026-12-23). The same program the stock list
        # builds where the reading names both columns, per currency as any amount is (_per_unit).
        multiplied = self.pair_options(table, plain, SLOT_MEASURE, PRODUCT_LINES, read_by=SLOT_PRODUCT)
        for function in NUMBER_AGGREGATES if multiplied else ():
            base = agg + s(coordinate(SLOT_AGGREGATE, function)) + s(coordinate(SLOT_ROW_OP, TIMES)) + self.type_score(A_NUMBER)
            frames += self.condition_frames(base, (multiplied,), lambda options, where, f=function: _product(f, options[0], table.id, where, unit, index), table, index, placed, max_policy=2)
        # one column's average weighted by another ("the average price weighted by units sold"), of the same pairs, only
        # where the kinds call reads one (product:weighted above zero): "what is the average age weighted by resting bp"
        # was answered 'the average of Age' (the generated sweep, 2026-12-23: none of 7 right). The figure is the column
        # the reading's measure names the more firmly, the other the weight; where it names the two alike, both orders,
        # for the choice to decide (_weighed). Not where the lines name their currency: a figure per currency is no calc.
        weighed = [_Option(option.score, sides) for option in self.pair_options(table, plain, SLOT_MEASURE, PRODUCT_WEIGHTED, read_by=SLOT_PRODUCT)
                   for sides in _weighed(option.payload, self.s)] if unit is None else []
        if weighed:     # an average, one number over the kept lines (language.form_of)
            frames += self.condition_frames(agg + self.type_score(A_NUMBER) + s(coordinate(SLOT_AGGREGATE, AVG)), (weighed,), lambda options, where: _weighted_average(table.id, options[0], where, index), table, index, placed, max_policy=2)
        # the average, the highest, the lowest or the total of each line's days between two of its date columns ("the
        # average number of days between recorded date and published date"): only where the kinds call reads a figure
        # of those days (apart:figure above zero), of the date columns the reading likeliest measures, in each order
        apart = self.kind(SLOT_APART, APART_FIGURE)
        spans = self.lengths_apart(table, index, SLOT_MEASURE) if apart > 0 else []
        for function in NUMBER_AGGREGATES if spans else ():
            base = agg + apart + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
            frames += self.condition_frames(base, (spans,), lambda options, where, f=function: _days_figure(f, options[0], table.id, where), table, index, placed)
        count = agg + s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT)
        # a figure of lines taken by place ("the average age of the first three on the list", "how many of the first ten
        # games were wins"): only where the order call reads the first or the last lines, the question states how
        # many, and the reading holds a figure, and that figure, likelier than not (a list of the first lines' cells is
        # a rank's, below); not where the lines name their currency, whose figures are given per currency
        for end in ORDER_ENDS if unit is None and s(coordinate(SLOT_FORM, AGG)) > 0 else ():
            placed_at = s(coordinate(SLOT_ORDER, end))
            for n, stated in self.rank_counts() if placed_at > 0 else ():
                taken = Taken(end, n)
                for function in NUMBER_AGGREGATES:
                    read = s(coordinate(SLOT_AGGREGATE, function))
                    if read > 0:
                        base = agg + read + self.type_score(A_NUMBER) + placed_at + s(stated)
                        frames += self.condition_frames(base, (measures,), lambda options, where, f=function, t=taken: _taken(f, options[0], table.id, where, t), table, index, atoms, max_policy=2)
                if s(coordinate(SLOT_AGGREGATE, COUNT)) > 0:
                    frames += self.condition_frames(count + placed_at + s(stated), (), lambda options, where, t=taken: _taken(COUNT, None, table.id, where, t), table, index, atoms, min_conditions=1, max_policy=2)
        # a total or an average of the few highest or lowest numbers of a column ("what is the total of the three highest
        # age values" was answered with the three lines, "what is the average of the five highest age values" with the
        # average of the ages above 5: the generated sweep, 2026-12-23, none of 10 right): the lines holding the
        # measure's own highest or lowest numbers, as many as the question states (Taken by a direction), of the number
        # columns the reading names, only where the kinds call reads that end (taken:highest, taken:lowest above zero)
        # and the reading holds that figure; not where the lines name their currency, whose figures are given per currency
        for end in DIRECTIONS if unit is None else ():
            read_end = self.kind(SLOT_TAKEN, end)
            for n, stated in self.rank_counts() if read_end > 0 else ():
                for function in (SUM, AVG):
                    read = s(coordinate(SLOT_AGGREGATE, function))
                    if read > 0:
                        frames += self.condition_frames(agg + read + self.type_score(A_NUMBER) + read_end + s(stated), (plain,), lambda options, where, f=function, t=Taken(end, n): _taken(f, options[0], table.id, where, t), table, index, atoms, max_policy=2)
        # a total, an average, a lowest or a highest of a column over the few lines holding another column's highest or
        # lowest values, a date column's latest or earliest ("what is the average tmin of the 10 days with the latest
        # fecha" was answered with the average of tmin where fecha holds "10", "what is the average views of the 10 talks
        # with the latest recorded date" with the average of views: the generated sweep over DataBench's training
        # tables, 2026-12-23, none of 10 right): of the number columns the reading names as the measure, each taken by
        # a date or a number column it names (Taken.by, never the figure's own column), as many as the question states,
        # only where the kinds call reads that end (taken_by:highest, taken_by:lowest above zero) and the reading holds
        # that figure; not where the lines name their currency, whose figures are given per currency
        for end in DIRECTIONS if unit is None else ():
            read_end = self.kind(SLOT_TAKEN_BY, end)
            ordered = self.ordered_pairs(table, index, plain) if read_end > 0 else []
            for n, stated in self.rank_counts() if ordered else ():
                for function in NUMBER_AGGREGATES:
                    read = s(coordinate(SLOT_AGGREGATE, function))
                    if read > 0:
                        frames += self.condition_frames(agg + read + self.type_score(A_NUMBER) + read_end + s(stated), (ordered,), lambda options, where, f=function, e=end, c=n: _taken(f, options[0][0], table.id, where, Taken(e, c, options[0][1])), table, index, atoms, max_policy=2)
        # "the US and Jamaica combined", "members from Lawton and Oklahoma City": a total or a count over a choice of named
        # values is one figure over both; an average, a lowest or a highest of a choice is a rank's question
        frames += self.condition_frames(count, (), lambda options, where: Agg(COUNT, None, table.id, where), table, index, placed, choices=True)
        unheld = self.unheld_options(table, index) if self.late else []
        if unheld:     # the lines of a year the column does not hold: none
            frames.append(_Frame(count + s(coordinate(SLOT_CONDITIONS, table.id, 1)), (unheld,), lambda options: Agg(COUNT, None, table.id, (options[0],))))
        none_met = self.met_by_none(table, index, atoms) if self.late else []
        if none_met:
            frames.append(_Frame(count + s(coordinate(SLOT_CONDITIONS, table.id, 2)), (none_met,), lambda options: Agg(COUNT, None, table.id, tuple(atom.condition for atom in options[0]))))
        if table.stated_mask:     # "how many records in the dataset" counts a long table's summary lines too (Agg.summaries)
            frames += self.condition_frames(count, (), lambda options, where: _with_summaries(Agg(COUNT, None, table.id, where), index), table, index, placed, choices=True)
        if s(coordinate(SLOT_ORDER, RUN)) > 0:     # the most lines in a row ("how many consecutive wins"): only where the order call reads a run
            frames += self.condition_frames(count + s(coordinate(SLOT_ORDER, RUN)), (), lambda options, where: _longest_run(table.id, where), table, index, placed, min_conditions=1, choices=True)
        distinct = agg + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)) + self.type_score(A_COUNT)
        keys = self.column_options(table, all_positions, SLOT_MEASURE)
        frames += self.condition_frames(distinct, (keys,), lambda options, where: Agg(COUNT_DISTINCT, options[0], table.id, where), table, index, placed, max_policy=2)
        # a list column's items counted apart beside its whole cells ("how many unique speakers" of "['A', 'B']" cells)
        listed_columns = [option for option in keys if option.payload.position in table.list_columns]
        frames += self.condition_frames(distinct, (listed_columns,), lambda options, where: Agg(COUNT_DISTINCT, options[0], table.id, where, items=True), table, index, placed, max_policy=2) if listed_columns else []
        # the different years, or months, a date column's days fall in, beside its different days ("how many different
        # years does the published date cover"): a late form, the grain the choice's to read as a breakdown's is
        # the pairs two columns make, counted ("how many different combinations of sex and chest pain type")
        paired = self.pair_options(table, keys, SLOT_MEASURE, PAIRS_COUNTED)
        if paired:
            frames += self.condition_frames(distinct, (paired,), lambda options, where: _pairs_counted(table.id, options[0], where), table, index, placed, max_policy=2)
        # a date column's different years or months ("over how many years do the invoices run"): only where the kinds
        # call reads it (extent:year, extent:year_month above zero), and its weeks, quarters, half years or decades the sorted call's
        for grain, covered in (*((grain, self.kind(SLOT_EXTENT, grain)) for grain in BREAKDOWN_GRAINS), *self.stretches_read()):
            dated_keys = self.dated(table, index, keys, grain) if covered > 0 else []
            if dated_keys:
                frames += self.condition_frames(distinct + covered, (dated_keys,), lambda options, where, g=grain: Agg(COUNT_DISTINCT, options[0], table.id, where, grain=g), table, index, placed, max_policy=2)
        frames += self.groups_frames(table, index, placed, distinct, listed, keys, columns)
        # one average over a key's groups of each group's own lines or total ("the average number of orders per
        # customer": the lines over the number of different customers), a number: only where the kinds call reads it
        # (per:count, per:sum above zero)
        per_keys = self.column_options(table, all_positions, SLOT_KEY) if self.kinds and self.positive(SLOT_PER) else []
        averaged = s(coordinate(SLOT_FORM, CALC)) + table_score + self.type_score(A_NUMBER)
        if per_keys and self.kind(SLOT_PER, COUNT) > 0:
            frames += self.condition_frames(averaged + self.kind(SLOT_PER, COUNT) + s(coordinate(SLOT_AGGREGATE, COUNT)), (per_keys,),
                                            lambda options, where: _group_average(table.id, COUNT, None, options[0], where), table, index, placed, max_policy=2)
        if per_keys and self.kind(SLOT_PER, SUM) > 0:
            frames += self.condition_frames(averaged + self.kind(SLOT_PER, SUM) + s(coordinate(SLOT_AGGREGATE, SUM)), (per_keys, plain),
                                            lambda options, where: _group_average(table.id, SUM, options[1], options[0], where), table, index, placed, max_policy=2)
        # a date key's years or months as the groups ("the average number of reviews per month"), beside its different
        # days: which of them is the choice's to read, as a breakdown's grain is
        for grain, read in (*((grain, 0.0) for grain in BREAKDOWN_GRAINS), *self.stretches_read()):
            dated_per = [option for option in self.dated(table, index, per_keys, grain) if table.own_days(option.payload.position) is not None]
            if dated_per and self.kind(SLOT_PER, COUNT) > 0:
                frames += self.condition_frames(averaged + self.kind(SLOT_PER, COUNT) + s(coordinate(SLOT_AGGREGATE, COUNT)) + read, (dated_per,),
                                                lambda options, where, g=grain: _group_average(table.id, COUNT, None, options[0], where, g, table.own_days(options[0].position)),
                                                table, index, placed, max_policy=2)
            if dated_per and self.kind(SLOT_PER, SUM) > 0:
                frames += self.condition_frames(averaged + self.kind(SLOT_PER, SUM) + s(coordinate(SLOT_AGGREGATE, SUM)) + read, (dated_per, plain),
                                                lambda options, where, g=grain: _group_average(table.id, SUM, options[1], options[0], where, g, table.own_days(options[0].position)),
                                                table, index, placed, max_policy=2)
        # the highest group's figure less the lowest's, or over it ("what is the difference between the highest and the
        # lowest average unit price across branch values" was answered with the column's own highest less its lowest, and
        # "how far apart are the highest and lowest average tmin among the season values" with each season's average: the
        # generated sweep, 2026-12-23, none of 13 right): one ranking of a key's groups by their lines counted or a number
        # column added or averaged, its two ends (language.group_gap), only where the kinds call reads it (gap:difference,
        # gap:ratio above zero), each figure ordered by the reading's aggregate. A count needs no number column; a total or
        # an average is not built where the lines name their currency, whose figures are given per currency.
        gap_keys = self.column_options(table, all_positions, SLOT_KEY) if self.kinds and self.positive(SLOT_GAP) else []
        for value, op in GAP_OPS.items() if gap_keys else ():
            read = self.kind(SLOT_GAP, value)
            if read <= 0:
                continue
            ends = averaged + read + s(coordinate(SLOT_CALC_OP, op))
            frames += self.condition_frames(ends + s(coordinate(SLOT_AGGREGATE, COUNT)), (gap_keys,),
                                            lambda options, where, o=op: _group_gap(table.id, o, COUNT, None, options[0], where), table, index, placed, max_policy=2)
            for function in (SUM, AVG) if unit is None and plain else ():
                frames += self.condition_frames(ends + s(coordinate(SLOT_AGGREGATE, function)), (gap_keys, plain),
                                                lambda options, where, o=op, f=function: _group_gap(table.id, o, f, options[1], options[0], where), table, index, placed, max_policy=2)
        # rank
        rank = s(coordinate(SLOT_FORM, RANK)) + table_score
        rank_measures = self.measure_options(table, index, dates=True)
        counts = self.rank_counts()
        group_keys = self.column_options(table, all_positions + ([SECTION] if any(table.section_texts) else []), SLOT_KEY, typed=True)
        pair_keys = self.pair_options(table, group_keys, SLOT_KEY, PAIRS_RANKED, typed=True)
        # the place a named line or group holds in a ranking ("where does Alabama rank among states by number of
        # tornadoes"): only where the kinds call reads one (place:held above zero). A rank whose conditions name the
        # line, or a value of the group's key, answers with its place among the rest (_line_place, _group_place); the
        # answer is a number, so the keys score as keys alone
        held_place = self.kind(SLOT_PLACE, PLACE_HELD)
        place_keys = self.column_options(table, all_positions, SLOT_KEY) if held_place > 0 else []
        weekday = self.kind(SLOT_GRAIN, GRAIN_WEEKDAY)     # a date key's day of the week as the group, only where the kinds call reads it
        hour = self.kind(SLOT_GRAIN, GRAIN_HOUR)           # a time column's hour of the day as the group, the same
        # the line, or the group, whose own dates lie the furthest apart or the closest ("which bridge was the oldest when it
        # was listed", "which customer takes the longest to pay on average"): only where the clock call reads it
        ranked_apart = self.kind(SLOT_APART, APART_RANKED)
        lengths = self.lengths_apart(table, index, SLOT_MEASURE) if ranked_apart > 0 else []
        for direction in DIRECTIONS:
            turn = rank + s(coordinate(SLOT_DIRECTION, direction))
            line = turn + s(coordinate(SLOT_ENTITY, ENTITY_LINE))
            if lengths:
                frames += self.condition_frames(line + ranked_apart, (shown, lengths), lambda options, where, d=direction: _line_rank(table, index, d, where, options[1], options[0]), table, index, atoms, rank=True, choices=True)
                for function in NUMBER_AGGREGATES:
                    base = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP)) + s(coordinate(SLOT_AGGREGATE, function)) + ranked_apart
                    frames += self.condition_frames(base, (group_keys, lengths), lambda options, where, d=direction, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f)), table, index, atoms, rank=True, max_policy=2)
            if held_place > 0:
                asked = held_place + self.type_score(A_NUMBER)
                frames += self.condition_frames(line + asked, (rank_measures,), lambda options, where, d=direction: _line_place(table, index, d, where, options[0]), table, index, atoms, min_conditions=1, rank=True)
                counted_place = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP)) + s(coordinate(SLOT_AGGREGATE, COUNT)) + asked
                frames += self.condition_frames(counted_place, (place_keys,), lambda options, where, d=direction: _group_place(table, d, where, None, options[0], COUNT), table, index, atoms, min_conditions=1, rank=True, max_policy=2)
                for function in (SUM, AVG, MIN, MAX):
                    figured_place = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP)) + s(coordinate(SLOT_AGGREGATE, function)) + asked
                    frames += self.condition_frames(figured_place, (place_keys, plain), lambda options, where, d=direction, f=function: _group_place(table, d, where, options[1], options[0], f), table, index, atoms, min_conditions=1, rank=True, max_policy=2)
            frames += self.condition_frames(line, (shown, rank_measures), lambda options, where, d=direction: _line_rank(table, index, d, where, options[1], options[0]), table, index, atoms, rank=True, choices=True)
            # "between Florida and Ohio, which spent more": among one choice of named values the line is named by the
            # column the choice is in, whatever the reading's shown slot says (the answer is Florida or Ohio)
            frames += self.condition_frames(line, (rank_measures,), lambda options, where, d=direction: _choice_rank(table, index, d, where, options[0]), table, index, atoms, min_conditions=1, rank=True, choices=True)
            group = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP))
            for function in (SUM, AVG, MIN, MAX):
                base = group + s(coordinate(SLOT_AGGREGATE, function))
                frames += self.condition_frames(base, (group_keys, measures if function == SUM else plain), lambda options, where, d=direction, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f), table, index, atoms, rank=True, max_policy=2, choices=True)
            # the group of the top median or standard deviation ("which branch has the highest median unit price"), on
            # the kinds list, only where the order call's figure question reads one
            for function in SERIES_AGGREGATES if self.kinds else ():
                read = s(coordinate(SLOT_AGGREGATE, function))
                if read > 0:
                    frames += self.condition_frames(group + read, (group_keys, plain), lambda options, where, d=direction, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f), table, index, atoms, rank=True, max_policy=2)
            # and by the first or the last day each group has ("our newest customer", "who hasn't ordered for the longest
            # time"), alone or so many of them, only where the clock call reads that the question takes things by it
            for end, function in OWN_DAYS.items():
                own_day = self.kind(SLOT_OWN_DAY, end)
                for stated, more in ((0.0, {}), *((s(name), {"count": n}) for n, name in counts)) if own_day > 0 else ():
                    frames += self.condition_frames(group + own_day + s(coordinate(SLOT_AGGREGATE, function)) + stated, (group_keys, self.own_days(table, index)),
                                                    lambda options, where, d=direction, f=function, m=more: _by_own_day(table, index, options, where, d, f, **m), table, index, atoms, rank=True, max_policy=2, choices=True)
            # and of the most different values of another column ("which region has the most different clients"), alone or so
            # many of them: on the late lists, only where the reading counts different values
            different = s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
            for stated, more in ((0.0, {}), *((s(name), {"count": n}) for n, name in counts)) if self.late and different > 0 else ():
                frames += self.condition_frames(group + different + stated, (group_keys, self.column_options(table, all_positions, SLOT_MEASURE)), lambda options, where, d=direction, m=more: _of_different(table, index, Rank, *options, where, entity=ENTITY_GROUP, direction=d, **m),
                                                table, index, atoms, rank=True, max_policy=2, choices=True)
            # and of the best of one figure over another ("which region has the best margin", "the campaign with the
            # lowest cost per lead"): of each group's totals
            over = self.ratio_options(table, index)
            if over:
                frames += self.condition_frames(group, (group_keys, over), lambda options, where, d=direction: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=RATIO)), table, index, atoms, rank=True, max_policy=2)
                for n, stated in self.rank_counts():
                    frames += self.condition_frames(group + s(stated), (group_keys, over), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=RATIO, count=n)), table, index, atoms, rank=True, max_policy=2)
            sized = group + s(coordinate(SLOT_AGGREGATE, SUM)) + s(coordinate(SLOT_SIZE, BY_SIZE))
            frames += self.condition_frames(sized, (group_keys, self.signed(index, plain)), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, by_size=True), table, index, atoms, rank=True, max_policy=2)
            counted = group + s(coordinate(SLOT_AGGREGATE, COUNT))
            frames += self.condition_frames(counted, (group_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT), table, index, atoms, rank=True, max_policy=2, choices=True)
            frames += self.kept_rank_frames(table, index, atoms, group, direction, group_keys, plain) if self.kinds else []
            # the pair two keys make that holds the most lines, or the top figure ("which pair of sex and chest pain
            # type has the most patients", "the combination of branch and city with the highest average rating")
            if pair_keys:
                frames += self.condition_frames(counted, (pair_keys,), lambda options, where, d=direction: _pair_rank(table.id, d, where, None, options[0], COUNT), table, index, atoms, rank=True, max_policy=2)
                for function in (SUM, AVG, MIN, MAX):
                    figured = group + s(coordinate(SLOT_AGGREGATE, function))
                    frames += self.condition_frames(figured, (pair_keys, measures if function == SUM else plain), lambda options, where, d=direction, f=function: _pair_rank(table.id, d, where, options[1], options[0], f), table, index, atoms, rank=True, max_policy=2)
            # "how many songs were released in the year with the most releases": the top group's own figure the answer,
            # offered beside the group where the reading holds the answer a count (or, of a total, a number)
            figure_keys = self.column_options(table, all_positions + ([SECTION] if any(table.section_texts) else []), SLOT_KEY)     # the figure's type scores, not the key's
            if self.type_score(A_COUNT) > 0:
                frames += self.condition_frames(counted + self.type_score(A_COUNT), (figure_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, figure=True), table, index, atoms, rank=True, max_policy=2)
            # "the most common age range (0-18, 18-30, 30-50, 50+)": the ranges the question states the groups of a
            # number key, the answer a range as written; the numbers that are their edges state no count of a rank
            for bands, stated in self.stated_bands():
                banded = counted + s(stated) + self.type_score(A_NAME)
                band_keys = self.band_options(table, index, figure_keys, bands)
                frames += self.condition_frames(banded, (band_keys,), lambda options, where, d=direction, b=bands: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0][0], function=COUNT, bands=b, band_unit=options[0][1]), table, index, atoms, rank=True, max_policy=2, choices=True)
                for function in NUMBER_AGGREGATES if self.late else ():     # "which price range brings in the most revenue"
                    frames += self.condition_frames(group + s(coordinate(SLOT_AGGREGATE, function)) + s(stated) + self.type_score(A_NAME), (band_keys, measures if function == SUM else plain),
                                                    lambda options, where, d=direction, b=bands, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0][0], function=f, bands=b, band_unit=options[0][1]), table, index, atoms, rank=True, max_policy=2)
                for n, several in self.rank_counts(apart=tuple(band_numbers(bands))):
                    frames += self.condition_frames(banded + s(several), (band_keys,), lambda options, where, d=direction, b=bands, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0][0], function=COUNT, count=n, bands=b, band_unit=options[0][1])), table, index, atoms, rank=True, max_policy=2)
            if self.type_score(A_NUMBER) > 0:
                totalled = group + s(coordinate(SLOT_AGGREGATE, SUM)) + self.type_score(A_NUMBER)
                frames += self.condition_frames(totalled, (figure_keys, measures), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, figure=True), table, index, atoms, rank=True, max_policy=2)
            # a list column's items as the groups, beside its whole cells ("the most mentioned user" of "['A', 'B']" cells)
            listed_keys = [option for option in group_keys if option.payload.position in table.list_columns]
            if listed_keys:
                frames += self.condition_frames(counted, (listed_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, items=True), table, index, atoms, rank=True, max_policy=2, choices=True)
                if self.type_score(A_COUNT) > 0:     # "how many times has the most mentioned user been mentioned": the top item's count
                    frames += self.condition_frames(counted + self.type_score(A_COUNT), ([option for option in figure_keys if option.payload.position in table.list_columns],), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, items=True, figure=True), table, index, atoms, rank=True, max_policy=2)
            # a date key's year or month of any year as the group ("which year had the most hires", "which month were
            # the most games played"): offered beside the day's own groups, under the same scores, for a count and a
            # total. Not its year-month: a group cell '2009-10' answers "which month" as no one asks it (the month's
            # name), and was answered unwarned wrong where the day's groups had erred. Its week, quarter, half year or decade
            # only where the sorted call reads one ("which week had the most orders", "was the first or the second half better")
            for grain, read in ((GRAIN_YEAR, 0.0), (GRAIN_CALENDAR_MONTH, 0.0), *self.stretches_read()):
                dated_keys = self.dated(table, index, group_keys, grain)
                if not dated_keys:
                    continue
                frames += self.condition_frames(counted + read, (dated_keys,), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, grain=g), table, index, atoms, rank=True, max_policy=2)
                summed_by = group + s(coordinate(SLOT_AGGREGATE, SUM)) + read
                frames += self.condition_frames(summed_by, (dated_keys, measures), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, grain=g), table, index, atoms, rank=True, max_policy=2)
                # and by an average, a lowest or a highest ("which year has the highest average rating"), only where the
                # reading holds that figure: until 2026-12-23 the day's own groups alone were ranked by one, and the
                # question was answered with a single date (the generated sweep: none of 3 right)
                for function in (AVG, MIN, MAX) if self.kinds else ():
                    figured_by = s(coordinate(SLOT_AGGREGATE, function))
                    if figured_by > 0:
                        frames += self.condition_frames(group + figured_by + read, (dated_keys, plain), lambda options, where, d=direction, g=grain, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, grain=g), table, index, atoms, rank=True, max_policy=2)
                # and by the different values of another column ("which month had the most different clients" was the day
                # with the most, 2026-12-26)
                if self.late and different > 0:
                    frames += self.condition_frames(group + different + read, (dated_keys, self.column_options(table, all_positions, SLOT_MEASURE)),
                                                    lambda options, where, d=direction, g=grain: _of_different(table, index, Rank, *options, where, entity=ENTITY_GROUP, direction=d, grain=g), table, index, atoms, rank=True, max_policy=2)
            dated_keys = self.dated(table, index, group_keys, GRAIN_WEEKDAY) if weekday > 0 else []
            if dated_keys:     # "which day of the week has the most trips", "the weekday with the highest average fare": the day's name the answer
                named_keys = [_Option(s(coordinate(SLOT_KEY, option.payload.name)) + self.type_score(A_NAME), option.payload) for option in dated_keys]
                frames += self.condition_frames(counted + weekday, (named_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, grain=GRAIN_WEEKDAY), table, index, atoms, rank=True, max_policy=2)
                for function in (SUM, AVG):
                    figured = group + s(coordinate(SLOT_AGGREGATE, function)) + weekday
                    frames += self.condition_frames(figured, (named_keys, measures if function == SUM else plain), lambda options, where, d=direction, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, grain=GRAIN_WEEKDAY), table, index, atoms, rank=True, max_policy=2)
            # "which hour of the day has the most respondents by submitted at": a column of times grouped by the hour
            # its cells write, the hour (0 to 23) the answer; only where the kinds call reads the hours as the groups
            hour_keys = [_Option(s(coordinate(SLOT_KEY, option.payload.name)) + self.type_score(A_NUMBER), option.payload) for option in group_keys
                         if option.payload.position in table.time_columns] if hour > 0 else []
            if hour_keys:
                frames += self.condition_frames(counted + hour, (hour_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, grain=GRAIN_HOUR), table, index, atoms, rank=True, max_policy=2)
                for function in (SUM, AVG):
                    figured = group + s(coordinate(SLOT_AGGREGATE, function)) + hour
                    frames += self.condition_frames(figured, (hour_keys, measures if function == SUM else plain), lambda options, where, d=direction, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, grain=GRAIN_HOUR), table, index, atoms, rank=True, max_policy=2)
            for n, stated in counts:     # "the 5 oldest", "the 2 most common": exactly that many, scored by the stated number
                many = s(stated)
                # a choice of named values keeps those lines or groups for several as it does for one ("among codes 48, 49,
                # 50 and 51, which two", "the 3 largest orders from Leeds and York"), on the late lists
                among = self.late
                frames += self.condition_frames(line + many, (shown, rank_measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n)), table, index, atoms, rank=True, choices=among)
                if lengths:     # "which three projects took the longest" ranked them by their budget (made-up projects, 2026-12-25)
                    frames += self.condition_frames(line + many + ranked_apart, (shown, lengths), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n)), table, index, atoms, rank=True, choices=among)
                    for function in NUMBER_AGGREGATES:
                        base = group + s(coordinate(SLOT_AGGREGATE, function)) + many + ranked_apart
                        frames += self.condition_frames(base, (group_keys, lengths), lambda options, where, d=direction, n=n, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, count=n)), table, index, atoms, rank=True, max_policy=2, choices=among)
                worded = [option for option in rank_measures if isinstance(option.payload, Words)]
                if worded:     # "the word counts of the 3 longest posts": the figures themselves, which no column shows
                    frames += self.condition_frames(line + many + self.type_score(A_NUMBER), (worded,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[0], (), count=n)), table, index, atoms, rank=True)
                frames += self.condition_frames(counted + many, (group_keys,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n)), table, index, atoms, rank=True, max_policy=2, choices=among)
                if pair_keys:     # "the 3 most common combinations of education and marital status"
                    frames += self.condition_frames(counted + many, (pair_keys,), lambda options, where, d=direction, n=n: _pair_rank(table.id, d, where, None, options[0], COUNT, count=n), table, index, atoms, rank=True, max_policy=2)
                if listed_keys:     # the top items of a list column
                    frames += self.condition_frames(counted + many, (listed_keys,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n, items=True)), table, index, atoms, rank=True, max_policy=2)
                summed = group + s(coordinate(SLOT_AGGREGATE, SUM)) + many
                frames += self.condition_frames(summed, (group_keys, measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, count=n)), table, index, atoms, rank=True, max_policy=2, choices=among)
                # a date key's years, its months of any year, its days of the week and a time's hours, as the one at the top
                # is above: "which 3 years had the highest average fuel oil price" was the 3 days with the highest, and
                # "the two cheapest months for propane in 2022" two days of it (the generated sweep, 2026-12-26)
                for keys, grain, read in self.grained(table, index, group_keys, weekday, hour) if self.kinds else ():
                    frames += self.condition_frames(counted + many + read, (keys,), lambda options, where, d=direction, n=n, g=grain: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n, grain=g)),
                                                    table, index, atoms, rank=True, max_policy=2)
                    for function in (SUM, AVG, MIN, MAX):
                        asks = s(coordinate(SLOT_AGGREGATE, function))
                        if function == SUM or asks > 0:
                            frames += self.condition_frames(group + asks + many + read, (keys, measures if function == SUM else plain),
                                                            lambda options, where, d=direction, n=n, g=grain, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, count=n, grain=g)),
                                                            table, index, atoms, rank=True, max_policy=2)
                for function in (AVG, MIN, MAX):     # "the bottom 2 branches by average rating"
                    figured = group + s(coordinate(SLOT_AGGREGATE, function)) + many
                    frames += self.condition_frames(figured, (group_keys, plain), lambda options, where, d=direction, n=n, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, count=n)), table, index, atoms, rank=True, max_policy=2, choices=among)
            peer_sets = self.peer_options(table, index)
            end = FIRST if direction == LOWEST else LAST
            if s(coordinate(SLOT_ORDER, end)) > 0:     # the first or last lines as listed: only where the order question reads it
                # the order slot, not the form, says the lines are taken by place: their cells answer a question read
                # as a rank of lines and one read as a show ("the first venue", "list the page counts of the first
                # five books") alike, so the frame takes the likelier of the two readings
                ranked = rank + s(coordinate(SLOT_ENTITY, ENTITY_LINE))
                placed_at = s(coordinate(SLOT_ORDER, end))
                place = [_Option(0.0, LineOrder(table.id))]
                frames += self.condition_frames(max(ranked, form) + placed_at, (shown, place), lambda options, where, d=direction: Rank(ENTITY_LINE, table.id, d, where, options[1], options[0]), table, index, atoms, rank=True, max_policy=2)
                for n, stated in counts:
                    frames += self.condition_frames(max(ranked, listed) + placed_at + s(stated), (shown, place), lambda options, where, d=direction, n=n: Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n), table, index, atoms, rank=True, max_policy=2)
            peer = turn + s(coordinate(SLOT_ENTITY, ENTITY_PEER))
            if peer_sets:     # each set at its own answer type: columns called by a period answer with a date (Catalog.peers_kind)
                typed_sets = [_Option(option.score + self.type_score(self.decoder.catalog.peers_kind(table.id, option.payload)), option.payload) for option in peer_sets]
                frames += self.condition_frames(peer, (typed_sets,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0]), table, index, atoms, rank=True, max_policy=1)
                frames += self.condition_frames(peer + s(coordinate(SLOT_SIZE, BY_SIZE)), (typed_sets,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], by_size=True), table, index, atoms, rank=True, max_policy=1)
                for n, stated in counts:     # "which three states", the states a column each: exactly that many of more peers
                    wider = [option for option in typed_sets if len(option.payload) > n]
                    if wider:
                        frames += self.condition_frames(peer + s(stated), (wider,), lambda options, where, d=direction, n=n: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], count=n), table, index, atoms, rank=True, max_policy=1)
            if index.peer_marks:
                marks = [_Option(s(coordinate(SLOT_VALUE, table.id, mark)) + s(coordinate(SLOT_PEERS, table.id, peers_name(index.mark_columns(mark)))), mark) for mark in index.peer_marks]
                marks = sorted(marks, key=lambda option: round(-option.score, _ROUND))
                if index.flag_sets:
                    flags = sorted((_Option(s(coordinate(SLOT_PEERS, table.id, peers_name(held))), held) for held in index.flag_sets), key=lambda option: (round(-option.score, _ROUND), sorted(table.column_rank[position] for position in option.payload)))
                    frames += self.condition_frames(peer + self.type_score(A_NAME), (flags, marks), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], mark=options[1]), table, index, atoms, rank=True, max_policy=0)
                frames += self.condition_frames(peer + self.type_score(A_NAME), (marks,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=index.mark_columns(options[0]), mark=options[0]), table, index, atoms, rank=True, max_policy=0)
        frames += self.sorted_frames(table, index, atoms, together, measures, plain) if self.kinds else []
        # the sheet itself: the number of the table's own columns ("how many columns does the sheet have" was answered
        # with its number of lines), and which of them holds the most blank cells over its data lines ("which column has
        # the most missing values" with the column of the highest total; the generated sweep, 2026-12-23), each with no
        # condition, of a table of one tab, only where the kinds call reads it (sheet:columns, sheet:blanks above zero)
        columns_read, blanks_read = self.kind(SLOT_SHEET, SHEET_COLUMNS), self.kind(SLOT_SHEET, SHEET_BLANKS)
        if table.kind == KIND_TABLE and columns_read > 0:
            frames.append(_Frame(agg + columns_read + self.type_score(A_COUNT) + s(coordinate(SLOT_CONDITIONS, table.id, 0)), (), lambda options: Agg(COLUMN_COUNT, None, table.id)))
        if table.kind == KIND_TABLE and blanks_read > 0 and len(own) > 1:
            blanks = rank + s(coordinate(SLOT_DIRECTION, HIGHEST)) + s(coordinate(SLOT_ENTITY, ENTITY_PEER)) + blanks_read + self.type_score(A_NAME)
            frames.append(_Frame(blanks + s(coordinate(SLOT_CONDITIONS, table.id, 0)), (), lambda options: Rank(ENTITY_PEER, table.id, blanks=True)))
        # a check or a calc spends the comparison in its head: a line comparison inside one of its sides would read it
        # twice. Whether any line, no line or every line passes one has no comparison of its own (check_frames held)
        unlined = [option for option in atoms if not isinstance(option.payload.condition, CompareLine)]
        frames += self.calc_frames(table, index, unlined, measures, plain)
        frames += self.check_frames(table, index, unlined, atoms if self.late else unlined, measures, plain)
        frames += self.breakdown_frames(table, index, atoms, measures, plain, group_keys, unit)
        frames += self.several_frames(table, index, atoms, [option for option in group_keys if option.payload != unit], unit) if self.kinds else []
        return frames

    def groups_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], distinct: float, listed: float | None, keys: list[_Option], columns: list[_Option],
                      wrap=None) -> list[_Frame]:
        """The groups of a key column kept by a figure of their own (language.Groups), counted and listed, only where
        the kinds call reads the question so (group_tests): "how many song titles appear more than once", "which
        countries have more than 10 billionaires". Counted, they stand where a distinct count of the key
        stands (``distinct``, the key its measure: ``keys``; kept by a figure of a measure, the key in the key slot, as a
        breakdown reads it); listed, where a list of it stands (``listed``, the key
        shown: ``columns``; None builds no list). A total or an average is of a number column the reading asks to
        filter. ``wrap`` makes the program of the counted groups, where it is not the count itself (a yes or no of any or
        none: check_frames)."""
        frames: list[_Frame] = []
        made = (lambda groups: groups) if wrap is None else (lambda groups: None if groups is None else wrap(groups))     # noqa: E731
        figures = self.column_options(table, index.number_columns, SLOT_FILTER)
        # groups kept by a figure of a measure are counted by their key in the key slot (language.coordinates)
        by_key = self.column_options(table, [column.position for column in table.columns], SLOT_KEY)

        def ways(options):
            """A key's own values, then the months, the years and what else of the calendar the question reads as groups of a
            date key's days: "which years had more than 5 orders" (language.Groups.grain)."""
            months = self.dated(table, index, options, GRAIN_MONTH)
            return [(options, None, 0.0), *([(months, GRAIN_MONTH, 0.0)] if months else []), *self.grained(table, index, options, self.kind(SLOT_GRAIN, GRAIN_WEEKDAY), self.kind(SLOT_GRAIN, GRAIN_HOUR))]

        for test, kept, _number in self.group_tests(table, index):
            measured, stated = test[0] in KEPT_BY_MEASURE, int(test[1] is not None)
            for counted, grain, read in ways(by_key if measured else keys):
                frames += self.condition_frames(distinct + kept + read, (counted, figures) if measured else (counted,), lambda options, where, t=test, g=grain: made(_kept_groups(table, index, options, t, where, False, g)),
                                                table, index, atoms, max_policy=2, stated=stated)
            for shown, grain, read in ways(columns) if listed is not None else ():
                frames += self.condition_frames(listed + kept + read, (shown, figures) if measured else (shown,), lambda options, where, t=test, g=grain: _kept_groups(table, index, options, t, where, True, g),
                                                table, index, atoms, max_policy=2, stated=stated)
        # the groups that stand with every different value of another column, or with each of those the question names
        # (KEPT_STANDS), where the kinds call reads one of the two
        across = [_Option(0.0, Col(table.id, column.position)) for column in table.columns if len(index.value_lines.get(column.position, ())) > 1]
        for stands in (STANDS_EVERY, STANDS_NAMED):
            read = self.kind(SLOT_STANDS, stands)
            if read <= 0:
                continue
            build = lambda options, where, named=stands == STANDS_NAMED, listing=False: _standing_groups(table, options, named, where, listing)     # noqa: E731
            fewest, sides, held = (1, (), self.written_together(table, index, atoms)) if stands == STANDS_NAMED else (0, (across,), atoms)
            frames += self.condition_frames(distinct + read, (keys, *sides), lambda options, where, b=build: made(b(options, where)), table, index, held, min_conditions=fewest, max_policy=2, choices=True)
            if listed is not None:
                frames += self.condition_frames(listed + read, (columns, *sides), lambda options, where, b=build: b(options, where, listing=True), table, index, held, min_conditions=fewest, max_policy=2, choices=True)
        # the groups whose total, or count of lines, is above or below the average group's ("which vendors charged more in
        # total than the average vendor" listed every vendor; made-up sheets, 2026-12-25), where the reading holds a
        # figure against its own average and a column of groups, some of several lines: of one line each, the average
        # group is the average line (CompareOwn)
        s, own = self.s, self.kind(SLOT_OWN, AVG)
        above = [op for op in self.comparisons() if op in (GT, GE, LT, LE)] or [GT, LT]
        for function, measured in ((SUM, (figures,)), (COUNT, ())) if own > 0 and self.positive(SLOT_KEY) else ():
            if s(coordinate(SLOT_AGGREGATE, function)) <= 0:
                continue
            for op in above:
                stated = own + s(coordinate(SLOT_AGGREGATE, function)) + s(coordinate(SLOT_COMPARISON, op))
                build = lambda options, where, g, t=(KEPT_AVERAGE, op, None, "", False), listing=False: _kept_groups(table, index, options, t, where, listing, g) if g is not None or _on_several_lines(index, options[0]) else None     # noqa: E731
                for counted, grain, read in ways(by_key):
                    frames += self.condition_frames(distinct + stated + read, (counted, *measured), lambda options, where, b=build, g=grain: made(b(options, where, g)), table, index, atoms, max_policy=2)
                for shown, grain, read in ways(columns) if listed is not None else ():
                    frames += self.condition_frames(listed + stated + read, (shown, *measured), lambda options, where, b=build, g=grain: b(options, where, g, listing=True), table, index, atoms, max_policy=2)
        return frames

    def written_together(self, table: CatalogTable, index: TableIndex, atoms: list[_Option]) -> list[_Option]:
        """The conditions with, of each column of words, those of its values the question writes out, two or more of them, as
        one: what the things it asks for stand with, where the kinds call reads that it names each (STANDS_NAMED), or on no
        line of which they stand (absence_frames). Of "does Ben work both early and late shifts" the value question read
        Ben alone (a made-up rota), and of "who hasn't a single X in D, E, F or G" one of the four (2026-12-25)."""
        conditions, out = {option.payload.condition for option in atoms}, []
        for position in index.text_columns:
            named = written_whole(self.reading.question, index.value_lines.get(position, ()), table.written_spelling[position])
            if 2 <= len(named) <= NAMED_LISTED_MOST:
                together = index.atom_of(OneOf(Col(table.id, position), tuple(sorted(named))), position)
                if together.condition not in conditions:
                    out.append(_Option(self.atom_score(together), together))
        return sorted([*atoms, *out], key=lambda option: round(-option.score, _ROUND)) if out else atoms

    def group_tests(self, table: CatalogTable, index: TableIndex) -> list[tuple[tuple[str, str | None, float | None, str, bool], float, float | None]]:
        """How the question keeps the groups of a key by a figure of their own, as the kinds call reads it (a groups
        coordinate above zero): ((the kind (Groups.kept), the comparison and the number its figure is held against, and
        whether that is an amount below zero (SIZE_BELOW) or a share of the whole), the score of the three, the number as the question states it). A stated
        number is each of the likeliest the reading scores above zero (STATED_GROUPS_MOST), at the size the figure is
        held against (stated_on), under each comparison it names, or any when it names none, as a condition reads it
        (reading_atoms). A number between 0 and 1 is a share of the whole too ("which vendors account for more than 15% of
        the spending" listed every vendor of an amount above 0.15; made-up sheets, 2026-12-25), and of a count of lines,
        which is never below one, that alone."""
        s = self.s
        numbers = sorted(self.stated_on(table), key=lambda stated: (round(-s(stated[0]), _ROUND), stated[0]))
        numbers = [stated for stated in numbers if stated[0] in list(dict.fromkeys(name for name, _figure, _count in numbers))[:STATED_GROUPS_MOST]]
        asked = self.comparisons() or list(COMPARE_OPS)
        tests = [((kind, None, None, "", False), self.kind(SLOT_GROUPS, kind), None) for kind in (KEPT_REPEATED, KEPT_SINGLE)]
        for kind in KEPT_STATED:
            for name, figure, counted_as in numbers:
                for op in self.ops_of(float(name.split(":", 1)[1]), asked, counted=kind == COUNT):
                    kept, number = self.kind(SLOT_GROUPS, kind) + s(name) + s(coordinate(SLOT_COMPARISON, op)), float(name.split(":", 1)[1])
                    part = 0 < number < 1
                    if not part or kind != COUNT:
                        tests.append(((kind, op, counted_as if kind == COUNT else figure, "", False), kept, number))
                    if part and kind != AVG:
                        tests.append(((kind, op, number, "", True), kept, number))
                    if kind != COUNT and (below := self.below_figure(index, op, figure)) is not None:     # a total below zero by the amount stated
                        tests.append(((kind, *below, SIZE_BELOW, False), kept, number))
        # the groups whose average is above or below the measure's overall average ("how many seasons have an average
        # tmin above the overall average tmin" counted the seasons: the generated sweep's second round, 2026-12-23,
        # none of 12 right), under each comparison the reading names above or below, else both
        tests += [((KEPT_OVERALL, op, None, "", False), self.kind(SLOT_GROUPS, KEPT_OVERALL) + s(coordinate(SLOT_COMPARISON, op)) + s(coordinate(SLOT_OWN, AVG)), None)
                  for op in [op for op in asked if op in (GT, GE, LT, LE)] or [GT, LT]]
        return [held for held in tests if self.kind(SLOT_GROUPS, held[0][0]) > 0]

    def kept_rank_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], group: float, direction: str, keys: list[_Option], figures: list[_Option]) -> list[_Frame]:
        """The top of the groups a figure of their own keeps (Rank.kept), only where the kinds call reads groups so kept
        (group_tests): "I only care about cuisines with at least 100 restaurants. Which of those gets the best average
        review" was answered with the best cuisine of any size, its 100 read as a bound on the restaurants' id
        (2026-12-25). ``group`` is the score of a ranking of groups in ``direction``, by their lines or a figure of a
        number column; the top one, or as many as another number states, or the top one's own figure where the reading
        holds the answer a number."""
        s = self.s
        frames: list[_Frame] = []
        bounds = self.column_options(table, index.number_columns, SLOT_FILTER)
        figured = self.column_options(table, [column.position for column in table.columns], SLOT_KEY) if self.type_score(A_NUMBER) > 0 else []     # the figure's type scores, not the key's
        for test, kept, number in self.group_tests(table, index):
            for function in (COUNT, *NUMBER_AGGREGATES):
                base = group + s(coordinate(SLOT_AGGREGATE, function)) + kept
                slots, stated = (() if function == COUNT else (figures,)) + ((bounds,) if test[0] in KEPT_BY_MEASURE else ()), int(test[1] is not None)

                def build(options, where, count=1, figure=False, t=test, f=function):
                    return _kept_rank(table, index, options, t, f, direction, where, count, figure)

                frames += self.condition_frames(base, (keys, *slots), build, table, index, atoms, rank=True, max_policy=2, stated=stated)
                for several, name in self.rank_counts(apart=() if number is None else (number,)):
                    frames += self.condition_frames(base + s(name), (keys, *slots), lambda options, where, b=build, c=several: b(options, where, count=c), table, index, atoms, rank=True, max_policy=2, stated=stated)
                if figured:
                    frames += self.condition_frames(base + self.type_score(A_NUMBER), (figured, *slots), lambda options, where, b=build: b(options, where, figure=True), table, index, atoms, rank=True, max_policy=2, stated=stated)
        return frames

    def sorted_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], together: list[_Option], measures: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """Every line, group or peer column in the order of a figure (Rank.every), the different values of a column in
        their own order, and every line in a column's (Show.order): only where the sorted call reads that the question
        asks for the whole of a list in order (sorted:highest or sorted:lowest above zero). "Rank the players by
        touchdowns" was answered with the players as the sheet lists them, "list the shippers from most orders to fewest"
        with the shippers and the one line each has in the shippers' own table (2026-12-25). And what stands at both ends of
        a ranking ("who are the youngest and the oldest": Rank.ends), only where the sorted call reads that (several:ends)."""
        s = self.s
        frames: list[_Frame] = []
        table_score = s(coordinate(SLOT_TABLE, table.id))
        every_position = [column.position for column in table.columns] + ([SECTION] if any(table.section_texts) else [])
        single = self.column_options(table, every_position, SLOT_SHOWN)
        shown = [_Option(option.score, (option.payload,)) for option in single] + together
        keys = self.column_options(table, every_position, SLOT_KEY)
        dated = [option for option in keys if option.payload.position in index.date_columns]
        listed = [option for option in keys if option.payload.position in table.list_columns]
        own = tuple(Col(table.id, column.position) for column in table.columns if column.col >= 0)
        for direction, whole, read in (*((direction, {"every": True}, self.kind(SLOT_SORTED, direction)) for direction in DIRECTIONS), (HIGHEST, {"ends": True}, self.kind(SLOT_SEVERAL, SEVERAL_ENDS))):
            if read <= 0:
                continue
            asked = table_score + read + self.type_score(A_LIST)
            as_rank = s(coordinate(SLOT_FORM, RANK))      # a whole ranking also as the figure of each group, or the list, put in order (scoring.read_names)
            ranked = {entity: asked + as_rank + s(coordinate(SLOT_ENTITY, entity)) for entity in (ENTITY_LINE, ENTITY_GROUP, ENTITY_PEER)}
            if "every" in whole:
                ranked = {entity: max(score, asked + s(coordinate(SLOT_FORM, BREAKDOWN if entity == ENTITY_GROUP else SHOW))) for entity, score in ranked.items()}
            frames += self.condition_frames(ranked[ENTITY_LINE], (shown, self.measure_options(table, index, dates=True)),
                                            lambda options, where, d=direction, w=whole: Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], **w), table, index, atoms, rank=True, max_policy=2, choices=True)
            group = ranked[ENTITY_GROUP]
            counted = group + s(coordinate(SLOT_AGGREGATE, COUNT))
            by_time = [(dated, {"grain": GRAIN_YEAR, **whole}, 0.0), (dated, {"grain": GRAIN_CALENDAR_MONTH, **whole}, 0.0),
                       *((self.dated(table, index, keys, grain), {"grain": grain, **whole}, stretch) for grain, stretch in self.stretches_read())]
            for held, more, stretch in ((keys, whole, 0.0), *by_time, (listed if "every" in whole else [], {"items": True, **whole}, 0.0)):
                if held:
                    frames += self.condition_frames(counted + stretch, (held,), lambda options, where, d=direction, m=more: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, **m), table, index, atoms, rank=True, max_policy=2, choices=True)
            for function in (SUM, AVG, MIN, MAX):
                figured = group + s(coordinate(SLOT_AGGREGATE, function))
                for held, more, stretch in ((keys, whole, 0.0), *by_time):
                    if held:
                        frames += self.condition_frames(figured + stretch, (held, measures if function == SUM else plain), lambda options, where, d=direction, f=function, m=more: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, **m),
                                                        table, index, atoms, rank=True, max_policy=2, choices=True)
            for end, function in OWN_DAYS.items():       # by the first or the last day each has ("the customers by their last order, most recent first")
                own_day = self.kind(SLOT_OWN_DAY, end)
                if own_day > 0:
                    frames += self.condition_frames(group + own_day + s(coordinate(SLOT_AGGREGATE, function)), (keys, self.own_days(table, index)),
                                                    lambda options, where, d=direction, f=function, w=whole: _by_own_day(table, index, options, where, d, f, **w), table, index, atoms, rank=True, max_policy=2, choices=True)
            different = s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
            if different > 0:       # by how many different values of another column each holds
                frames += self.condition_frames(group + different, (keys, self.column_options(table, every_position, SLOT_MEASURE)), lambda options, where, d=direction, w=whole: _of_different(table, index, Rank, *options, where, entity=ENTITY_GROUP, direction=d, **w),
                                                table, index, atoms, rank=True, max_policy=2, choices=True)
            peers = self.peer_options(table, index)
            if peers:
                frames += self.condition_frames(ranked[ENTITY_PEER], (peers,), lambda options, where, d=direction, w=whole: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], **w), table, index, atoms, rank=True, max_policy=1)
            if "ends" in whole:
                continue
            listing = asked + s(coordinate(SLOT_FORM, SHOW)) + s(coordinate(SLOT_LISTING, "yes"))
            frames += self.condition_frames(listing, (shown,), lambda options, where, d=direction: _in_its_order(table.id, options[0], where, d), table, index, atoms, max_policy=2, choices=True)
            every_cell = s(coordinate(SLOT_LISTING, EVERY_COLUMN))
            if every_cell > 0 and len(own) > 1:
                frames += self.condition_frames(listing + every_cell, (self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE),), lambda options, where, d=direction: _in_its_order(table.id, own, where, d, by=options[0]), table, index, atoms, max_policy=2)
        return frames

    def breakdown_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], measures: list[_Option], plain: list[_Option], keys: list[_Option], unit: Col | None) -> list[_Frame]:
        """A figure for each group of a key column ("visits per department"): a sum, an average, a lowest, a highest, or a
        count of lines; per currency too where the table names its lines' currency. Spent only when the reading names the
        breakdown form, which CLEF's reading can and the small reader cannot (its form head is the four FORMS)."""
        if coordinate(SLOT_FORM, BREAKDOWN) not in self.reading.scores:
            return []
        s = self.s
        each = s(coordinate(SLOT_FORM, BREAKDOWN)) + s(coordinate(SLOT_TABLE, table.id))
        frames: list[_Frame] = []
        grouped = [option for option in keys if option.payload != unit]      # the unit is no group of its own
        for function in NUMBER_AGGREGATES:     # "monthly vs yearly": a choice among named values keeps those groups
            base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
            figures = measures if function == SUM else plain
            frames += self.condition_frames(base, (grouped, figures), lambda options, where, f=function: _figure_of_groups(table, index, _per_unit(Breakdown(f, options[1], table.id, (options[0],), where), unit, index)), table, index, atoms, max_policy=2, choices=True)
        # each group's first or last day ("when did each person last log in", "the most recent order date per customer"): on
        # the late lists, only where the reading holds that end. No form held it: every different day was answered, or the
        # one day of them all (made-up sheets, 2026-12-26)
        for function in (MIN, MAX) if self.late else ():
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(each + read + self.type_score(A_DATE), (grouped, self.own_days(table, index)), lambda options, where, f=function: _day_of_groups(table, index, f, options, where), table, index, atoms, max_policy=2, choices=True)
        # a median or a standard deviation for each group ("median unit price by branch", which the one median of the
        # column answered: the generated sweep's second round, 2026-12-23, none of its two right), on the kinds list,
        # only where the order call's figure question reads one
        for function in SERIES_AGGREGATES if self.kinds else ():
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(each + read + self.type_score(A_NUMBER), (grouped, plain), lambda options, where, f=function: _figure_of_groups(table, index, _per_unit(Breakdown(f, options[1], table.id, (options[0],), where), unit, index)), table, index, atoms, max_policy=2, choices=True)
        # the different values of another column for each group, or for each year or month of a date ("how many different
        # clients does each region have"): on the late lists, only where the reading counts different values. Of the figures of
        # a group no form held it, and the lines of each region were counted ("Ann" ordering twice in North was two clients)
        different = s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
        if self.late and different > 0:
            counted_columns = self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE)
            for held, more, stretch in ((grouped, {}, 0.0), *((self.dated(table, index, grouped, grain), {"grain": grain}, stretch) for grain, stretch in (*((grain, 0.0) for grain in BREAKDOWN_GRAINS), *self.stretches_read()))):
                if held:
                    frames += self.condition_frames(each + different + self.type_score(A_COUNT) + stretch, (held, counted_columns), lambda options, where, m=more: _of_different(table, index, Breakdown, *options, where, **m), table, index, atoms, max_policy=2, choices=True)
        # one figure over another for each group ("the margin by region", "the cost per lead of each campaign"): of its totals
        ratios = self.ratio_options(table, index)
        if ratios:
            frames += self.condition_frames(each + self.type_score(A_NUMBER), (grouped, ratios), lambda options, where: _per_unit(Breakdown(RATIO, options[1], table.id, (options[0],), where), unit, index), table, index, atoms, max_policy=2, choices=True)
        # each group's own ("the average number of days to deliver for each region"), where the clock call reads one
        ranked_apart = self.kind(SLOT_APART, APART_RANKED)
        lengths = self.lengths_apart(table, index, SLOT_MEASURE) if ranked_apart > 0 else []
        for function in NUMBER_AGGREGATES if lengths else ():
            frames += self.condition_frames(each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER) + ranked_apart, (grouped, lengths),
                                            lambda options, where, f=function: _figure_of_groups(table, index, Breakdown(f, options[1], table.id, (options[0],), where)), table, index, atoms, max_policy=2)
        counted = each + s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT)
        frames += self.condition_frames(counted, (keys,), lambda options, where: Breakdown(COUNT, None, table.id, (options[0],), where), table, index, atoms, max_policy=2, choices=True)
        # a figure for each pair two keys make, a pivot's two fields ("patients for each sex and chest pain type", "the
        # average age by sex and chest pain type" were answered by one of the two, 2026-12-23)
        paired = self.pair_options(table, grouped, SLOT_KEY, PAIRS_EACH, typed=True)
        if paired:
            frames += self.condition_frames(counted, (paired,), lambda options, where: _pair_breakdown(table, index, COUNT, None, options[0], where, unit), table, index, atoms, max_policy=2)
            for function in NUMBER_AGGREGATES:
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
                frames += self.condition_frames(base, (paired, measures if function == SUM else plain), lambda options, where, f=function: _pair_breakdown(table, index, f, options[1], options[0], where, unit), table, index, atoms, max_policy=2)
        # the ranges the question states as a number key's groups ("how many people are in each age group: 12-17, 18-34,
        # 35-54 and 55+" listed each age), on the late lists
        for bands, stated in self.stated_bands() if self.late else ():
            banded = self.band_options(table, index, keys, bands)
            for function in NUMBER_AGGREGATES:
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER) + s(stated)
                frames += self.condition_frames(base, (banded, measures if function == SUM else plain),
                                                lambda options, where, f=function, b=bands: _per_unit(Breakdown(f, options[1], table.id, (options[0][0],), where, bands=b, band_unit=options[0][1]), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted + s(stated), (banded,), lambda options, where, b=bands: Breakdown(COUNT, None, table.id, (options[0][0],), where, bands=b, band_unit=options[0][1]), table, index, atoms, max_policy=2)
        # a date key grouped by its month or year ("orders per month", "hires per year"): offered beside the day's own
        # groups, under the same scores; by its week, quarter, half year or decade ("sales by quarter") where the sorted
        # call reads one
        for grain, stretch in (*((grain, 0.0) for grain in BREAKDOWN_GRAINS), *self.stretches_read()):
            dated = self.dated(table, index, grouped, grain)
            for function in NUMBER_AGGREGATES if dated else ():
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER) + stretch
                figures = measures if function == SUM else plain
                frames += self.condition_frames(base, (dated, figures), lambda options, where, f=function, g=grain: _per_unit(Breakdown(f, options[1], table.id, (options[0],), where, grain=g), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted + stretch, (dated,), lambda options, where, g=grain: Breakdown(COUNT, None, table.id, (options[0],), where, grain=g), table, index, atoms, max_policy=2) if dated else []
        # a date key grouped by its day of the week ("sales by day of the week"): only where the kinds call reads it
        weekday = self.kind(SLOT_GRAIN, GRAIN_WEEKDAY)
        dated = self.dated(table, index, grouped, GRAIN_WEEKDAY) if weekday > 0 else []
        if dated:
            for function in NUMBER_AGGREGATES:
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER) + weekday
                figures = measures if function == SUM else plain
                frames += self.condition_frames(base, (dated, figures), lambda options, where, f=function: _per_unit(Breakdown(f, options[1], table.id, (options[0],), where, grain=GRAIN_WEEKDAY), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted + weekday, (dated,), lambda options, where: Breakdown(COUNT, None, table.id, (options[0],), where, grain=GRAIN_WEEKDAY), table, index, atoms, max_policy=2)
        # a column of times grouped by the hour of the day its cells write ("respondents by hour of the day"): only
        # where the kinds call reads the hours as the groups
        hour = self.kind(SLOT_GRAIN, GRAIN_HOUR)
        timed = [option for option in grouped if option.payload.position in table.time_columns] if hour > 0 else []
        if timed:
            for function in NUMBER_AGGREGATES:
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER) + hour
                figures = measures if function == SUM else plain
                frames += self.condition_frames(base, (timed, figures), lambda options, where, f=function: _per_unit(Breakdown(f, options[1], table.id, (options[0],), where, grain=GRAIN_HOUR), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted + hour, (timed,), lambda options, where: Breakdown(COUNT, None, table.id, (options[0],), where, grain=GRAIN_HOUR), table, index, atoms, max_policy=2)
        return frames

    @staticmethod
    def adds_to_a_rate(table: CatalogTable, index: TableIndex, position: int) -> bool:
        """Whether a column's figure over several lines is the total of one column over that of another (TableIndex.quotients)
        whatever stands beside it: of a margin or a change the two columns stand on the same lines, since a revenue whose
        cost no cell writes is no margin of 100%, and beside another figure its line is read all the same."""
        measure = index.quotients.get(position)
        if measure is None or not part_of_itself(measure):
            return measure is not None
        first, second = (table.numbers[column.position] for column in (measure.left.left, measure.left.right))
        return all((one is None) == (other is None) for one, other in zip(first, second))

    def several_sets(self, table: CatalogTable) -> list[tuple[tuple[tuple[str, int | None], ...], float]]:
        """The figures of a table's columns the several call reads as asked for side by side, each set with its score, in the
        order they are shown: the count of lines, then the columns' as the sheet has them, the lowest of one before its highest."""
        out = []
        for name in self.positive(SLOT_OF_SEVERAL) if self.kinds else ():
            owner, _, figures = name.split(":", 1)[1].partition("=")
            if owner != table.id:
                continue
            held = [(function, int(position) if position else None) for function, _, position in (figure.partition(".") for figure in figures.split("+"))]
            out.append((tuple(sorted(held, key=lambda figure: (-1 if figure[1] is None else figure[1], _SHOWN_FIRST.index(figure[0])))), self.s(name)))
        return out

    def several_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], keys: list[_Option], unit: Col | None) -> list[_Frame]:
        """Several figures side by side (language.Breakdown ``also``), of all the lines kept and for each group of a key, a
        month or a year of its days; and where a figure of each of several columns is asked, or how many of each column's
        numbers are as the question says, one row a column (``by_column``)."""
        s, sets = self.s, self.several_sets(table)
        together, each = self.kind(SLOT_SEVERAL, SEVERAL_FIGURES), self.kind(SLOT_SEVERAL, SEVERAL_EACH)
        frames: list[_Frame] = []
        dated = {(grain, stretch): self.dated(table, index, keys, grain) for grain, stretch in (*((grain, 0.0) for grain in BREAKDOWN_GRAINS), *self.stretches_read())} if sets else {}
        numbers = [float(name.split(":", 1)[1]) for name in self.positive(SLOT_NUMBER)] if sets else []
        for held, read in sets:
            if not all(self.adds_to_a_rate(table, index, position) for function, position in held if function == RATIO):
                continue
            columns = tuple(dict.fromkeys(position for _function, position in held if position is not None))
            functions = tuple(dict.fromkeys(function for function, _position in held))
            counted = any(function == COUNT and position is not None for function, position in held)
            head = read + s(coordinate(SLOT_TABLE, table.id)) + self.type_score(A_COUNT if all(function in (COUNT, COUNT_DISTINCT) for function in functions) else A_NUMBER)
            if together > 0 and not counted:
                figures = tuple((function, None if position is None else index.quotients[position] if function == RATIO else
                                 DateOf(Col(table.id, position)) if position in index.date_columns and function != COUNT_DISTINCT else Col(table.id, position)) for function, position in held)
                build = lambda options, where, f=figures, grain=None: _side_by_side(table, index, f, options, where, unit, grain)     # noqa: E731
                frames += self.condition_frames(head + together + s(coordinate(SLOT_FORM, AGG)), (), build, table, index, atoms, max_policy=2, choices=True)
                grouped = head + together + s(coordinate(SLOT_FORM, BREAKDOWN))
                frames += self.condition_frames(grouped, (keys,), build, table, index, atoms, max_policy=2, choices=True)
                for (grain, stretch), days in dated.items():
                    if days:
                        frames += self.condition_frames(grouped + stretch, (days,), lambda options, where, b=build, g=grain: b(options, where, grain=g), table, index, atoms, max_policy=2, choices=True)
            # the same figures of each of the columns, the columns the rows
            if len(columns) < 2 or len(held) != len(columns) * len(functions) or not set(columns) <= set(index.number_columns):
                continue
            measure = Across(tuple(Col(table.id, position) for position in columns))
            rowed = head + each + s(coordinate(SLOT_FORM, BREAKDOWN))
            if counted and len(functions) == 1:
                for number in self.numbers_on_all(table, index, measure.columns, numbers):
                    for op in self.ops_of(number, self.comparisons()):
                        if op in (LT, LE, GT, GE):
                            limit = s(coordinate(SLOT_COMPARISON, op)) + s(coordinate(SLOT_NUMBER, number_text(number)))
                            frames += self.condition_frames(rowed + limit, (), lambda _options, where, b=(op, number), m=measure: None if any(compares_with(condition, b[1]) for condition in where) else
                                                            Breakdown(COUNT, m, table.id, (), where, by_column=True, bounds=b), table, index, atoms, max_policy=2, choices=True, stated=1)
            elif each > 0 and not counted and not {COUNT_DISTINCT, RATIO} & {*functions}:     # a column's cells are counted by a limit, and alone; a rate is of two columns' cells
                frames += self.condition_frames(rowed, (), lambda _options, where, f=functions, m=measure: Breakdown(f[0], m, table.id, (), where, also=tuple((function, m) for function in f[1:]), by_column=True),
                                                table, index, atoms, max_policy=2, choices=True)
        return frames

    def check_ways(self) -> dict[str, float]:
        """The ways a check compares, each with its score: those the reading holds above zero, or, where it holds none,
        above, below and equal alike unscored. The comparison slot asks how a question restricts rows and offers no
        equal, so where it reads no way, equal (no coordinate, 0) stood above above and below (a large negative each):
        "did production exceed consumption" was read as whether they are equal (FD-0387, FD-0241, FD-0578)."""
        ways = {op: self.s(coordinate(SLOT_COMPARISON, op)) for op in CHECK_OPS if coordinate(SLOT_COMPARISON, op) in self.reading.scores}
        return {op: score for op, score in ways.items() if score > 0} or dict.fromkeys((GT, LT, EQ), 0.0)

    def check_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], held: list[_Option], measures: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """A yes or no: whether any or no kept line exists, whether every base line also meets one more condition, and
        an aggregate or a count against a number the question states. Spent only when the reading names the check form,
        which CLEF's reading can and the small reader cannot (its form head is the four FORMS).
        held: the conditions a count of lines against none, or a claim of every line, is asked of, a line held against
        a named one among them on the late lists ("did any province have a higher rate than Canada")."""
        if coordinate(SLOT_FORM, CHECK) not in self.reading.scores:
            return []
        s = self.s
        base = s(coordinate(SLOT_FORM, CHECK)) + s(coordinate(SLOT_TABLE, table.id)) + self.type_score(A_YES_NO)
        counted = s(coordinate(SLOT_AGGREGATE, COUNT))
        frames: list[_Frame] = []
        group_keys = self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE) if self.kinds and (self.positive(SLOT_GROUPS) or self.positive(SLOT_STANDS)) else []
        for quantifier in (ANY, NO):
            head = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + counted
            frames += self.condition_frames(head, (), lambda options, where, q=quantifier: Check(q, Agg(COUNT, None, table.id, where)), table, index, held, min_conditions=1, max_policy=2)
            unheld = self.unheld_options(table, index) if self.late else []
            if unheld:
                frames.append(_Frame(head + s(coordinate(SLOT_CONDITIONS, table.id, 1)), (unheld,), lambda options, q=quantifier: Check(q, Agg(COUNT, None, table.id, (options[0],)))))
            none_met = self.met_by_none(table, index, atoms) if self.late else []
            if none_met:
                frames.append(_Frame(head + s(coordinate(SLOT_CONDITIONS, table.id, 2)), (none_met,), lambda options, q=quantifier: Check(q, Agg(COUNT, None, table.id, tuple(atom.condition for atom in options[0])))))
            # some group, or none, kept by a figure of its own ("does any name appear more than once"): the kept groups
            # counted against zero, only where the kinds call reads groups so kept (groups_frames)
            kept_groups = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
            frames += self.groups_frames(table, index, atoms, kept_groups, None, group_keys, [], wrap=lambda groups, q=quantifier: _checked(q, groups))
            # some, or none, of a figure ("did Oregon report any cases that week"): its total over the kept lines against zero
            some = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + s(coordinate(SLOT_AGGREGATE, SUM))
            frames += self.condition_frames(some, (plain,), lambda options, where, q=quantifier: Check(q, Agg(SUM, options[0], table.id, where)), table, index, atoms, min_conditions=1, max_policy=2)
        every = base + s(coordinate(SLOT_QUANTIFIER, EVERY)) + counted
        for at in range(3):          # which kept condition is the one every base line must also meet
            frames += self.condition_frames(every, (), lambda options, where, i=at: _every(table.id, where, i), table, index, held, min_conditions=at + 1, max_policy=2)
        ways = self.check_ways()
        asked = list(ways)
        versus = base + s(coordinate(SLOT_QUANTIFIER, VERSUS))
        # a versus the question names in its own two words ("more or less than 2126") is also built in those words, each
        # versus below once, scored by the words in place of a comparison
        said = self.said_words()
        counted_columns = self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE)
        left_plain = self.left_columns(plain, SLOT_MEASURE)     # a share's two sides are columns, as a calc's share of a whole reads them
        numbers = self.stated_on(table)
        ratios = self.ratio_options(table, index)
        # every one, or any one, of several columns against the number, where the reading holds that quantifier: the lowest
        # or the highest of their cells. "Do college graduates account for more than half the purchases of every type of
        # shoe?", a column a type, was answered from one of the four types alone, yes for no with no warning (2026-12-25)
        each_column = [(quantifier, base + s(coordinate(SLOT_QUANTIFIER, quantifier))) for quantifier in (EVERY, ANY) if self.late and s(coordinate(SLOT_QUANTIFIER, quantifier)) > 0]
        cell_sets = [_Option(option.score, Across(tuple(Col(table.id, position) for position in option.payload))) for option in self.across_options(table, index)] if each_column else []
        # zero is how a figure is read to have fallen or risen ("go down"), and says so of changes alone: no count is below
        # zero and every one is above it, whatever the years hold. "Did the number of factory workers go down every single
        # year from 1998 to 2008?" was no for yes, with no warning (2026-12-25)
        signed_sets = [option for option in cell_sets if any(column.position in index.signed_columns for column in option.payload.columns)]
        first = list(dict.fromkeys(name for name, _figure, _count in numbers))[:2 + (len(self.shares) if self.late else 0)]     # a share is stated two ways, one of them in the figure's scale
        for stated, number, counted_as in (held for held in numbers if held[0] in first):
            held_under = [self.ops_of(float(stated.split(":", 1)[1]), asked, counted=held) for held in (False, True)]
            for op in dict.fromkeys(op for held in held_under for op in held):
                figured, countable = (op in held for held in held_under)
                head = versus + ways.get(op, 0.0) + s(stated)
                below = self.below_figure(index, op, number)     # a total a deficit is: below zero by the amount stated
                for function in NUMBER_AGGREGATES if figured else ():
                    if below is not None:
                        frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (plain,), lambda options, where, f=function, bound=below: Check(VERSUS, Agg(f, options[0], table.id, where), *bound, below=SIZE_BELOW) if isinstance(options[0], Col) and options[0].position in index.signed_columns else None, table, index, atoms, max_policy=2)
                    frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain,), lambda options, where, f=function, o=op, n=number: Check(VERSUS, Agg(f, options[0], table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                if countable:
                    frames += self.condition_frames(head + counted, (), lambda options, where, o=op, n=counted_as: Check(VERSUS, Agg(COUNT, None, table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                shares = [option for option in ratios if abs(number) <= 1 or not part_of_itself(option.payload) and not index.shows_percent(option.payload)] if figured else []     # "is the margin above 20%": of a share, a share
                if shares:
                    frames += self.condition_frames(head, (shares,), lambda options, where, o=op, n=number: Check(VERSUS, Agg(RATIO, options[0], table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                sets = cell_sets if number else signed_sets
                for quantifier, held in each_column if sets and figured and op in (GT, GE, LT, LE) else ():
                    function = MIN if (quantifier == EVERY) == (op in (GT, GE)) else MAX
                    frames += self.condition_frames(held + ways.get(op, 0.0) + s(stated), (sets,), lambda options, where, f=function, o=op, n=number: Check(VERSUS, Agg(f, options[0], table.id, where, cells=True), op=o, number=n), table, index, atoms, max_policy=2)
                # the share of the lines the conditions keep, of every line or of the lines one of two conditions keeps,
                # against a share the question states ("do more than half of the patients have more than 3
                # pregnancies": the half was read as a bound of the column, or the count compared with 0.5; the
                # generated sweep's second round, 2026-12-23, none of 4 right): on the kinds list, a stated number
                # between 0 and 1
                # and a measure's share of its total the same way, of the lines of several named values too ("do Office and
                # Travel make up more than half of the spending"; made-up sheets, 2026-12-25)
                if self.kinds and figured and 0 < number < 1:
                    for whole, (function, slots) in product((None, 0, 1), ((COUNT, ()), (SUM, (plain,)))):
                        frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), slots, lambda options, where, o=op, n=number, w=whole: _share_versus(table.id, options, where, o, n, w), table, index, atoms,
                                                        min_conditions=1 if whole is None else 2, max_policy=2, choices=True)
                # how many different values a column holds, against the number ("are there more than 3 regions?")
                if countable:
                    frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)), (counted_columns,), lambda options, where, o=op, n=counted_as: Check(VERSUS, Agg(COUNT_DISTINCT, options[0], table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                # one total's share of another over the same lines, against the number ("did federal funds account for
                # more than half of the total"): only where the reading holds a division
                if figured and coordinate(SLOT_CALC_OP, OVER) in self.reading.scores:
                    shared = head + s(coordinate(SLOT_CALC_OP, OVER)) + s(coordinate(SLOT_AGGREGATE, SUM))
                    frames += self.condition_frames(shared, (left_plain, plain), lambda options, where, o=op, n=number: _ratio_versus(table.id, options, where, o, n), table, index, atoms, max_policy=2)
            if said is not None:
                words, spoken = said
                head = versus + spoken + s(stated)
                for function in NUMBER_AGGREGATES:
                    frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain,), lambda options, where, f=function, n=number, w=words: Check(VERSUS, Agg(f, options[0], table.id, where), number=n, said=w), table, index, atoms, max_policy=2)
                frames += self.condition_frames(head + counted, (), lambda options, where, n=counted_as, w=words: Check(VERSUS, Agg(COUNT, None, table.id, where), number=n, said=w), table, index, atoms, max_policy=2)
        frames += self.is_frames(table, index, atoms, base, ways)
        # a number against another aggregate of the same lines ("is the average of a above the average of b?"), and
        # whether a column's values are all different (its distinct count is the count of lines)
        for op in asked:
            head = versus + ways[op]
            for function in NUMBER_AGGREGATES:
                frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain, plain), lambda options, where, f=function, o=op: _versus_aggregate(table.id, options, where, f, o), table, index, atoms, max_policy=1)
        if said is not None:
            words, spoken = said
            for function in NUMBER_AGGREGATES:
                frames += self.condition_frames(versus + spoken + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain, plain), lambda options, where, f=function, w=words: _versus_aggregate(table.id, options, where, f, None, w), table, index, atoms, max_policy=1)
        all_positions = [column.position for column in table.columns]
        distinct = versus + s(coordinate(SLOT_COMPARISON, EQ)) + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)) + counted
        frames += self.condition_frames(distinct, (self.column_options(table, all_positions, SLOT_MEASURE),), lambda options, where: Check(VERSUS, Agg(COUNT_DISTINCT, options[0], table.id, where), op=EQ, right=Agg(COUNT, None, table.id, where)), table, index, atoms, max_policy=1)
        # beside it, on every list, whether any value, and whether no value, is on more than one line (language.Groups),
        # scored by the quantifier the reading holds: the check above answers whether every value is its own, so "are
        # there any duplicate songs" was answered False, likely correct, where songs repeat (the generated sweep,
        # 2026-12-24: 20 such questions over 40 tables, none decided right, 11 wrong with no warning). Of the reading's
        # likeliest columns alone: of every column, 26 of the 47 lines listed for "are there any organizations in the
        # dataset" were repeats, one of each column, above its own reading (DataBench dev 063_Influencers/0). Only where
        # the reading holds a count of different values ("duplicate", "unique") or states the number 1 a value's lines
        # are counted against ("more than once": "does any name appear more than once" reads "once" as the number 1 and
        # no count of different values, and without it the check of every name its own was served, True, likely
        # correct, where no Titanic name repeats), and scored by it: on every yes or no, whether any Protein (g) is on
        # more than one line stood first on the list of "are there foods that do not contain protein" (DataBench dev
        # 056_Emoji/3, decided at 0.86, then warned), and the repeats of three columns on that of 063_Influencers/0,
        # which was answered by whether any is_organization is on more than one line
        different = s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
        once = max((s(name) for name in self.positive(SLOT_NUMBER) if float(name.split(":", 1)[1]) == 1.0), default=0.0)
        for quantifier in (ANY, NO) if different > 0 or once > 0 else ():
            repeated = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + different + once
            frames += self.condition_frames(repeated, (self.column_options(table, all_positions, SLOT_MEASURE)[:REPEATED_COLUMNS_MOST],), lambda options, where, q=quantifier: _checked(q, _kept_groups(table, index, options, (KEPT_REPEATED, None, None, "", False), where, False)), table, index, atoms, max_policy=1)
        # one number column on two lines or two sets of lines ("was a's time above b's?")
        shown_numbers = self.column_options(table, index.number_columns, SLOT_SHOWN)
        two = s(coordinate(SLOT_CONDITIONS, table.id, 2))
        summed = s(coordinate(SLOT_AGGREGATE, SUM))
        worked = self.totalled_options(table)
        # the conditions both groups share ("did ana score higher than ben in math"), as a difference of two groups takes
        # them (calc_frames): without them the two were compared over every line, and the condition said nothing
        for held, other in self.contrast_groups(table, atoms):
            sides, cells = self.sides(table, index, held, other), self.sides(table, index, held, other, cells=True)
            for held_so, other_so, both, stated in self.shared_ways(table, index, atoms, held, other):
                sides_so = self.sides(table, index, held_so, other_so)
                for op in asked:
                    frames.append(_two_sided(versus + ways[op] + stated + counted, (), sides_so, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, None, options, o), shared=both))
                    frames.append(_two_sided(versus + ways[op] + stated + summed, (plain,), sides_so, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o), shared=both))
                    if worked:
                        frames.append(_two_sided(versus + ways[op] + stated, (worked,), sides_so, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o, function=_totalled(options[0])), shared=both))
                    if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                        frames.append(_two_sided(versus + ways[op] + stated + s(coordinate(SLOT_AGGREGATE, AVG)), (plain,), sides_so, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o, function=AVG), shared=both))
            for op in asked:
                frames.append(_two_sided(versus + ways[op] + two, (shown_numbers,), cells, lambda options, o=op: _versus_lines(table, options, o)))
                # the lines of one value against those of another, counted or a measure added ("more reporting entries
                # than domestic flights", "more passengers than domestic flights")
                frames.append(_two_sided(versus + ways[op] + two + counted, (), sides, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, None, options, o)))
                frames.append(_two_sided(versus + ways[op] + two + summed, (plain,), sides, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o)))
                if worked:     # by a figure no column holds ("is the lounge bigger than the bedroom")
                    frames.append(_two_sided(versus + ways[op] + two, (worked,), sides, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o, function=_totalled(options[0]))))
                # by their averages ("do superhost listings cost more on average than the others": read as their totals
                # until 2026-12-23, the larger group's total won whatever its average; on the stock list too since
                # 2026-12-24, where two groups are no longer two lines' cells, _versus_lines)
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                    frames.append(_two_sided(versus + ways[op] + two + s(coordinate(SLOT_AGGREGATE, AVG)), (plain,), sides, lambda options, o=op: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], o, function=AVG)))
            if said is not None:
                frames.append(_two_sided(versus + said[1] + two, (shown_numbers,), cells, lambda options, w=said[0]: _versus_lines(table, options, None, w)))
                frames.append(_two_sided(versus + said[1] + two + counted, (), sides, lambda options, w=said[0]: _versus_groups(self.asked_late(table), table, index, None, options, None, w)))
                frames.append(_two_sided(versus + said[1] + two + summed, (plain,), sides, lambda options, w=said[0]: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], None, w)))
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                    frames.append(_two_sided(versus + said[1] + two + s(coordinate(SLOT_AGGREGATE, AVG)), (plain,), sides, lambda options, w=said[0]: _versus_groups(self.asked_late(table), table, index, options[0], options[1:], None, w, function=AVG)))
        # one line, or a group's average, against a figure of all of them ("does Kaya earn more than the average", "is the
        # average salary in Berlin higher than the overall average": each was set against another line's or another
        # office's, right by luck where it was; made-up sheets, 2026-12-25), as a calculation sets them (calc_frames)
        for function in CELL_AGGREGATES if self.late else ():
            if s(coordinate(SLOT_AGGREGATE, function)) <= 0:
                continue
            head = versus + s(coordinate(SLOT_AGGREGATE, function))
            for count, stated in ((1, s(coordinate(SLOT_CONDITIONS, table.id, 1))), (2, two)):
                chosen = self.condition_slot(table, index, atoms, count, True)
                for part in range(count):
                    for op in asked:
                        frames.append(_Frame(head + ways[op] + stated, (plain, chosen), lambda options, o=op, f=function, at=part: _against_all(table, index, options, f, at, lambda one, whole: Check(VERSUS, one, op=o, right=whole))))
                    if said is not None:
                        frames.append(_Frame(head + said[1] + stated, (plain, chosen), lambda options, w=said[0], f=function, at=part: _against_all(table, index, options, f, at, lambda one, whole: Check(VERSUS, one, right=whole, said=w))))
        # one group's total, or its lines counted, against the average group's ("did we spend more at Cole than at the
        # average vendor"), as a calculation sets them (calc_frames)
        for function, figures in ((SUM, (plain,)), (COUNT, ())):
            head = versus + s(coordinate(SLOT_AGGREGATE, function))
            for count, stated in ((1, s(coordinate(SLOT_CONDITIONS, table.id, 1))), (2, two)) if self.averages_groups(function) else ():
                chosen = self.condition_slot(table, index, atoms, count, True)
                for part, op in product(range(count), asked):
                    frames.append(_Frame(head + ways[op] + stated, (*figures, chosen), lambda options, o=op, f=function, at=part: _against_average_group(table, index, f, options, at, lambda one, average: Check(VERSUS, one, op=o, right=average))))
        # whether the top one by one rank is also the top one by another: the same line, or the same group's key
        same = base + s(coordinate(SLOT_QUANTIFIER, SAME))
        rank_measures = self.measure_options(table, index, dates=True)
        shown = self.shown_options(table, all_positions)
        keys = self.column_options(table, all_positions, SLOT_KEY, typed=True)
        for first in DIRECTIONS:
            for second in DIRECTIONS:
                turn = same + s(coordinate(SLOT_DIRECTION, first)) + s(coordinate(SLOT_DIRECTION, second))
                frames += self.condition_frames(turn + s(coordinate(SLOT_ENTITY, ENTITY_LINE)), (shown, rank_measures, rank_measures), lambda options, where, a=first, b=second: _same_lines(table.id, options, where, a, b), table, index, atoms, max_policy=1)
                grouped = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP))
                frames += self.condition_frames(grouped + counted + s(coordinate(SLOT_AGGREGATE, SUM)), (keys, measures), lambda options, where, a=first, b=second: _same_groups(table.id, options[0], where, (COUNT, None, a), (SUM, options[1], b)), table, index, atoms, max_policy=1)
                frames += self.condition_frames(grouped + s(coordinate(SLOT_AGGREGATE, SUM)), (keys, measures, measures), lambda options, where, a=first, b=second: _same_groups(table.id, options[0], where, (SUM, options[1], a), (SUM, options[2], b)), table, index, atoms, max_policy=1)
                frames += self.condition_frames(grouped + s(coordinate(SLOT_AGGREGATE, AVG)), (keys, plain, plain), lambda options, where, a=first, b=second: _same_groups(table.id, options[0], where, (AVG, options[1], a), (AVG, options[2], b)), table, index, atoms, max_policy=1)
        return frames

    def averages_groups(self, function: str) -> bool:
        """Whether the reading averages a figure over groups, their totals or their lines counted (``function``): the
        kinds call reads so (per:sum, per:count), or the reading holds an average and a column of groups ("than the
        average vendor"). For the kinds list."""
        return self.kinds and (self.kind(SLOT_PER, function) > 0 or self.s(coordinate(SLOT_AGGREGATE, AVG)) > 0 and bool(self.positive(SLOT_KEY)))

    def is_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], base: float, ways: dict[str, float]) -> list[_Frame]:
        """Is the top line's shown value, or the top group's key, a text the reading names on that column ("is the
        oldest one male?"), or how does a shown number compare with a stated one ("older than 30")?"""
        s = self.s
        head = base + s(coordinate(SLOT_QUANTIFIER, IS)) + s(coordinate(SLOT_FORM, RANK))
        prefix = f"{table.id}."
        texts = []
        for name in sorted(self.positive(SLOT_VALUE), key=lambda name: (round(-self.s(name), _ROUND), name)):
            body = name.split(":", 1)[1]
            if body.startswith(prefix):
                position, _, value = body[len(prefix):].partition("=")
                if 0 <= int(position) < len(table.columns) and _number_or_none(value) is None:
                    texts.append((int(position), value, name))
        texts = texts[:3]
        numbers = [(float(name.split(":", 1)[1]), name) for name in self.positive(SLOT_NUMBER)[:2]]
        rank_measures = self.measure_options(table, index, dates=True)
        frames: list[_Frame] = []
        # is the cell of the line the conditions keep a text the reading names ("did the hospital have a significantly
        # higher rate": its Comparison Results is that text): a lookup, read by no rank, so no rank's form or entity is
        # spent on it
        kept = base + s(coordinate(SLOT_QUANTIFIER, IS))
        for position, value, name in texts:
            column = Col(table.id, position)
            frames += self.condition_frames(kept + s(name) + s(coordinate(SLOT_SHOWN, column.name)), (), lambda options, where, c=column, v=value: _is_text(Show(table.id, (c,), where), v), table, index, atoms, min_conditions=1, max_policy=3)
        for direction in DIRECTIONS:
            turn = head + s(coordinate(SLOT_DIRECTION, direction))
            line = turn + s(coordinate(SLOT_ENTITY, ENTITY_LINE))
            group = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP)) + s(coordinate(SLOT_AGGREGATE, COUNT))
            for position, value, name in texts:
                column = Col(table.id, position)
                frames += self.condition_frames(line + s(name), (rank_measures,), lambda options, where, d=direction, c=column, v=value: _is_text(Rank(ENTITY_LINE, table.id, d, where, options[0], (c,)), v), table, index, atoms, rank=True, max_policy=2)
                frames += self.condition_frames(group + s(name), (), lambda options, where, d=direction, c=column, v=value: _is_text(Rank(ENTITY_GROUP, table.id, d, where, None, key=c, function=COUNT), v), table, index, atoms, rank=True, max_policy=2)
            for number, name in numbers:
                for position in index.number_columns:
                    column = Col(table.id, position)
                    for op in self.ops_of(number, list(ways)):
                        frames += self.condition_frames(line + s(name) + ways.get(op, 0.0) + s(coordinate(SLOT_SHOWN, column.name)), (rank_measures,), lambda options, where, d=direction, c=column, o=op, n=number: _is_number(Rank(ENTITY_LINE, table.id, d, where, options[0], (c,)), o, n), table, index, atoms, rank=True, max_policy=1)
        return frames

    def peer_options(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        key = (table.id, "peers")
        kept = self.slots.get(key)
        if kept is not None:
            return kept
        sets = list(index.peer_sets)
        for name in self.positive(SLOT_PEERS):
            owner, _, positions = name.split(":", 1)[1].partition("=")
            if owner == table.id:
                held = tuple(int(position) for position in positions.split(","))
                if held not in sets:
                    sets.append(held)
        options = [_Option(self.s(coordinate(SLOT_PEERS, table.id, peers_name(held))), held) for held in sets]
        order = sorted(range(len(options)), key=lambda at: (round(-options[at].score, _ROUND), options[at].payload not in index.stated_sets, sorted(table.column_rank[position] for position in options[at].payload)))
        self.slots[key] = [options[at] for at in order]
        return self.slots[key]

    def across_options(self, table: CatalogTable, index: TableIndex) -> list[_Option]:
        """The peer sets a figure is taken across (their sum line by line, their average, lowest or highest cell by
        cell): every set but a pair only its headers make, which a rank compares and a show reads side by side
        (TableIndex.header_pairs)."""
        return [option for option in self.peer_options(table, index) if option.payload not in index.header_pairs]

    def contrast_groups(self, table: CatalogTable, atoms: list[_Option]) -> list[tuple]:
        """Per column, two of its conditions to set against each other (two lines, or two sets of lines): a calc's a - b,
        a check's a against b. Each as (left options, right options), columns in the sheet's rank order. The two ends of a
        stretch of time the reading holds are two of them (stretch_ends), and so are the two sets three or more named
        values make (named_sides)."""
        sides = self.named_sides(table, atoms)
        atoms = self.without_choices(atoms)
        ends = self.stretch_ends(table, atoms)
        if ends or sides:
            atoms = sorted((*atoms, *ends, *sides), key=lambda option: (round(-option.score, _ROUND), _atom_order(table, option.payload)))
        by_column: dict[int, list[_Option]] = {}
        for option in self.per_column(atoms, self.policy.calc_values):
            by_column.setdefault(option.payload.group, []).append(option)
        return [(self.left_atoms(held, shared_only=True), self.without_shared(held)) for group, held in sorted(by_column.items(), key=lambda item: table.column_rank.get(item[0], item[0])) if len(held) >= 2]

    def sides(self, table: CatalogTable, index: TableIndex, held: list[_Option], other: list[_Option], op: str | None = None, sized: bool = False, cells: bool = False) -> _Sides:
        """The pairs of two lists of a column's conditions that can be the two sides of a calculation under ``op``, taken
        by its size or not, or of a comparison (no ``op``): sets of lines, or with ``cells`` one line's cell each (_apart)."""
        key = (id(held), id(other), op, sized, cells)
        slot = self.paired.get(key)
        if slot is None:     # it holds the two lists, so no later list takes the number of one of them
            asked = self.asked_late(table)
            slot = self.paired[key] = _Sides(held, other, lambda left, right: _apart(asked, table, index, left, right, op, sized, cells))
        return slot

    def shared_ways(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], held: list[_Option], other: list[_Option]) -> list[tuple]:
        """The conditions the two sides of a contrast share, on the late lists: one, two or three of them, each as (the
        left's options, the right's, the conditions' slot, the score of as many conditions stated). A table with one
        figure a line says what the figure is by several of its columns, and a question of two things names them all:
        "did Oxford beat Cambridge on the overall Times score in 2016" is two universities under one year and one
        criterion, and with one shared condition alone no list held it (db_university, 2026-12-25). Past one, only
        between two sides the reading itself names (names_side)."""
        ways = []
        for count in (1, 2, 3) if self.late else ():
            if count == 2:
                held, other = [option for option in held if self.names_side(index, option)], [option for option in other if self.names_side(index, option)]
            slot = self.condition_slot(table, index, self.without_choices(atoms), count, True)
            if held and other and not (isinstance(slot, _Conditions) and slot.groups < count):
                ways.append((held, other, slot, self.s(coordinate(SLOT_CONDITIONS, table.id, count + 2))))
        return ways

    def named_sides(self, table: CatalogTable, atoms: list[_Option]) -> list[_Option]:
        """The two sets that three or more named values of one column make where the question sets some of them against
        the others: the values it writes first and those it writes after them, parted at each place between two. "How much
        more was spent on Rent than on Office and Meals together" was answered with Office less Meals, and "how much more
        did Acme and Birch charge than Cole and Dorn" with what all four charged (made-up sheets, 2026-12-25). A side of
        one value is that value's own condition, which stands here already. None where the question writes one of the
        values nowhere, so no order of them is known. For the late lists."""
        out: dict[Condition, _Option] = {}
        for option in atoms if self.late else ():
            condition = option.payload.condition
            if not isinstance(condition, OneOf) or option.payload.run or len(condition.values) < 3:
                continue
            written = _as_written(condition.values, self.reading.question)
            for cut in range(1, len(written)):
                for side in (written[:cut], written[cut:]):
                    if len(side) >= 2:
                        atom = self.decoder.indexes[table.id].atom_of(OneOf(condition.column, tuple(value for value in condition.values if value in side)), option.payload.group)
                        out[atom.condition] = _Option(self.atom_score(atom), atom)
        return list(out.values())

    def stretch_ends(self, table: CatalogTable, atoms: list[_Option]) -> list[_Option]:
        """The day, or the month, a stretch of time the reading holds begins with and the one it ends with, each as a
        side of a contrast: "how far did the number in care fall between March 23 2021 and November 8 2026" asks for
        the figures of those two days, and the date questions read the stretch between them alone
        (closed.composed_period_scores), so the first day was set against every day between the two (the generated sweep,
        2026-12-25). Each scores half of the stretch, which the two of them state. The years a stretch of whole years
        runs between are periods the words read. For the late lists."""
        index = self.decoder.indexes[table.id]
        held = {option.payload.condition for option in atoms}
        out: list[_Option] = []
        for option in atoms if self.late else ():
            condition = option.payload.condition
            if not isinstance(condition, InPeriod) or condition.span.kind != P_RANGE or option.score <= 0:
                continue
            filtered = self.s(coordinate(SLOT_FILTER, condition.column.name))
            for ends in _span_ends(condition.span):
                sides = [InPeriod(condition.column, span) for span in ends]
                if all(index.mask(side) for side in sides):
                    out.extend(_Option(filtered + (option.score - filtered) / 2, index.atom_of(side, option.payload.group)) for side in sides if side not in held)
        return out

    def reads_set(self, table: CatalogTable, measure) -> bool:
        """Whether a measure may be one side of a calculation between two measures: any but a set of peers added across
        that the reading neither names nor adds. A sum across is offered wherever the reading holds a plus at any
        score, and every set of peers less one of them stood above the two things the question sets against each
        other: "by how much did it raise its resident mileage rate" was read as every rate of 2025 added across less
        the mileage rate, 2089 (the generated sweep, 2026-12-25)."""
        return not isinstance(measure, Across) or max(self.s(coordinate(SLOT_ROW_OP, ACROSS_OP)), self.s(coordinate(SLOT_PEERS, table.id, peers_name(tuple(column.position for column in measure.columns))))) > 0

    def calc_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], measures: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """Calc as a contrast: two sides differing in one slot. Spent only when the reading scores calc at all."""
        choices, atoms = atoms, self.without_choices(atoms)
        s = self.s
        form = s(coordinate(SLOT_FORM, CALC))
        if coordinate(SLOT_FORM, CALC) not in self.reading.scores:
            return []
        frames: list[_Frame] = []
        measures, plain = self.amounts(index, measures), self.amounts(index, plain)
        table_score = s(coordinate(SLOT_TABLE, table.id))
        base = form + table_score
        selectors = [self.condition_slot(table, index, atoms, count, True) for count in (1, 2, 3)]
        read_lines = [self.condition_slot(table, index, atoms, count, True, any_line=True) for count in (1, 2)]

        def conditions(count: int) -> float:
            return s(coordinate(SLOT_CONDITIONS, table.id, count))

        groups = self.contrast_groups(table, choices)
        worked = self.totalled_options(table)
        aggregate = s(coordinate(SLOT_AGGREGATE, SUM))
        shown_numbers = self.column_options(table, index.number_columns, SLOT_SHOWN)
        left_shown = self.left_columns(shown_numbers, SLOT_SHOWN)
        left_measures = self.left_columns([option for option in measures if self.reads_set(table, option.payload)], SLOT_MEASURE)
        for op, sized in _CALC_READINGS:
            head = base + s(coordinate(SLOT_CALC_OP, op)) + self.type_score(A_PERCENT if op == OVER else A_NUMBER) + (s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) if sized else 0.0)
            # one column, two lines or two sets of lines: the value differs
            for held, other in groups:
                contrasted, cells = self.sides(table, index, held, other, op, sized), self.sides(table, index, held, other, op, sized, cells=True)
                frames.append(_two_sided(head + aggregate + conditions(2), (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z)))
                frames.append(_two_sided(head + conditions(2), (shown_numbers,), cells, lambda options, o=op, z=sized: _contrast_show(table, options, o, z)))
                # of a figure no column holds, worked out on the lines of each ("how much bigger is the lounge than the
                # bedroom" of a sheet of lengths and widths)
                if worked:
                    frames.append(_two_sided(head + conditions(2), (worked,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z, _totalled(options[0]))))
                    frames.append(_two_sided(head + conditions(3), (worked,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z, _totalled(options[0])), shared=selectors[0]))
                frames.append(_two_sided(head + aggregate + conditions(3), (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z), shared=selectors[0]))
                # the two sets of lines by their averages, and counted ("the difference in average rating between
                # recommended and not recommended reviews", "how many more men than women", "the ratio of steel to wood
                # coasters"). Until 2026-12-23 a contrast read one cell or a total on each side: 17 of 18 differences and
                # 9 of 12 ratios a training sheet's own columns invite were wrong (the natural-question sweep).
                # Only between two sets the reading itself names (each side's condition scored above zero): beside the
                # one class a question names, every other class made a contrast, and a column's averages and counts by
                # each filled the list ("survival rate in third class" lost its share to third class over second).
                # And only under the operator the reading holds: every other operator's contrast of the same two sets
                # stood in the list of each question that counts two values. On the stock list too since 2026-12-24,
                # where two groups are no longer the cells of their first lines (_contrast_show)
                held, other = [option for option in held if self.names_side(index, option)], [option for option in other if self.names_side(index, option)]
                if not held or not other or s(coordinate(SLOT_CALC_OP, op)) <= 0:
                    continue
                contrasted = self.sides(table, index, held, other, op, sized)
                averaged, counted_lines = head + s(coordinate(SLOT_AGGREGATE, AVG)), head + s(coordinate(SLOT_AGGREGATE, COUNT))
                # two and three conditions both sides share ("by how much did South Beach raise its resident mileage
                # rate from the 2025 rates to the 2026 ones": the district and the kind of rate): with one, the two
                # kinds' rates were added on each side, 49 for 13 (the generated sweep, 2026-12-25)
                for _held, _other, both, stated in self.shared_ways(table, index, atoms, held, other)[1:]:
                    frames.append(_two_sided(head + aggregate + stated, (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z), shared=both))
                    if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                        frames.append(_two_sided(averaged + stated, (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z, AVG), shared=both))
                    frames.append(_two_sided(counted_lines + stated, (), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, (None, *options), o, z, COUNT), shared=both))
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:     # an average is read where the reading holds one
                    frames.append(_two_sided(averaged + conditions(2), (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z, AVG)))
                    frames.append(_two_sided(averaged + conditions(3), (plain,), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, options, o, z, AVG), shared=selectors[0]))
                frames.append(_two_sided(counted_lines + conditions(2), (), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, (None, *options), o, z, COUNT)))
                frames.append(_two_sided(counted_lines + conditions(3), (), contrasted, lambda options, o=op, z=sized: _contrast_agg(self.asked_late(table), table, index, (None, *options), o, z, COUNT), shared=selectors[0]))
            for count, chosen in enumerate(read_lines, 1):
                # one line, two columns
                frames.append(_Frame(head + conditions(count), (left_shown, shown_numbers, chosen), lambda options, o=op, z=sized: _columns_on_a_line(table, index, options, o, z)))
            # one set of lines, two measures
            frames.append(_Frame(head + aggregate + conditions(0), (left_measures, plain), lambda options, o=op, z=sized: _two_measures(table, options, o, z)))
            for count, chosen in enumerate(selectors, 1):
                frames.append(_Frame(head + aggregate + conditions(count), (left_measures, plain, chosen), lambda options, o=op, z=sized: _two_measures(table, options, o, z)))
        # a change as a share of where it started ("the percent change in reviews from 2020 to 2021", "by what percent
        # did sales grow from March to April"): what it came to less where it started, over where it started, only where
        # the kinds call reads it (change:share above zero), between two sets the reading itself names or two columns
        # of one line; the left of the reading's contrast is what it came to
        changed = self.kind(SLOT_CHANGE, CHANGE_SHARE)
        if changed > 0:
            head = base + changed + self.type_score(A_PERCENT)
            for held, other in groups:
                held, other = [option for option in held if self.names_side(index, option)], [option for option in other if self.names_side(index, option)]
                if not held or not other:
                    continue
                contrasted, cells = self.sides(table, index, held, other, MINUS), self.sides(table, index, held, other, MINUS, cells=True)
                for function in (SUM, AVG):
                    frames.append(_two_sided(head + s(coordinate(SLOT_AGGREGATE, function)) + conditions(2), (plain,), contrasted, lambda options, f=function: _change(_contrast_agg(self.asked_late(table), table, index, options, MINUS, False, f))))
                frames.append(_two_sided(head + s(coordinate(SLOT_AGGREGATE, COUNT)) + conditions(2), (), contrasted, lambda options: _change(_contrast_agg(self.asked_late(table), table, index, (None, *options), MINUS, False, COUNT))))
                # and over the lines both keep by what else is named ("by what percent did chair revenue in the North
                # change from 2023 to 2025"), as a difference takes them
                for _held, _other, both, stated in self.shared_ways(table, index, atoms, held, other):
                    for function in (SUM, AVG):
                        frames.append(_two_sided(head + s(coordinate(SLOT_AGGREGATE, function)) + stated, (plain,), contrasted, lambda options, f=function: _change(_contrast_agg(self.asked_late(table), table, index, options, MINUS, False, f)), shared=both))
                    frames.append(_two_sided(head + s(coordinate(SLOT_AGGREGATE, COUNT)) + stated, (), contrasted, lambda options: _change(_contrast_agg(self.asked_late(table), table, index, (None, *options), MINUS, False, COUNT)), shared=both))
                frames.append(_two_sided(head + conditions(2), (shown_numbers,), cells, lambda options: _change(_contrast_show(table, options, MINUS))))
            for count, chosen in enumerate(read_lines, 1):
                frames.append(_Frame(head + conditions(count), (left_shown, shown_numbers, chosen), lambda options: _change(_columns_on_a_line(table, index, options, MINUS))))
            # or of the two columns' totals, over every line or the lines kept ("by what percent did sales in the Leeds
            # branches change from 2024 to 2025"), which a difference of two columns reads (_two_measures)
            for function in (SUM, AVG) if self.late else ():
                figured = head + s(coordinate(SLOT_AGGREGATE, function))
                frames.append(_Frame(figured + conditions(0), (left_measures, plain), lambda options, f=function: _change(_two_measures(table, options, MINUS, function=f))))
                for count, chosen in enumerate(selectors, 1):
                    frames.append(_Frame(figured + conditions(count), (left_measures, plain, chosen), lambda options, f=function: _change(_two_measures(table, options, MINUS, function=f))))
            # and one line, or a group's average, from a figure of all the lines ("how many percent above the average
            # salary does Gita earn" was answered by Gita's share of every salary added; made-up sheets, 2026-12-25)
            for function in CELL_AGGREGATES:
                if s(coordinate(SLOT_AGGREGATE, function)) > 0:
                    for count, chosen in enumerate(selectors[:2], 1):
                        for part in range(count):
                            frames.append(_Frame(head + s(coordinate(SLOT_AGGREGATE, function)) + conditions(count), (plain, chosen),
                                                 lambda options, f=function, at=part: _change(_against_all(table, index, options, f, at, lambda one, whole: Calc(one, MINUS, whole)))))
        # the share one of a cell's figures is of them all, over the kept lines' totals ("what percentage of its games did
        # the 1961 team win", of "97-43"): only where the figures call reads such a share
        shares = [_Option(score, (part, whole)) for part, whole, score in self.shares_joined(table)]
        if shares:
            head = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT)
            frames.append(_Frame(head + conditions(0), (shares,), lambda options: _total_share(table, options)))
            for count, chosen in enumerate(selectors, 1):
                frames.append(_Frame(head + conditions(count), (shares, chosen), lambda options: _total_share(table, options)))
        # one line, or a group's average, against a figure of all the lines, or of a wider group's ("how much above the
        # average salary is Gita paid", "what percent of the average does Finn earn", "how much more do engineers make than
        # the average employee"): each was answered with its one side, or with a share of every salary added (made-up
        # sheets, 2026-12-25: none of five right). Only under the figure and the operator the reading holds
        for op, function in product((MINUS, OVER), CELL_AGGREGATES) if self.late else ():
            if s(coordinate(SLOT_CALC_OP, op)) <= 0 or s(coordinate(SLOT_AGGREGATE, function)) <= 0:
                continue
            head = base + s(coordinate(SLOT_CALC_OP, op)) + self.type_score(A_PERCENT if op == OVER else A_NUMBER) + s(coordinate(SLOT_AGGREGATE, function))
            for count, chosen in enumerate(selectors[:2], 1):
                for part in range(count):
                    frames.append(_Frame(head + conditions(count), (plain, chosen), lambda options, o=op, f=function, at=part: _against_all(table, index, options, f, at, lambda one, whole: Calc(one, o, whole))))
                    if op == MINUS:      # "how much less than the average does Lars earn"
                        frames.append(_Frame(head + conditions(count), (plain, chosen), lambda options, f=function, at=part: _against_all(table, index, options, f, at, lambda one, whole: Calc(whole, MINUS, one))))
        # one group's total, or its lines counted, against the average group's ("how much more did Acme charge than the
        # average vendor" was Acme's total less another vendor's; made-up sheets, 2026-12-25: none of four right), only
        # where the reading averages over groups
        for function, figures in ((SUM, (plain,)), (COUNT, ())):
            head = base + s(coordinate(SLOT_CALC_OP, MINUS)) + self.type_score(A_NUMBER) + s(coordinate(SLOT_AGGREGATE, function))
            for count, chosen in enumerate(selectors[:2], 1) if self.averages_groups(function) else ():
                for part in range(count):
                    for lacks in (False, True):     # and what the group lacks of it ("how much less than the average vendor")
                        frames.append(_Frame(head + conditions(count), (*figures, chosen), lambda options, f=function, at=part, t=lacks: _against_average_group(table, index, f, options, at, lambda one, average: Calc(average, MINUS, one) if t else Calc(one, MINUS, average))))
        # one measure's spread, its highest less its lowest over the kept lines ("how long have they been playing", "the
        # difference between the highest and the lowest average"): a contrast of two aggregates of one column
        spread = base + s(coordinate(SLOT_CALC_OP, MINUS)) + self.type_score(A_NUMBER) + s(coordinate(SLOT_AGGREGATE, MAX)) + s(coordinate(SLOT_AGGREGATE, MIN))
        frames.append(_Frame(spread + conditions(0), (plain,), lambda options: _spread(table, options)))
        frames.append(_Frame(spread + conditions(1), (plain, selectors[0]), lambda options: _spread(table, options)))
        # and any two of its highest, its average and its lowest, less or over, on the late lists: "how far above the
        # average is the largest purchase" and "how many times bigger is the largest amount than the smallest" were
        # answered with the highest less the lowest (made-up sheets, 2026-12-25). The two figures the reading holds the
        # likeliest, whatever each scores (a question of two names neither as its figure), under the operator it holds
        likeliest = sorted(AGGREGATES, key=lambda function: round(-s(coordinate(SLOT_AGGREGATE, function)), _ROUND))[:2]
        for op in (MINUS, OVER) if self.late and set(likeliest) <= set(CELL_AGGREGATES) else ():
            if s(coordinate(SLOT_CALC_OP, op)) <= 0:
                continue
            high, low = sorted(likeliest, key=(MAX, AVG, MIN).index)
            head = base + s(coordinate(SLOT_CALC_OP, op)) + self.type_score(A_PERCENT if op == OVER else A_NUMBER) + s(coordinate(SLOT_AGGREGATE, high)) + s(coordinate(SLOT_AGGREGATE, low))
            frames.append(_Frame(head + conditions(0), (plain,), lambda options, o=op, a=high, b=low: _spread(table, options, a, o, b)))
            frames.append(_Frame(head + conditions(1), (plain, selectors[0]), lambda options, o=op, a=high, b=low: _spread(table, options, a, o, b)))
        # the days a date column's days span, its latest day less its earliest ("how many days are there between the
        # earliest and the latest order"): the same contrast of one column's two ends, of its days (language.day_spread);
        # only where the kinds call reads it (extent:days above zero)
        spanned = self.kind(SLOT_EXTENT, EXTENT_DAYS)
        days = [_Option(s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position))) for position in index.date_columns] if spanned > 0 else []
        if days:
            frames.append(_Frame(spread + spanned + conditions(0), (days,), lambda options: _spread(table, options)))
            frames.append(_Frame(spread + spanned + conditions(1), (days, selectors[0]), lambda options: _spread(table, options)))
        # the days from one line's date to another's ("how many days after the Michigan race is the one at Bristol"), only
        # where the clock call reads two rows' dates (apart:rows above zero), between two lines the reading itself names
        apart = self.kind(SLOT_APART, APART_ROWS)
        days = [_Option(s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position))) for position in index.date_columns] if apart > 0 else []
        for held, other in groups if days else ():
            held, other = [option for option in held if self.names_side(index, option)], [option for option in other if self.names_side(index, option)]
            if held and other:
                head = base + apart + s(coordinate(SLOT_CALC_OP, MINUS)) + self.type_score(A_NUMBER)
                frames.append(_Frame(head + conditions(2), (days, held, other), lambda options: _rows_apart(table, index, options)))
                frames.append(_Frame(head + conditions(3), (days, held, other, selectors[0]), lambda options: _rows_apart(table, index, options)))
        # a share: part over whole, and a over a plus b on one line
        share = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT) + conditions(1)
        # on the late lists a share is of the lines of several named values too: "what share of all spending was on Office
        # and Travel" was answered with Office over Travel, 1.68 for 0.69 (made-up sheets, 2026-12-25)
        kept = [self.condition_slot(table, index, choices, count, True, choices=True) for count in (1, 2, 3)] if self.late else selectors
        parts = kept[0]
        if self.positive(SLOT_CALC_LEFT):
            parts = sorted((_Option(option.score + sum(self.s(coordinate(SLOT_CALC_LEFT, name)) for name in option.payload[0].names), option.payload) for option in parts), key=lambda option: round(-option.score, _ROUND))
        frames.append(_Frame(share + aggregate, (plain, parts), lambda options: _part_of_whole(table, options)))
        # the share of lines a condition keeps: "what percentage of orders are from Lyon" counts lines on both sides
        frames.append(_Frame(share + s(coordinate(SLOT_AGGREGATE, COUNT)), (parts,), lambda options: _part_of_whole(table, (None, *options), COUNT)))
        # the share of a group's lines a further condition keeps: "what percentage of first class passengers survived"
        # counts the lines both conditions keep over the lines the group's keeps, either condition naming the group.
        # Until 2026-12-22 a count share's whole was every line: that question read first class over all passengers. And
        # of a group's total, since 2026-12-25: "what share of Travel spending came from Acme" was answered with
        # Travel's share of all the spending (made-up sheets). The group is kept by one condition or by two ("of Acme's
        # spending in March, what share was Travel").
        within = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT)
        for count, chosen in enumerate(kept[1:], 2) if self.late else ():
            for part in range(count):
                frames.append(_Frame(within + conditions(count) + s(coordinate(SLOT_AGGREGATE, COUNT)), (chosen,), lambda options, at=part: _part_of_whole(table, (None, *options), COUNT, at)))
                frames.append(_Frame(within + conditions(count) + aggregate, (plain, chosen), lambda options, at=part: _part_of_whole(table, options, SUM, at)))
        if not self.late:
            frames.append(_Frame(share + s(coordinate(SLOT_CALC_OP, PLUS)), (left_shown, shown_numbers, read_lines[0]), lambda options: _share_on_a_line(table, options)))
        # one figure over it and another together, over the kept lines: "what percentage of its games did the 1961 team
        # win" is 97 of the 97 and 43 its record 97-43 writes, where every list held one over the other, 2.26 for 0.69
        # (the generated sweep, 2026-12-25), and one line's own share, which costs an addition the question does not state
        together = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT) + aggregate
        wholes = self.whole_options(table, index, plain) if self.late else []
        for count, chosen in ((0, None), *enumerate(selectors[:2], 1)) if wholes else ():
            frames.append(_Frame(together + conditions(count), (wholes, *((chosen,) if chosen is not None else ())), lambda options: _share_together(table, options)))
        return frames

    def whole_options(self, table: CatalogTable, index: TableIndex, plain: list[_Option]) -> list[_Option]:
        """(a column of figures, it and others together) for a share's two sides: a figure a cell writes beside others
        over all the cell writes, which set together are one thing (10 of the 17 games of a record of 10-6-1), and one of
        two columns over the two of them ("what percentage of its games did Harbor win" of columns W and L), among the
        likeliest PAIR_COLUMNS, at the score of the addition the question leaves unsaid."""
        left = {option.payload: option.score for option in self.left_columns(plain, SLOT_MEASURE)}
        cells = [tuple(Col(table.id, position) for position in held) for held in index.cell_figures.values()]
        out = [_Option(left[one], (one, Across(held) if len(held) > 2 else RowArithmetic(one, PLUS, held[held[0] == one]))) for held in cells for one in held if one in left]
        added = self.s(coordinate(SLOT_ROW_OP, PLUS))
        out.extend(_Option(left[one.payload] + other.score + added, (one.payload, RowArithmetic(one.payload, PLUS, other.payload))) for one, other in permutations(plain[:PAIR_COLUMNS], 2)
                   if not index.one_money((one.payload.position, other.payload.position)) and not any({one.payload, other.payload} <= set(held) for held in cells))
        return sorted(out, key=lambda option: (round(-option.score, _ROUND), option.payload[0].position, measure_columns(option.payload[1])[-1].position))

    def cross_table_frames(self) -> list[_Frame]:
        """Two tables: two blocks of one tab or two tabs, the same line in each. Only for tables the reading itself names.
        Its two conditions may not both use up one number the question states once (_spent_twice): the frame adds both
        sides' scores, and one bound read on each table outranked the count the question asked and filled the list
        (fresh dev FD-0110, FD-0428, 2026-12-23, once a compared number carried its own coordinate)."""
        s = self.s
        form = s(coordinate(SLOT_FORM, CALC))
        named = [table for table in self.decoder.catalog.tables if self.reading.score(coordinate(SLOT_TABLE, table.id)) > 0]
        if len(named) < 2:
            return []
        frames = self.checks_apart(named) if self.kinds else []
        if coordinate(SLOT_FORM, CALC) not in self.reading.scores:
            return frames
        for first in named:
            for second in named:
                if first.id == second.id:
                    continue
                a_columns = self.column_options(first, self.decoder.indexes[first.id].number_columns, SLOT_SHOWN)
                b_columns = self.column_options(second, self.decoder.indexes[second.id].number_columns, SLOT_SHOWN)
                a_atoms = self.per_column(self.atoms_of(first, self.decoder.indexes[first.id]), self.policy.rank_values)
                b_atoms = self.per_column(self.atoms_of(second, self.decoder.indexes[second.id]), self.policy.rank_values)
                base = form + s(coordinate(SLOT_TABLE, first.id)) + s(coordinate(SLOT_TABLE, second.id))
                for op, sized in _CALC_READINGS:
                    if sized and first.id > second.id:
                        continue
                    frames.append(_Frame(base + s(coordinate(SLOT_CALC_OP, op)) + (s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) if sized else 0.0), (a_columns, a_atoms, b_columns, b_atoms),
                                         lambda options, a=first, b=second, o=op, z=sized: None if self.late and _spent_twice((options[1], options[3])) else Calc(Show(a.id, (options[0],), (options[1].condition,)), o, Show(b.id, (options[2],), (options[3].condition,)), magnitude=z)))
                frames += self.figures_apart(first, second, base) if self.kinds else []
        return frames

    def checks_apart(self, named: Sequence[CatalogTable]) -> list[_Frame]:
        """A yes or no between a figure of one table and one of another: a line's cell of each, or a figure of the lines of
        each over all of them or over those one condition both hold keeps (shared_conditions). "Did San Diego County get
        more VA money than the whole state of Nevada", the county on its state's tab and the state on the states' own, was
        answered with the difference of the two: only a calculation set two tables' figures against each other (the
        generated sweep, 2026-12-26). For the kinds list alone."""
        if coordinate(SLOT_FORM, CHECK) not in self.reading.scores:
            return []
        s = self.s
        versus = s(coordinate(SLOT_FORM, CHECK)) + self.type_score(A_YES_NO) + s(coordinate(SLOT_QUANTIFIER, VERSUS))
        ways = self.check_ways()
        frames: list[_Frame] = []
        for first, second in permutations(named, 2):
            base = versus + s(coordinate(SLOT_TABLE, first.id)) + s(coordinate(SLOT_TABLE, second.id))
            sides = []
            for table in (first, second):
                index = self.decoder.indexes[table.id]
                sides += [self.column_options(table, index.number_columns, SLOT_SHOWN), self.per_column(self.atoms_of(table, index), self.policy.rank_values)]
            measures = [[option for option in self.measure_options(table, self.decoder.indexes[table.id]) if option.score > 0][:FIGURES_APART_MOST] for table in (first, second)]
            shared = self.shared_conditions(first, second)
            for op, way in ways.items():
                frames.append(_Frame(base + way, tuple(sides), lambda options, a=first, b=second, o=op: None if _spent_twice((options[1], options[3])) else Check(
                    VERSUS, Show(a.id, (options[0],), (options[1].condition,)), op=o, right=Show(b.id, (options[2],), (options[3].condition,)))))
                for function in (SUM, AVG, COUNT):
                    read = s(coordinate(SLOT_AGGREGATE, function))
                    slots = () if function == COUNT else tuple(measures)
                    if read <= 0 or not all(slots):
                        continue
                    build = lambda options, held=(None, None), a=first, b=second, o=op, f=function: Check(     # noqa: E731
                        VERSUS, Agg(f, options[0] if f != COUNT else None, a.id, held[:1] if held[0] is not None else ()), op=o,
                        right=Agg(f, options[1] if f != COUNT else None, b.id, held[1:] if held[1] is not None else ()))
                    frames.append(_Frame(base + way + read + s(coordinate(SLOT_CONDITIONS, first.id, 0)), slots, build))
                    if shared:
                        frames.append(_Frame(base + way + read + s(coordinate(SLOT_CONDITIONS, first.id, 1)), (*slots, shared), lambda options, b=build: b(options[:-1], options[-1])))
        return frames

    def figures_apart(self, first: CatalogTable, second: CatalogTable, base: float) -> list[_Frame]:
        """A figure of one table's lines against the same figure of another's, over every line of each or over those one
        condition both tables hold keeps (shared_conditions): "everything they ever ordered less everything they have
        paid" is the total of the order lines' quantity x price of a customer less the total of that customer's
        payments, 41,623.44, and was answered with two totals of the order lines, 154,018.36 (the generated sweep over
        linked tabs, 2026-12-25): a contrast's two figures stood on one table. Of the operators and the figures the
        reading holds and the measures it names, for the kinds list alone."""
        s = self.s
        measures = [[option for option in self.measure_options(table, self.decoder.indexes[table.id]) if option.score > 0][:FIGURES_APART_MOST] for table in (first, second)]
        left = [_Option(option.score + sum(s(coordinate(SLOT_CALC_LEFT, name)) for name in measure_coordinates(option.payload) if slot_of(name) not in KIND_SLOTS), option.payload) for option in measures[0]]
        shared = self.shared_conditions(first, second)
        frames = []
        for op in CALC_OPS:
            if s(coordinate(SLOT_CALC_OP, op)) <= 0 or op == PLUS and first.id > second.id:
                continue
            for function in (SUM, AVG, COUNT):
                read = s(coordinate(SLOT_AGGREGATE, function))
                slots = () if function == COUNT else (left, measures[1])
                if read <= 0 or not all(slots):
                    continue
                head = base + s(coordinate(SLOT_CALC_OP, op)) + read + self.type_score(A_PERCENT if op == OVER else A_NUMBER)
                build = lambda options, held=(None, None), o=op, f=function: Calc(     # noqa: E731
                    Agg(f, options[0] if f != COUNT else None, first.id, held[:1] if held[0] is not None else ()), o,
                    Agg(f, options[1] if f != COUNT else None, second.id, held[1:] if held[1] is not None else ()))
                frames.append(_Frame(head + s(coordinate(SLOT_CONDITIONS, first.id, 0)), slots, build))
                if shared:
                    frames.append(_Frame(head + s(coordinate(SLOT_CONDITIONS, first.id, 1)), (*slots, shared), lambda options, b=build: b(options[:-1], options[-1])))
        return frames

    def shared_conditions(self, first: CatalogTable, second: CatalogTable) -> list[_Option]:
        """The conditions the lines of two tables can both be kept by, best first: one value, part or period of one
        column, which each of them holds, its own or a copy a key puts there (Catalog.identities): the orders and the
        payments of one customer, whose name stands on the customers alone."""
        identities = self.decoder.catalog.identities

        def by_root(table: CatalogTable) -> dict[tuple, _Option]:
            held: dict[tuple, _Option] = {}
            for option in self.atoms_of(table, self.decoder.indexes[table.id]):
                column = getattr(option.payload.condition, "column", None)
                if isinstance(column, Col) and column.position >= 0:
                    at = (column.table, column.position)
                    held.setdefault((identities.get(at, at), *same_but_column(option.payload.condition)), option)
            return held

        ours, theirs = by_root(first), by_root(second)
        both = [_Option(option.score + theirs[key].score, (option.payload.condition, theirs[key].payload.condition)) for key, option in ours.items() if key in theirs]
        return sorted(both, key=lambda option: round(-option.score, _ROUND))[:self.policy.rank_values]


def _as_written(values: Sequence[str] | Sequence[float], question: str) -> tuple:
    """Values in the order a question writes them, each where it first writes a word of it that none of the others holds;
    nothing where it writes one of them nowhere."""
    words = words_of(question)
    held = {value: {*words_of(number_text(value) if isinstance(value, float) else value)} for value in values}
    places = {}
    for value in values:
        own = held[value].difference(*(held[other] for other in values if other != value))
        places[value] = next((at for at, word in enumerate(words) if word in own), None)
    return tuple(sorted(values, key=places.get)) if None not in places.values() else ()


def _written_out(value: str, question: str) -> bool:
    """Whether a question writes both numbers of a bin ("30-34"), and neither of them again: it names the bin, and has
    no number left for a run that begins or ends there ("the 30 to 34 group", against "30 or older" and "of those 50 or
    older, how many are 50 to 54"). A run is scored as the value it is read from, so the bin and its own runs filled
    the list: "what percent of the overall cancer rate among women 50 to 54 is breast cancer" was answered 1.0, that
    bin over the bins from it on, and the two rates it sets against each other were not listed (the generated sweep,
    2026-12-25)."""
    held = Counter(digits_stated(value))
    written = Counter(digits_stated(question))
    return len(held) > 1 and all(written[number] == times for number, times in held.items())


def _stated_as(atom: Atom, stated: Mapping[float, float]) -> Atom:
    """A condition scored by the numbers the question states, where it holds others: {a number it holds: the one stated}."""
    names = {coordinate(SLOT_NUMBER, number_text(held)): coordinate(SLOT_NUMBER, number_text(number)) for held, number in stated.items()}
    return Atom(atom.condition, atom.group, tuple(names.get(name, name) for name in atom.names))


def _in_seconds(numbers: Sequence[float], table: CatalogTable, position: int) -> list[float]:
    """A stated number as a column of times counts it: the times are read in seconds ("3:36" is 216), so "below 5
    minutes" is below 300; a number of hours too, where the times run past an hour. None for any other column."""
    if position not in table.durations:
        return []
    longest = max((number for number in table.numbers[position] if number is not None), default=0.0)
    scales = (60.0, 3600.0) if longest >= 3600 else (60.0,)
    return [number * scale for scale in scales for number in numbers]


def _number_or_none(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _occurring(index: TableIndex, table: CatalogTable, atoms: Sequence[Atom], any_line: bool = False) -> bool:
    """Conditions on distinct columns that sit together on at least one line: a data line, unless the conditions
    address printed lines (language.addresses_printed, as execution reads them: a printed line's label, or the lines
    directly under a band) or the form reads any line, as a show does. The census regions directly under their band
    are printed over their divisions: checked against the data lines alone, "the top two census regions" was never
    listed (fresh dev FD-0380, 2026-12-05)."""
    if len({atom.group for atom in atoms}) != len(atoms):
        return False
    mask = table.all_mask if any_line else table.lines_read(tuple(atom.condition for atom in atoms))
    for atom in atoms:
        mask &= index.mask(atom.condition)
        if not mask:
            return False
    return True


def _kept_mask(index: TableIndex, table: CatalogTable, atoms: Sequence[Atom]) -> int:
    mask = table.all_mask
    for atom in atoms:
        mask &= index.mask(atom.condition)
    return mask


def _keeps_lines(index: TableIndex, table: CatalogTable, atoms: Sequence[Atom]) -> bool:
    return bool(_kept_mask(index, table, atoms))


def _stated_thing(atom: Atom) -> bool:
    """A condition of one cell against something the question states: a value or a part of a text, a number, a period, a blank."""
    return isinstance(atom.condition, (Equals, Compare, Contains, Between, InPeriod, IsBlank)) and any(name.split(":", 1)[0] in (SLOT_VALUE, SLOT_CONTAINS, SLOT_NUMBER, SLOT_PERIOD, SLOT_BLANK) for name in atom.names)


def _broad_thing(atom: Atom) -> bool:
    """A condition of a cell against several stated things, against all but one or some, or against another column's cell."""
    return isinstance(atom.condition, (OneOf, NotEquals, InPeriods, CompareColumns))


def _numbers_of(atom: Atom, sizes: Mapping[str, str]) -> frozenset[float]:
    """The numbers a condition takes from the question: one it compares with, at the size the question writes it
    (_sizes_of), or a value of its column written so."""
    out = set()
    for name in atom.names:
        slot, _, rest = sizes.get(name, name).partition(":")
        text = rest if slot == SLOT_NUMBER else rest.partition("=")[2] if slot == SLOT_VALUE else ""
        number = _number_or_none(text) if text else None
        if number is not None:
            out.add(number)
    return frozenset(out)


def _leaves_a_number(atoms: Sequence[Atom], numbers: frozenset[float], sizes: Mapping[str, str]) -> bool:
    """A set that takes one stated number twice and leaves another the question states: "how many passengers in class 3
    paid more than 100" is no count of class 3 above a fare of 3. A number and its percent (0.1 and 10) are one."""
    if len(numbers) < 2:
        return False
    taken = [_numbers_of(atom, sizes) for atom in atoms]
    used = frozenset().union(*taken)
    if not any(first & second and any(name.startswith(_NUMBER) for atom in (atoms[at], atoms[beyond]) for name in atom.names)
               for at, first in enumerate(taken) for beyond, second in enumerate(taken) if at < beyond):
        return False
    return any(number not in used and hundredth(number) not in used and all(number != hundredth(held) for held in used) for number in numbers)


def _same(number: float, other: float) -> bool:
    return abs(number - other) <= 1e-9 * max(1.0, abs(number))


def _plain(number: float) -> float:
    """A stated number divided by a unit, without the last bits the division leaves."""
    return float(f"{number:.12g}")


def _sizes_of(numbers: Collection[float], question: str, made: Iterable[tuple[float, float]] | None = None) -> dict[float, float]:
    """{a number: the number it is another size of}, of the numbers a reading holds: "$60 billion" is read as 60, as
    60,000 on a table of millions and as 60,000,000,000, and "60%" as 60 and 0.6. One stated number fills one condition
    at one size: "over $60 billion" kept the lines whose balance is below -60,000 and whose exports are above 60 (the
    generated sweep, 2026-12-25). The one the question writes in digits, else the smallest. A late reading says which
    number it made each size of (``made``: (a size, the number), closed.magnitude_scores), and a share stands beside its
    hundredth: "between 1 lakh and 10 lakh" is 100,000 and 1,000,000, and was "between 10 and 1000000", every number a
    whole power of ten from another being its size (2026-12-26)."""
    written, of = set(digits_stated(question)), {}
    for size, number in made or ():     # the number written in digits before one said in a word
        if size not in written and (size not in of or number in written and of[size] not in written):
            of[size] = number

    def one(number: float, other: float) -> bool:
        if made is not None:
            return of.get(number, number) == of.get(other, other) or _same(number, hundredth(other)) or _same(other, hundredth(number))
        power = math.log10(abs(other / number)) if number and other else 0.0
        return abs(power) > 1.5 and abs(power - round(power)) < 1e-9
    out = {}
    for number in numbers:
        same = [other for other in numbers if other == number or one(number, other)]
        first = min((other for other in same if other in written), key=abs, default=min(same, key=abs))
        if number not in written and first != number:
            out[number] = first
    return out


@dataclass(frozen=True)
class _Asked:
    """Which columns of a table a question asks conditions of: those whose filter the reading scores above zero, where
    two or more are (``columns``); of those, the ones it names, writing a word of the header (``named``)."""
    columns: frozenset[int] = frozenset()
    named: frozenset[int] = frozenset()
    question: str = ""
    sizes: Mapping[str, str] = field(default_factory=dict)     # the numbers read at another size than written (_sizes_of)

    def times(self, stated: str) -> int:
        """How often the question writes one stated thing: a part of a text, or a number."""
        if stated.startswith(f"{SLOT_CONTAINS}="):
            text = stated.split("=", 1)[1].rpartition("=")[0]     # its anchor follows it (_stated)
            return len(re.findall(rf"(?<!\w){re.escape(text)}(?!\w)", fold(self.question)))
        return times_stated(self.question, float(stated.split(":", 1)[1])) if stated.startswith(_NUMBER) else 0


def _asked_of_each(shared: frozenset[str], groups: Collection[int], asked: _Asked, late: bool) -> bool:
    """One thing the question states, spent on two columns: it asks a condition of each, and names each ("leeds in both
    the pickup and the dropoff address", "both social support and freedom above 0.9", "no bmi and no age"), or writes
    the thing once for each ("from york to york"). A question that does neither means one of the columns: "data
    scientists" stands in a job title and in a segment (Professionals), and both kept answered 5.25 for 5.92. One "other
    than" may be said of each column's own value ("neither in Sales nor in Austin", "both a cable network and a radio
    station" of a sheet that writes "None"), on the late lists, where either column asked of may take it alone too."""
    things = [name for name in shared if not name.startswith(_COMPARISON)]
    if not things:     # one comparison word of two different numbers is lent, or read once (_lent)
        return late and shared == {_OTHER_THAN} and set(groups) <= asked.columns
    if not set(groups) <= asked.columns or not (late or all(name.startswith(f"{SLOT_CONTAINS}=") for name in things)):
        return False
    return set(groups) <= asked.named or all(asked.times(name) >= len(groups) for name in things)


def _said_twice(first: Atom, second: Atom, asked: _Asked) -> bool:
    """Whether two conditions, each on a column of its own, read twice what the question says once:

    a stretch of time and a wider one it lies in, where the question writes the wider as part of the other alone
    (_written_apart): "how many root beers did we sell in September 2015" kept the bottles bought in September 2015 whose
    sale falls in 2015, 377 for 886, or in its third quarter, 209. "Placed in 2015 and shipped in September" says both,
    and a year written twice is written for each.
    a value and a part of its own words, unless the question asks of both columns (_asked_of_each): "how many campuses does
    American Preparatory Academy run" kept that district's schools whose own name holds those words too, 6 for 7.
    the line a text names, and that very text left out: "incidents with an administration of justice offence" read the
    other line whose label begins so, 67.8 for 10.6 (all three: the generated sweep, 2026-12-25).
    one word of comparison, of two pairs of a line's columns: a number beside a pair may share its word (_lent), a second
    pair may not."""
    a, b = first.condition, second.condition
    if isinstance(a, CompareColumns) and isinstance(b, CompareColumns) and a.op == b.op != NE and a.dated is None and b.dated is None:
        return True
    spans = _period_kept(a), _period_kept(b)
    if None not in spans:
        for wide, narrow in (spans, spans[::-1]):
            if wide != narrow and wide.start <= narrow.start and (narrow.end or narrow.start) <= (wide.end or wide.start):
                return not _written_apart(asked.question, wide)
    for one, other in ((a, b), (b, a)):
        if isinstance(one, Equals) and isinstance(one.value, str) and isinstance(other, Contains) and not other.negated:
            value, part = fold(one.value), fold(other.text)
            shorter, longer = sorted((value, part), key=len)
            if f" {' '.join(words_of(shorter))} " in f" {' '.join(words_of(longer))} ":
                return not _asked_of_each(frozenset((f"{SLOT_CONTAINS}={shorter}={ANYWHERE}",)), (first.group, second.group), asked, True)
        if isinstance(one, NotEquals) and isinstance(other, OnLine) and fold(str(one.value)) == fold(other.text):
            return True
    return False


def _turned_dates(pair: Sequence[Atom]) -> tuple[Condition, Condition] | None:
    """Two stretches of time held on two date columns, each on the other's; None of any other two conditions. The reading says
    which columns and which stretches a question states, and not which stretch is said of which."""
    first, second = (atom.condition for atom in pair)
    if not (isinstance(first, InPeriod) and isinstance(second, InPeriod)) or first.span == second.span:
        return None
    return replace(first, span=second.span), replace(second, span=first.span)


def _period_kept(condition: Condition) -> PeriodSpan | None:
    """The dated stretch a condition keeps a column's days in; None of any other condition, a month of any year and the days
    of the week among them."""
    held = condition.first if isinstance(condition, Either) else condition
    return held.span if isinstance(held, InPeriod) and held.span.start is not None else None


# what stands before the year of a shorter stretch of time: its month, with or without a day, its quarter, or its month's or day's digits
_BEFORE_ITS_YEAR = rf"(?:(?:{'|'.join(MONTHS)})\.?(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?,?\s+(?:of\s+)?|(?:{'|'.join(QUARTERS)}|quarter)\s+(?:of\s+)?|\d{{1,2}}[/.-])"


def _written_apart(question: str, wide: PeriodSpan) -> bool:
    """Whether a question writes a stretch of time that a shorter one it states lies in, and not only within that one: a year
    elsewhere than in its month's ("September 2015", "Sept 3rd, 2015"), its quarter's ("Q3 of 2015") or a day's digits
    ("3/9/2015", "2015-09-03"), a quarter at all, a month more than once. Any other stretch is taken as written."""
    said, words = question.casefold(), words_of(question)
    if wide.kind == P_YEAR:
        year = wide.start[:4]
        within = re.findall(rf"{_BEFORE_ITS_YEAR}{year}(?!\w)|(?<!\w){year}[/.-]\d{{1,2}}(?!\d)", said)
        return len(re.findall(rf"(?<!\d){year}(?!\d)", said)) > len(within)
    if wide.kind == P_QUARTER:
        return any(word in QUARTERS or word.startswith("quarter") for word in words)
    if wide.kind == P_MONTH:
        return sum(MONTHS.get(word) == int(wide.start[5:7]) for word in words) > 1
    return True


def _spent_twice(atoms: Sequence[Atom], asked: _Asked = _Asked()) -> bool:
    """Two of a contrast's conditions use up one thing the question states once (a number, a comparison word): the
    rule a set of conditions keeps (_Conditions._fits), over a contrast's two sides and what they share, with no word
    lent. A frame adds its slots' scores, so two conditions of one stated bound scored it twice and outranked the count
    the question asked ("how many have glucose of at least 100 but under 126", 2026-12-23)."""
    return any((shared := _stated(first, asked) & _stated(second, asked)) and not (first.group != second.group and _asked_of_each(shared, (first.group, second.group), asked, True))
               or first.group != second.group and _said_twice(first, second, asked)
               for at, first in enumerate(atoms) for second in atoms[at + 1:])


def _totalled(measure) -> str:
    """The function that says what a worked-out figure comes to over several lines: the lines' figures added, or of one
    figure over another the total of the one over the total of the other."""
    return RATIO if one_over_another(measure) else SUM


def _apart(asked, table, index, left, right, op=None, sized=False, cells=False) -> bool:
    """Whether two conditions of one column can be the two sides of a calculation under ``op``, or of a comparison (no
    ``op``), whatever figure of theirs it takes and whatever else both keep: two, that use up nothing the question
    states once (_spent_twice) and are not one read twice (_one_and_wider); of a sum, or of a difference by its size, in
    one order; each one line's cell with ``cells``, and no group's (_a_group)."""
    if left is right or (op == PLUS or sized) and repr(left.condition) > repr(right.condition) or asked is not None and _spent_twice((left, right), asked):
        return False
    if cells and any(_a_group(index, table, side) for side in (left, right)) or _one_and_wider(index, left, right, op):
        return False
    if cells or op is None:
        return True
    # two sets of named values added are one set, whose own total an aggregate reads; and one set of lines is no two sides
    return not (op == PLUS and any(isinstance(side.condition, OneOf) and not side.run for side in (left, right))) and _kept_mask(index, table, (left,)) != _kept_mask(index, table, (right,))


def _shared_by(asked, table, index, left, right, atoms) -> bool:
    """Whether two sides can share the conditions ``atoms``, of other columns than theirs: nothing the question states
    once is used up twice, and each side keeps lines with them."""
    return not (asked is not None and _spent_twice((left, right, *atoms), asked)) and _keeps_lines(index, table, (left, *atoms)) and _keeps_lines(index, table, (right, *atoms))


def _contrast_agg(asked, table, index, options, op, sized=False, function=SUM):
    """A figure of one side's lines against the same of the other's (_apart), over what both share."""
    measure, left, right, *shared = options
    atoms = shared[0] if shared else ()
    if op == OVER and not atoms and any(not table.data_mask & ~index.mask(side.condition) for side in (left, right)):
        return None     # a condition every line meets is no side of a ratio: the whole table is a share's whole as it is (_part_of_whole)
    if atoms and (not _shared_by(asked, table, index, left, right, atoms) or _kept_mask(index, table, (left, *atoms)) == _kept_mask(index, table, (right, *atoms))):
        return None     # with what they share the two sides are one set of lines: "50 to 54" over "50 to 54 or 55 to 59", both between 50 and 54, was 1.0
    with_shared = tuple(atom.condition for atom in atoms)
    return Calc(Agg(function, measure, table.id, with_shared + (left.condition,)), op, Agg(function, measure, table.id, with_shared + (right.condition,)), magnitude=sized)


def _change(difference):
    """What a figure came to less where it started, as a share of where it started (language.change_sides); None where
    there is no such difference."""
    return Calc(difference, OVER, difference.right) if difference is not None else None


def _group_average(table_id, function, measure, key, where, grain=None, days=None):
    """One average over a key's groups of each group's lines counted, or of a measure added (language.group_average):
    the lines that hold a key over the number of different keys. With a grain, the groups are a date key's years or
    months: the lines that hold a day (``days``, the key's first and last day) over the number of different years or
    months. None where the measure is the key itself."""
    if measure == key:
        return None
    if grain is None:
        return Calc(Agg(function, measure, table_id, (*where, IsBlank(key, True))), OVER, Agg(COUNT_DISTINCT, key, table_id, where))
    held = InPeriod(key, PeriodSpan(P_RANGE, *days))
    return Calc(Agg(function, measure, table_id, (*where, held)), OVER, Agg(COUNT_DISTINCT, key, table_id, where, grain=grain))


def _group_gap(table_id, op, function, measure, key, where):
    """The highest group's figure less the lowest's, or over it (language.group_gap): one ranking of a key's groups by
    their lines counted or a measure added or averaged, the top group's figure at each end, the highest on the left.
    None where the measure is the key itself."""
    if measure == key:
        return None
    high = Rank(ENTITY_GROUP, table_id, HIGHEST, where, measure, key=key, function=function, figure=True)
    return Calc(high, op, replace(high, direction=LOWEST))


def _product(function: str, pair: tuple[Col, Col], table_id: str, where: tuple[Condition, ...], unit: Col | None, index: TableIndex) -> Agg | Breakdown | None:
    """A figure of two number columns multiplied line by line, the earlier column first: the program the stock list
    builds of two columns the reading names (_Search.measure_options), per currency where the lines name theirs
    (_per_unit). None of a money column and its own conversion, which are one amount twice."""
    if index.one_money(tuple(column.position for column in pair)):
        return None
    return _per_unit(Agg(function, RowArithmetic(pair[0], TIMES, pair[1]), table_id, where), unit, index)


def _weighed(pair: tuple[Col, Col], s) -> list[tuple[Col, Col]]:
    """A pair's (figure, weight) orders: the column the reading's measure names the more firmly is the figure ("the
    average age weighted by resting bp" names Age), and where it names the two alike, both, the earlier column first."""
    first, second = (round(s(coordinate(SLOT_MEASURE, column.name)), _ROUND) for column in pair)
    if first == second:
        return [pair, (pair[1], pair[0])]
    return [pair] if first > second else [(pair[1], pair[0])]


def _weighted_average(table_id: str, sides: tuple[Col, Col], where: tuple[Condition, ...], index: TableIndex) -> Calc | None:
    """One column's average weighted by another over the kept lines (language.weighted_average): the total of the figure
    times the weight over the total of the weight on the lines holding a number in the figure. None of a money column
    and its own conversion, which are one amount twice."""
    figure, weight = sides
    if index.one_money((figure.position, weight.position)):
        return None
    return Calc(Agg(SUM, RowArithmetic(figure, TIMES, weight), table_id, where), OVER, Agg(SUM, weight, table_id, (*where, IsNumber(figure))))


def _one_and_wider(index, left, right, op=None) -> bool:
    """Is one side of a contrast a part of the other's own words, or are the two texts read two ways (_read_alike)? The
    question sets two sets against each other; a value and a part of its own words are one set read twice: "what share of
    listings have a host response time of within an hour" was answered 1.0, the lines of "within an hour" over those
    holding "an hour", where 0.27 is right (Airbnbs: the generated sweep, 2026-12-24). By the words, not by the lines each
    keeps: "how many more customers are on a monthly plan than on basic" sets two sets against each other though every
    basic plan is a monthly one. An item is a part of the cells that list it, and of no other item: "how many more people
    know java than javascript".

    Nor are the sides read from one value or one date the question states (_read_from_one), but where ``op`` divides a
    part of some lines by all of them ("what share of the 2021 to 2026 total came in 2021"), nor two that leave values
    out by halves (_left_out_by_halves)."""
    first, second = left.condition, right.condition
    if any(isinstance(part, Contains) and _stands_in(part, whole) for part, whole in ((first, second), (second, first))) or not _read_alike(index, first, second):
        return True
    if _left_out_by_halves(index, first, second):
        return True
    if not (left.run or right.run) and all(isinstance(side, (Equals, OneOf)) for side in (first, second)) and _values_named(first)[0] & _values_named(second)[0]:
        return True     # "Office" against "Office or Travel": a value the question names once stands on one side
    held, whole = index.mask(first), index.mask(second)
    return _read_from_one(index, left, right) and not (op == OVER and held != whole and not held & ~whole)


def _read_from_one(index, left, right) -> bool:
    """Are the two sides of a contrast read from one thing the question states? A run of a column's values and the value
    it is read from (Decoder.run_atoms), or two such runs of one value that share a line; and a stretch of days or of
    numbers and the day, month, year or number it begins or ends with. The value or the date is stated once and scored
    on each side, and so outranked the two things the question names: "what do the breast, lung and colorectal rates
    add up to for the 30 to 34 group" was answered 32.0, the breast rate of "30 to 34" plus those of the ages before it,
    and "how far did the number in care fall between March 23 2021 and November 8 2026" 10,108,375, the first day less
    the total of every day between the two (the generated sweep, 2026-12-25). Two runs of one value that share no line
    are two sets ("30 or older" against "under 30"), and so are a stretch and a year inside it. Periods named one by one
    ("March and April") are one side: against one of themselves, or a stretch that holds some of them, their dates would
    be read on both, and such pairs took half the places of a question that names two dates."""
    first, second = left.condition, right.condition
    if any(isinstance(side, InPeriods) for side in (first, second)) and getattr(first, "column", None) == getattr(second, "column", None):
        return bool(index.mask(first) & index.mask(second))
    if left.run or right.run:
        if left.run and right.run and not index.mask(first) & index.mask(second):
            return False
        ways = [atom.run or _values_named(atom.condition) for atom in (left, right)]
        return all(ways) and not any(one.isdisjoint(other) for one in ways[0] for other in ways[1])
    a, b = _stretch(first), _stretch(second)
    if a is None or b is None or isinstance(a.first, str) != isinstance(b.first, str):
        return False
    return a == b or any(one.single and (one.first <= other.first <= one.last or one.first <= other.last <= one.last) for one, other in ((a, b), (b, a)))


def _left_out_by_halves(index: TableIndex, first: Condition, second: Condition) -> bool:
    """Do both sides leave values out, or does one keep some of what the other leaves out? The question leaves out once
    what it names: every other value is set against it whole ("how many more were sold outside Ohio than in Ohio"). "How
    much of the Commerce Department's R&D went to something other than NOAA or the standards institute" was read as
    every agency but the department and the institute, less the institute, 97 for 64, and as every one but the
    department less every one but the institute, which is the institute less the department (the generated sweep,
    2026-12-25)."""
    out = [isinstance(condition, NotEquals) for condition in (first, second)]
    if all(out) or not any(out):
        return all(out)
    without, other = (first, second) if out[0] else (second, first)
    named, kept = 0, index.mask(other)
    for value in without.values:
        named |= index.mask(Equals(without.column, value))
    return bool(named & kept) and named != kept


def _values_named(condition: Condition) -> tuple[frozenset[str], ...]:
    """The values of its column a condition names, as a run says what it is read from (Atom.run)."""
    named = (condition.value,) if isinstance(condition, Equals) else condition.values if isinstance(condition, (OneOf, NotEquals)) else ()
    return (frozenset(fold(str(value)) for value in named),) if named else ()


@dataclass(frozen=True)
class _Stretch:
    """The first and the last of the days, or of the numbers, a condition keeps, and whether it names them as one: a
    day, a month, a year, a number."""
    first: object
    last: object
    single: bool


_DAY = re.compile(r"\d{4}-\d\d-\d\d")


def _stretch(condition: Condition) -> _Stretch | None:
    """Where the days, or the numbers, a condition keeps begin and end; None of any other condition, a month of any year
    and the days of the week among them."""
    if isinstance(condition, Either) and isinstance(condition.first, InPeriod):     # with the cells that write its year alone (_Search.with_the_year_alone)
        condition = condition.first
    if isinstance(condition, InPeriod) and condition.span.start is not None:
        return _Stretch(condition.span.start, condition.span.end or condition.span.start, condition.span.kind != P_RANGE)
    if isinstance(condition, InYears):
        return _Stretch(condition.first, condition.last, condition.first == condition.last)
    if isinstance(condition, Between):
        return _Stretch(condition.low, condition.high, False)
    if isinstance(condition, Equals) and (not isinstance(condition.value, str) or _DAY.fullmatch(condition.value)):
        return _Stretch(condition.value, condition.value, True)
    return None


def _span_ends(span: PeriodSpan) -> list[tuple[PeriodSpan, PeriodSpan]]:
    """What a stretch of time begins with and what it ends with: its first and its last day and, of whole months of one
    year, the month each. A stretch says neither whether its question wrote days or months: "between April 1 and April 30"
    is the whole of one month, and with its months alone the price of no day was set against the other's (the generated
    sweep, 2026-12-26). The years a stretch of whole years runs between are periods the words read."""
    if span.through is not None:
        return [(PeriodSpan(P_MONTH, month=span.month), PeriodSpan(P_MONTH, month=span.through))]
    first, last = span.start, span.end or span.start
    days = [(PeriodSpan(P_DAY, first, first), PeriodSpan(P_DAY, last, last))] if first != last else []
    months = [period_from_name(day[:7]) for day in (first, last)]
    whole = months[0].start == first and months[1].end == last and months[0] != months[1] and (first[5:], last[5:]) != ("01-01", "12-31")
    return [(months[0], months[1]), *days] if whole else days


def _stands_in(part: Contains, whole: Condition) -> bool:
    """Does a part of a text, or an item of a list, stand in the text another condition compares a column's cells with?
    The cells that hold it and those that do not are two sets, whatever the texts ("how many more games at home than
    away" over opponents written "@ Elm" and "Elm")."""
    text = whole.text if isinstance(whole, Contains) else whole.value if isinstance(whole, Equals) else None
    if not isinstance(text, str) or part.negated != (isinstance(whole, Contains) and whole.negated):
        return False
    if part.anchor in ITEMS:
        return lists_item(fold(text), fold(part.text), ITEMS[part.anchor])
    return fold(part.text) in fold(text)


def _contrast_show(table, options, op, sized=False):
    """One line's cell against another's, by a calculation ("how much higher was a's time than b's"), each side the one
    line its condition keeps; two groups of lines are contrasted by a figure of their lines (_contrast_agg), as they are
    compared (_versus_lines): "what is the difference in average wid between affection and achievement" was answered
    115 from one line of each (the generated sweep, 2026-12-24)."""
    column, left, right = options
    return Calc(Show(table.id, (column,), (left.condition,)), op, Show(table.id, (column,), (right.condition,)), magnitude=sized)


def _a_group(index, table, side) -> bool:
    """A side that keeps lines by their cells and keeps more than one: a group, compared by a figure of its lines
    (_versus_groups, _contrast_agg), never by its first line's cell. A side that addresses a printed line (its label, a
    band's direct lines, a stated summary value: language.addresses_printed) names that line however many lines print
    its label (a heading's own parts, the same table printed again in another unit), and is compared by the line's cell,
    as a read takes the shortest label: "did us beet sugar production exceed cane sugar production in 2021/22" compared
    the totals of every line holding each label, the cane heading's five states and both units, and answered No, which
    the two lines' cells answered Yes (fresh dev FD-0440; outside review, 2026-12-24)."""
    return not addresses_printed((side.condition,)) and _kept_lines(index, table, (side.condition,)) > 1


def _columns_on_a_line(table, index, options, op, sized=False):
    """One line's cell against another of its cells. Of more lines than one, the first one's are no figure of them, as
    of two lines set against each other (_a_group): "by what percent did units sold online change from 2023 to 2024" was
    the first of twelve online lines' own change, -63% for 46% (made-up sales, 2026-12-25)."""
    a, b, atoms = options
    if a == b or ((op == PLUS or sized) and a > b):
        return None
    where = tuple(atom.condition for atom in atoms)
    if not addresses_printed(where) and _kept_lines(index, table, where) > 1:
        return None
    return Calc(Show(table.id, (a,), where), op, Show(table.id, (b,), where), magnitude=sized)


def _versus_lines(table, options, op, said=None):
    """One line's cell against another's ("was a's time above b's"), each side the one line its condition keeps. Where a
    side keeps more lines, the first one's cell is no figure of them: "is the average rank higher for Finance &
    Investments than for Technology" was answered True by the first two such lines' ranks, where the averages say False
    (the generated sweep, 2026-12-24: 13 such answers, 9 right by chance, 3 wrong with no warning); the groups are
    compared by a figure of their lines (_versus_groups)."""
    column, left, right = options
    return Check(VERSUS, Show(table.id, (column,), (left.condition,)), op=op, right=Show(table.id, (column,), (right.condition,)), said=said)


def _versus_groups(asked, table, index, measure, options, op, said=None, function=SUM):
    """The lines one condition keeps against those another keeps: counted (no measure), or a measure added or averaged."""
    left, right, *shared = options
    atoms = shared[0] if shared else ()
    if atoms and not _shared_by(asked, table, index, left, right, atoms):
        return None
    function = COUNT if measure is None else function
    where = tuple(atom.condition for atom in atoms)
    return Check(VERSUS, Agg(function, measure, table.id, (*where, left.condition)), op=op, right=Agg(function, measure, table.id, (*where, right.condition)), said=said)


def _versus_aggregate(table_id, options, where, function, op, said=None):
    a, b = options
    if a == b:
        return None
    try:
        return Check(VERSUS, Agg(function, a, table_id, where), op=op, right=Agg(function, b, table_id, where), said=said)
    except ValueError:        # two measures sharing a column, over the same lines: one figure twice
        return None


def _line_rank(table, index, direction, where, measure, shown):
    """A rank of lines showing what the reading's shown slot names; the one that shows its choice's own column is the
    choice rank's (_choice_rank), scored without a shown column. A rank among the one line its conditions keep is no
    rank: its answer is that line's cell whatever it is ranked by ("1998 of the line with the highest 1978" on the
    education line answered "in which surveyed year was education highest", 2026-11-29), which the line's read says."""
    program = Rank(ENTITY_LINE, table.id, direction, where, measure, shown)
    if shows_its_choice(program) or (where and _kept_lines(index, table, where) <= 1):
        return None
    return program


def _outside(held: Between) -> Either:
    """The lines on either side of a range."""
    return Either(Compare(held.column, LE if held.open_low else LT, held.low), Compare(held.column, GE if held.open_high else GT, held.high))


def _either_of(first: Condition, second: Condition) -> Either | None:
    """Either of two conditions as language.Either takes them, in either order; None where it takes neither order (two
    conditions of one column that are no range's outside and no two parts of a text)."""
    for a, b in ((first, second), (second, first)):
        try:
            return Either(a, b)
        except ValueError:
            continue
    return None


def _implies(held: Contains, part: Contains) -> bool:
    """Whether every text that holds ``held`` its way holds ``part`` its way: "vaccination" stands in every text that
    holds "vaccination and immunization", and a text that starts with "anna" starts with "an"."""
    (outer, outer_at), (inner, inner_at) = part_sought(held.text, held.anchor), part_sought(part.text, part.anchor)
    if inner_at == ANYWHERE:
        return inner in outer
    return outer_at == inner_at and (outer.startswith(inner) if inner_at == STARTS else outer.endswith(inner) if inner_at == ENDS else False)


def _read_alike(index: TableIndex, first: Condition, second: Condition) -> bool:
    """Are two texts of one column read alike, neither as an item of its lists or both? "Python and R" is the cells that list
    both, or those that hold both, never those that list Python and hold an r; nor is "java or javascript" set against each
    other by the cells that list one and the cells that are the other. A text the column lists nowhere, and that is no list
    of its own, is read as it can be."""
    if not all(isinstance(side, (Contains, Equals)) for side in (first, second)) or first.column != second.column:
        return True
    lists = [isinstance(side, Contains) and side.anchor in ITEMS for side in (first, second)]
    if lists[0] == lists[1]:
        return True
    other = second if lists[0] else first
    text, mark = other.text if isinstance(other, Contains) else other.value, ITEMS[(first if lists[0] else second).anchor]
    if not isinstance(text, str) or isinstance(other, Contains) and other.anchor != ANYWHERE:
        return True
    return mark not in text and index.item_mark(other.column.position, fold(text)) is None


def _both_of(held: Contains, other: Contains, without: bool) -> Both | None:
    """Two parts of one column's text as language.Both takes them: ``held`` and ``other`` both held (in the one order it
    takes two held parts in: None for the other order), or with ``without`` the first held and the second not. None
    where the pair says no more than one of its parts does: a text that holds one always holds the other its way
    ("vaccination and immunization" and "vaccination" together are the first alone, and no text holds the first
    without the second)."""
    if _implies(held, other) or (not without and _implies(other, held)):
        return None
    try:
        return Both(held, replace(other, negated=True) if without else other)
    except ValueError:
        return None


def _checked(quantifier: str, groups: Groups | None) -> Check | None:
    """Whether any, or no, group of ``groups`` is kept (None where no such groups stand); of the one group a condition names,
    whether it is."""
    one = groups is not None and any(isinstance(condition, Equals) and condition.column == groups.key for condition in groups.where)
    return None if groups is None or one and quantifier == NO else Check(quantifier, groups)


def _kept_groups(table, index: TableIndex, options, test: tuple[str, str | None, float | None, str, bool], where, listing: bool, grain: str | None = None) -> Groups | None:
    """The groups of a key kept by a figure of their own (Groups), or the months and other stretches of its days (``grain``): of more than one line or of exactly one, or by a
    stated number against their count of lines or the total or the average of a measure that is another column, or by
    the share of all of it that count or total is (share), or by
    that average against the measure's own overall one (KEPT_OVERALL, no number), or by that count or total against the
    average group's (KEPT_AVERAGE, no number). None
    where the key is no column of cells (a line's label), a condition addresses printed lines (groups are of data
    lines: "the total line" is in no group), the key is the measure, a condition already reads that measure, or the
    number is an amount below zero and the measure holds none. test: _Search.group_tests."""
    key, measure = options[0], options[1] if len(options) > 1 else None
    kind, op, number, below, share = test
    if below and measure.position not in index.signed_columns:
        return None
    if key.position < 0 or addresses_printed(where):
        return None
    if measure is not None and (measure == key or any(getattr(condition, "column", None) == measure for condition in where)):
        return None
    return Groups(table.id, key, kind, where, measure, op, number, listing, below, share, grain=grain)


def _standing_groups(table, options, named: bool, where, listing: bool) -> Groups | None:
    """The groups of a key that stand with every different value of another column (options: the key, then it), or with
    each of the values the question names of one (``named``: the one choice of values among the conditions names both the
    column and them). None where a condition keeps one value of that column, or none: a group standing with one value is
    a line a condition keeps."""
    key = options[0]
    choices = [condition for condition in where if isinstance(condition, OneOf)]
    if key.position < 0 or addresses_printed(where) or len(choices) != int(named):
        return None
    measure = choices[0].column if named else options[1]
    beside = [condition for condition in where if condition not in choices and measure in columns_of(condition)]
    if measure.position < 0 or measure == key or any(named or isinstance(condition, (Equals, IsBlank)) for condition in beside):
        return None
    return Groups(table.id, key, KEPT_STANDS, where, measure, listing=listing)


def _kept_rank(table, index: TableIndex, options, test: tuple[str, str | None, float | None, str, bool], function: str, direction: str, where, count: int, figure: bool) -> Rank | None:
    """The top groups of a key among those a figure of their own keeps (Rank.kept): options holds the key, then the
    column the groups are ranked by, where they are not ranked by their lines, then the one that keeps them, where that is
    no count. None where the groups are none (_kept_groups), or are ranked by their own key."""
    key, *columns = options
    measure = None if function == COUNT else columns.pop(0)
    kept = _kept_groups(table, index, (key, *columns), test, where, False)
    if kept is None or measure == key:
        return None
    return Rank(ENTITY_GROUP, table.id, direction, where, measure, key=key, function=function, count=count, figure=figure, kept=kept)


def _named(condition) -> Named | None:
    """The item a condition names by its text: a value of a column, no summary value among them. A year or another number is
    one as a word is: "what place does 2018 come in", of births by year, had no line named and was answered with the year
    of the most births (the generated sweep, 2026-12-25). None of any other condition."""
    if not isinstance(condition, Equals) or condition.stated or condition.column.position < 0:
        return None
    return Named(condition.column, condition.value if isinstance(condition.value, str) else number_text(condition.value))


def _line_place(table, index, direction, where, measure) -> Rank | None:
    """The place a named line holds among the lines ranked by a measure (Rank.place): of the conditions, the one that
    names the line is the value keeping the fewest lines, the first such in the conditions' order; the others keep the
    lines it is ranked among. None where no condition names a line, the measure is where lines stand, the named
    column is the measure's own, or the value names more than one of those lines: a name on several lines is a group
    of them, whose place is a group's (_group_place), and no one line's."""
    named = [condition for condition in where if _named(condition) is not None]
    if not named or isinstance(measure, LineOrder) or addresses_printed(where):
        return None
    name = min(named, key=lambda condition: index.mask(condition).bit_count())
    if name.column in measure_columns(measure) or _kept_lines(index, table, where) != 1 or any(_says_the_name(condition, name) for condition in where if condition is not name):
        return None
    return Rank(ENTITY_LINE, table.id, direction, tuple(condition for condition in where if condition is not name), measure, (), place=_named(name))


def _group_place(table, direction, where, measure, key: Col, function: str) -> Rank | None:
    """The place a named group holds among a key's groups ranked by a figure (Rank.place): the one condition that names
    a value of the key says which group, and the others keep the lines the groups are of. None where no condition, or
    more than one, names a value of the key, or one addresses printed lines: a place is among data lines."""
    named = [condition for condition in where if _named(condition) is not None and condition.column == key]
    if len(named) != 1 or addresses_printed(where) or (measure is not None and key in measure_columns(measure)):
        return None
    if any(_says_the_name(condition, named[0]) for condition in where if condition is not named[0]):
        return None
    return Rank(ENTITY_GROUP, table.id, direction, tuple(condition for condition in where if condition is not named[0]), measure, key=key, function=function, place=_named(named[0]))


def _says_the_name(condition: Condition, name: Equals) -> bool:
    """Whether a condition keeps lines by words of the very name that says whose place is asked, or by either of two things
    of which one is so. "Where do teaching or mentoring come in the men's ranking" had thirteen places of that line among
    the lines whose name holds "or mentoring", one line or two, and the one among all fifteen not on the list (the
    generated sweep, 2026-12-25)."""
    if isinstance(condition, (Either, Both)):
        return _says_the_name(condition.first, name) or _says_the_name(condition.second, name)
    text = condition.text if isinstance(condition, Contains) and not condition.negated else condition.value if isinstance(condition, Equals) else None
    return isinstance(text, str) and condition.column == name.column and f" {' '.join(words_of(text))} " in f" {' '.join(words_of(str(name.value)))} "


def _pair_breakdown(table, index, function: str, measure, pair: tuple[Col, Col], where: tuple[Condition, ...], unit: Col | None) -> Breakdown | None:
    """A figure for each pair two keys make (Breakdown.keys), per currency where the lines name theirs; None where the
    measure is one of the keys, or an average, a lowest or a highest would read one line a group (_figure_of_groups)."""
    if measure is not None and set(measure_columns(measure)) & set(pair):
        return None
    try:
        program = Breakdown(function, measure, table.id, pair, where)
        return program if function == COUNT else _figure_of_groups(table, index, _per_unit(program, unit, index))
    except ValueError:
        return None


def _days_figure(function: str, measure: DaysBetween, table_id: str, where: tuple[Condition, ...]) -> Agg | None:
    """A figure of the kept lines' days between two of their date columns (language.DaysBetween); None under a
    condition that reads printed lines, which hold no dates of a line of their own."""
    if addresses_printed(where):
        return None
    return Agg(function, measure, table_id, where)


def _pairs_counted(table_id: str, pair: tuple[Col, Col], where: tuple[Condition, ...]) -> Agg | None:
    """The different pairs two columns make on the kept lines, counted (Agg.also); None where the conditions read
    lines no pair is made of (the printed ones)."""
    try:
        return Agg(COUNT_DISTINCT, pair[0], table_id, where, also=pair[1])
    except ValueError:
        return None


def _pair_rank(table_id: str, direction: str, where: tuple[Condition, ...], measure, pair: tuple[Col, Col], function: str, count: int = 1) -> Rank | None:
    """The pairs two keys make ranked by their count of lines or by a figure of a measure (Rank.also); None where the
    conditions read lines no pair is made of, or the measure is one of the keys."""
    if measure is not None and set(measure_columns(measure)) & set(pair):
        return None
    try:
        return Rank(ENTITY_GROUP, table_id, direction, where, measure, key=pair[0], function=function, also=pair[1], count=count)
    except ValueError:
        return None


def _in_its_order(table_id: str, shown: tuple[Col, ...], where: tuple, direction: str, by: Col | None = None) -> Show | None:
    """A column's different values in their own order, or every line in the order of the column ``by`` (Show.order); None
    where the conditions keep a printed line, or the first column shown is the headings the lines stand under."""
    if shown[0].position < 0 or addresses_printed(where):
        return None
    return Show(table_id, shown, where, listing=True, every=by is not None, order=direction, by=by)


def _several(table, index, program: Rank) -> Rank | None:
    """A rank by a measure that keeps several lines or groups ("the 3 highest"), or None where its conditions keep one
    line: among one line there is nothing to rank, as for a rank that keeps one (_line_rank). "The top 3 sources of
    other state taxes" was read as "the 3 lines with the highest Fiscal Year 2024 on the line 'other state taxes'" and
    answered that one line, its list of 23 candidates holding two answers; the four such readings the references chose
    were all wrong (fresh dev FD-0155, FD-0167, FD-0454, FD-0480, 2026-12-04). Lines taken by place are no rank: the
    first of the lines a condition keeps is an answer, were it one line."""
    return None if program.where and _kept_lines(index, table, program.where) <= 1 else program


def _of_different(table, index, form, key: Col, counted: Col, where: tuple[Condition, ...], entity: str | None = None, direction: str | None = None, **more) -> Breakdown | Rank | None:
    """How many different values of one column the lines of each group of another hold, for each group (Breakdown) or as
    what ranks them (Rank); None of a column with itself."""
    if key == counted or key.position < 0 and form is Breakdown:
        return None
    if form is Breakdown:
        return Breakdown(COUNT_DISTINCT, counted, table.id, (key,), where, **more)
    return _several(table, index, Rank(entity, table.id, direction, where, counted, key=key, function=COUNT_DISTINCT, **more))


def _figure_of_groups(table, index, program: Agg | Breakdown) -> Agg | Breakdown | None:
    """An average, a lowest or a highest for each group, or None where no group holds two of the lines its conditions
    keep: one line's average is its own figure, and the question asked the figure over the lines. "Average homeless ED
    encounters per age group in 2023-2024", four lines, one an age group, was answered with the four figures (fresh
    dev FD-0488), "the average number of nonfaculty researchers in health fields each year from 2018 through 2022"
    with the five years' (FD-0258, 2026-12-04). A total keeps its groups of one line: "the total for each" names each
    line's own figure, a list one may ask for."""
    if not isinstance(program, Breakdown) or program.function == SUM or len(program.keys) != 1 or program.grain is not None or program.bands:
        return program
    mask = table.lines_read(program.where)
    for condition in program.where:
        mask &= index.mask(condition)
    return None if mask and index.groups_of_one(program.keys[0].position, mask) else program


def _day_of_groups(table, index, function: str, options: tuple, where: tuple[Condition, ...]) -> Breakdown | None:
    """The earliest or the latest day of each group; None for the days a column's own groups are, and where no group holds
    two lines to be the first or the last of (_figure_of_groups)."""
    key, measure = options
    return None if measure.column == key else _figure_of_groups(table, index, Breakdown(function, measure, table.id, (key,), where))


def _by_own_day(table, index, options: tuple, where: tuple[Condition, ...], direction: str, function: str, **more) -> Rank | None:
    """The groups of a key ranked by the first or the last day each has; None for the days a column's own groups are."""
    key, measure = options
    return None if measure.column == key else _several(table, index, Rank(ENTITY_GROUP, table.id, direction, where, measure, key=key, function=function, **more))


# the order several figures of one column are shown in
_SHOWN_FIRST = (COUNT, SUM, AVG, RATIO, MEDIAN, MIN, MAX, COUNT_DISTINCT)


def _side_by_side(table, index, figures: tuple, keys: tuple, where: tuple[Condition, ...], unit: Col | None, grain: str | None = None) -> Breakdown | None:
    """Several figures of the lines kept, or of each group's (Breakdown.also), per currency where the lines name theirs; None
    where a figure is of the column that groups, or no group holds two lines to work one out of (_figure_of_groups)."""
    (function, measure), also = figures[0], figures[1:]
    if keys and any(held is not None and set(measure_columns(held)) & set(keys) for _function, held in figures):
        return None
    split = unit if unit is not None and any(_per_unit(Agg(one, held, table.id, where), unit, index).__class__ is Breakdown for one, held in figures if one in NUMBER_AGGREGATES and isinstance(held, Col)) else None
    try:
        program = Breakdown(function, measure, table.id, keys, where, unit=split, grain=grain, also=also)
        parts = one_by_one(program)
    except ValueError:
        return None
    return program if all(_figure_of_groups(table, index, part) is not None for part in parts if part.function != COUNT) else None


def _kept_lines(index: TableIndex, table: CatalogTable, where: tuple) -> int:
    """How many lines the conditions keep: data lines, or any line where one addresses a printed one."""
    mask = table.lines_read(where)
    for condition in where:
        mask &= index.mask(condition)
        if not mask:
            return 0
    return mask.bit_count()


def _choice_rank(table, index, direction, where, measure):
    """The line a rank takes among one choice of named values, named by the column the choice is in; None without one,
    or where the conditions keep one line (_line_rank: a rank among one line is no rank)."""
    choices = [condition for condition in where if isinstance(condition, OneOf)]
    if len(choices) != 1 or _kept_lines(index, table, where) <= 1:
        return None
    return Rank(ENTITY_LINE, table.id, direction, where, measure, (choices[0].column,))


def _taken(function, measure, table_id, where, taken):
    """A figure of lines taken by place, or None under a condition that addresses printed lines: only data lines stand
    in line, so a label's line is no one of the first or the last."""
    if addresses_printed(where):
        return None
    return Agg(function, measure, table_id, where, taken=taken)


def _longest_run(table_id, where):
    """The most lines in a row the conditions keep, or None where a longest run cannot read them (a printed line)."""
    try:
        return Agg(LONGEST_RUN, None, table_id, where)
    except ValueError:
        return None


def _tie_broken(program, tie: str):
    """A ranking of lines (by a shown column of its table) or of groups, its ties broken in the order the question
    states; any other program, or None, as it is."""
    if not isinstance(program, Rank) or program.entity == ENTITY_PEER:
        return program
    try:
        return replace(program, tie=tie)
    except ValueError:
        return program


def _with_summaries(program, index: TableIndex):
    """A figure read again with the summary lines its conditions keep (language.Agg summaries): on a long
    table that states "Statewide" beside its counties, "how many health indicator records in the dataset are Prevention
    Agenda indicators" counts the Statewide lines (fresh dev FD-0342, lost when A9 printed them), while "how many
    calendar quarters had a feed value of at least $12" counts no annual line (FD-0432, won). Both readings are
    listed and each read-as says which; the choice tells them apart. None where the conditions keep no summary line,
    and for any other program."""
    if not isinstance(program, Agg) or not index.summary_lines(program):
        return None
    try:
        return replace(program, summaries=True)
    except ValueError:
        return None


def _nth_ranked(program, nth: int):
    """A rank of one line or one group answering the nth place of its ranking; None for any other program."""
    if not isinstance(program, Rank) or program.count != 1 or program.nth != 1:
        return None
    try:
        return replace(program, nth=nth)
    except ValueError:
        return None


def _by_its_size(program, indexes: Mapping[str, TableIndex]):
    """A program of one number stated by its size, for a question that asks how large a fall is: "how many percentage
    points did gdp of sport industries in new brunswick recede in 2013" of a cell the sheet writes as -1.2 asks 1.2, and
    "by what percentage did the number of data entry clerks decline" of -59 asks 59. Each such program is stated so in
    place of the figure as written, not listed beside it: listed together, the readings of the figure as written
    returned one answer between them, and its summed probability took the choice from the size, the likeliest reading
    of the four falls of HiTab's dev questions that missed so (closed.choose_answer, 2026-12-04). A show of one cell of
    a column of numbers, a total, an average, a lowest or a highest, a calc, and such a figure stated in a unit or
    rounded; every other program as it is, and a figure of no sign answers as before."""
    if isinstance(program, Stated):
        figure = _by_its_size(program.figure, indexes)
        if figure is program.figure:
            return program
        try:
            return replace(program, figure=figure)
        except ValueError:     # a stated calc reads the calc as it is
            return program
    if isinstance(program, Show):
        shown = program.shown[0]
        if program.magnitude or len(program.shown) != 1 or not isinstance(shown, Col) or shown.position not in indexes[program.table].number_columns:
            return program
    elif isinstance(program, Agg):
        if program.magnitude or program.function not in NUMBER_AGGREGATES:
            return program
    elif not isinstance(program, Calc) or program.magnitude:
        return program
    elif program.op == MINUS and repr(program.left) > repr(program.right):     # the size of a difference, once per pair (_contrast_show)
        program = Calc(program.right, MINUS, program.left)
    try:
        return replace(program, magnitude=True)
    except ValueError:
        return program


def _stated_figure(program, catalog: Catalog, percent: bool, **stated):
    """A one-number program stated in a unit, rounded, or both (``stated``, the fields of its Stated), or one figure over
    another per so many of the second; None for any other program, for a count rounded to a whole number or a part of one
    with no unit (it is a whole number as it stands, and its stated twin would answer the same under another line; "how
    many visitors came, to the nearest ten" is 20 of 23) and for a figure a stated unit of time
    says nothing of (Catalog.time_scale). A share read in percent is rounded in percent (units.read_in_percent)."""
    if program is None or ("power" not in stated and (stated.get("places") or 0) >= 0 and isinstance(program, Agg) and program.function in (COUNT, COUNT_DISTINCT, LONGEST_RUN)):
        return None
    if "time" in stated and catalog.time_scale(program, stated["time"]) is None:
        return None
    if set(stated) == {"places"} and read_in_percent(program, catalog, percent):
        stated["per"] = IN_PERCENT
    try:
        return Stated(program, **stated)
    except ValueError:
        return None


def _same_lines(table_id, options, where, first, second):
    """Whether the line with the first-most of one measure is the line with the second-most of another."""
    shown, a, b = options
    try:
        return Check(SAME, Rank(ENTITY_LINE, table_id, first, where, a, shown), right=Rank(ENTITY_LINE, table_id, second, where, b, shown))
    except ValueError:
        return None


def _same_groups(table_id, key, where, left, right):
    """Whether one group key tops two ranks of the same groups: each side (function, measure, direction)."""
    sides = [Rank(ENTITY_GROUP, table_id, direction, where, measure, key=key, function=function) for function, measure, direction in (left, right)]
    try:
        return Check(SAME, sides[0], right=sides[1])
    except ValueError:
        return None


def _share_versus(table_id, measured, where, op, number, whole=None):
    """The lines the conditions keep, counted or a measure added over them (``measured``: none, or the one), over the
    same of every data line, or of the lines the condition at ``whole`` keeps (one of two), against a stated share; None
    where there is no condition to share by."""
    if not where or (whole is not None and len(where) != 2):
        return None
    base = () if whole is None else (where[whole],)
    figure = Agg(SUM, measured[0], table_id, where) if measured else Agg(COUNT, None, table_id, where)
    return Check(VERSUS, Calc(figure, OVER, replace(figure, where=base)), op=op, number=number)


def _ratio_versus(table_id, options, where, op, number):
    """One total over another on the same lines, against a stated number; None for a column over itself."""
    a, b = options
    if a == b:
        return None
    return Check(VERSUS, Calc(Agg(SUM, a, table_id, where), OVER, Agg(SUM, b, table_id, where)), op=op, number=number)


def _two_measures(table, options, op, sized=False, function=SUM):
    a, b, *chosen = options
    if a == b or ((op == PLUS or sized) and repr(a) > repr(b)):
        return None
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(function, a, table.id, where), op, Agg(function, b, table.id, where), magnitude=sized)


def _total_share(table, options):
    (part, whole), *chosen = options
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(SUM, part, table.id, where), OVER, Agg(SUM, whole, table.id, where))


def _spread(table, options, high=MAX, op=MINUS, low=MIN):
    """Two figures of one measure over the same lines, the higher on the left: its highest less its lowest."""
    measure, *chosen = options
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(high, measure, table.id, where), op, Agg(low, measure, table.id, where))


def _rows_apart(table, index, options):
    """The days from one line's date to another's (language.rows_apart), from the earlier of the two on: None where the
    lines a side keeps hold no day, or more than one, which are no one row's."""
    days, one, other, *shared = options
    if one is other:
        return None
    dated = []
    for side in (one, other):
        where = (side.condition, *(atom.condition for atom in (shared[0] if shared else ())))
        mask = table.lines_read(where)
        for condition in where:
            mask &= index.mask(condition)
        held = {table.days[days.column.position][i] for i in range(len(table.lines)) if mask >> i & 1} - {None}
        if len(held) != 1:
            return None
        dated.append((held.pop(), where))
    (_, earlier), (_, later) = sorted(dated, key=lambda side: side[0])
    return Calc(Agg(MIN, days, table.id, later), MINUS, Agg(MIN, days, table.id, earlier)) if later != earlier else None


def _part_of_whole(table, options, function=SUM, part: int = 0):
    """A measure added over the lines the conditions keep, or those lines counted, over the same of the lines every
    condition but the one at ``part`` keeps: the share of a group, or of the whole table where there is one condition."""
    measure, atoms = options
    where = tuple(atom.condition for atom in atoms)
    return Calc(Agg(function, measure, table.id, where), OVER, Agg(function, measure, table.id, where[:part] + where[part + 1:]))


def _against_all(table, index, options, function, part: int, held_against):
    """The figure of the lines the conditions keep against ``function`` of the lines all of them but the one at ``part``
    keep, as ``held_against`` puts the two: one line's own cell ("Gita's salary less the average salary"), or a group's
    average against the average. None for a group under the highest or the lowest, which is a figure of one line."""
    measure, atoms = options
    where = tuple(atom.condition for atom in atoms)
    whole = Agg(function, measure, table.id, where[:part] + where[part + 1:])
    if isinstance(measure, Col) and _kept_lines(index, table, where) == 1:
        return held_against(Show(table.id, (measure,), where), whole)
    return held_against(replace(whole, where=where), whole) if function == AVG else None


def _on_several_lines(index: TableIndex, column: Col) -> bool:
    """Does some value of a column of cells stand on more than one line, so that its groups are more than its lines?"""
    return column.position >= 0 and any(len(lines) > 1 for lines in index.value_lines[column.position].values())


def _against_average_group(table, index, function, options, part: int, held_against):
    """The total, or the lines counted, of the group the condition at ``part`` names (a value of a column, a month or a
    year of a column of days) against the average of all such groups over the lines the other conditions keep
    (language.group_average), as ``held_against`` puts the two. None where it names no one group, or where each group
    is one line: the average group is the average line there (_against_all)."""
    *measured, atoms = options
    where = tuple(atom.condition for atom in atoms)
    named, others, measure = where[part], where[:part] + where[part + 1:], measured[0] if measured else None
    grain = {P_MONTH: GRAIN_MONTH, P_YEAR: GRAIN_YEAR}.get(named.span.kind) if isinstance(named, InPeriod) else None
    if grain is None and (not isinstance(named, Equals) or not _on_several_lines(index, named.column)):
        return None
    average = _group_average(table.id, function, measure, named.column, others, grain, table.own_days(named.column.position) if grain is not None else None)
    return None if average is None else held_against(Agg(function, measure, table.id, where), average)


def _share_together(table, options):
    (one, whole), *chosen = options
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(SUM, one, table.id, where), OVER, Agg(SUM, whole, table.id, where))


def _share_on_a_line(table, options):
    a, b, atoms = options
    if a == b:
        return None
    where = (atoms[0].condition,)
    return Calc(Show(table.id, (a,), where), OVER, Calc(Show(table.id, (b,), where), PLUS, Show(table.id, (a,), where)))


__all__ = ["Decoded", "Decoder", "POLICY", "Policy", "table_reach"]
