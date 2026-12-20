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
from typing import Callable, Mapping, Sequence

from engine.program.catalog import Catalog, CatalogTable
from engine.program.index import Atom, TableIndex, index_of
from engine.program.semantics import fold, header_numbers, number_text
from engine.program.language import (SUMMED_IN, Absent, Between, Words, Across, ComparedCells, Agg, Taken, addresses_printed, shows_its_choice, Breakdown, Calc, Check, Col, OneOf, Compare, CompareColumns, CompareLine, Condition, Contains, DateOf, Equals, InPeriod, InYears, InSection, IsBlank, IsNumber, LineOrder, NotEquals, OnLine, PercentOf, Program, Rank, RowArithmetic, SECTION, Show, Size, answer_type_of, is_sound, measure_columns, measure_coordinates, peers_name, period_from_name, shown_together, Stated, STATED_POWERS)
from engine.program.names import (GE, LE, BETWEEN, CELL_AGGREGATES, FIRST, LAST, ORDER_ENDS, LONGEST_RUN, LOWEST, RUN, SERIES_AGGREGATES, SLOT_ORDER, A_COUNT, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, ANY, BREAKDOWN, CHECK, CHECK_OPS, COMPARE_OPS, EQ, EVERY, EVERY_COLUMN, GT, IS, LT, NEIGHBOURS, NO, SAID_ABOVE, SAID_BELOW, SAME, SLOT_NEIGHBOUR, SLOT_QUANTIFIER, SLOT_SAID, VERSUS, AGG, AVG, BY_SIZE, CALC, CALC_OPS, COUNT, COUNT_DISTINCT, DIRECTIONS, EACH_BY_SIZE, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, MAX, MIN, MINUS, NE, NUMBER_AGGREGATES, OVER, PLUS, RANK, ROW_OPS, SHOW, SLOT_AGGREGATE,
                                  SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_LEFT, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_KEY, SLOT_LINE, SLOT_LISTING, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SECTION,
                                  SLOT_SHOWN, SLOT_SIZE, SLOT_TABLE, SLOT_VALUE, SLOT_GRAIN, STATED_BY_SIZE, SUM, TIMES, BREAKDOWN_GRAINS, GRAIN_CALENDAR_MONTH, GRAIN_YEAR, PERCENT_OP, contains_parts, coordinate, slot_of, SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_NAMED, MANY_NAMED, PAIR_NAMED, SLOT_TIE)
from engine.program.scoring import DEFAULT_WEIGHTS, Reading, ScoredProgram, Weights, score_program
from engine.sheet.names import P_RANGE, PRINTED_ROLES

_LINE_GROUP = -2
_SECTION_GROUP = -3
_PLACE_GROUP = -4     # a line listed before or after the line a value names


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

    __slots__ = ("left",)

    def __init__(self, left: int):
        self.left = left


@dataclass(frozen=True, slots=True)
class _Option:
    score: float
    payload: object


def _stated(atom: Atom) -> frozenset[str]:
    """What one condition uses up: a number the question states, its comparison word, or its asking for a blank, fills one condition, not two. A period may fill two: a start date and an end date in one month (98.2)."""
    return frozenset(name for name in atom.names if name.startswith(_ONCE))


def _periods(atom: Atom) -> frozenset[str]:
    return frozenset(name for name in atom.names if name.startswith(_PERIOD))


_ONCE = (f"{SLOT_NUMBER}:", f"{SLOT_BLANK}:", f"{SLOT_COMPARISON}:")
_PERIOD = f"{SLOT_PERIOD}:"
RANK_COUNT_MOST = 50           # a rank keeps at most this many when the question states how many
# A calc's readings: each operator with its sign, and a difference stated by its size ("the difference between the Malabar
# class and the UT507 class" is how far apart the two are, whichever is larger: 60, not -60), built once per pair.
_CALC_READINGS = (*((op, False) for op in CALC_OPS), (MINUS, True))
_ROUND = 9                     # scores compare at this many places, so a float's last bits, which follow the order terms were added in, never break a tie
_CLOSE = 1e-8
NAMED_VALUES_MOST = 6          # as many values as a question names together, and the reading's set question offers (closed.value_set_question):
                               # "coal, petroleum liquids, petroleum coke, natural gas, and other fossil gas" beside a facility type (FD-0209)
RUN_ANCHORS = 3                # a run of a column's values is read from its three likeliest values the reading names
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
        return (5, "", (rank[measure.column.position],))
    if isinstance(measure, LineOrder):
        return (6, "", ())
    return (4, "", tuple(sorted(rank[column.position] for column in measure.columns)))


class _Node:
    """Some conditions already chosen, and the lines they keep."""

    __slots__ = ("chosen", "score", "mask", "groups", "stated", "periods", "full")

    def __init__(self, chosen: tuple[int, ...], score: float, mask: int | None, groups: frozenset[int], stated: frozenset[str], periods: frozenset[str] = frozenset(), full: frozenset[str] = frozenset()):
        self.chosen, self.score, self.mask, self.groups, self.stated, self.periods, self.full = chosen, score, mask, groups, stated, periods, full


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
            held = self.facts[at] = (atom.group, _stated(atom), _periods(atom), self.index.mask(atom.condition))
        return held

    def _fits(self, node: _Node, at: int) -> bool:
        group, stated, periods, mask = self._facts(at)
        if group in node.groups or (node.stated and stated and not node.stated.isdisjoint(stated)) or (node.full and periods and not node.full.isdisjoint(periods)):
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
        group, stated, periods, lines = self._facts(at)
        mask = lines if node.mask is None else node.mask & lines
        if mask:
            self._offer(_Node(chosen, node.score + option.score, mask, node.groups | {group}, node.stated | stated, node.periods | periods, node.full | (node.periods & periods)))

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
    partition: tuple[str, ...] = ()  # evidence for a total bound by its section and exact interval
    incomplete: tuple[InSection, Compare] | None = None  # an equivalent-looking predicate with a different extent
    complete: bool = False   # independently bound by the question's explicit roles


@dataclass(frozen=True, slots=True)
class Decoded:
    """The top programs, and what it took: the size of the space the policy kept, frames, and tuples popped."""
    programs: tuple[ScoredProgram, ...]
    candidates: int
    frames: int
    pops: int
    enumerated: tuple[Program, ...] = ()
    supported: tuple[tuple[Program, str], ...] = ()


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

    def decode(self, reading: Reading, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS) -> Decoded:
        """The top k programs, best first, each scored and its contributions named."""
        bound: dict[Program, tuple[str, ...]] = {}
        supported = []
        programs, candidates, frames, pops = self.enumerate(reading, k=k, weights=weights, bound=bound,
                                                          supported=supported)
        scored = [score_program(program, reading, self.catalog, weights, evidence=bound.get(program)) for program in programs]
        order = sorted(range(len(scored)), key=lambda at: (round(-scored[at].score, _ROUND), len(scored[at].contributions), at))
        return Decoded(_one_of_each_twin(tuple(scored[at] for at in order)), candidates, frames, pops, tuple(programs), tuple(supported))

    def enumerate(self, reading: Reading, *, k: int = 50, weights: Weights = DEFAULT_WEIGHTS,
                  bound: dict[Program, tuple[str, ...]] | None = None, supported=None) -> tuple[list[Program], int, int, int]:
        """The search alone: programs in the order the frames give them, the size of the kept space, the frames, the tuples popped."""
        search = _Search(self, reading, weights)
        frames: list[_Frame] = []
        for table in search.linked_tables():
            frames.extend(search.table_frames(table))
        frames.extend(search.cross_table_frames())
        if supported is not None:
            supported.extend(search.supported)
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
            frames = [replace(frame, build=lambda options, b=frame.build, t=tie: _tie_broken(b(options), t)) for frame in frames]
        # a fall asked by its size: where the reading holds it above zero (the order call's question, closed.SIZE_QUESTION),
        # every program of one number states it by its size, in place of the figure as written (_by_its_size)
        if search.s(coordinate(SLOT_SIZE, STATED_BY_SIZE)) > 0:
            frames = [replace(frame, build=lambda options, b=frame.build: _by_its_size(b(options), self.indexes)) for frame in frames]
        return _best(frames, k, self.policy, lambda program: _without_held_places(program, self.indexes), bound,
                     search.resolve_addition)


