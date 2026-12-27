"""The typed k-best over programs: scores come in as data on named coordinates, programs come out best first, each with the named contributions that scored it. No learned part: an encoder fills the same names and nothing here changes.

A frame is one program shape on one table: its fixed coordinates, then slots, each a list of options sorted by score. A program is one option from each slot, so a frame's score is additive and its programs enumerate best first by the lazy product search: pop the best tuple, push its
successors. All frames share one heap, ties break by frame order then slot positions, and a slot's options tie by what they read (CatalogTable.column_rank, an atom's own words), never by where a column stands: so the result depends neither on hashing nor on the sheet's column order. Fewer conditions come first among equals, because their frames come first.

What is kept is design/program_language.txt's policy (Policy below): every table; every column of a slot's type, the top 50 of each type on a table over 50 columns; all values with one condition for show, agg and count, the top 50 per column for rank forms, the top 50 per column with two
conditions, the top 20 with three, on occurring combinations only; periods and numbers from the reading's own coordinates; calc as a contrast in one slot, never all pairs of programs. A condition beyond the third needs a strong score.
Pruned on links, for the worst case: a question reads the tables its links reach best (linked_tables), and a value is a condition only where the reading reaches it. A program resting on a value no name and no word reaches would be asked about anyway.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, replace
from itertools import combinations
from itertools import permutations
from typing import Callable, Mapping, Sequence

from engine.program.catalog import Catalog, CatalogTable
from engine.program.index import Atom, TableIndex, index_of
from engine.program.semantics import bands_named, fold
from engine.program.names import SLOT_BANDS, GE, LE
from engine.program.names import (EITHER_OR, GRAIN_WEEKDAY, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, KEPT_STATED, LENGTH_CHARACTERS, LENGTH_WORDS, PLACE_HELD, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE)
from engine.program.names import CHANGE_SHARE, EXTENT_DAYS, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS, SLOT_PER
from engine.program.names import CORRELATION, PERCENTILE, PERCENTILE_LEVELS, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import SLOT_TAKEN
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT
from engine.program.names import MULTIPLES, SLOT_MULTIPLE
from engine.program.names import DEVIATION_COUNTS, SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.semantics import number_text
from engine.program.language import Either, Groups, Named
from engine.program.language import PeriodSpan
from engine.program.language import InHours
from engine.program.names import GRAIN_HOUR, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
from engine.program.language import Both
from engine.program.names import ANYWHERE, BOTH_AND, BOTH_WITHOUT, ENDS, SLOT_BOTH, STARTS
from engine.program.language import CompareDays, DaysBetween
from engine.program.names import APART_FIGURE, APART_LINES, SLOT_APART
from engine.program.names import GAP_OPS, HIGHEST, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import COLUMN_COUNT, SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET
from engine.program.catalog import KIND_TABLE
from engine.sheet.names import V_NUMBER
from engine.program.language import (condition_coordinates, SUMMED_IN, Absent, Between, Words, Across, Agg, Taken, addresses_printed, shows_its_choice, Breakdown, Calc, Check, Col, OneOf, Compare, CompareLength, CompareOwn, OWN_BOUNDS, OWN_ENDS, CompareColumns, CompareLine, Condition, Contains, DateOf, Equals, InPeriod, InYears, InSection, IsBlank, IsNumber, LineOrder, NotEquals, OnLine, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, answer_type_of, is_sound, measure_columns, measure_coordinates, peers_name, period_from_name, shown_together, Stated, STATED_POWERS)
from engine.program.names import (SLOT_SETTLED, SLOT_BOUNDS, EACH_BOUND, BETWEEN, CELL_AGGREGATES, FIRST, LAST, ORDER_ENDS, LONGEST_RUN, LOWEST, RUN, SERIES_AGGREGATES, SLOT_ORDER, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, ANY, BREAKDOWN, CHECK, CHECK_OPS, COMPARE_OPS, EQ, EVERY, EVERY_COLUMN, GT, IS, LT, NEIGHBOURS, NO, SAID_ABOVE, SAID_BELOW, SAME, SLOT_NEIGHBOUR, SLOT_QUANTIFIER, SLOT_SAID, VERSUS, AGG, AVG, BY_SIZE, CALC, CALC_OPS, COUNT, COUNT_DISTINCT, DIRECTIONS, EACH_BY_SIZE, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, MAX, MIN, MINUS, NE, NUMBER_AGGREGATES, OVER, PLUS, RANK, ROW_OPS, SHOW, SLOT_AGGREGATE,
                                  SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_LEFT, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_KEY, SLOT_LINE, SLOT_LISTING, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SECTION,
                                  SLOT_SHOWN, SLOT_SIZE, SLOT_TABLE, SLOT_VALUE, STATED_BY_SIZE, SUM, TIMES, BREAKDOWN_GRAINS, GRAIN_CALENDAR_MONTH, GRAIN_YEAR, PERCENT_OP, contains_parts, coordinate, slot_of, SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_NAMED, MANY_NAMED, SLOT_TIE)
from engine.program.scoring import DEFAULT_WEIGHTS, Reading, ScoredProgram, Weights, score_program
from engine.sheet.names import P_RANGE, PRINTED_ROLES

_LINE_GROUP = -2
_SECTION_GROUP = -3
_PLACE_GROUP = -4     # a line listed before or after the line a value names
_WEEKDAY_GROUP = -1000     # a date column's days of the week, from here down by its position: a group beside the column's own
_LENGTH_GROUP = -20000     # a text column's length against a stated number, from here down by its position: a group beside the column's own
_OWN_GROUP = -40000        # a number column against a figure of its own, from here down by its position: a group beside the column's own
_EITHER_GROUP = -100000    # either of two conditions, from here down by its place among those built: each a group of its own
_HOUR_GROUP = -60000       # a time column's part of the day, from here down by its position: a group beside the column's own (a day and an hour)
HOURS_READ_MOST = 2        # the likeliest hours the kinds call reads a part of the day as starting at, and as ending before
_APART_GROUP = -60000      # a line's days between two of its date columns against a stated number: one such condition, a group beside the columns' own
_MONTHDAY_GROUP = -80000   # a date column's day of the month, from here down by its position: a group beside the column's own period
EITHER_SIDES_MOST = 3       # a column's likeliest conditions that may be a side of an either
EITHER_OWN_SIDES_MOST = 8   # the same, where both sides are that one column's
EITHER_COLUMNS_MOST = 3     # the likeliest columns an either's two sides are of
EITHER_PAIRS_MOST = 6       # the likeliest pairs built as an either
_BOTH_GROUP = -200000      # two parts of one column's cells, both held or one without the other, from here down by its place among those built: each a group of its own
BOTH_PAIRS_MOST = 6         # the likeliest pairs of one column's parts built so
STATED_GROUPS_MOST = 2     # the stated numbers groups are tried as kept against, the likeliest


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

    __slots__ = ("left", "lend")

    def __init__(self, left: int, lend: bool = False):
        self.left = left
        self.lend = lend     # the question compares two or more numbers (bounds:each): two conditions may read one comparison word (_lent)


@dataclass(frozen=True, slots=True)
class _Option:
    score: float
    payload: object


def _stated(atom: Atom) -> frozenset[str]:
    """What one condition uses up: a number the question states, its comparison word, or its asking for a blank, fills one
    condition, not two. A period may fill two: a start date and an end date in one month (98.2)."""
    return frozenset(name for name in atom.names if name.startswith(_ONCE))


def _lent(atom: Atom) -> frozenset[str]:
    """The comparison word of a condition that compares a number the question states: a second such condition, on
    another number, may read the same word ("patients over 60 with cholesterol above 240" says "above" of both; until
    2026-12-22 the one comparison filled one condition and the other number was read as a value, Age is 60). A
    condition without a stated number shares no word, and a number is still one condition's. Read only where the
    compared call reads two or more numbers as bounds (closed.compared_scores: bounds:each; _Checks.lend)."""
    if not any(name.startswith(_NUMBER) for name in atom.names):
        return frozenset()
    return frozenset(name for name in atom.names if name.startswith(_COMPARISON))


def _periods(atom: Atom) -> frozenset[str]:
    return frozenset(name for name in atom.names if name.startswith(_PERIOD))


_ONCE = (f"{SLOT_NUMBER}:", f"{SLOT_BLANK}:", f"{SLOT_COMPARISON}:")
_PERIOD = f"{SLOT_PERIOD}:"
_NUMBER = f"{SLOT_NUMBER}:"
_COMPARISON = f"{SLOT_COMPARISON}:"
RANK_COUNT_MOST = 50           # a rank keeps at most this many when the question states how many
# A calc's readings: each operator with its sign, and a difference stated by its size ("the difference between the Malabar
# class and the UT507 class" is how far apart the two are, whichever is larger: 60, not -60), built once per pair.
_CALC_READINGS = (*((op, False) for op in CALC_OPS), (MINUS, True))
_ROUND = 9                     # scores compare at this many places, so a float's last bits, which follow the order terms were added in, never break a tie
_CLOSE = 1e-8
NAMED_VALUES_MOST = 6          # as many values as a question names together, and the reading's set question offers (closed.value_set_question):
                               # "coal, petroleum liquids, petroleum coke, natural gas, and other fossil gas" beside a facility type (FD-0209)
RUN_ANCHORS = 3                # a run of a column's values is read from its three likeliest values the reading names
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


class _Conditions:
    """Sets of k conditions on k distinct columns, best first, generated on demand from combinations that occur: "enumerate occurring combinations from the data, not from a cross product" (design/program_language.txt). Used as a slot: option i is the i-th best such set.

    A prefix tree over the conditions in score order. A node's next conditions are those later in the order, on another column, that keep a line with it, computed only when the node is reached, so a prefix that keeps few lines costs one AND per condition and rules most of them out at once. A heap holds each node's next child at an upper bound of its best completion. Bitmasks make the check one AND."""

    def __init__(self, atoms: list[_Option], count: int, index: TableIndex, table: CatalogTable, score_of: Callable[[tuple[Atom, ...]], float], checks: _Checks, *, any_line: bool = False):
        self.atoms = atoms
        self.checks = checks
        self.any_line = any_line
        self.scores = [option.score for option in atoms]
        self.facts: list[tuple | None] = [None] * len(atoms)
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
            held = self.facts[at] = (atom.group, _stated(atom), _periods(atom), self.index.mask(atom.condition), _lent(atom) if self.checks.lend else frozenset())
        return held

    def _fits(self, node: _Node, at: int) -> bool:
        group, stated, periods, mask, lent = self._facts(at)
        if group in node.groups or (node.full and periods and not node.full.isdisjoint(periods)):
            return False
        if node.stated and stated:
            # a comparison word two conditions share is one both lend: each compares its own stated number (_lent)
            shared = node.stated & stated
            if shared and not (shared <= lent and shared <= node.lent):
                return False
        return node.mask is None or bool(node.mask & mask)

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
            if not _occurring(self.index, self.table, atoms, self.any_line):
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

    def has(self, i: int) -> bool:
        while len(self.found) <= i:
            if not self._next():
                return False
        return True

    def __getitem__(self, i: int) -> _Option:
        self.has(i)
        return self.found[i]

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

    def decode_kinds(self, reading: Reading, late: Decoded, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS, places: int = 25) -> Decoded | None:
        """The kinds list's programs: the late list's with the forms of the kinds list among them. ``reading`` is the
        late reading with what the kinds call reads, ``late`` the late list's decode. The list's own forms are the
        programs this reading's decode with them (decode kinds) holds that ``late`` does not: they take at most
        ``places`` of the k places, best first, and the late list's programs the others, each scored by this reading,
        all in the decoder's order. A kind's term put fifty kept-groups forms on one list and left on it no plain
        filter, which the late list had answered by (fresh dev, 2026-12-23): a list's own forms never crowd out the
        forms the list before it held. None where the decode holds no such form: the kinds list is the late list."""
        decoded = self.decode(reading, k=k, weights=weights, late=True, kinds=True)
        held = {scored.program for scored in late.programs}
        own = [scored for scored in decoded.programs if scored.program not in held][:places]
        if not own:
            return None
        kept = [score_program(scored.program, reading, self.catalog, weights) for scored in late.programs[:k - len(own)]]
        return Decoded(_one_of_each_twin(_best_first([*own, *kept])), decoded.candidates, decoded.frames, decoded.pops)

    def enumerate(self, reading: Reading, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS, late: bool = False, kinds: bool = False) -> tuple[list[Program], int, int, int]:
        """The search alone: programs in the order the frames give them, the size of the kept space, the frames, the tuples popped."""
        search = _Search(self, reading, weights, late, kinds)
        frames: list[_Frame] = []
        for table in search.linked_tables():
            frames.extend(search.table_frames(table))
        frames.extend(search.cross_table_frames())
        # a figure the question asks stated in a unit or rounded: each frame again, its one-number programs stated so,
        # scored by the coordinates that ask it; only where the order call's questions read one
        plain = list(frames)
        frames.extend(_Frame(frame.base + score, frame.slots, lambda options, b=frame.build, u=power, p=places: _stated_figure(b(options), u, p))
                      for power, places, score in search.stated_ways() for frame in plain)
        # the one line or group at a place of a ranking below its top ("the second highest"): each frame again, its
        # ranks of one answering that place; only where the order call's question reads a place
        frames.extend(_Frame(frame.base + score, frame.slots, lambda options, b=frame.build, n=nth: _nth_ranked(b(options), n))
                      for nth, score in search.nth_ways() for frame in plain)
        # an order the question states for ties ("if there is a tie use alphabetical order"): every ranking of lines or
        # groups breaks its ties by it (_tie_broken); only where the order call's question reads one
        tie = search.tie_order()
        if tie is not None:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build, t=tie: _tie_broken(b(options), t)) for frame in frames]
        # a fall asked by its size: where the reading holds it above zero (the order call's question, closed.SIZE_QUESTION),
        # every program of one number states it by its size, in place of the figure as written (_by_its_size)
        if search.s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) > 0:
            frames = [_Frame(frame.base, frame.slots, lambda options, b=frame.build: _by_its_size(b(options), self.indexes)) for frame in frames]
        return _best(frames, k, self.policy, lambda program: _without_held_places(program, self.indexes), kinds)

    def without_unasked_lines(self, program: Program, unasked: Callable[[str], bool]) -> Program:
        """The program without each printed line its other conditions keep alone already (_without_held_places) and the
        question does not ask for: ``unasked`` says it of the line's coordinate. What it keeps, and so its answer, is
        the same."""
        plain = _without_held_places(program, self.indexes, lambda condition: isinstance(condition, OnLine) and all(map(unasked, condition_coordinates(condition))))
        return plain if is_sound(plain, own_length=True) else program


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
    places alone (Decoder.without_unasked_lines)."""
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


def _best_first(scored: Sequence[ScoredProgram]) -> tuple[ScoredProgram, ...]:
    """Scored programs in the decoder's order: by rounded score, then the fewer contributions, then the order given."""
    order = sorted(range(len(scored)), key=lambda at: (round(-scored[at].score, _ROUND), len(scored[at].contributions), at))
    return tuple(scored[at] for at in order)


def _one_of_each_twin(scored: tuple) -> tuple:
    """The decoded programs, best first, without the lower of each pair of checks that say one thing in opposite words:
    "whether there is any line where ..." and "whether there is no line where ..." over the same lines (or the same
    total) always answer Yes and No between them. Which of the two the question asks is the reading's quantifier, read
    once; listed together, the answer's word was chosen among readings that differ in nothing else ("did Oregon report
    any cases" answered Yes by "whether the total is 0", 2026-11-28). An equal score keeps the first."""
    kept, seen = [], set()
    for item in scored:
        program = item.program
        if isinstance(program, Check) and program.quantifier in (ANY, NO):
            if program.left in seen:
                continue
            seen.add(program.left)
        kept.append(item)
    return tuple(kept)


def _size(slot) -> int:
    return slot.size() if isinstance(slot, _Conditions) else len(slot)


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
    return Breakdown(program.function, program.measure, program.table, program.keys, program.where, unit=unit, grain=program.grain)


def _bound(frame: _Frame, indices: tuple[int, ...]) -> float | None:
    """A tuple's score, or an upper bound on it while a lazy slot has not reached that far; None when a slot cannot hold it."""
    total = frame.base
    for slot, i in zip(frame.slots, indices):
        if isinstance(slot, _Conditions):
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


def _best(frames: list[_Frame], k: int, policy: Policy, reading_of: Callable[[Program], Program] | None = None, kinds: bool = False) -> tuple[list[Program], int, int, int]:
    """The k best programs of the frames, best first. ``reading_of`` gives the one reading two programs may both state
    (_without_held_places): only the first of them is listed. ``kinds``: a line shown by the text its own length ranks
    ("which name is the longest") is sound, a form of the kinds list (language.is_sound own_length)."""
    heap: list[tuple[float, int, tuple[int, ...]]] = []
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
                heapq.heappush(heap, (round(-bound, _ROUND), at, root))
    visited: set[tuple[int, tuple[int, ...]]] = set()
    seen: set[Program] = set()
    out: list[Program] = []
    pops = 0
    while heap and len(out) < k and pops < policy.max_pops:
        negative, at, indices = heapq.heappop(heap)
        pops += 1
        frame = frames[at]
        if not all(slot.has(i) for slot, i in zip(frame.slots, indices) if isinstance(slot, _Conditions)):
            continue
        real = _score(frame, indices)
        if real < -negative - _CLOSE:
            heapq.heappush(heap, (round(-real, _ROUND), at, indices))
            continue
        for j in range(len(indices)):
            following = indices[:j] + (indices[j] + 1,) + indices[j + 1:]
            if (at, following) not in visited:
                bound = _bound(frame, following)
                if bound is not None:
                    visited.add((at, following))
                    heapq.heappush(heap, (round(-bound, _ROUND), at, following))
        program = frame.build(tuple(frame.slots[j][i].payload for j, i in enumerate(indices)))
        if program is None or program in seen or not is_sound(program, own_length=kinds):
            continue
        seen.add(program)
        if reading_of is not None:
            reading = reading_of(program)
            if reading != program and reading in seen:
                continue
            seen.add(reading)
        out.append(program)
    return out, candidates, len(frames), pops


def _score(frame: _Frame, indices: tuple[int, ...]) -> float:
    return frame.base + sum(frame.slots[j][i].score for j, i in enumerate(indices))


def _absent_listing(table_id: str, shown: Col, key: Col, by: Col, where: tuple[Condition, ...]) -> Show | None:
    """A listing of shown whose key no line holding where holds; none where a condition reads a band or a printed line."""
    if any(isinstance(condition, (InSection, OnLine, Either)) or condition.column.table != by.table for condition in where):
        return None
    return Show(table_id, (shown,), (), listing=True, absent=Absent(key, by, where))


BAND_KEYS_MOST = 3     # the number columns stated ranges are tried as the groups of, the likeliest keys