def _without_held_places(program: Program, indexes: Mapping[str, TableIndex]) -> Program:
    """The program without the sections and lines its other conditions hold already: a section or a line that keeps
    every line a program's other conditions keep says nothing they do not ("on the line hunting and fishing and under
    license taxes" keeps the line "on the line hunting and fishing" keeps; "Data_item is Milk production and on the line
    oct-dec quarter 4 milk production" keeps what the item and the quarter keep). Two programs equal but for such
    places are one reading, and the k best list it once, by the higher of the two: listed twice, the fifty held
    twenty-five readings of the Census Bureau's state tax collections and the right one fell out (fresh dev FD-0107,
    2026-11-29), and a line beside the values that name it held the place a year's condition needed (FD-0430,
    2026-12-01). Both are still built, so the reading's own count of conditions scores each as it stands (a year's
    panel and its period, "under Year 2023 and the period falls in 2023", is the higher of its pair)."""
    try:
        if isinstance(program, Stated):
            return replace(program, figure=_without_held_places(program.figure, indexes))
        if isinstance(program, Calc):
            return replace(program, left=_without_held_places(program.left, indexes), right=_without_held_places(program.right, indexes))
        if isinstance(program, Check):
            return replace(program, left=_without_held_places(program.left, indexes), right=None if program.right is None else _without_held_places(program.right, indexes))
        # For a distinct ranking, min and max of the grouping value are the same value.
        # This is only the equality key. _best retains the higher scoring original.
        if isinstance(program, Rank) and program.distinct_values and program.function == MIN:
            program = replace(program, function=MAX)
        where = program.where
        if len(where) < 2 or not any(isinstance(condition, (InSection, OnLine)) for condition in where):
            return program
        index = indexes[program.table]
        masks = {condition: index.mask(condition) for condition in where}
        kept = list(where)
        for condition in where:
            if not isinstance(condition, (InSection, OnLine)) or len(kept) < 2:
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


def _best(frames: list[_Frame], k: int, policy: Policy, reading_of: Callable[[Program], Program] | None = None,
          bindings: dict[Program, tuple[str, ...]] | None = None,
          resolve_addition: Callable | None = None) -> tuple[list[Program], int, int, int]:
    """The k best programs of the frames, best first. ``reading_of`` gives the one reading two programs may both state
    (_without_held_places): only the first of them is listed."""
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
    # A unique, fully bound partition needs no product search. Reserve one of the k verification slots
    # before partial combinations can displace it. The ordinary scoring, verifier and choice still apply.
    incomplete = None
    total = None
    bound_totals = [frame for frame in frames if frame.partition]
    if k > 0 and len(bound_totals) == 1:
        total = bound_totals[0].build(())
        if total is not None and is_sound(total):
            seen.add(total)
            if reading_of is not None:
                seen.add(reading_of(total))
            if bindings is not None:
                bindings[total] = bound_totals[0].partition
            incomplete = bound_totals[0].incomplete
            out.append(total)
    completed = [frame for frame in frames if frame.complete]
    if len(completed) == 1 and len(out) < k:
        intended = completed[0].build(())
        if intended is not None and intended not in seen and is_sound(intended):
            shown = reading_of(intended) if reading_of else intended
            if shown not in seen:
                out.append(intended)
                seen.update((intended, shown))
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
        if program is None or program in seen or not is_sound(program):
            continue
        seen.add(program)
        if resolve_addition and isinstance(program, (Stated, Calc)):
            resolved = resolve_addition(program, total, incomplete)
            if resolved != program:
                if resolved in seen or not is_sound(resolved):
                    continue
                program = resolved
                seen.add(program)
        if incomplete and isinstance(program, (Show, Agg, Breakdown, Rank)):
            # An ordinary numeric comparison silently drops text bins like "4 to 9".
            # Only reject precisely the proven short read in the very same section.
            if len(program.where) == 2 and all(condition in program.where for condition in incomplete):
                continue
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
    if any(isinstance(condition, (InSection, OnLine)) or condition.column.table != by.table for condition in where):
        return None
    return Show(table_id, (shown,), (), listing=True, absent=Absent(key, by, where))