class _Search:
    """One question's frames."""

    def __init__(self, decoder: Decoder, reading: Reading, weights: Weights, late: bool = False, kinds: bool = False):
        self.decoder = decoder
        self.late = late     # the late forms are built too (Decoder.decode)
        self.kinds = kinds   # and the kinds list's (Decoder.decode)
        self.reading = reading
        self.weights = weights
        self.policy = decoder.policy
        self.checks = _Checks(self.policy.condition_checks, reading.scores.get(coordinate(SLOT_BOUNDS, EACH_BOUND), 0.0) > 0)
        self.slots: dict[tuple, object] = {}
        self.sequences: dict[tuple, int] = {}                       # a sequence of conditions -> its number
        self.lists: dict[int, tuple[list, int]] = {}                # a list of conditions seen (by identity, held) -> its sequence's number
        self.plain: dict[int, tuple[list, list]] = {}               # a list of conditions seen -> itself without choices
        self.by_slot: dict[str, list[str]] = {}
        for name in sorted(reading.scores):
            self.by_slot.setdefault(slot_of(name), []).append(name)

    def s(self, name: str) -> float:
        return self.weights.of(slot_of(name)) * self.reading.score(name)

    def positive(self, slot: str) -> list[str]:
        return [name for name in self.by_slot.get(slot, ()) if self.reading.score(name) > 0]

    def stated_ways(self) -> list[tuple[int, int | None, float]]:
        """How the reading asks a figure stated: (power of ten of its unit or 0, decimal places or None, score). The
        likeliest unit and the likeliest rounding it scores above zero, together and, since a sheet may already hold
        its figures in the unit asked, the rounding alone."""
        def best(slot: str) -> tuple[int, float] | None:
            names = sorted(self.positive(slot), key=lambda name: (round(-self.s(name), _ROUND), name))
            return (int(names[0].split(":", 1)[1]), self.s(names[0])) if names else None
        unit, places = best(SLOT_UNIT), best(SLOT_PLACES)
        ways = []
        if unit is not None and unit[0] in STATED_POWERS:
            ways.append((unit[0], places[0] if places else None, unit[1] + (places[1] if places else 0.0)))
        if places is not None:
            ways.append((0, places[0], places[1]))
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

    def range_ends(self) -> tuple[float, float] | None:
        """The range the reading reads: its two likeliest stated numbers, low first, where the order call's range question
        reads a range (comparison:between above zero) and they differ; else None."""
        if self.s(coordinate(SLOT_COMPARISON, BETWEEN)) <= 0:
            return None
        stated = sorted(self.positive(SLOT_NUMBER), key=lambda name: (round(-self.s(name), _ROUND), name))[:2]
        ends = sorted(float(name.split(":", 1)[1]) for name in stated)
        return (ends[0], ends[1]) if len(ends) == 2 and ends[0] < ends[1] else None

    def stated_ranges(self) -> set[tuple[float, float]]:
        """The ranges the reading reads, each as its two ends, low first: the range between two stated numbers
        (range_ends) and each period it scores that spans whole years, from one year to a later one ("from 2018 through
        2026", the period 2018-01-01..2026-12-31)."""
        out = {ends} if (ends := self.range_ends()) is not None else set()
        for name in self.positive(SLOT_PERIOD):
            span = period_from_name(name.split(":", 1)[1])
            if span.kind == P_RANGE and span.start and span.end and span.start[4:] == "-01-01" and span.end[4:] == "-12-31" and span.start[:4] < span.end[:4]:
                out.add((float(span.start[:4]), float(span.end[:4])))
        return out

    def one_of_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """"Germany or France", "1994 or 2009": a column whose values the reading scores positively, two or more of them,
        kept as one condition; each pair of its three likeliest values, and, where it holds three or more, all of them
        together, up to NAMED_VALUES_MOST ("the Senate's salaries across Collin, Dallas and Denton counties", "coal,
        petroleum liquids, petroleum coke and natural gas": the reading's set question reads up to NAMED_VALUES_MOST values
        as named together, and pairs alone built no reading of three; fresh dev, 2026-11-29), and only where the reading's count
        of the values the question names is three or more (named:many, closed.named_count_scores): without it a third
        value that scored beside a named pair made a set of three ("Greene and New York counties" took New York City's
        region too), as did kinds a question only means ("networks that do not air sports"). Not in a column of dates or of
        figures: "April through June of 2024" is a period, and its three months named as values took every year's;
        "a finish time under 46:58" is a comparison, and four of the times under it named as values counted four
        (WikiTableQuestions dev nt-8956). A value is read as Equals reads it:
        a number in a number column as a number, any other as its text. A number is chosen among only where the question
        writes it (a number it states, or a year): "more than 1 existing loan" names no "2 or 3". Two values that are the
        ends of a range the reading reads (stated_ranges: "from 2018 through 2026") are that range, no choice of the two:
        an average over the years 2018 and 2026 crowded out the one over the years from 2018 to 2026 (fresh dev FD-0582)."""
        prefix = f"{table.id}."
        ranges = self.stated_ranges()
        written = {float(name.split(":", 1)[1]) for name in self.positive(SLOT_NUMBER)}
        written |= {float(body) for body in (name.split(":", 1)[1] for name in self.positive(SLOT_PERIOD)) if body.isdigit()}
        stated: dict[int, list[str | float]] = {}
        known: dict[tuple[int, bool], set] = {}      # (column, whether numbers) -> the values stated so far, as they are compared
        many = self.s(coordinate(SLOT_NAMED, MANY_NAMED)) > 0
        for name in sorted(self.positive(SLOT_VALUE), key=lambda name: (round(-self.s(name), _ROUND), name)):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            if not 0 <= position < len(table.columns):
                continue
            number = _number_or_none(value)
            held = number if number is not None and position in index.number_columns and table.columns[position].kind == "number" else value
            if number is not None and number not in written:
                continue
            compared = held if isinstance(held, float) else fold(held)
            seen = known.setdefault((position, isinstance(held, float)), set())
            if compared not in seen:
                seen.add(compared)
                stated.setdefault(position, []).append(held)
        out = []
        for position, values in sorted(stated.items()):
            for kind in (str, float):
                named = [value for value in values if isinstance(value, kind)]
                top = named[:3]
                for i in range(len(top)):
                    for j in range(i + 1, len(top)):
                        pair = tuple(sorted((top[i], top[j]), key=fold if kind is str else None))
                        numbers = [_number_or_none(str(value)) for value in pair]
                        if None not in numbers and tuple(sorted(numbers)) in ranges:
                            continue
                        out.append(index.atom_of(OneOf(Col(table.id, position), pair), position))
                        # the lines of neither value ("outside Manhattan and Brooklyn"), where the reading holds a negation
                        if self.late and kind is str and self.reading.score(coordinate(SLOT_COMPARISON, NE)) > 0:
                            out.append(index.atom_of(NotEquals(Col(table.id, position), pair[0], pair[1:]), position))
                # not a column of dates or of figures: "April through June" is a period and "under 46:58" a comparison,
                # each read by its own condition; their values named one by one are examples, NAMED_VALUES_MOST at most
                # and only where the reading's count of the values the question names is three or more (named:many):
                # the count opens the set and scores nothing, so the set stands by its values' scores as a pair does
                if len(named) >= 3 and many and position not in index.date_columns and position not in index.number_columns:
                    out.append(index.atom_of(OneOf(Col(table.id, position), tuple(sorted(named[:NAMED_VALUES_MOST], key=fold if kind is str else None))), position))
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
        names holds no run."""
        prefix = f"{table.id}."
        candidates: list[tuple[float, str, int, str]] = []     # (score, coordinate, column, the value it names)

        def runs_in(position: int) -> bool:
            return 0 <= position < len(table.columns) and position not in index.date_columns and table.columns[position].kind != "number"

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
            placed: list[tuple[tuple[str, ...], int, str]] = []
            for value, name in held:
                for ordered, at in self._run_lists(table, position, value):
                    placed.append((ordered, at, name))
                    for run in (ordered[at:], ordered[at + 1:], ordered[:at + 1], ordered[:at]):
                        if len(run) >= 2:
                            runs.setdefault(tuple(sorted(run, key=fold)), (filtered, name))
            for (first, a, name_a), (second, b, name_b) in combinations(placed, 2):
                if first == second and a != b:
                    run = first[min(a, b):max(a, b) + 1]
                    runs.setdefault(tuple(sorted(run, key=fold)), (filtered, name_a, name_b))
            for values, names in runs.items():
                out.append(Atom(index.stated(OneOf(column, values)), position, names, run=True))
        return out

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
        for name in sorted(self.positive(SLOT_NUMBER), key=lambda name: (round(-self.s(name), _ROUND), name)):
            value = float(name.split(":", 1)[1])
            if value.is_integer() and 2 <= value <= RANK_COUNT_MOST and value not in apart and int(value) not in {n for n, _ in out}:
                out.append((int(value), name))
        return out[:2]

    def stated_bands(self) -> list[tuple[tuple[float, ...], str]]:
        """The ranges the question states for a number column's groups (words.py reads them), with the coordinate that
        states them; the likeliest."""
        names = sorted(self.positive(SLOT_BANDS), key=lambda name: (round(-self.s(name), _ROUND), name))
        return [(bands_named(name.split(":", 1)[1]), name) for name in names[:1]]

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
            out.setdefault(atom.condition, atom)
        for atom in self.either_atoms(table, index, list(out.values())):
            out.setdefault(atom.condition, atom)
        for atom in self.both_atoms(table, index, list(out.values())):
            out.setdefault(atom.condition, atom)
        held = [(_Option(self.atom_score(atom), atom), _atom_order(table, atom)) for atom in out.values()]
        held.sort(key=lambda item: (round(-item[0].score, _ROUND), item[1]))
        return [option for option, _ in held]

    def atom_score(self, atom: Atom) -> float:
        return sum(self.s(name) for name in atom.names) + (RUN_PRIOR if atom.run else 0.0)

    def kind(self, slot: str, value: str) -> float:
        """What the kinds call reads of one kind of question (closed.kinds_scores), for the kinds list alone
        (engine/program/answer.py): a kind's forms are built for no stock list and no late list, whatever its reading
        holds."""
        return self.s(coordinate(slot, value)) if self.kinds else 0.0

    def own_bounds(self) -> dict[float, set[str]]:
        """Each number the compared call reads as a bound, with the comparison it reads for it (bounds:<number>=<comparison>),
        where it reads two or more numbers so (bounds:each); empty otherwise."""
        own: dict[float, set[str]] = {}
        for name in self.positive(SLOT_BOUNDS) if self.checks.lend else ():
            stated, _, op = name.split(":", 1)[1].partition("=")
            if op:
                own.setdefault(float(stated), set()).add(op)
        return own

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

        Two sides of one column too, where they are the lines outside a range ("an age below 21 or above 38") or the
        texts holding either of two parts ("names that mention james or thomas"), as language.Either takes them: the
        first was answered with one of its two bounds, or with the second bound moved to another column, and the
        second with one of its two words (the generated sweep, 2026-12-23: none of seven right)."""
        if self.kind(SLOT_EITHER, EITHER_OR) <= 0:
            return []
        own = self.own_bounds()
        bounded = lambda condition: isinstance(condition, Compare) and isinstance(condition.number, (int, float))     # noqa: E731
        by_column: dict[Col, list[Atom]] = {}
        sides = [atom for atom in atoms if isinstance(atom.condition, (Equals, NotEquals, Contains, InPeriod, InYears, Compare, Between, IsBlank))
                 and atom.condition.column.position >= 0 and not getattr(atom.condition, "stated", False) and not atom.run and self.atom_score(atom) > 0
                 and not (own and bounded(atom.condition) and float(atom.condition.number) not in own)]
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
            out.append(index.atom_of(Contains(Col(table.id, position), text, anchor), position))
            if not_equal and self.kinds:     # "names that do not mention james": the text cells that do not hold it
                out.append(index.atom_of(Contains(Col(table.id, position), text, anchor, negated=True), position))
        for name in self.by_slot.get(SLOT_VALUE, ()):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            if position < 0 or position >= len(table.columns):
                continue
            number = _number_or_none(value)
            if number is not None and position in index.number_columns and table.columns[position].kind == "number":
                out.append(index.atom_of(Equals(Col(table.id, position), number), position))
                if not_equal and self.late:
                    # "not in third class" over classes 1 to 3: the lines of any other number, scored as the value the
                    # reading names (the question writes no number for the comparison's own coordinates to score)
                    column = Col(table.id, position)
                    out.append(Atom(Compare(column, NE, number), position, (coordinate(SLOT_FILTER, column.name), coordinate(SLOT_COMPARISON, NE), name)))
            else:
                out.append(index.atom_of(Equals(Col(table.id, position), value), position))
                if not_equal:
                    out.append(index.atom_of(NotEquals(Col(table.id, position), value), position))
        out.extend(self.one_of_atoms(table, index))
        out.extend(self.run_atoms(table, index))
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
            dated = [position for position, days in enumerate(table.days) if position not in index.date_columns and self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0 and any(days)]
            for position in (*index.date_columns, *dated):
                if table.table.columns[position].kind != V_NUMBER:
                    out.extend(index.atom_of(InPeriod(Col(table.id, position), span), _MONTHDAY_GROUP - position) for span in monthdays)
        if periods:
            # a column the sheet types as dates; or one the reading itself asks to filter that holds any day
            named = [position for position, days in enumerate(table.days) if position not in index.date_columns and self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0 and any(days)]
            for position in (*index.date_columns, *named):
                col = Col(table.id, position)
                # days of the week are a condition of their own beside the column's period ("weekend sales in March")
                # a day of the week is read of written dates, never of a number column's serial days (a salary of 45,000)
                out.extend(index.atom_of(InPeriod(col, span), position if span.weekdays is None else _WEEKDAY_GROUP - position) for span in periods
                           if span.weekdays is None or table.table.columns[position].kind != V_NUMBER)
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
            own = self.own_bounds()
            for position in index.number_columns:
                col = Col(table.id, position)
                ops = [op for op in asked if op in COMPARE_OPS and not (op == EQ and position in index.few_numbers)]     # a few-valued column states its values as Equals
                for number in (*numbers, *_in_seconds(numbers, table, position)):
                    out.extend(index.atom_of(Compare(col, op, number), position) for op in ops if number not in own or op in own[number])
            # two bounds of one column ("at least 50 but under 70 mph"): a number the compared call reads from below and
            # a higher one it reads from above are one column's range, each end open or kept as its comparison says
            lows = sorted((number, op) for number, held in own.items() for op in held if op in (GT, GE))
            highs = sorted((number, op) for number, held in own.items() for op in held if op in (LT, LE))
            for low, low_op in lows:
                for high, high_op in highs:
                    if low < high and (low_op == GT or high_op == LT):     # both ends kept is the range the range question reads (Between)
                        out.extend(index.atom_of(Between(Col(table.id, position), low, high, open_low=low_op == GT, open_high=high_op == LT), position) for position in index.number_columns)
            # a text's length against a stated number ("names of more than 29 characters", "reviews under 50 words"):
            # only where the kinds call reads the question as measuring a text by its length, of the columns it can mean,
            # and under the comparisons the reading names; a length stated with none is that length ("titles of 3
            # words"), so the number a rank counts its lines by ("the 3 longest posts") fills no list with comparisons
            for column, characters, _asked in self.lengths_asked(table):
                measure = Words(column, characters=characters)
                out.extend(index.atom_of(CompareLength(measure, op, number), _LENGTH_GROUP - column.position)
                           for op in (named or (EQ,)) if op in COMPARE_OPS for number in numbers if number not in own or op in own[number])
            # a line's days between two of its date columns against a stated number ("how many talks took more than 104
            # days from recorded date to published date"): only where the kinds call reads the lines kept so
            # (apart:lines above zero), of the date columns the reading likeliest filters by, in each order, under the
            # comparisons the reading names; a number of days stated with none is that number
            for option in self.days_apart(table, index, SLOT_FILTER) if self.kind(SLOT_APART, APART_LINES) > 0 else ():
                out.extend(index.atom_of(CompareDays(option.payload, op, number), _APART_GROUP)
                           for op in (named or (EQ,)) if op in COMPARE_OPS for number in numbers if number not in own or op in own[number])
        # a range between the two likeliest numbers the question states, both ends kept ("a score between 300 and 310"):
        # only where the order call's range question reads one
        ends = self.range_ends()
        if ends is not None:
            out.extend(index.atom_of(Between(Col(table.id, position), ends[0], ends[1]), position) for position in index.number_columns)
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
                if table.columns[position].kind == "number" and self.named_column(column) > 0:
                    out.extend(index.atom_of(CompareOwn(column, op, function), _OWN_GROUP - position) for op in ((EQ,) if function in OWN_ENDS else bounds))
            # a date column's lines in the latest or the earliest year, or month, its days hold ("published in the last
            # year of the data"): the same end, of a date the reading names; which grain is the choice's to read
            for position in sorted(index.date_columns) if function in OWN_ENDS else ():
                column = Col(table.id, position)
                if self.named_column(column) > 0:
                    out.extend(index.atom_of(CompareOwn(column, EQ, function, grain), _OWN_GROUP - position) for grain in BREAKDOWN_GRAINS)
        # a bound that is a multiple of the column's own figure ("an age more than twice the average", "at least half
        # the highest age"): only where the kinds call reads a multiple, of each figure it reads of a column's own, for
        # the number columns the reading names and under the comparisons a bound is read under above. A multiple of
        # the highest or the lowest is a bound as the average's is. Read as the number it states, "half" gave 'Age is
        # at least 0.5', and with no number to hold every line was counted (the generated sweep, 2026-12-23).
        multiples = [factor for factor in MULTIPLES if self.kind(SLOT_MULTIPLE, number_text(factor)) > 0]
        for factor in multiples:
            for function in (*OWN_BOUNDS, *OWN_ENDS):
                if self.kind(SLOT_OWN, function) <= 0:
                    continue
                for position in sorted(index.number_columns):
                    column = Col(table.id, position)
                    if table.columns[position].kind == "number" and self.named_column(column) > 0:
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
                if table.columns[position].kind == "number" and self.named_column(column) > 0:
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
                    if table.columns[position].kind == "number" and self.named_column(column) > 0:
                        out.append(index.atom_of(CompareOwn(column, BETWEEN, AVG, within=percent), _OWN_GROUP - position))
        for comparison in self.positive(SLOT_COMPARISON):
            op = comparison.split(":", 1)[1]
            if "@" in op or op == BETWEEN:
                continue
            scored = sorted((position for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0), key=lambda position: (round(-self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)), _ROUND), table.column_rank[position]))[:self.policy.compared_columns]
            for a in scored:
                out.extend(index.atom_of(CompareColumns(Col(table.id, a), op, Col(table.id, b)), a) for b in scored if a != b)
                # a multiple of the other column's number on the line ("the age at least double the fare" was answered
                # 'Age is at least Fare', 593 for 412; the generated sweep, 2026-12-23): only where the kinds call reads
                # a multiple, under a comparison a bound is read under
                out.extend(index.atom_of(CompareColumns(Col(table.id, a), op, Col(table.id, b), factor=factor), a) for factor in multiples if op in (GT, GE, LT, LE) for b in scored if a != b)
        out.extend(self.line_compared_atoms(table, index))
        for blank in self.positive(SLOT_BLANK):
            word = blank.split(":", 1)[1]
            if word == "number":
                out.extend(index.atom_of(IsNumber(Col(table.id, position)), position) for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0)
            else:
                out.extend(self._blank_atom(table, index, position, filled=word == "filled") for position in range(len(table.columns)))
                out.extend(self.empty_list_atoms(table, index, filled=word == "filled"))
        # a part of the day a column of times falls in ("how many respondents have a submitted at before 6 am", "...
        # between 9 am and 5 pm"): only where the kinds call reads an hour the part starts at or ends before (the
        # generated sweep over DataBench's training tables, 2026-12-23: each was answered by every line or a day's)
        out.extend(index.atom_of(part, _HOUR_GROUP - part.column.position) for part in self.hours_asked(table))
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
        (DataBench dev 056_Emoji/2, 2026-12-02: no such food, answered). By the cells alone."""
        column = Col(table.id, position)
        atom = index.atom_of(IsBlank(column, filled=filled), position)
        if position in index.number_columns:
            every = (1 << len(table.lines)) - 1
            if index.mask(IsBlank(column, filled=True)) == every and index.mask(Compare(column, EQ, 0.0)):
                return Atom(Compare(column, NE if filled else EQ, 0.0), position, atom.names)
        return atom

    def line_compared_atoms(self, table: CatalogTable, index: TableIndex) -> list[Atom]:
        """"More medals than Canada": a comparison the reading names, against a text value it names on this table that
        one data line holds (the line; "not much competition" names a category, not a line), for the number columns it
        reads likeliest as filter or measure; the two likeliest values, three columns. Before or after it, the lines
        listed before or after that line too, by their place ("how many movies was she in before Vampire Family"), from a
        value that is no date. A day whose side the side call settled (closed.side_record) is a time and names no line:
        "how many orders have come in since December 14" kept the orders whose No. is above that of December 14's one
        order, the days after it again under another name (2026-12-26)."""
        asked = [op for op in dict.fromkeys(name.split(":", 1)[1] for name in self.positive(SLOT_COMPARISON)) if op in COMPARE_OPS]
        if not asked:
            return []
        prefix = f"{table.id}."
        settled = [period_from_name(name.split(":", 1)[1]) for name in self.positive(SLOT_SETTLED)]
        named: list[tuple[int, str]] = []
        for name in sorted(self.positive(SLOT_VALUE), key=lambda name: (round(-self.s(name), _ROUND), name)):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            lines = index.value_lines.get(position, {}).get(fold(value), ())
            if position in index.date_columns and any(span.start <= (table.days[position][i] or "") <= (span.end or span.start) for i in lines for span in settled):
                continue
            names_one_line = sum(table.reads_as_record[i] for i in lines) == 1
            if 0 <= position < len(table.columns) and position not in index.number_columns and _number_or_none(value) is None and names_one_line:
                named.append((position, value))
        if not named:
            return []
        def read(position: int) -> float:
            col = Col(table.id, position).name
            return max(self.s(coordinate(SLOT_FILTER, col)), self.s(coordinate(SLOT_MEASURE, col)))
        columns = sorted(index.number_columns, key=lambda position: (round(-read(position), _ROUND), table.column_rank[position]))[:3]
        # never from a date: a date names a time, which a period before or after it reads (InPeriod)
        placed = [index.atom_of(CompareLine(LineOrder(table.id), op, Col(table.id, key), value), _PLACE_GROUP)
                  for op in asked if op in (LT, GT) for key, value in named[:2] if key not in index.date_columns]
        return [index.atom_of(CompareLine(Col(table.id, position), op, Col(table.id, key), value), position)
                for op in asked for key, value in named[:2] for position in columns] + placed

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
            sided = self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, start.payload.name))) if slot == SLOT_MEASURE else 0.0
            options.append(_Option(start.score + end.score + sided, DaysBetween(start.payload, end.payload)))
        rank = table.column_rank
        return sorted(options, key=lambda option: (round(-option.score, _ROUND), rank[option.payload.start.position], rank[option.payload.end.position]))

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

    def measure_options(self, table: CatalogTable, index: TableIndex, *, dates: bool = False, arithmetic: bool = True) -> list[_Option]:
        """Measures: a number column; two under an operator; peers added across; a size; for a rank, a date column read as its day."""
        key = (table.id, "measures", dates, arithmetic)
        held = self.slots.get(key)
        if held is not None:
            return held
        columns = self.column_options(table, index.number_columns, SLOT_MEASURE)
        options = list(columns)
        size = self.s(coordinate(SLOT_SIZE, EACH_BY_SIZE))
        options.extend(_Option(option.score + size, Size(option.payload)) for option in columns)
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
            options.extend(self.percent_options(top, [option for option in columns if option.payload.position in index.rate_columns], index))
            if coordinate(SLOT_ROW_OP, PLUS) in self.reading.scores:
                weight = self.s(coordinate(SLOT_ROW_OP, PLUS))
                for peers in self.across_options(table, index):
                    options.append(_Option(peers.score + weight, Across(tuple(Col(table.id, position) for position in peers.payload))))
        if dates:
            options.extend(_Option(self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position))) for position in index.date_columns)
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
                share = PercentOf(a.payload, b.payload)
                options.append(_Option(a.score + b.score + weight, share))
                for op in (MINUS, PLUS):
                    if op in weights:
                        sided = self.s(coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, a.payload.name))) if op == MINUS else 0.0
                        options.append(_Option(a.score + b.score + weight + weights[op] + sided, RowArithmetic(a.payload, op, share)))
        return options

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
            slot = _Conditions(keep, count, index, table, self.set_score, self.checks, any_line=any_line)
        self.slots[key] = slot
        return slot

    def condition_frames(self, base: float, slots: tuple, build, table: CatalogTable, index: TableIndex, atoms: list[_Option], *, min_conditions: int = 0, max_policy: int = 3, rank: bool = False, any_line: bool = False, choices: bool = False) -> list[_Frame]:
        """One frame per number of conditions, fewest first. Past max_policy, only conditions the reading scores strongly."""
        frames = []
        for count in range(min_conditions, 7):
            total = base + self.s(coordinate(SLOT_CONDITIONS, table.id, count))
            if count == 0:
                frames.append(_Frame(total, slots, lambda options, b=build: b(options, ())))
                continue
            if count > max_policy and count <= 3:
                slot = _Conditions([option for option in (atoms if choices else self.without_choices(atoms)) if option.score >= self.policy.strong_condition], count, index, table, self.set_score, self.checks, any_line=any_line)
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
        frames += self.condition_frames(listed, (columns,), lambda options, where: Show(table.id, (options[0],), where, listing=True), table, index, atoms, max_policy=2)
        together = [option for option in shown if len(option.payload) > 1]     # columns the reading names together (shown_options)
        for size in (2, 3):     # and the table's top columns, as many as the reading says are shown together, however firmly each is named
            top = tuple(sorted((option.payload for option in columns[:size]), key=lambda column: column.position))
            if len(top) == size and self.reading.score(shown_together(top)[0]) > 0 and all(option.payload != top for option in together):
                together.append(_Option(sum(s(coordinate(SLOT_SHOWN, column.name)) for column in top) + sum(s(name) for name in shown_together(top)) + self.type_score(answer_type_of(Show(table.id, top), self.decoder.catalog.column_kind)), top))
        together.sort(key=lambda option: (round(-option.score, _ROUND), len(option.payload), tuple(sorted(table.column_rank[column.position] for column in option.payload))))
        if together and (s(coordinate(SLOT_LISTING, "yes")) > 0 or self.type_score(A_LIST) > 0):     # only where it asks for a list
            frames += self.condition_frames(listed, (together,), lambda options, where: Show(table.id, options[0], where, listing=True), table, index, atoms, max_policy=2)
        frames += self.absent_frames(table, index, atoms, listed, columns)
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
        # the earliest or the latest day of a date column ("what is the earliest hire date", "when was the last order"):
        # the lowest or the highest of its days, answered as a date. Until 2026-12-23 a figure read number columns only,
        # so the reading's own lowest of a date column built nothing and the answer was every different date.
        # a column the sheet types as dates, or one holding days that the reading itself names as the measure (a date
        # column most of whose cells say "n/a" is typed as text: "the earliest due date" read another column's)
        named = [position for position, days in enumerate(table.days) if position not in index.date_columns and any(days) and s(coordinate(SLOT_MEASURE, Col(table.id, position).name)) > 0]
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
        frames += self.condition_frames(magnitude, (plain,), lambda options, where: Agg(SUM, options[0], table.id, where, magnitude=True), table, index, placed)
        for function in SERIES_AGGREGATES:     # a median or a standard deviation of a number column: only where the order call's figure question reads one
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(agg + read + self.type_score(A_NUMBER), (plain,), lambda options, where, f=function: Agg(f, options[0], table.id, where), table, index, placed)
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
        spans = self.days_apart(table, index, SLOT_MEASURE) if apart > 0 else []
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
        # call reads it (extent:year, extent:year_month above zero)
        for grain in BREAKDOWN_GRAINS:
            covered = self.kind(SLOT_EXTENT, grain)
            dated_keys = [option for option in keys if option.payload.position in index.date_columns] if covered > 0 else []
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
        dated_per = [option for option in per_keys if option.payload.position in index.date_columns and table.own_days(option.payload.position) is not None]
        for grain in BREAKDOWN_GRAINS if dated_per else ():
            if self.kind(SLOT_PER, COUNT) > 0:
                frames += self.condition_frames(averaged + self.kind(SLOT_PER, COUNT) + s(coordinate(SLOT_AGGREGATE, COUNT)), (dated_per,),
                                                lambda options, where, g=grain: _group_average(table.id, COUNT, None, options[0], where, g, table.own_days(options[0].position)),
                                                table, index, placed, max_policy=2)
            if self.kind(SLOT_PER, SUM) > 0:
                frames += self.condition_frames(averaged + self.kind(SLOT_PER, SUM) + s(coordinate(SLOT_AGGREGATE, SUM)), (dated_per, plain),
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
        for direction in DIRECTIONS:
            turn = rank + s(coordinate(SLOT_DIRECTION, direction))
            line = turn + s(coordinate(SLOT_ENTITY, ENTITY_LINE))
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
            sized = group + s(coordinate(SLOT_AGGREGATE, SUM)) + s(coordinate(SLOT_SIZE, BY_SIZE))
            frames += self.condition_frames(sized, (group_keys, plain), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, by_size=True), table, index, atoms, rank=True, max_policy=2)
            counted = group + s(coordinate(SLOT_AGGREGATE, COUNT))
            frames += self.condition_frames(counted, (group_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT), table, index, atoms, rank=True, max_policy=2, choices=True)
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
                band_keys = [option for option in figure_keys if option.payload.position in index.number_columns][:BAND_KEYS_MOST]
                frames += self.condition_frames(banded, (band_keys,), lambda options, where, d=direction, b=bands: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, bands=b), table, index, atoms, rank=True, max_policy=2, choices=True)
                for n, several in self.rank_counts(apart=bands):
                    frames += self.condition_frames(banded + s(several), (band_keys,), lambda options, where, d=direction, b=bands, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n, bands=b)), table, index, atoms, rank=True, max_policy=2)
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
            # name), and was answered unwarned wrong where the day's groups had erred.
            dated_keys = [option for option in group_keys if option.payload.position in index.date_columns]
            for grain in (GRAIN_YEAR, GRAIN_CALENDAR_MONTH) if dated_keys else ():
                frames += self.condition_frames(counted, (dated_keys,), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, grain=g), table, index, atoms, rank=True, max_policy=2)
                summed_by = group + s(coordinate(SLOT_AGGREGATE, SUM))
                frames += self.condition_frames(summed_by, (dated_keys, measures), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, grain=g), table, index, atoms, rank=True, max_policy=2)
                # and by an average, a lowest or a highest ("which year has the highest average rating"), only where the
                # reading holds that figure: until 2026-12-23 the day's own groups alone were ranked by one, and the
                # question was answered with a single date (the generated sweep: none of 3 right)
                for function in (AVG, MIN, MAX) if self.kinds else ():
                    figured_by = s(coordinate(SLOT_AGGREGATE, function))
                    if figured_by > 0:
                        frames += self.condition_frames(group + figured_by, (dated_keys, plain), lambda options, where, d=direction, g=grain, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, grain=g), table, index, atoms, rank=True, max_policy=2)
            if weekday > 0 and dated_keys:     # "which day of the week has the most trips", "the weekday with the highest average fare": the day's name the answer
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
                frames += self.condition_frames(line + many, (shown, rank_measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n)), table, index, atoms, rank=True)
                worded = [option for option in rank_measures if isinstance(option.payload, Words)]
                if worded:     # "the word counts of the 3 longest posts": the figures themselves, which no column shows
                    frames += self.condition_frames(line + many + self.type_score(A_NUMBER), (worded,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[0], (), count=n)), table, index, atoms, rank=True)
                frames += self.condition_frames(counted + many, (group_keys,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n)), table, index, atoms, rank=True, max_policy=2)
                if pair_keys:     # "the 3 most common combinations of education and marital status"
                    frames += self.condition_frames(counted + many, (pair_keys,), lambda options, where, d=direction, n=n: _pair_rank(table.id, d, where, None, options[0], COUNT, count=n), table, index, atoms, rank=True, max_policy=2)
                if listed_keys:     # the top items of a list column
                    frames += self.condition_frames(counted + many, (listed_keys,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n, items=True)), table, index, atoms, rank=True, max_policy=2)
                summed = group + s(coordinate(SLOT_AGGREGATE, SUM)) + many
                frames += self.condition_frames(summed, (group_keys, measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, count=n)), table, index, atoms, rank=True, max_policy=2)
                for function in (AVG, MIN, MAX):     # "the bottom 2 branches by average rating"
                    figured = group + s(coordinate(SLOT_AGGREGATE, function)) + many
                    frames += self.condition_frames(figured, (group_keys, plain), lambda options, where, d=direction, n=n, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, count=n)), table, index, atoms, rank=True, max_policy=2)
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
        # a check or a calc spends the comparison in its head: a line comparison inside one of its sides would read it twice
        unlined = [option for option in atoms if not isinstance(option.payload.condition, CompareLine)]
        frames += self.calc_frames(table, index, unlined, measures, plain)
        frames += self.check_frames(table, index, unlined, measures, plain)
        frames += self.breakdown_frames(table, index, atoms, measures, plain, group_keys, unit)
        return frames

    def groups_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], distinct: float, listed: float | None, keys: list[_Option], columns: list[_Option],
                      wrap=None) -> list[_Frame]:
        """The groups of a key column kept by a figure of their own (language.Groups), counted and listed, only where
        the kinds call reads the question so (a groups coordinate above zero): "how many song titles appear more than
        once", "which countries have more than 10 billionaires". Counted, they stand where a distinct count of the key
        stands (``distinct``, the key its measure: ``keys``); listed, where a list of it stands (``listed``, the key
        shown: ``columns``; None builds no list). A stated number is each of the likeliest the reading scores above
        zero (STATED_GROUPS_MOST), under each comparison it names, or any when it names none, as a condition reads it
        (reading_atoms); a total or an average is of a number column the reading asks to filter. ``wrap`` makes the
        program of the counted groups, where it is not the count itself (a yes or no of any or none: check_frames)."""
        s = self.s
        frames: list[_Frame] = []
        made = (lambda groups: groups) if wrap is None else (lambda groups: None if groups is None else wrap(groups))     # noqa: E731
        numbers = sorted(self.positive(SLOT_NUMBER), key=lambda name: (round(-s(name), _ROUND), name))[:STATED_GROUPS_MOST]
        asked = [op for op in dict.fromkeys(name.split(":", 1)[1].split("@", 1)[0] for name in self.positive(SLOT_COMPARISON)) if op in COMPARE_OPS] or list(COMPARE_OPS)
        figures = self.column_options(table, index.number_columns, SLOT_FILTER)
        for kind in (KEPT_REPEATED, KEPT_SINGLE, *KEPT_STATED):
            kept = self.kind(SLOT_GROUPS, kind)
            if kept <= 0:
                continue
            if kind not in KEPT_STATED:
                frames += self.condition_frames(distinct + kept, (keys,), lambda options, where, k=kind: made(_kept_groups(table, options, k, None, None, where, False)), table, index, atoms, max_policy=2)
                if listed is not None:
                    frames += self.condition_frames(listed + kept, (columns,), lambda options, where, k=kind: _kept_groups(table, options, k, None, None, where, True), table, index, atoms, max_policy=2)
                continue
            for name in numbers:
                number = float(name.split(":", 1)[1])
                for op in asked:
                    stated = kept + s(name) + s(coordinate(SLOT_COMPARISON, op))
                    slots = lambda held: (held,) if kind == COUNT else (held, figures)     # noqa: E731
                    build = lambda options, where, k=kind, o=op, n=number, listing=False: _kept_groups(table, options, k, o, n, where, listing)     # noqa: E731
                    frames += self.condition_frames(distinct + stated, slots(keys), lambda options, where, b=build: made(b(options, where)), table, index, atoms, max_policy=2)
                    if listed is not None:
                        frames += self.condition_frames(listed + stated, slots(columns), lambda options, where, b=build: b(options, where, listing=True), table, index, atoms, max_policy=2)
        # the groups whose average is above or below the measure's overall average ("how many seasons have an average
        # tmin above the overall average tmin" counted the seasons: the generated sweep's second round, 2026-12-23,
        # none of 12 right), under each comparison the reading names above or below, else both
        overall = self.kind(SLOT_GROUPS, KEPT_OVERALL)
        for op in ([op for op in asked if op in (GT, GE, LT, LE)] or [GT, LT]) if overall > 0 else ():
            stated = overall + s(coordinate(SLOT_COMPARISON, op))
            build = lambda options, where, o=op, listing=False: _kept_groups(table, options, KEPT_OVERALL, o, None, where, listing)     # noqa: E731
            frames += self.condition_frames(distinct + stated, (keys, figures), lambda options, where, b=build: made(b(options, where)), table, index, atoms, max_policy=2)
            if listed is not None:
                frames += self.condition_frames(listed + stated, (columns, figures), lambda options, where, b=build: b(options, where, listing=True), table, index, atoms, max_policy=2)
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
        # a median or a standard deviation for each group ("median unit price by branch", which the one median of the
        # column answered: the generated sweep's second round, 2026-12-23, none of its two right), on the kinds list,
        # only where the order call's figure question reads one
        for function in SERIES_AGGREGATES if self.kinds else ():
            read = s(coordinate(SLOT_AGGREGATE, function))
            if read > 0:
                frames += self.condition_frames(each + read + self.type_score(A_NUMBER), (grouped, plain), lambda options, where, f=function: _figure_of_groups(table, index, _per_unit(Breakdown(f, options[1], table.id, (options[0],), where), unit, index)), table, index, atoms, max_policy=2, choices=True)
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
        # a date key grouped by its month or year ("orders per month", "hires per year"): offered beside the day's own
        # groups, under the same scores
        dated = [option for option in grouped if option.payload.position in index.date_columns]
        for grain in BREAKDOWN_GRAINS if dated else ():
            for function in NUMBER_AGGREGATES:
                base = each + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
                figures = measures if function == SUM else plain
                frames += self.condition_frames(base, (dated, figures), lambda options, where, f=function, g=grain: _per_unit(Breakdown(f, options[1], table.id, (options[0],), where, grain=g), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted, (dated,), lambda options, where, g=grain: Breakdown(COUNT, None, table.id, (options[0],), where, grain=g), table, index, atoms, max_policy=2)
        # a date key grouped by its day of the week ("sales by day of the week"): only where the kinds call reads it
        weekday = self.kind(SLOT_GRAIN, GRAIN_WEEKDAY)
        if weekday > 0 and dated:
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

    def check_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], measures: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """A yes or no: whether any or no kept line exists, whether every base line also meets one more condition, and
        an aggregate or a count against a number the question states. Spent only when the reading names the check form,
        which CLEF's reading can and the small reader cannot (its form head is the four FORMS)."""
        if coordinate(SLOT_FORM, CHECK) not in self.reading.scores:
            return []
        s = self.s
        base = s(coordinate(SLOT_FORM, CHECK)) + s(coordinate(SLOT_TABLE, table.id)) + self.type_score(A_YES_NO)
        counted = s(coordinate(SLOT_AGGREGATE, COUNT))
        frames: list[_Frame] = []
        group_keys = self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE) if self.kinds and self.positive(SLOT_GROUPS) else []
        for quantifier in (ANY, NO):
            head = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + counted
            frames += self.condition_frames(head, (), lambda options, where, q=quantifier: Check(q, Agg(COUNT, None, table.id, where)), table, index, atoms, min_conditions=1, max_policy=2)
            unheld = self.unheld_options(table, index) if self.late else []
            if unheld:
                frames.append(_Frame(head + s(coordinate(SLOT_CONDITIONS, table.id, 1)), (unheld,), lambda options, q=quantifier: Check(q, Agg(COUNT, None, table.id, (options[0],)))))
            # some group, or none, kept by a figure of its own ("does any name appear more than once"): the kept groups
            # counted against zero, only where the kinds call reads groups so kept (groups_frames)
            kept_groups = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
            frames += self.groups_frames(table, index, atoms, kept_groups, None, group_keys, [], wrap=lambda groups, q=quantifier: Check(q, groups))
            # some, or none, of a figure ("did Oregon report any cases that week"): its total over the kept lines against zero
            some = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + s(coordinate(SLOT_AGGREGATE, SUM))
            frames += self.condition_frames(some, (plain,), lambda options, where, q=quantifier: Check(q, Agg(SUM, options[0], table.id, where)), table, index, atoms, min_conditions=1, max_policy=2)
        every = base + s(coordinate(SLOT_QUANTIFIER, EVERY)) + counted
        for at in range(3):          # which kept condition is the one every base line must also meet
            frames += self.condition_frames(every, (), lambda options, where, i=at: _every(table.id, where, i), table, index, atoms, min_conditions=at + 1, max_policy=2)
        # the way a check compares, each with its score: the ways the reading holds above zero, or, where it holds none,
        # above, below and equal alike unscored. The comparison slot asks how a question restricts rows and offers no
        # equal, so where it reads no way, equal (no coordinate, 0) stood above above and below (a large negative
        # each): "did production exceed consumption" was read as whether they are equal (FD-0387, FD-0241, FD-0578)
        ways = {op: self.s(coordinate(SLOT_COMPARISON, op)) for op in CHECK_OPS if coordinate(SLOT_COMPARISON, op) in self.reading.scores and self.s(coordinate(SLOT_COMPARISON, op)) > 0} or dict.fromkeys((GT, LT, EQ), 0.0)
        asked = list(ways)
        versus = base + s(coordinate(SLOT_QUANTIFIER, VERSUS))
        # a versus the question names in its own two words ("more or less than 2126") is also built in those words, each
        # versus below once, scored by the words in place of a comparison
        said = self.said_words()
        counted_columns = self.column_options(table, [column.position for column in table.columns], SLOT_MEASURE)
        left_plain = self.left_columns(plain, SLOT_MEASURE)     # a share's two sides are columns, as a calc's share of a whole reads them
        for stated in self.positive(SLOT_NUMBER)[:2]:
            number = float(stated.split(":", 1)[1])
            for op in asked:
                head = versus + ways[op] + s(stated)
                for function in NUMBER_AGGREGATES:
                    frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain,), lambda options, where, f=function, o=op, n=number: Check(VERSUS, Agg(f, options[0], table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                frames += self.condition_frames(head + counted, (), lambda options, where, o=op, n=number: Check(VERSUS, Agg(COUNT, None, table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                # the share of the lines the conditions keep, of every line or of the lines one of two conditions keeps,
                # against a share the question states ("do more than half of the patients have more than 3
                # pregnancies": the half was read as a bound of the column, or the count compared with 0.5; the
                # generated sweep's second round, 2026-12-23, none of 4 right): on the kinds list, a stated number
                # between 0 and 1
                if self.kinds and 0 < number < 1:
                    for whole in (None, 0, 1):
                        frames += self.condition_frames(head + counted, (), lambda options, where, o=op, n=number, w=whole: _share_of_lines(table.id, where, o, n, w), table, index, atoms,
                                                        min_conditions=1 if whole is None else 2, max_policy=2)
                # how many different values a column holds, against the number ("are there more than 3 regions?")
                frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)), (counted_columns,), lambda options, where, o=op, n=number: Check(VERSUS, Agg(COUNT_DISTINCT, options[0], table.id, where), op=o, number=n), table, index, atoms, max_policy=2)
                # one total's share of another over the same lines, against the number ("did federal funds account for
                # more than half of the total"): only where the reading holds a division
                if coordinate(SLOT_CALC_OP, OVER) in self.reading.scores:
                    shared = head + s(coordinate(SLOT_CALC_OP, OVER)) + s(coordinate(SLOT_AGGREGATE, SUM))
                    frames += self.condition_frames(shared, (left_plain, plain), lambda options, where, o=op, n=number: _share_versus(table.id, options, where, o, n), table, index, atoms, max_policy=2)
            if said is not None:
                words, spoken = said
                head = versus + spoken + s(stated)
                for function in NUMBER_AGGREGATES:
                    frames += self.condition_frames(head + s(coordinate(SLOT_AGGREGATE, function)), (measures if function == SUM else plain,), lambda options, where, f=function, n=number, w=words: Check(VERSUS, Agg(f, options[0], table.id, where), number=n, said=w), table, index, atoms, max_policy=2)
                frames += self.condition_frames(head + counted, (), lambda options, where, n=number, w=words: Check(VERSUS, Agg(COUNT, None, table.id, where), number=n, said=w), table, index, atoms, max_policy=2)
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
        # 2026-12-24: 20 such questions over 40 tables, none decided right, 11 wrong with no warning)
        for quantifier in (ANY, NO):
            repeated = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT))
            frames += self.condition_frames(repeated, (self.column_options(table, all_positions, SLOT_MEASURE),), lambda options, where, q=quantifier: _checked(q, _kept_groups(table, options, KEPT_REPEATED, None, None, where, False)), table, index, atoms, max_policy=1)
        # one number column on two lines or two sets of lines ("was a's time above b's?")
        shown_numbers = self.column_options(table, index.number_columns, SLOT_SHOWN)
        two = s(coordinate(SLOT_CONDITIONS, table.id, 2))
        summed = s(coordinate(SLOT_AGGREGATE, SUM))
        for held, other in self.contrast_groups(table, self.without_choices(atoms)):
            for op in asked:
                frames.append(_Frame(versus + ways[op] + two, (shown_numbers, held, other), lambda options, o=op: _versus_lines(self.late, table, index, options, o)))
                # the lines of one value against those of another, counted or a measure added ("more reporting entries
                # than domestic flights", "more passengers than domestic flights")
                frames.append(_Frame(versus + ways[op] + two + counted, (held, other), lambda options, o=op: _versus_groups(self.late, table, None, options, o)))
                frames.append(_Frame(versus + ways[op] + two + summed, (plain, held, other), lambda options, o=op: _versus_groups(self.late, table, options[0], options[1:], o)))
                # by their averages ("do superhost listings cost more on average than the others": read as their totals
                # until 2026-12-23, the larger group's total won whatever its average; on the stock list too since
                # 2026-12-24, where two groups are no longer two lines' cells, _versus_lines)
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                    frames.append(_Frame(versus + ways[op] + two + s(coordinate(SLOT_AGGREGATE, AVG)), (plain, held, other), lambda options, o=op: _versus_groups(self.late, table, options[0], options[1:], o, function=AVG)))
            if said is not None:
                frames.append(_Frame(versus + said[1] + two, (shown_numbers, held, other), lambda options, w=said[0]: _versus_lines(self.late, table, index, options, None, w)))
                frames.append(_Frame(versus + said[1] + two + counted, (held, other), lambda options, w=said[0]: _versus_groups(self.late, table, None, options, None, w)))
                frames.append(_Frame(versus + said[1] + two + summed, (plain, held, other), lambda options, w=said[0]: _versus_groups(self.late, table, options[0], options[1:], None, w)))
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:
                    frames.append(_Frame(versus + said[1] + two + s(coordinate(SLOT_AGGREGATE, AVG)), (plain, held, other), lambda options, w=said[0]: _versus_groups(self.late, table, options[0], options[1:], None, w, function=AVG)))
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
                    for op in ways:
                        frames += self.condition_frames(line + s(name) + ways[op] + s(coordinate(SLOT_SHOWN, column.name)), (rank_measures,), lambda options, where, d=direction, c=column, o=op, n=number: _is_number(Rank(ENTITY_LINE, table.id, d, where, options[0], (c,)), o, n), table, index, atoms, rank=True, max_policy=1)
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
        a check's a against b. Each as (left options, right options), columns in the sheet's rank order."""
        by_column: dict[int, list[_Option]] = {}
        for option in self.per_column(atoms, self.policy.calc_values):
            by_column.setdefault(option.payload.group, []).append(option)
        return [(self.left_atoms(held, shared_only=True), self.without_shared(held)) for group, held in sorted(by_column.items(), key=lambda item: table.column_rank.get(item[0], item[0])) if len(held) >= 2]

    def calc_frames(self, table: CatalogTable, index: TableIndex, atoms: list[_Option], measures: list[_Option], plain: list[_Option]) -> list[_Frame]:
        """Calc as a contrast: two sides differing in one slot. Spent only when the reading scores calc at all."""
        atoms = self.without_choices(atoms)
        s = self.s
        form = s(coordinate(SLOT_FORM, CALC))
        if coordinate(SLOT_FORM, CALC) not in self.reading.scores:
            return []
        frames: list[_Frame] = []
        table_score = s(coordinate(SLOT_TABLE, table.id))
        base = form + table_score
        selectors = [self.condition_slot(table, index, atoms, count, True) for count in (1, 2, 3)]
        read_lines = [self.condition_slot(table, index, atoms, count, True, any_line=True) for count in (1, 2)]

        def conditions(count: int) -> float:
            return s(coordinate(SLOT_CONDITIONS, table.id, count))

        groups = self.contrast_groups(table, atoms)
        aggregate = s(coordinate(SLOT_AGGREGATE, SUM))
        shown_numbers = self.column_options(table, index.number_columns, SLOT_SHOWN)
        left_shown = self.left_columns(shown_numbers, SLOT_SHOWN)
        left_measures = self.left_columns(measures, SLOT_MEASURE)
        for op, sized in _CALC_READINGS:
            head = base + s(coordinate(SLOT_CALC_OP, op)) + self.type_score(A_PERCENT if op == OVER else A_NUMBER) + (s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) if sized else 0.0)
            # one column, two lines or two sets of lines: the value differs
            for held, other in groups:
                frames.append(_Frame(head + aggregate + conditions(2), (plain, held, other), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, options, o, z)))
                frames.append(_Frame(head + conditions(2), (shown_numbers, held, other), lambda options, o=op, z=sized: _contrast_show(self.late, table, index, options, o, z)))
                frames.append(_Frame(head + aggregate + conditions(3), (plain, held, other, selectors[0]), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, options, o, z)))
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
                averaged = head + s(coordinate(SLOT_AGGREGATE, AVG))
                if s(coordinate(SLOT_AGGREGATE, AVG)) > 0:     # an average is read where the reading holds one
                    frames.append(_Frame(averaged + conditions(2), (plain, held, other), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, options, o, z, AVG)))
                    frames.append(_Frame(averaged + conditions(3), (plain, held, other, selectors[0]), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, options, o, z, AVG)))
                counted_lines = head + s(coordinate(SLOT_AGGREGATE, COUNT))
                frames.append(_Frame(counted_lines + conditions(2), (held, other), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, (None, *options), o, z, COUNT)))
                frames.append(_Frame(counted_lines + conditions(3), (held, other, selectors[0]), lambda options, o=op, z=sized: _contrast_agg(self.late, table, index, (None, *options), o, z, COUNT)))
            for count, chosen in enumerate(read_lines, 1):
                # one line, two columns
                frames.append(_Frame(head + conditions(count), (left_shown, shown_numbers, chosen), lambda options, o=op, z=sized: _columns_on_a_line(table, options, o, z)))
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
                for function in (SUM, AVG):
                    frames.append(_Frame(head + s(coordinate(SLOT_AGGREGATE, function)) + conditions(2), (plain, held, other), lambda options, f=function: _change(_contrast_agg(self.late, table, index, options, MINUS, False, f))))
                frames.append(_Frame(head + s(coordinate(SLOT_AGGREGATE, COUNT)) + conditions(2), (held, other), lambda options: _change(_contrast_agg(self.late, table, index, (None, *options), MINUS, False, COUNT))))
                frames.append(_Frame(head + conditions(2), (shown_numbers, held, other), lambda options: _change(_contrast_show(self.late, table, index, options, MINUS))))
            for count, chosen in enumerate(read_lines, 1):
                frames.append(_Frame(head + conditions(count), (left_shown, shown_numbers, chosen), lambda options: _change(_columns_on_a_line(table, options, MINUS))))
        # one measure's spread, its highest less its lowest over the kept lines ("how long have they been playing", "the
        # difference between the highest and the lowest average"): a contrast of two aggregates of one column
        spread = base + s(coordinate(SLOT_CALC_OP, MINUS)) + self.type_score(A_NUMBER) + s(coordinate(SLOT_AGGREGATE, MAX)) + s(coordinate(SLOT_AGGREGATE, MIN))
        frames.append(_Frame(spread + conditions(0), (plain,), lambda options: _spread(table, options)))
        frames.append(_Frame(spread + conditions(1), (plain, selectors[0]), lambda options: _spread(table, options)))
        # the days a date column's days span, its latest day less its earliest ("how many days are there between the
        # earliest and the latest order"): the same contrast of one column's two ends, of its days (language.day_spread);
        # only where the kinds call reads it (extent:days above zero)
        spanned = self.kind(SLOT_EXTENT, EXTENT_DAYS)
        days = [_Option(s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), DateOf(Col(table.id, position))) for position in index.date_columns] if spanned > 0 else []
        if days:
            frames.append(_Frame(spread + spanned + conditions(0), (days,), lambda options: _spread(table, options)))
            frames.append(_Frame(spread + spanned + conditions(1), (days, selectors[0]), lambda options: _spread(table, options)))
        # a share: part over whole, and a over a plus b on one line
        share = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT) + conditions(1)
        parts = selectors[0]
        if self.positive(SLOT_CALC_LEFT):
            parts = sorted((_Option(option.score + sum(self.s(coordinate(SLOT_CALC_LEFT, name)) for name in option.payload[0].names), option.payload) for option in parts), key=lambda option: round(-option.score, _ROUND))
        frames.append(_Frame(share + aggregate, (plain, parts), lambda options: _part_of_whole(table, options)))
        # the share of lines a condition keeps: "what percentage of orders are from Lyon" counts lines on both sides
        frames.append(_Frame(share + s(coordinate(SLOT_AGGREGATE, COUNT)), (parts,), lambda options: _count_share(table, options)))
        # the share of a group's lines a second condition keeps: "what percentage of first class passengers survived"
        # counts the lines both conditions keep over the lines the group's keeps, either condition naming the group.
        # Until 2026-12-22 a count share's whole was every line: that question read first class over all passengers.
        within = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT) + conditions(2) + s(coordinate(SLOT_AGGREGATE, COUNT))
        for whole in (0, 1) if self.late else ():
            frames.append(_Frame(within, (selectors[1],), lambda options, w=whole: _count_share_within(table, options, w)))
        frames.append(_Frame(share + s(coordinate(SLOT_CALC_OP, PLUS)), (left_shown, shown_numbers, read_lines[0]), lambda options: _share_on_a_line(table, options)))
        return frames

    def cross_table_frames(self) -> list[_Frame]:
        """Two tables: two blocks of one tab or two tabs, the same line in each. Only for tables the reading itself names.
        Its two conditions may not both use up one number the question states once (_spent_twice): the frame adds both
        sides' scores, and one bound read on each table outranked the count the question asked and filled the list
        (fresh dev FD-0110, FD-0428, 2026-12-23, once a compared number carried its own coordinate)."""
        s = self.s
        form = s(coordinate(SLOT_FORM, CALC))
        named = [table for table in self.decoder.catalog.tables if self.reading.score(coordinate(SLOT_TABLE, table.id)) > 0]
        if coordinate(SLOT_FORM, CALC) not in self.reading.scores or len(named) < 2:
            return []
        frames: list[_Frame] = []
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
        return frames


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
    mask = table.all_mask if any_line or addresses_printed(tuple(atom.condition for atom in atoms)) else table.data_mask
    for atom in atoms:
        mask &= index.mask(atom.condition)
        if not mask:
            return False
    return True


def _keeps_lines(index: TableIndex, table: CatalogTable, atoms: Sequence[Atom]) -> bool:
    mask = table.all_mask
    for atom in atoms:
        mask &= index.mask(atom.condition)
    return bool(mask)


def _spent_twice(atoms: Sequence[Atom]) -> bool:
    """Two of a contrast's conditions use up one thing the question states once (a number, a comparison word): the
    rule a set of conditions keeps (_Conditions._fits), over a contrast's two sides and what they share, with no word
    lent. A frame adds its slots' scores, so two conditions of one stated bound scored it twice and outranked the count
    the question asked ("how many have glucose of at least 100 but under 126", 2026-12-23)."""
    return any(_stated(first) & _stated(second) for at, first in enumerate(atoms) for second in atoms[at + 1:])


def _contrast_agg(late, table, index, options, op, sized=False, function=SUM):
    measure, left, right, *shared = options
    if left is right or ((op == PLUS or sized) and repr(left.condition) > repr(right.condition)):
        return None
    atoms = shared[0] if shared else ()
    if late and _spent_twice((left, right, *atoms)):
        return None
    if any(atom.group == left.group for atom in atoms) or (atoms and not (_keeps_lines(index, table, (left, *atoms)) and _keeps_lines(index, table, (right, *atoms)))):
        return None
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


def _contrast_show(late, table, index, options, op, sized=False):
    """One line's cell against another's, by a calculation ("how much higher was a's time than b's"), each side the one
    line its condition keeps; two groups of lines are contrasted by a figure of their lines (_contrast_agg), as they are
    compared (_versus_lines): "what is the difference in average wid between affection and achievement" was answered
    115 from one line of each (the generated sweep, 2026-12-24)."""
    column, left, right = options
    if left is right or ((op == PLUS or sized) and repr(left.condition) > repr(right.condition)) or (late and _spent_twice((left, right))):
        return None
    if any(_a_group(index, table, side) for side in (left, right)):
        return None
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


def _columns_on_a_line(table, options, op, sized=False):
    a, b, atoms = options
    if a == b or ((op == PLUS or sized) and a > b):
        return None
    where = tuple(atom.condition for atom in atoms)
    return Calc(Show(table.id, (a,), where), op, Show(table.id, (b,), where), magnitude=sized)


def _versus_lines(late, table, index, options, op, said=None):
    """One line's cell against another's ("was a's time above b's"), each side the one line its condition keeps. Where a
    side keeps more lines, the first one's cell is no figure of them: "is the average rank higher for Finance &
    Investments than for Technology" was answered True by the first two such lines' ranks, where the averages say False
    (the generated sweep, 2026-12-24: 13 such answers, 9 right by chance, 3 wrong with no warning); the groups are
    compared by a figure of their lines (_versus_groups)."""
    column, left, right = options
    if left is right or (late and _spent_twice((left, right))):
        return None
    if any(_a_group(index, table, side) for side in (left, right)):
        return None
    return Check(VERSUS, Show(table.id, (column,), (left.condition,)), op=op, right=Show(table.id, (column,), (right.condition,)), said=said)


def _versus_groups(late, table, measure, options, op, said=None, function=SUM):
    """The lines one condition keeps against those another keeps: counted (no measure), or a measure added or averaged."""
    left, right = options
    if left is right or (late and _spent_twice((left, right))):
        return None
    function = COUNT if measure is None else function
    return Check(VERSUS, Agg(function, measure, table.id, (left.condition,)), op=op, right=Agg(function, measure, table.id, (right.condition,)), said=said)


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
    outer, inner = fold(held.text), fold(part.text)
    if part.anchor == ANYWHERE:
        return inner in outer
    return held.anchor == part.anchor and (outer.startswith(inner) if part.anchor == STARTS else outer.endswith(inner) if part.anchor == ENDS else False)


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
    """Whether any, or no, group of ``groups`` is kept (None where no such groups stand)."""
    return None if groups is None else Check(quantifier, groups)


def _kept_groups(table, options, kind: str, op: str | None, number: float | None, where, listing: bool) -> Groups | None:
    """The groups of a key kept by a figure of their own (Groups): of more than one line or of exactly one, or by a
    stated number against their count of lines or the total or the average of a measure that is another column, or by
    that average against the measure's own overall one (KEPT_OVERALL, no number). None
    where the key is no column of cells (a line's label), a condition addresses printed lines (groups are of data
    lines: "the total line" is in no group), the key is the measure, or a condition already reads that measure."""
    key, measure = options[0], options[1] if len(options) > 1 else None
    if key.position < 0 or addresses_printed(where):
        return None
    if measure is not None and (measure == key or any(getattr(condition, "column", None) == measure for condition in where)):
        return None
    return Groups(table.id, key, kind, where, measure, op, number, listing)


def _named(condition) -> bool:
    """A condition that names an item by its text: a value of a column, no summary value among them."""
    return isinstance(condition, Equals) and isinstance(condition.value, str) and not condition.stated and condition.column.position >= 0


def _line_place(table, index, direction, where, measure) -> Rank | None:
    """The place a named line holds among the lines ranked by a measure (Rank.place): of the conditions, the one that
    names the line is the value keeping the fewest lines, the first such in the conditions' order; the others keep the
    lines it is ranked among. None where no condition names a line, the measure is where lines stand, the named
    column is the measure's own, or the value names more than one of those lines: a name on several lines is a group
    of them, whose place is a group's (_group_place), and no one line's."""
    named = [condition for condition in where if _named(condition)]
    if not named or isinstance(measure, LineOrder) or addresses_printed(where):
        return None
    name = min(named, key=lambda condition: index.mask(condition).bit_count())
    if name.column in measure_columns(measure) or _kept_lines(index, table, where) != 1:
        return None
    return Rank(ENTITY_LINE, table.id, direction, tuple(condition for condition in where if condition is not name), measure, (), place=Named(name.column, name.value))


def _group_place(table, direction, where, measure, key: Col, function: str) -> Rank | None:
    """The place a named group holds among a key's groups ranked by a figure (Rank.place): the one condition that names
    a value of the key says which group, and the others keep the lines the groups are of. None where no condition, or
    more than one, names a value of the key, or one addresses printed lines: a place is among data lines."""
    named = [condition for condition in where if _named(condition) and condition.column == key]
    if len(named) != 1 or addresses_printed(where) or (measure is not None and key in measure_columns(measure)):
        return None
    return Rank(ENTITY_GROUP, table.id, direction, tuple(condition for condition in where if condition is not named[0]), measure, key=key, function=function, place=Named(key, named[0].value))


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


def _several(table, index, program: Rank) -> Rank | None:
    """A rank by a measure that keeps several lines or groups ("the 3 highest"), or None where its conditions keep one
    line: among one line there is nothing to rank, as for a rank that keeps one (_line_rank). "The top 3 sources of
    other state taxes" was read as "the 3 lines with the highest Fiscal Year 2024 on the line 'other state taxes'" and
    answered that one line, its list of 23 candidates holding two answers; the four such readings the references chose
    were all wrong (fresh dev FD-0155, FD-0167, FD-0454, FD-0480, 2026-12-04). Lines taken by place are no rank: the
    first of the lines a condition keeps is an answer, were it one line."""
    return None if program.where and _kept_lines(index, table, program.where) <= 1 else program


def _figure_of_groups(table, index, program: Agg | Breakdown) -> Agg | Breakdown | None:
    """An average, a lowest or a highest for each group, or None where no group holds two of the lines its conditions
    keep: one line's average is its own figure, and the question asked the figure over the lines. "Average homeless ED
    encounters per age group in 2023-2024", four lines, one an age group, was answered with the four figures (fresh
    dev FD-0488), "the average number of nonfaculty researchers in health fields each year from 2018 through 2022"
    with the five years' (FD-0258, 2026-12-04). A total keeps its groups of one line: "the total for each" names each
    line's own figure, a list one may ask for."""
    if not isinstance(program, Breakdown) or program.function == SUM or len(program.keys) != 1 or program.grain is not None:
        return program
    mask = table.all_mask if addresses_printed(program.where) else table.data_mask
    for condition in program.where:
        mask &= index.mask(condition)
    return None if mask and index.groups_of_one(program.keys[0].position, mask) else program