class _Search:
    """One question's frames."""

    def __init__(self, decoder: Decoder, reading: Reading, weights: Weights):
        self.decoder = decoder
        self.supported = []
        self.reading = reading
        self.weights = weights
        self.policy = decoder.policy
        self.checks = _Checks(self.policy.condition_checks)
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
        """"Germany or France", "1994 or 2009": a column’s likeliest values, two or more of them,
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
        # A weak member is eligible only with its named partner.
        grounded: dict[int, list[str | float]] = {}
        alternatives = [name for name in self.by_slot.get(SLOT_VALUE, ())
                        if self.s(name) > 0 or self.s(coordinate(SLOT_NAMED, PAIR_NAMED, name)) > 0]
        for name in sorted(alternatives, key=lambda name: (round(-self.s(name), _ROUND), name)):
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
                if self.s(coordinate(SLOT_NAMED, PAIR_NAMED, name)) > 0:
                    grounded.setdefault(position, []).append(held)
                if self.s(name) > 0:
                    stated.setdefault(position, []).append(held)
        out = []
        for position in sorted(stated.keys() | grounded.keys()):
            values = stated.get(position, [])
            for kind in (str, float):
                named = [value for value in values if isinstance(value, kind)]
                top = named[:3]
                pairs = [(value, other) for i, value in enumerate(top) for other in top[i + 1:]]
                explicit = [value for value in grounded.get(position, ()) if isinstance(value, kind)]
                if len(explicit) == 2 and not all(value in top for value in explicit):
                    pairs.append(tuple(explicit))
                for members in pairs:
                    pair = tuple(sorted(members, key=fold if kind is str else None))
                    numbers = [_number_or_none(str(value)) for value in pair]
                    if None not in numbers and tuple(sorted(numbers)) in ranges:
                        continue
                    out.append(index.atom_of(OneOf(Col(table.id, position), pair), position))
                # not a column of dates or of figures: "April through June" is a period and "under 46:58" a comparison,
                # each read by its own condition; their values named one by one are examples, NAMED_VALUES_MOST at most
                # and only where the reading's count of the values the question names is three or more (named:many):
                # the count opens the set and scores nothing, so the set stands by its values' scores as a pair does
                if len(named) >= 3 and many and position not in index.date_columns and position not in index.number_columns:
                    out.append(index.atom_of(OneOf(Col(table.id, position), tuple(sorted(named[:NAMED_VALUES_MOST], key=fold if kind is str else None))), position))
        return out

    def resolve_addition(self, program, partition, incomplete=None):
        """One requested population should contribute each source row once.
        Require a whole-bin proof or a supported union. Never rewrite deliberate
        repeated arithmetic, different measures, ratios, differences or weights."""
        figure = program.figure if isinstance(program, Stated) else program
        if not isinstance(figure, Calc) or figure.op != PLUS or not isinstance(figure.left, Agg):
            return program
        a, b = figure.left, figure.right
        if not isinstance(b, Agg) or a == b or a.table != b.table:
            return program
        index = self.decoder.indexes[a.table]
        masks = index.additive_scopes(figure)
        if masks is None:
            return program
        left, right = masks
        if not (left & right):
            return program
        union = left | right
        intent = self.reading.intent
        if intent.role(SLOT_FORM) == CALC and intent.role(SLOT_CALC_OP) == PLUS:
            return program
        resolved = None
        same_measure = (partition is not None and partition.table == a.table
                        and partition.measure == a.measure and partition.function == a.function)
        if left == right:
            # Two distinct predicates can read the same truncated interval. Only
            # repair the precise short comparison certified by the partition,
            # paired with a label set carrying bins absent from this section.
            if (not same_measure or not incomplete or SLOT_CALC_OP not in intent.excluded
                    or intent.role(SLOT_FORM) not in (SHOW, AGG)):
                return program
            complete = index.population(partition)
            if not complete or (union & complete) != union or union == complete:
                return program
            section, values = partition.where
            for simple, listed in ((a, b), (b, a)):
                if len(simple.where) != 2 or set(simple.where) != set(incomplete):
                    continue
                if len(listed.where) != 2 or section not in listed.where:
                    continue
                other = next((c for c in listed.where if isinstance(c, OneOf)), None)
                if (other is not None and other.column == values.column and not other.numbers
                        and any(not (index.mask(Equals(other.column, v)) & index.mask(section) & index.table.data_mask)
                                for v in other.values)):
                    return replace(program, figure=partition) if isinstance(program, Stated) else partition
            return program
        if same_measure and index.population(partition) == union:
            # All three readings must refer to the same section. Matching numbers
            # or equal cardinalities alone cannot certify the interval.
            section, values = partition.where
            if all(section in operand.where and len(operand.where) == 2 and
                   any(isinstance(c, (OneOf, Equals, Compare, Between)) and c.column == values.column
                       for c in operand.where) for operand in (a, b)):
                resolved = partition
        if resolved is None and intent.role(SLOT_FORM) == AGG and intent.role(SLOT_AGGREGATE) == a.function:
            from engine.program.language import condition_coordinates
            common = tuple(c for c in a.where if c in b.where)
            rest = [tuple(c for c in operand.where if c not in common) for operand in (a, b)]
            if not all(len(terms) == 1 and isinstance(terms[0], (Equals, OneOf)) for terms in rest):
                return program
            x, y = (terms[0] for terms in rest)
            if x.column != y.column or x.stated or y.stated:
                return program
            values = [v for c in (x, y) for v in (c.values if isinstance(c, OneOf) else (c.value,))]
            if len({isinstance(v, str) for v in values}) != 1:
                return program
            members = tuple(sorted({fold(v) if isinstance(v, str) else v for v in values}))
            if not 2 <= len(members) <= NAMED_VALUES_MOST:
                return program
            named = OneOf(x.column, members)
            required = {n for n in intent.members(SLOT_VALUE) if n.startswith(f"{SLOT_VALUE}:{x.column.name}=")}
            if set(condition_coordinates(named)[1:]) != required:
                return program
            required_values = set(intent.members(SLOT_VALUE))
            if not required_values.issubset({term for c in (*common, named) for term in condition_coordinates(c)}):
                return program
            merged = replace(a, where=(*common, index.atom_of(named, x.column.position).condition))
            if index.population(merged) == union:
                resolved = merged
        if resolved is None:
            return program
        return replace(program, figure=resolved) if isinstance(program, Stated) else resolved

    def _anchor(self, table, index, column, value):
        """One exact text label on this source, including a family column that
        maps back to exactly one physical member column."""
        candidates = []
        for p in range(len(table.table.columns)):
            col = table.col(p)
            if col.name != column and (column, col.name) not in self.reading.aliases:
                continue
            if self.s(coordinate(SLOT_VALUE, col.name, value)) <= 0:
                continue
            atom = index.stated(Equals(col, value))
            if index.mask(atom) & (table.all_mask if atom.stated else table.data_mask):
                candidates.append(atom)
        return candidates[0] if len(candidates) == 1 else None

    def _code_scope(self, table, index):
        """A short category mentioned across sheets and supported by longer
        descriptive text on a subset of its rows. Never expand a substring
        spanning multiple codes, a unique identifier, or an arbitrary initial."""
        candidates = set()
        exact = self.positive(SLOT_VALUE)
        for name in exact:
            key, _, value = name.partition(":")[2].partition("=")
            if not key.startswith(table.id + ".") or not (2 <= len(value) <= 4 and value.isalpha()):
                continue
            col = next((table.col(p) for p in range(len(table.table.columns)) if table.col(p).name == key), None)
            if col is None or any(n != name and n.startswith(f"{SLOT_VALUE}:{key}=") for n in exact):
                continue
            matches = index.mask(Equals(col, value)) & table.data_mask
            if matches.bit_count() < 2 or matches == table.data_mask:
                continue
            # A second physical source with the same field must independently
            # support this exact code. A family alias is not another witness.
            from engine.program.catalog import KIND_TABLE
            label = fold(table.columns[col.position].name)
            if not label or not any(
                other.kind == KIND_TABLE and other.tab != table.tab
                and any(fold(c.name) == label and coordinate(SLOT_VALUE, other.col(c.position).name, value) in exact
                        for c in other.table.columns)
                for other in self.decoder.catalog.tables):
                continue
            for term in self.positive(SLOT_CONTAINS):
                field, text, anchor = contains_parts(term)
                if len(text) <= len(value) or not fold(text).startswith(value):
                    continue
                for p in range(len(table.table.columns)):
                    if p == col.position or table.col(p).name != field:
                        continue
                    subset = index.mask(Contains(table.col(p), text, anchor)) & table.data_mask
                    if subset and subset != matches and (subset & matches) == subset:
                        candidates.add(Equals(col, value))
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _physical_binding(self, table, index, complete):
        """Resolve constraints that require workbook evidence in addition to the
        slot winners. Each proof supplies one whole executable program or none."""
        intent = self.reading.intent
        role = intent.role
        if role(SLOT_TABLE) != table.id or table.adds_twice:
            return None
        form, function = role(SLOT_FORM), role(SLOT_AGGREGATE)
        if (isinstance(complete, Rank) and complete.function == SUM and complete.entity == ENTITY_GROUP
                and complete.grain is None and isinstance(complete.measure, Col)
                and isinstance(complete.key, Col) and len(complete.where) == 1
                and isinstance(complete.where[0], Equals) and complete.count > 1):
            # Probe the entire printed slice, including peer subtotals. Only
            # carry that scope to execution if the same slice reconciles.
            level = replace(complete.where[0], stated=True)
            total = index.covering_group(complete.key, complete.measure, (level,))
            if total and not self.nth_ways() and not self.tie_order():
                return replace(complete, where=(level, NotEquals(complete.key, total))), "group_total"
        if form == CHECK and role(SLOT_QUANTIFIER) == ANY and self.reading.base_threshold is not None:
            # Convert one explicit magnitude exactly once against a numeric unit
            # printed on the measured column. A year heading alone is not a unit.
            import re
            from decimal import Decimal
            comparison = role(SLOT_COMPARISON)
            expected = MAX if comparison in (GT, GE) else MIN if comparison in (LT, LE) else None
            section = role(SLOT_SECTION)
            measure = role(SLOT_MEASURE) or role(SLOT_SHOWN)
            if not expected or function != expected or not section or not section.startswith(table.id + "="):
                return None
            band = InSection(table.id, section.partition("=")[2])
            for p in index.number_columns:
                col = table.col(p)
                if col.name != measure or band.text not in index.bands:
                    continue
                header = table.columns[p].name
                # A cross-tab value can refer to this measure or section only
                # when the source explicitly names it. Never silently omit a
                # second entity, and do not rescale rates with a denominator.
                names = [name.partition("=")[2] for name in intent.members(SLOT_VALUE)]
                if any(value != band.text and fold(value) not in fold(header) for value in names):
                    continue
                if "%" in header or "/" in header or re.search(r"\bper\b", header, re.I):
                    continue
                units = re.findall(r"(?<![\d.,])1(?:,000){1,4}(?![\d,])", header)
                if len(units) != 1 or (index.mask(band) & table.data_mask).bit_count() < 2:
                    continue
                size = int(units[0].replace(",", ""))
                threshold = float(Decimal(str(self.reading.base_threshold)) / Decimal(size))
                return Check(VERSUS, Agg(expected, col, table.id, (band,)), op=comparison,
                             number=threshold), "scaled_comparison"
        if form != AGG or role(SLOT_SECTION) or role(SLOT_LINE) or role(SLOT_COMPARISON):
            return None
        window = dict(self.reading.windows).get(table.id)
        if window and function in (*CELL_AGGREGATES, SUM) and len(intent.members(SLOT_VALUE)) == 1:
            owner, _, value = role(SLOT_VALUE).partition("=")
            anchor = self._anchor(table, index, owner, value)
            if (anchor and anchor.column.position not in window and all(p in index.number_columns for p in window)
                    and (not role(SLOT_MEASURE) or role(SLOT_MEASURE) in {table.col(p).name for p in window})):
                where = (anchor,)
                if _kept_lines(index, table, where) == 1:
                    return Agg(function, Across(tuple(table.col(p) for p in window)), table.id, where,
                               cells=function != SUM), "period_window"
        if (not intent.members(SLOT_VALUE) and not window and not role(SLOT_PERIOD) and function in (SUM, AVG)
                and SLOT_FILTER in intent.excluded and role(SLOT_MEASURE)):
            col = next((table.col(p) for p in index.number_columns if table.col(p).name == role(SLOT_MEASURE)), None)
            if col:
                code = self._code_scope(table, index)
                if code and code.column != col:
                    return Agg(function, col, table.id, (code,)), "category_key"
        return None

    def bound_program(self, table, index, placed):
        """Compose a complete interpretation before independent slots compete for space.
        Require a single binding for each named role and never resolve ambiguity by column order.
        The same AST, scorer, verifier and chooser still decide whether it answers the question.
        """
        from engine.program.language import condition_coordinates
        intent = self.reading.intent
        role = intent.role
        single = len(self.decoder.catalog.tables) == 1 and role(SLOT_TABLE) is None and SLOT_TABLE not in intent.excluded
        if not intent.bindings or not (single or role(SLOT_TABLE) == table.id):
            return None
        columns = {col.name: col for col in (table.col(i) for i in range(len(table.columns)))}
        form, function = role(SLOT_FORM), role(SLOT_AGGREGATE)
        measure, shown, key = (columns.get(role(slot)) for slot in (SLOT_MEASURE, SLOT_SHOWN, SLOT_KEY))
        wanted = {name for name, _ in intent.bindings if slot_of(name) in (
            SLOT_VALUE, SLOT_SECTION, SLOT_PERIOD, SLOT_LINE, SLOT_COMPARISON)}
        # Calendar dates and number spans can come from the deterministic reader instead of an
        # offered option. Bind only the unique stated period or a uniquely supported threshold.
        periods = intent.members(SLOT_PERIOD) or self.positive(SLOT_PERIOD)
        date_atoms = []
        if len(periods) == 1:
            date_atoms = [o.payload.condition for o in placed if isinstance(o.payload.condition, (InPeriod, InYears))
                          and periods[0] in condition_coordinates(o.payload.condition)]
            year = periods[0].split(":", 1)[1]
            if date_atoms:
                wanted.add(periods[0])
            elif len(year) == 4 and year.isdigit() and len(index.year_columns) == 1:
                position = next(iter(index.year_columns))
                year_value = coordinate(SLOT_VALUE, table.col(position).name, year)
                if any(isinstance(o.payload.condition, Equals) and year_value in condition_coordinates(o.payload.condition)
                       for o in placed):
                    wanted.discard(periods[0])
                    wanted.add(year_value)
                else:
                    return None
        pair = None
        if form == CALC and role(SLOT_CALC_OP) in (MINUS, OVER, PLUS):
            # Two explicitly named siblings. Keep all other predicates common to both sides.
            # The side of a noncommutative operation must have independent support.
            grouped = {}
            for option in placed:
                atom = option.payload
                condition = atom.condition
                if isinstance(condition, Equals) and not condition.stated:
                    name = condition_coordinates(condition)[1]
                    if (name in intent.members(SLOT_VALUE) and len(intent.members(SLOT_VALUE)) > 1
                            or self.s(coordinate(SLOT_NAMED, PAIR_NAMED, name)) > 0):
                        grouped.setdefault(condition.column, {})[name] = atom
            siblings = [group for group in grouped.values() if len(group) == 2]
            if len(siblings) == 1:
                group = siblings[0]
                left = [name for name in group if self.s(coordinate(SLOT_CALC_LEFT, name)) > 0]
                if len(left) == 1 or role(SLOT_CALC_OP) == PLUS:
                    first = left[0] if len(left) == 1 else min(group)
                    pair = (group[first], group[next(name for name in group if name != first)])
                    wanted.difference_update(group)
                else:
                    return None
        grain = role(SLOT_GRAIN)
        if grain and (not key or key.position not in index.date_columns or form not in (BREAKDOWN, RANK)):
            return None
        if (not wanted and not pair and not grain) or form not in (AGG, SHOW, RANK, BREAKDOWN, CALC):
            return None
        # A joint interpretation means disjunction within a column and conjunction
        # across columns. Never keep a proper subset when binding the complete frame.
        members = {}
        for term in sorted(wanted):
            if slot_of(term) == SLOT_VALUE:
                members.setdefault(term.partition(":")[2].partition("=")[0], []).append(term)
        atoms = []
        for owner, names in members.items():
            if len(names) < 2:
                continue
            column = columns.get(owner)
            if (column is None or len(names) > NAMED_VALUES_MOST or column.position in index.date_columns
                    or role(SLOT_COMPARISON) is not None):
                return None
            values = {}
            for option in placed:
                condition = option.payload.condition
                if isinstance(condition, Equals) and condition.column == column:
                    term = condition_coordinates(condition)[1]
                    if term in names:
                        values[term] = condition.value
            if len(values) != len(names) or len({isinstance(value, str) for value in values.values()}) != 1:
                return None
            order = fold if all(isinstance(value, str) for value in values.values()) else None
            distinct = tuple(sorted(values.values(), key=order))
            if len(distinct) == 2 and distinct in self.stated_ranges():
                return None
            atoms.append(index.atom_of(OneOf(column, distinct), column.position))
            wanted.difference_update(names)
        for term in sorted(wanted):
            if any(term in condition_coordinates(atom.condition) for atom in atoms):
                continue
            choices = {}
            for option in placed:
                atom = option.payload
                condition = atom.condition
                names = condition_coordinates(condition)
                if term not in names:
                    continue
                if isinstance(condition, OneOf):
                    # An individual value is not independent evidence for a union.
                    continue
                if isinstance(condition, (InYears, InPeriod)) and role(SLOT_FILTER) and (
                        condition.column.name != role(SLOT_FILTER) and len(date_atoms) > 1):
                    continue
                if isinstance(condition, Compare):
                    if role(SLOT_FILTER) and condition.column.name != role(SLOT_FILTER):
                        continue
                    number = coordinate(SLOT_NUMBER, number_text(condition.number))
                    if self.s(number) <= 0 or (intent.members(SLOT_NUMBER) and number not in intent.members(SLOT_NUMBER)):
                        continue
                if isinstance(condition, (InYears, InPeriod, Compare)) and not (table.data_mask & index.mask(condition)):
                    continue
                choices[condition] = atom
            if len(choices) != 1:
                return None
            atoms.append(next(iter(choices.values())))
        scopes = [[*atoms, side] for side in pair] if pair else [atoms]
        if not all(_occurring(index, table, scope, any_line=form == SHOW) for scope in scopes):
            return None
        where = tuple(atom.condition for atom in atoms)
        used = {name for scope in scopes for atom in scope for name in condition_coordinates(atom.condition)}
        if form == SHOW and shown is None and role(SLOT_ANSWER_TYPE) == A_PERCENT:
            from engine.sheet.names import F_PERCENT
            options = [table.col(i) for i, column in enumerate(table.columns) if column.format_kind == F_PERCENT]
            if len(options) == 1 and _kept_lines(index, table, where) == 1:
                shown = options[0]
        if role(SLOT_FILTER) and coordinate(SLOT_FILTER, role(SLOT_FILTER)) not in used:
            return None
        if function == COUNT:
            measure = None
        if function == COUNT_DISTINCT and measure is None and shown is not None and (key is None or key == shown):
            measure = shown
        numeric = measure is not None and measure.position in index.number_columns
        valid = function == COUNT or (function == COUNT_DISTINCT and measure is not None) or (
            function in NUMBER_AGGREGATES and numeric)
        if pair:
            if not valid or function == COUNT_DISTINCT:
                return None
            left, right = (Agg(function, measure, table.id, (*where, side.condition)) for side in pair)
            program = Calc(left, role(SLOT_CALC_OP), right)
        elif form == SHOW and shown is not None:
            listing = role(SLOT_ANSWER_TYPE) == A_LIST
            if not listing:
                mask = table.all_mask
                for condition in where:
                    mask &= index.mask(condition)
                if mask.bit_count() != 1:
                    return None
            program = Show(table.id, (shown,), where, listing=listing)
        elif form == AGG and valid:
            program = Agg(function, measure, table.id, where)
        elif form == BREAKDOWN and valid and key is not None and function != COUNT_DISTINCT:
            if grain is not None and grain not in BREAKDOWN_GRAINS:
                return None
            program = _figure_of_groups(table, index, Breakdown(function, measure, table.id, (key,), where, grain=grain))
            if program is None:
                return None
        elif form == RANK and role(SLOT_DIRECTION) in DIRECTIONS:
            # A threshold, year or between endpoint cannot simultaneously specify top N.
            ranks = [(n, name) for n, name in self.rank_counts() if name not in used
                     and coordinate(SLOT_PERIOD, n) not in periods]
            if len(ranks) != 1 and not (grain and not ranks):
                return None
            count = ranks[0][0] if ranks else 1
            if role(SLOT_ENTITY) == ENTITY_LINE and shown is not None and numeric and not grain:
                program = Rank(ENTITY_LINE, table.id, role(SLOT_DIRECTION), where, measure, (shown,), count=count)
            elif (role(SLOT_ENTITY) == ENTITY_GROUP and key and numeric and count > 1 and not grain
                  and function is None and SLOT_AGGREGATE not in intent.excluded
                  and self.positive(SLOT_AGGREGATE) == [coordinate(SLOT_AGGREGATE, SUM)]
                  and len(where) == 1 and isinstance(where[0], Equals)):
                # One physical value per key makes SUM identical to the value.
                # A weak operation vote is safe only after proving this grain.
                proposed = Rank(ENTITY_GROUP, table.id, role(SLOT_DIRECTION), where, measure, key=key,
                                function=SUM, count=count)
                if not is_sound(proposed) or not self._physical_binding(table, index, proposed):
                    return None
                program = proposed
            elif role(SLOT_ENTITY) == ENTITY_GROUP and key and valid and function != COUNT_DISTINCT:
                program = Rank(ENTITY_GROUP, table.id, role(SLOT_DIRECTION), where, measure, key=key,
                               function=function, count=count, grain=grain)
            else:
                return None
        elif form == CALC and role(SLOT_CALC_OP) == OVER and valid and function in (COUNT, SUM):
            # A share compares the filtered population to its parent, holding all other
            # conditions fixed. Do not invent a denominator for a multi-valued contrast.
            member = [c for c in where if isinstance(c, Equals) and role(SLOT_VALUE) is not None
                      and coordinate(SLOT_VALUE, role(SLOT_VALUE)) in condition_coordinates(c)]
            if len(member) != 1 or member[0].stated or role(SLOT_ANSWER_TYPE) != A_PERCENT:
                return None
            program = Calc(Agg(function, measure, table.id, where), OVER,
                           Agg(function, measure, table.id, tuple(c for c in where if c != member[0])))
        else:
            return None
        return program if is_sound(program) else None

    def partition_total(self, table: CatalogTable, index: TableIndex) -> _Frame | None:
        """One direct sum when a threshold partitions a named section into whole bins. Bind the section,
        measure and interval together before pruning. Arbitrary pairs of labels would lose the interior."""
        intent = self.reading.intent
        section_names = self.positive(SLOT_SECTION)
        # A positive score only beats a uniform alternative. A majority binding
        # can settle that competition, but never move a section between tables.
        if intent.members(SLOT_SECTION):
            if intent.role(SLOT_TABLE) not in (None, table.id):
                return None
            section_names = [name for name in section_names if name in intent.members(SLOT_SECTION)]
        if len(section_names) != 1 or not section_names[0].startswith(f"{SLOT_SECTION}:{table.id}="):
            return None
        section_name = section_names[0]
        section = InSection(table.id, section_name.split("=", 1)[1])
        if section.text not in index.bands or self.positive(SLOT_AGGREGATE) != [coordinate(SLOT_AGGREGATE, SUM)]:
            return None
        ops = self.positive(SLOT_COMPARISON)
        operations = self.positive(SLOT_CALC_OP)
        if (len(ops) != 1 or self.positive(SLOT_ORDER)
                or any(op != coordinate(SLOT_CALC_OP, PLUS) for op in operations)
                or self.reading.intent.role(SLOT_FORM) in (RANK, BREAKDOWN, CHECK)):
            return None
        op = ops[0].split(":", 1)[1]
        if op not in (GE, GT, LE, LT) or self.type_score(A_NUMBER) <= 0:
            return None
        measures = [p for p in index.number_columns if self.s(coordinate(SLOT_MEASURE, table.col(p).name)) > 0]
        required = self.reading.intent.role(SLOT_MEASURE)
        if required:
            measures = [p for p in measures if table.col(p).name == required]
        if len(measures) != 1:
            return None
        amount = table.col(measures[0])
        # Filter candidates can include the measure or a secondary label. Only a
        # complete, contiguous, nonoverlapping partition establishes the population.
        partitions = []
        for column in table.columns:
            key = table.col(column.position)
            if key == amount or self.s(coordinate(SLOT_FILTER, key.name)) <= 0:
                continue
            bins = index.partition(key.position, section)
            if bins:
                partitions.append((key, bins))
        if len(partitions) != 1:
            return None
        key, bins = partitions[0]
        numbers = self.positive(SLOT_NUMBER)
        if not numbers:
            # A year boundary may arrive as a period alone. Do not treat it as a quantity on another scale.
            if not all(1000 <= edge <= 10000 for b in bins for edge in b[:2] if edge is not None):
                return None
            numbers = [name for name in self.positive(SLOT_PERIOD) if name.split(":", 1)[1].isdigit()]
        matches = []
        for name in numbers:
            n = float(name.split(":", 1)[1])
            if not n.is_integer():
                continue
            cut = int(n) + (op in (GT, LE))
            for at in range(1, len(bins)):
                if bins[at][0] == cut:
                    selected = bins[at:] if op in (GE, GT) else bins[:at]
                    if len(selected) >= 2:
                        matches.append((name, selected))
        if len(matches) != 1:
            return None
        name, selected = matches[0]
        values = OneOf(key, tuple(sorted(b[2] for b in selected)))
        program = Agg(SUM, amount, table.id, (section, values))
        evidence = (coordinate(SLOT_TABLE, table.id), coordinate(SLOT_AGGREGATE, SUM),
                    coordinate(SLOT_FILTER, key.name), coordinate(SLOT_MEASURE, amount.name),
                    section_name, ops[0], name, coordinate(SLOT_ANSWER_TYPE, A_NUMBER))
        score = sum(self.s(term) for term in evidence)
        simple = Compare(key, op, float(name.split(":", 1)[1]))
        scope = index.mask(section) & table.data_mask
        differs = (index.mask(simple) ^ index.mask(values)) & scope
        return _Frame(score, (), lambda _: program, partition=evidence,
                      incomplete=(section, simple) if differs else None)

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

    def rank_counts(self) -> list[tuple[int, str]]:
        """The whole numbers the question states that could say how many a rank keeps (2 to RANK_COUNT_MOST), each with
        the coordinate that states it; at most two, the likeliest first."""
        out = []
        for name in sorted(self.positive(SLOT_NUMBER), key=lambda name: (round(-self.s(name), _ROUND), name)):
            value = float(name.split(":", 1)[1])
            if value.is_integer() and 2 <= value <= RANK_COUNT_MOST and int(value) not in {n for n, _ in out}:
                out.append((int(value), name))
        return out[:2]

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
        held = [(_Option(self.atom_score(atom), atom), _atom_order(table, atom)) for atom in out.values()]
        held.sort(key=lambda item: (round(-item[0].score, _ROUND), item[1]))
        return [option for option, _ in held]

    def atom_score(self, atom: Atom) -> float:
        return sum(self.s(name) for name in atom.names) + (RUN_PRIOR if atom.run else 0.0)

    def without_shared(self, held: list[_Option]) -> list[_Option]:
        """A column's conditions for the second side of a contrast: the coordinate both sides fill, the column's own, counts once."""
        shared = set(held[0].payload.names)
        for option in held:
            shared &= set(option.payload.names)
        taken = sum(self.s(name) for name in sorted(shared))
        return [_Option(option.score - taken, option.payload) for option in held]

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
        if periods:
            # a column the sheet types as dates; or one the reading itself asks to filter that holds any day
            named = [position for position, days in enumerate(table.days) if position not in index.date_columns and self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0 and any(days)]
            for position in (*index.date_columns, *named):
                col = Col(table.id, position)
                out.extend(index.atom_of(InPeriod(col, span), position) for span in periods)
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
            asked = [op for op in dict.fromkeys(name.split(":", 1)[1].split("@", 1)[0] for name in self.positive(SLOT_COMPARISON)) if op != BETWEEN] or COMPARE_OPS
            for position in index.number_columns:
                col = Col(table.id, position)
                ops = [op for op in asked if op in COMPARE_OPS and not (op == EQ and position in index.few_numbers)]     # a few-valued column states its values as Equals
                for number in (*numbers, *_in_seconds(numbers, table, position)):
                    out.extend(index.atom_of(Compare(col, op, number), position) for op in ops)
        # a range between the two likeliest numbers the question states, both ends kept ("a score between 300 and 310"):
        # only where the order call's range question reads one
        ends = self.range_ends()
        if ends is not None:
            out.extend(index.atom_of(Between(Col(table.id, position), ends[0], ends[1]), position) for position in index.number_columns)
        for comparison in self.positive(SLOT_COMPARISON):
            op = comparison.split(":", 1)[1]
            if "@" in op or op == BETWEEN:
                continue
            scored = sorted((position for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0), key=lambda position: (round(-self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)), _ROUND), table.column_rank[position]))[:self.policy.compared_columns]
            for a in scored:
                out.extend(index.atom_of(CompareColumns(Col(table.id, a), op, Col(table.id, b)), a) for b in scored if a != b)
        out.extend(self.line_compared_atoms(table, index))
        for blank in self.positive(SLOT_BLANK):
            word = blank.split(":", 1)[1]
            if word == "number":
                out.extend(index.atom_of(IsNumber(Col(table.id, position)), position) for position in index.number_columns if self.s(coordinate(SLOT_FILTER, Col(table.id, position).name)) > 0)
            else:
                out.extend(self._blank_atom(table, index, position, filled=word == "filled") for position in range(len(table.columns)))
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
        value that is no date."""
        asked = [op for op in dict.fromkeys(name.split(":", 1)[1] for name in self.positive(SLOT_COMPARISON)) if op in COMPARE_OPS]
        if not asked:
            return []
        prefix = f"{table.id}."
        named: list[tuple[int, str]] = []
        for name in sorted(self.positive(SLOT_VALUE), key=lambda name: (round(-self.s(name), _ROUND), name)):
            body = name.split(":", 1)[1]
            if not body.startswith(prefix):
                continue
            position, _, value = body[len(prefix):].partition("=")
            position = int(position)
            names_one_line = sum(table.reads_as_record[i] for i in index.value_lines.get(position, {}).get(fold(value), ())) == 1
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
        # a column of prose measured by its words ("the longest post"), where the reading names it as the measure
        options.extend(_Option(self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name)), Words(Col(table.id, position)))
                       for position in table.prose_columns if self.s(coordinate(SLOT_MEASURE, Col(table.id, position).name)) > 0)
        held = sorted(((option, _measure_order(table, option.payload)) for option in options), key=lambda item: (round(-item[0].score, _ROUND), item[1]))
        self.slots[key] = [option for option, _ in held]
        return self.slots[key]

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
        # A top-N frame spends the number in its head. If the reader says there is no comparison,
        # do not spend it again on a fallback threshold ("three states" became "amount != 3").
        # Other thresholds, explicit comparisons and cell-value matches keep their own evidence.
        counts = self.rank_counts()
        at_count = {}
        for n, _ in counts:
            at_count[n] = atoms
            if self.reading.no_comparison:
                at_count[n] = [option for option in atoms if not (
                    isinstance(option.payload.condition, Compare) and option.payload.condition.number == n)]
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
        complete = self.bound_program(table, index, placed) if unit is None else None
        physical = self._physical_binding(table, index, complete) if unit is None else None
        if physical and is_sound(physical[0]):
            complete = physical[0]
            self.supported.append(physical)
        if complete is not None:
            score = score_program(complete, self.reading, self.decoder.catalog, self.weights)
            frames.append(_Frame(score.score, (), lambda _: complete, complete=True))
        partition = self.partition_total(table, index) if unit is None else None
        if partition is not None:
            frames.append(partition)
        # a total or an average over a choice of named values is one figure over all of them ("the US and Jamaica
        # combined"; "the average annual percent change across beef and veal, pork and other meats", fresh dev FD-0552,
        # which only a total listed: 28.2 for 9.4); a lowest or a highest of a choice stays a rank's question
        for function in NUMBER_AGGREGATES:     # per currency where the lines name theirs (_per_unit)
            base = agg + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
            frames += self.condition_frames(base, (measures,), lambda options, where, f=function: _per_unit(Agg(f, options[0], table.id, where), unit, index), table, index, placed, choices=function in (SUM, AVG))
            if function in SUMMED_IN and table.stated_mask:     # and with the table's summary lines (Agg.summaries)
                frames += self.condition_frames(base, (measures,), lambda options, where, f=function: _with_summaries(_per_unit(Agg(f, options[0], table.id, where), unit, index), index), table, index, placed, choices=function in (SUM, AVG))
        # an average, a lowest or a highest of peer columns cell by cell ("the average across the ten years" of one line,
        # a tenth of their sum; Agg.cells): only where the reading holds that figure, over each peer set it offers, and
        # not where the lines name their currency, whose figures are given per currency
        cell_sets = [_Option(option.score, Across(tuple(Col(table.id, position) for position in option.payload))) for option in self.across_options(table, index)] if unit is None else []
        # A count on a horizontal axis asks how many cells pass a comparison. Require positive
        # evidence for the entire peer set, one operator and a row anchor outside those columns.
        if (cell_sets and self.s(coordinate(SLOT_AGGREGATE, COUNT)) > 0 and self.type_score(A_COUNT) > 0
                and len(self.positive(SLOT_COMPARISON)) == 1):
            comparison = self.positive(SLOT_COMPARISON)[0]
            op = comparison.split(":", 1)[1]
            for option in cell_sets if op in (GT, GE, LT, LE) else ():
                if option.score <= 0:
                    continue
                columns = option.payload.columns
                positions = {c.position for c in columns}
                headers = {n for c in table.columns if c.position in positions for n in header_numbers(c)}
                selectors = [atom for atom in atoms if atom.score > 0
                             and isinstance(atom.payload.condition, (Equals, Contains, OnLine, InSection))
                             and getattr(atom.payload.condition, "column", None) not in columns]
                base = agg + self.s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT)
                for name in self.positive(SLOT_NUMBER):
                    value = float(name.split(":", 1)[1])
                    if value in headers:
                        continue
                    test = ComparedCells(columns, op, value)
                    score = base + self.s(comparison) + self.s(name) + option.score
                    frames += self.condition_frames(score, (), lambda _, where, m=test: _count_peers(
                        table, index, m, where), table, index, selectors,
                        min_conditions=1, max_policy=2)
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
        count = agg + s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT)
        # a figure of lines taken by place ("the average age of the first three on the list", "how many of the first ten
        # games were wins"): only where the order call reads the first or the last lines, the question states how
        # many, and the reading holds a figure, and that figure, likelier than not (a list of the first lines' cells is
        # a rank's, below); not where the lines name their currency, whose figures are given per currency
        for end in ORDER_ENDS if unit is None and s(coordinate(SLOT_FORM, AGG)) > 0 else ():
            placed_at = s(coordinate(SLOT_ORDER, end))
            for n, stated in counts if placed_at > 0 else ():
                taken = Taken(end, n)
                for function in NUMBER_AGGREGATES:
                    read = s(coordinate(SLOT_AGGREGATE, function))
                    if read > 0:
                        base = agg + read + self.type_score(A_NUMBER) + placed_at + s(stated)
                        frames += self.condition_frames(base, (measures,), lambda options, where, f=function, t=taken: _taken(f, options[0], table.id, where, t), table, index, at_count[n], max_policy=2)
                if s(coordinate(SLOT_AGGREGATE, COUNT)) > 0:
                    frames += self.condition_frames(count + placed_at + s(stated), (), lambda options, where, t=taken: _taken(COUNT, None, table.id, where, t), table, index, at_count[n], min_conditions=1, max_policy=2)
        # "the US and Jamaica combined", "members from Lawton and Oklahoma City": a total or a count over a choice of named
        # values is one figure over both; an average, a lowest or a highest of a choice is a rank's question
        frames += self.condition_frames(count, (), lambda options, where: Agg(COUNT, None, table.id, where), table, index, placed, choices=True)
        if table.stated_mask:     # "how many records in the dataset" counts a long table's summary lines too (Agg.summaries)
            frames += self.condition_frames(count, (), lambda options, where: _with_summaries(Agg(COUNT, None, table.id, where), index), table, index, placed, choices=True)
        if s(coordinate(SLOT_ORDER, RUN)) > 0:     # the most lines in a row ("how many consecutive wins"): only where the order call reads a run
            frames += self.condition_frames(count + s(coordinate(SLOT_ORDER, RUN)), (), lambda options, where: _longest_run(table.id, where), table, index, placed, min_conditions=1, choices=True)
        distinct = agg + s(coordinate(SLOT_AGGREGATE, COUNT_DISTINCT)) + self.type_score(A_COUNT)
        keys = self.column_options(table, all_positions, SLOT_MEASURE)
        frames += self.condition_frames(distinct, (keys,), lambda options, where: Agg(COUNT_DISTINCT, options[0], table.id, where), table, index, placed, max_policy=2)

        def spellings(options, where):
            if index.has_spellings(options[0].position, where):
                return Agg(COUNT_DISTINCT, options[0], table.id, where, spellings=True)
            return None

        frames += self.condition_frames(distinct, (keys,), spellings, table, index, placed, max_policy=2)
        # rank
        rank = s(coordinate(SLOT_FORM, RANK)) + table_score
        rank_measures = self.measure_options(table, index, dates=True)
        group_keys = self.column_options(table, all_positions + ([SECTION] if any(table.section_texts) else []), SLOT_KEY, typed=True)
        for direction in DIRECTIONS:
            turn = rank + s(coordinate(SLOT_DIRECTION, direction))
            line = turn + s(coordinate(SLOT_ENTITY, ENTITY_LINE))
            frames += self.condition_frames(line, (shown, rank_measures), lambda options, where, d=direction: _line_rank(table, index, d, where, options[1], options[0]), table, index, atoms, rank=True, choices=True)
            # "between Florida and Ohio, which spent more": among one choice of named values the line is named by the
            # column the choice is in, whatever the reading's shown slot says (the answer is Florida or Ohio)
            frames += self.condition_frames(line, (rank_measures,), lambda options, where, d=direction: _choice_rank(table, index, d, where, options[0]), table, index, atoms, min_conditions=1, rank=True, choices=True)
            group = turn + s(coordinate(SLOT_ENTITY, ENTITY_GROUP))
            for function in (SUM, AVG, MIN, MAX):
                base = group + s(coordinate(SLOT_AGGREGATE, function))
                frames += self.condition_frames(base, (group_keys, measures if function == SUM else plain), lambda options, where, d=direction, f=function: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f), table, index, atoms, rank=True, max_policy=2, choices=True)
            sized = group + s(coordinate(SLOT_AGGREGATE, SUM)) + s(coordinate(SLOT_SIZE, BY_SIZE))
            frames += self.condition_frames(sized, (group_keys, plain), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, by_size=True), table, index, atoms, rank=True, max_policy=2)
            counted = group + s(coordinate(SLOT_AGGREGATE, COUNT))
            frames += self.condition_frames(counted, (group_keys,), lambda options, where, d=direction: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT), table, index, atoms, rank=True, max_policy=2, choices=True)
            # a date key's year or month of any year as the group ("which year had the most hires", "which month were
            # the most games played"): offered beside the day's own groups, under the same scores, for a count and a
            # total. Not its year-month: a group cell '2009-10' answers "which month" as no one asks it (the month's
            # name), and was answered unwarned wrong where the day's groups had erred.
            dated_keys = [option for option in group_keys if option.payload.position in index.date_columns]
            for grain in (GRAIN_YEAR, GRAIN_CALENDAR_MONTH) if dated_keys else ():
                support = s(coordinate(SLOT_GRAIN, grain))
                frames += self.condition_frames(counted + support, (dated_keys,), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, grain=g), table, index, atoms, rank=True, max_policy=2)
                summed_by = group + s(coordinate(SLOT_AGGREGATE, SUM)) + support
                frames += self.condition_frames(summed_by, (dated_keys, measures), lambda options, where, d=direction, g=grain: Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, grain=g), table, index, atoms, rank=True, max_policy=2)
            for n, stated in counts:     # "the 5 oldest", "the 2 most common": exactly that many, scored by the stated number
                many = s(stated)
                frames += self.condition_frames(line + many, (shown, rank_measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n)), table, index, at_count[n], rank=True)
                worded = [option for option in rank_measures if isinstance(option.payload, Words)]
                if worded:     # "the word counts of the 3 longest posts": the figures themselves, which no column shows
                    frames += self.condition_frames(line + many + self.type_score(A_NUMBER), (worded,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_LINE, table.id, d, where, options[0], (), count=n)), table, index, at_count[n], rank=True)
                frames += self.condition_frames(counted + many, (group_keys,), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, None, key=options[0], function=COUNT, count=n)), table, index, at_count[n], rank=True, max_policy=2)
                summed = group + s(coordinate(SLOT_AGGREGATE, SUM)) + many
                frames += self.condition_frames(summed, (group_keys, measures), lambda options, where, d=direction, n=n: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=SUM, count=n)), table, index, at_count[n], rank=True, max_policy=2)
                for function in (AVG, MIN, MAX):     # "the bottom 2 branches by average rating"
                    figured = group + s(coordinate(SLOT_AGGREGATE, function)) + many
                    frames += self.condition_frames(figured, (group_keys, plain), lambda options, where, d=direction, n=n, f=function: _several(table, index, Rank(ENTITY_GROUP, table.id, d, where, options[1], key=options[0], function=f, count=n)), table, index, at_count[n], rank=True, max_policy=2)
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
                    frames += self.condition_frames(max(ranked, listed) + placed_at + s(stated), (shown, place), lambda options, where, d=direction, n=n: Rank(ENTITY_LINE, table.id, d, where, options[1], options[0], count=n), table, index, at_count[n], rank=True, max_policy=2)
            peer = turn + s(coordinate(SLOT_ENTITY, ENTITY_PEER))
            if peer_sets:     # each set at its own answer type: columns called by a period answer with a date (Catalog.peers_kind)
                typed_sets = [_Option(option.score + self.type_score(self.decoder.catalog.peers_kind(table.id, option.payload)), option.payload) for option in peer_sets]
                frames += self.condition_frames(peer, (typed_sets,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0]), table, index, atoms, rank=True, max_policy=1)
                frames += self.condition_frames(peer + s(coordinate(SLOT_SIZE, BY_SIZE)), (typed_sets,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], by_size=True), table, index, atoms, rank=True, max_policy=1)
                for n, stated in counts:     # "which three states", the states a column each: exactly that many of more peers
                    wider = [option for option in typed_sets if len(option.payload) > n]
                    if wider:
                        frames += self.condition_frames(peer + s(stated), (wider,), lambda options, where, d=direction, n=n: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], count=n), table, index, at_count[n], rank=True, max_policy=1)
            if index.peer_marks:
                marks = [_Option(s(coordinate(SLOT_VALUE, table.id, mark)) + s(coordinate(SLOT_PEERS, table.id, peers_name(index.mark_columns(mark)))), mark) for mark in index.peer_marks]
                marks = sorted(marks, key=lambda option: round(-option.score, _ROUND))
                if index.flag_sets:
                    flags = sorted((_Option(s(coordinate(SLOT_PEERS, table.id, peers_name(held))), held) for held in index.flag_sets), key=lambda option: (round(-option.score, _ROUND), sorted(table.column_rank[position] for position in option.payload)))
                    frames += self.condition_frames(peer + self.type_score(A_NAME), (flags, marks), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=options[0], mark=options[1]), table, index, atoms, rank=True, max_policy=0)
                frames += self.condition_frames(peer + self.type_score(A_NAME), (marks,), lambda options, where, d=direction: Rank(ENTITY_PEER, table.id, d, where, peers=index.mark_columns(options[0]), mark=options[0]), table, index, atoms, rank=True, max_policy=0)
        # a check or a calc spends the comparison in its head: a line comparison inside one of its sides would read it twice
        unlined = [option for option in atoms if not isinstance(option.payload.condition, CompareLine)]
        frames += self.calc_frames(table, index, unlined, measures, plain)
        frames += self.check_frames(table, index, unlined, measures, plain)
        frames += self.breakdown_frames(table, index, atoms, measures, plain, group_keys, unit)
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
        counted = each + s(coordinate(SLOT_AGGREGATE, COUNT)) + self.type_score(A_COUNT)
        frames += self.condition_frames(counted, (keys,), lambda options, where: Breakdown(COUNT, None, table.id, (options[0],), where), table, index, atoms, max_policy=2, choices=True)
        # a date key grouped by its month or year ("orders per month", "hires per year"): offered beside the day's own
        # groups, under the same scores
        dated = [option for option in grouped if option.payload.position in index.date_columns]
        for grain in BREAKDOWN_GRAINS if dated else ():
            support = s(coordinate(SLOT_GRAIN, grain))
            for function in NUMBER_AGGREGATES:
                base = each + support + s(coordinate(SLOT_AGGREGATE, function)) + self.type_score(A_NUMBER)
                figures = measures if function == SUM else plain
                frames += self.condition_frames(base, (dated, figures), lambda options, where, f=function, g=grain: _per_unit(Breakdown(f, options[1], table.id, (options[0],), where, grain=g), unit, index), table, index, atoms, max_policy=2)
            frames += self.condition_frames(counted + support, (dated,), lambda options, where, g=grain: Breakdown(COUNT, None, table.id, (options[0],), where, grain=g), table, index, atoms, max_policy=2)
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
        for quantifier in (ANY, NO):
            head = base + s(coordinate(SLOT_QUANTIFIER, quantifier)) + counted
            frames += self.condition_frames(head, (), lambda options, where, q=quantifier: Check(q, Agg(COUNT, None, table.id, where)), table, index, atoms, min_conditions=1, max_policy=2)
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
        # one number column on two lines or two sets of lines ("was a's time above b's?")
        shown_numbers = self.column_options(table, index.number_columns, SLOT_SHOWN)
        two = s(coordinate(SLOT_CONDITIONS, table.id, 2))
        summed = s(coordinate(SLOT_AGGREGATE, SUM))
        for held, other in self.contrast_groups(table, self.without_choices(atoms)):
            for op in asked:
                frames.append(_Frame(versus + ways[op] + two, (shown_numbers, held, other), lambda options, o=op: _versus_lines(table, options, o)))
                # the lines of one value against those of another, counted or a measure added ("more reporting entries
                # than domestic flights", "more passengers than domestic flights")
                frames.append(_Frame(versus + ways[op] + two + counted, (held, other), lambda options, o=op: _versus_groups(table, None, options, o)))
                frames.append(_Frame(versus + ways[op] + two + summed, (plain, held, other), lambda options, o=op: _versus_groups(table, options[0], options[1:], o)))
            if said is not None:
                frames.append(_Frame(versus + said[1] + two, (shown_numbers, held, other), lambda options, w=said[0]: _versus_lines(table, options, None, w)))
                frames.append(_Frame(versus + said[1] + two + counted, (held, other), lambda options, w=said[0]: _versus_groups(table, None, options, None, w)))
                frames.append(_Frame(versus + said[1] + two + summed, (plain, held, other), lambda options, w=said[0]: _versus_groups(table, options[0], options[1:], None, w)))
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
                frames.append(_Frame(head + aggregate + conditions(2), (plain, held, other), lambda options, o=op, z=sized: _contrast_agg(table, index, options, o, z)))
                frames.append(_Frame(head + conditions(2), (shown_numbers, held, other), lambda options, o=op, z=sized: _contrast_show(table, options, o, z)))
                frames.append(_Frame(head + aggregate + conditions(3), (plain, held, other, selectors[0]), lambda options, o=op, z=sized: _contrast_agg(table, index, options, o, z)))
            for count, chosen in enumerate(read_lines, 1):
                # one line, two columns
                frames.append(_Frame(head + conditions(count), (left_shown, shown_numbers, chosen), lambda options, o=op, z=sized: _columns_on_a_line(table, options, o, z)))
            # one set of lines, two measures
            frames.append(_Frame(head + aggregate + conditions(0), (left_measures, plain), lambda options, o=op, z=sized: _two_measures(table, options, o, z)))
            for count, chosen in enumerate(selectors, 1):
                frames.append(_Frame(head + aggregate + conditions(count), (left_measures, plain, chosen), lambda options, o=op, z=sized: _two_measures(table, options, o, z)))
        # one measure's spread, its highest less its lowest over the kept lines ("how long have they been playing", "the
        # difference between the highest and the lowest average"): a contrast of two aggregates of one column
        spread = base + s(coordinate(SLOT_CALC_OP, MINUS)) + self.type_score(A_NUMBER) + s(coordinate(SLOT_AGGREGATE, MAX)) + s(coordinate(SLOT_AGGREGATE, MIN))
        frames.append(_Frame(spread + conditions(0), (plain,), lambda options: _spread(table, options)))
        frames.append(_Frame(spread + conditions(1), (plain, selectors[0]), lambda options: _spread(table, options)))
        # a share: part over whole, and a over a plus b on one line
        share = base + s(coordinate(SLOT_CALC_OP, OVER)) + self.type_score(A_PERCENT) + conditions(1)
        parts = selectors[0]
        if self.positive(SLOT_CALC_LEFT):
            parts = sorted((_Option(option.score + sum(self.s(coordinate(SLOT_CALC_LEFT, name)) for name in option.payload[0].names), option.payload) for option in parts), key=lambda option: round(-option.score, _ROUND))
        frames.append(_Frame(share + aggregate, (plain, parts), lambda options: _part_of_whole(table, options)))
        # the share of lines a condition keeps: "what percentage of orders are from Lyon" counts lines on both sides
        frames.append(_Frame(share + s(coordinate(SLOT_AGGREGATE, COUNT)), (parts,), lambda options: _count_share(table, options)))
        frames.append(_Frame(share + s(coordinate(SLOT_CALC_OP, PLUS)), (left_shown, shown_numbers, read_lines[0]), lambda options: _share_on_a_line(table, options)))
        return frames

    def cross_table_frames(self) -> list[_Frame]:
        """Two tables: two blocks of one tab or two tabs, the same line in each. Only for tables the reading itself names."""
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
                                         lambda options, a=first, b=second, o=op, z=sized: Calc(Show(a.id, (options[0],), (options[1].condition,)), o, Show(b.id, (options[2],), (options[3].condition,)), magnitude=z)))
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