def _kept_lines(index: TableIndex, table: CatalogTable, where: tuple) -> int:
    """How many lines the conditions keep: data lines, or any line where one addresses a printed one."""
    mask = table.all_mask if addresses_printed(where) else table.data_mask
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


def _stated_figure(program, power: int, places: int | None):
    """A one-number program stated in a unit, rounded, or both; None for any other program, and for a count rounded
    with no unit: it is a whole number as it stands, and its stated twin would answer the same under another line."""
    if program is None or (not power and isinstance(program, Agg) and program.function in (COUNT, COUNT_DISTINCT, LONGEST_RUN)):
        return None
    try:
        return Stated(program, power, places)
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


def _share_of_lines(table_id, where, op, number, whole=None):
    """The lines the conditions keep over every data line, or over the lines the condition at ``whole`` keeps (one of
    two), against a stated share; None where there is no condition to share by."""
    if not where or (whole is not None and len(where) != 2):
        return None
    base = () if whole is None else (where[whole],)
    return Check(VERSUS, Calc(Agg(COUNT, None, table_id, where), OVER, Agg(COUNT, None, table_id, base)), op=op, number=number)


def _share_versus(table_id, options, where, op, number):
    """One total over another on the same lines, against a stated number; None for a column over itself."""
    a, b = options
    if a == b:
        return None
    return Check(VERSUS, Calc(Agg(SUM, a, table_id, where), OVER, Agg(SUM, b, table_id, where)), op=op, number=number)