def _contrast_agg(table, index, options, op, sized=False):
    measure, left, right, *shared = options
    if left is right or ((op == PLUS or sized) and repr(left.condition) > repr(right.condition)):
        return None
    atoms = shared[0] if shared else ()
    if any(atom.group == left.group for atom in atoms) or (atoms and not (_keeps_lines(index, table, (left, *atoms)) and _keeps_lines(index, table, (right, *atoms)))):
        return None
    with_shared = tuple(atom.condition for atom in atoms)
    return Calc(Agg(SUM, measure, table.id, with_shared + (left.condition,)), op, Agg(SUM, measure, table.id, with_shared + (right.condition,)), magnitude=sized)


def _contrast_show(table, options, op, sized=False):
    column, left, right = options
    if left is right or ((op == PLUS or sized) and repr(left.condition) > repr(right.condition)):
        return None
    return Calc(Show(table.id, (column,), (left.condition,)), op, Show(table.id, (column,), (right.condition,)), magnitude=sized)


def _columns_on_a_line(table, options, op, sized=False):
    a, b, atoms = options
    if a == b or ((op == PLUS or sized) and a > b):
        return None
    where = tuple(atom.condition for atom in atoms)
    return Calc(Show(table.id, (a,), where), op, Show(table.id, (b,), where), magnitude=sized)


def _versus_lines(table, options, op, said=None):
    column, left, right = options
    if left is right:
        return None
    return Check(VERSUS, Show(table.id, (column,), (left.condition,)), op=op, right=Show(table.id, (column,), (right.condition,)), said=said)


def _versus_groups(table, measure, options, op, said=None):
    """The lines one condition keeps against those another keeps: counted (no measure), or a measure added."""
    left, right = options
    if left is right:
        return None
    function = COUNT if measure is None else SUM
    return Check(VERSUS, Agg(function, measure, table.id, (left.condition,)), op=op, right=Agg(function, measure, table.id, (right.condition,)), said=said)


def _versus_aggregate(table_id, options, where, function, op, said=None):
    a, b = options
    if a == b:
        return None
    try:
        return Check(VERSUS, Agg(function, a, table_id, where), op=op, right=Agg(function, b, table_id, where), said=said)
    except ValueError:        # two measures sharing a column, over the same lines: one figure twice
        return None


def _count_peers(table, index, measure, where):
    # Counting a set of columns counts each exactly once. Several overlapping section rows
    # would instead count a rectangle, even when it happened to yield the same answer.
    mask = table.all_mask if addresses_printed(where) else table.data_mask
    for condition in where:
        mask &= index.mask(condition)
    if mask.bit_count() != 1:
        return None
    return Agg(COUNT, measure, table.id, where, cells=True)


def _line_rank(table, index, direction, where, measure, shown):
    """A rank of lines showing what the reading's shown slot names; the one that shows its choice's own column is the
    choice rank's (_choice_rank), scored without a shown column. A rank among the one line its conditions keep is no
    rank: its answer is that line's cell whatever it is ranked by ("1998 of the line with the highest 1978" on the
    education line answered "in which surveyed year was education highest", 2026-11-29), which the line's read says."""
    program = Rank(ENTITY_LINE, table.id, direction, where, measure, shown)
    if shows_its_choice(program) or (where and _kept_lines(index, table, where) <= 1):
        return None
    return program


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


def _share_on_a_line(table, options):
    a, b, atoms = options
    if a == b:
        return None
    where = (atoms[0].condition,)
    return Calc(Show(table.id, (a,), where), OVER, Calc(Show(table.id, (b,), where), PLUS, Show(table.id, (a,), where)))


__all__ = ["Decoded", "Decoder", "POLICY", "Policy", "table_reach"]