def _two_measures(table, options, op, sized=False):
    a, b, *chosen = options
    if a == b or ((op == PLUS or sized) and repr(a) > repr(b)):
        return None
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(SUM, a, table.id, where), op, Agg(SUM, b, table.id, where), magnitude=sized)


def _spread(table, options):
    measure, *chosen = options
    where = tuple(atom.condition for atom in chosen[0]) if chosen else ()
    return Calc(Agg(MAX, measure, table.id, where), MINUS, Agg(MIN, measure, table.id, where))


def _part_of_whole(table, options):
    measure, atoms = options
    return Calc(Agg(SUM, measure, table.id, (atoms[0].condition,)), OVER, Agg(SUM, measure, table.id))


def _count_share(table, options):
    (atoms,) = options
    return Calc(Agg(COUNT, None, table.id, (atoms[0].condition,)), OVER, Agg(COUNT, None, table.id))


def _count_share_within(table, options, whole: int):
    """The lines two conditions keep over the lines one of them keeps: the share of a group (the condition at ``whole``)
    that the other condition keeps."""
    (atoms,) = options
    both = tuple(atom.condition for atom in atoms)
    return Calc(Agg(COUNT, None, table.id, both), OVER, Agg(COUNT, None, table.id, (both[whole],)))


def _share_on_a_line(table, options):
    a, b, atoms = options
    if a == b:
        return None
    where = (atoms[0].condition,)
    return Calc(Show(table.id, (a,), where), OVER, Calc(Show(table.id, (b,), where), PLUS, Show(table.id, (a,), where)))


__all__ = ["Decoded", "Decoder", "POLICY", "Policy", "table_reach"]
