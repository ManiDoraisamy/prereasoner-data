"""The verifier: run a decoder's top programs on the request's tables and say what each result shows, as named evidence. It decides nothing: the chooser (Phase 4) reads the evidence, today a caller may.

The evidence is design/answer_location.txt's. A shape and type check from the question alone flags wrong answers at almost no cost to right ones (section 5). A bare zero is no answer. A printed total ties a computed answer only when exact to 1e-6, nonzero, of 4+ significant digits, and the
line's label agrees with the program's filter: at the grader's 0.5% half of wrong sums "verify", at exact chance is 0.1-0.4%, and every long wrong sum that matched read the whole column (section 3). So a sum equal to a whole column's total when the program names a subset is a flag against it.
Agreement between siblings is worthless (sibling readers agree on 111 of 118 and it tells nothing), so no vote is here.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from engine.named.names import NONE

from engine.program.execute import Result, run
from engine.program.index import index_of
from engine.program.language import Agg, Breakdown, Calc, Check, Col, Contains, Equals, InPeriod, InYears, InSection, OnLine, Program, Rank, Stated, Show, addresses_printed, answer_type_of, conditions_of, measure_columns
from engine.program.names import (A_CODE, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, COUNT, COUNT_DISTINCT, ENTITY_LINE, EV_ADDS_TWICE, EV_BARE_ZERO, EV_EMPTY, EV_FAILED, EV_FILTER_DID_NOTHING, EV_FRACTION_FOR_COUNT, EV_MANY_ROWS, EV_PRINTED_TIE, EV_RAN, EV_REPEATED_LINES, EV_ROW_COUNT_FOR_AMOUNT, EV_ROW_DUMP, EV_SHAPE_AGREES,
                                  EV_TOO_LARGE_FOR_SHARE, EV_TYPE_AGREES, EV_WRONG_KIND, SUM, coarse_type)
from engine.program.names import AGG, SLOT_AGGREGATE, SLOT_ANSWER_TYPE, SLOT_FORM, SLOT_KEY, SLOT_MEASURE, SLOT_SHOWN
from engine.program.scoring import ScoredProgram
from engine.program.semantics import fold
from engine.program.store import RequestTables
from engine.sheet.names import PRINTED_ROLES, TOTAL

_ISO = re.compile(r"^\d{4}-\d{2}(-\d{2})?")
TIE_RELATIVE = 1e-6
TIE_ABSOLUTE = 1e-9
TIE_DIGITS = 4
SHAPE_ROWS = 50                # a rank's ties can return every line: the shape reads this many


@dataclass(frozen=True, slots=True)
class Evidence:
    """One named finding. holds says whether it is true of this result; detail is free text a person reads, an address or a count, never a decision."""
    name: str
    holds: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Verified:
    """A candidate with its result and its evidence, in the decoder's order."""
    scored: ScoredProgram
    result: Result | None
    evidence: tuple[Evidence, ...]

    def held(self, name: str) -> bool:
        return any(item.name == name and item.holds for item in self.evidence)


def _number(cell: object) -> float | None:
    if isinstance(cell, bool) or cell is None:
        return None
    if isinstance(cell, (int, float)):
        value = float(cell)
    else:
        text = str(cell).strip()
        if _ISO.match(text):
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    return value if math.isfinite(value) else None     # as the sheet reads cells: a non-finite value (a code such as INF) is not a number


def _kind(cell: object) -> str:
    if cell is None or (isinstance(cell, str) and not cell.strip()):
        return "null"
    if _number(cell) is not None:
        return "number"
    return "date" if isinstance(cell, str) and _ISO.match(cell.strip()) else "text"


def significant_digits(value: float) -> int:
    """Digits with trailing zeros off: 150,000 has 2, as answer_location.txt counts them."""
    text = f"{abs(value):.10f}".rstrip("0").rstrip(".").replace(".", "").lstrip("0")
    return len(text.rstrip("0")) if text else 0


def is_exact(a: float, b: float) -> bool:
    return abs(a - b) <= max(TIE_RELATIVE * abs(b), TIE_ABSOLUTE)


@dataclass(frozen=True, slots=True)
class CountConflict:
    """A competing count over exactly the same rows, and one margin against the listed operand."""
    alternative: int
    margin: float
    reason: str = "count"


@dataclass(frozen=True, slots=True)
class Alignment:
    """What an executed program satisfies, leaves out or adds to the supported interpretation."""
    supported: tuple[str, ...]
    missing: tuple[str, ...]
    unsupported: tuple[str, ...]
    overlapping: bool
    # Comparable additive populations only. Counts are diagnostic, the comparison uses row identities.
    population: tuple[int, int, int] | None = None

    def record(self):
        return dict(supported=self.supported, missing=self.missing, unsupported=self.unsupported,
                    overlapping=self.overlapping, population=self.population)


def align_programs(programs, verified, reading, catalog):
    from engine.program.language import coordinates, condition_coordinates
    from engine.program.names import slot_of, SLOT_COMPARISON, SLOT_FILTER, SLOT_VALUE, SLOT_PERIOD
    from engine.program.names import SLOT_CALC_OP, PLUS, CALC, coordinate
    intent = reading.intent
    explicit_sum = intent.role(SLOT_FORM) == CALC and intent.role(SLOT_CALC_OP) == PLUS
    requirements = tuple(name for name, _ in intent.bindings)
    result = []
    for program, check in zip(programs, verified, strict=True):
        names = set(coordinates(program, catalog.column_kind))
        names.update(term.coordinate for term in check.scored.contributions)
        extra = set()
        figure = program.figure if isinstance(program, Stated) else program
        population = None
        overlapping = check.held(EV_ADDS_TWICE)
        if isinstance(figure, Calc) and figure.op == PLUS and isinstance(figure.left, Agg):
            scopes = index_of(catalog.table(figure.left.table)).additive_scopes(figure)
            if scopes:
                left, right = scopes
                shared = (left & right).bit_count()
                population = (left.bit_count(), right.bit_count(), shared)
                overlapping |= bool(shared and left != right and not explicit_sum)
        for condition in conditions_of(program):
            if (isinstance(condition, Equals) and isinstance(condition.value, (int, float))
                    and 1000 <= condition.value <= 2999 and float(condition.value).is_integer()
                    and index_of(catalog.table(condition.column.table)).year_columns == (condition.column.position,)):
                names.add(coordinate(SLOT_PERIOD, str(int(condition.value))))
            for term in condition_coordinates(condition):
                slot = slot_of(term)
                if slot in (SLOT_COMPARISON, SLOT_FILTER, SLOT_VALUE, SLOT_PERIOD) and (
                        slot in intent.excluded and reading.score(term) <= 0):
                    extra.add(term)
        result.append(Alignment(tuple(name for name in requirements if name in names),
                                tuple(name for name in requirements if name not in names),
                                tuple(sorted(extra)), overlapping, population))
    return tuple(result)


def bound_population(program, alignment):
    """The first calculation can supply reliable source requirements to a retry.
    A row count reads its predicate columns and needs no measure. A displayed
    measure already satisfied by that same column adds no new requirement."""
    from engine.program.language import OneOf, condition_coordinates
    from engine.program.names import coordinate
    if (not isinstance(program, Agg) or not program.where or program.taken
            or program.summaries or program.magnitude or program.cells
            or alignment.unsupported or alignment.overlapping):
        return False
    required = {coordinate(SLOT_FORM, AGG), coordinate(SLOT_AGGREGATE, program.function)}
    redundant = set()
    if isinstance(program.measure, Col):
        required.add(coordinate(SLOT_MEASURE, program.measure.name))
        redundant.add(coordinate(SLOT_SHOWN, program.measure.name))
    elif program.function != COUNT or program.measure is not None:
        return False
    if set(alignment.missing) - redundant:
        return False
    for atom in program.where:
        if not isinstance(atom, (Equals, OneOf)) or atom.stated:
            return False
        # The column alone is insufficient. Every member must be grounded.
        required.update(condition_coordinates(atom))
    return required.issubset(alignment.supported)


def verified_binding(programs, alignments, supported):
    """Use a physical constraint only when its one complete witness ran and
    survived verification. The chooser still sees the competing alternatives."""
    if len(supported) != 1:
        return None
    target, reason = supported[0]
    matches = [i for i, program in enumerate(programs) if program == target]
    if len(matches) != 1 or alignments[matches[0]].overlapping:
        return None
    return matches[0], reason


def scoped_order(question, programs, alignments):
    """Offer the bound aggregate before its unfiltered twin. Never discard either.
    Require all the independent roles, a literal text value and a single unambiguous
    inclusion. Do not privilege a member of a comparison or a summary line."""
    from engine.program.language import condition_coordinates
    from engine.program.names import SLOT_FILTER, SLOT_VALUE, slot_of
    order = list(range(len(programs)))
    if not programs or not isinstance(programs[0], Agg) or programs[0].where:
        return order
    first = programs[0]
    if first.summaries or first.taken or first.cells or not isinstance(first.measure, Col):
        return order
    lack = set(alignments[0].missing)
    if {slot_of(name) for name in lack} != {SLOT_FILTER, SLOT_VALUE}:
        return order
    if not {SLOT_FORM, SLOT_MEASURE, SLOT_AGGREGATE}.issubset({slot_of(n) for n in alignments[0].supported}):
        return order
    matches = []
    question = fold(question)
    def named(value):
        return isinstance(value, str) and fold(value) and re.search(r"(?<!\w)" + re.escape(fold(value)) + r"(?!\w)", question)

    for j, candidate in enumerate(programs):
        if not isinstance(candidate, Agg) or len(candidate.where) != 1 or replace(candidate, where=()) != first:
            continue
        check = alignments[j]
        condition = candidate.where[0]
        if check.missing or check.unsupported or check.overlapping or not isinstance(condition, Equals):
            continue
        if condition.stated or not isinstance(condition.value, str) or set(condition_coordinates(condition)) != lack:
            continue
        if named(condition.value):
            # Two explicit peers make the singular interpretation unsafe to prioritize.
            from engine.program.language import OneOf
            for other in programs:
                for atom in conditions_of(other):
                    if isinstance(atom, (Equals, OneOf)) and atom.column == condition.column:
                        values = atom.values if isinstance(atom, OneOf) else (atom.value,)
                        if any(named(v) and fold(v) != fold(condition.value) for v in values):
                            return order
            matches.append(j)
    if len(matches) == 1:
        order.insert(0, order.pop(matches[0]))
    return order


def semantic_conflicts(programs, answers, alignments, reading, existing, *, representative=None):
    """Discount a disputed reading only when an executed witness resolves every required change.
    No hard exclusions for uncertain interpretations. The chooser applies at most one margin
    per candidate, subject to its existing rival-mass and unrelated-winner safeguards."""
    from engine.program.names import SLOT_DIRECTION, SLOT_CALC_OP, SLOT_GRAIN
    from engine.program.language import Compare, OneOf, condition_coordinates
    from engine.program.names import SLOT_LINE, SLOT_SECTION, SLOT_PERIOD, SLOT_VALUE, SLOT_COMPARISON, slot_of
    bindings = dict(reading.intent.bindings)
    conflicts = dict(existing)
    if not bindings:
        return conflicts
    # For single typed edits keep nested arithmetic sides, grouping,
    # filtering and occurrence order fixed when checking a disputed operation or column.
    def alternatives(program):
        if isinstance(program, (Breakdown, Rank)):
            yield SLOT_GRAIN, "grain"
        if isinstance(program, Breakdown) and len(program.keys) == 1 and not program.grain:
            yield SLOT_KEY, "keys"
        if isinstance(program, Rank) and program.entity != ENTITY_LINE and program.key is not None:
            yield SLOT_KEY, "key"
        if isinstance(program, (Agg, Breakdown)):
            if program.function not in (COUNT, COUNT_DISTINCT) and isinstance(program.measure, Col):
                yield SLOT_MEASURE, "measure"
                yield SLOT_AGGREGATE, "function"
        if isinstance(program, Rank):
            yield SLOT_DIRECTION, "direction"
            if isinstance(program.measure, Col) and not program.distinct_values:
                yield SLOT_MEASURE, "measure"
        if isinstance(program, Show) and len(program.shown) == 1 and not program.step:
            yield SLOT_SHOWN, "shown"
        if isinstance(program, Calc):
            yield SLOT_CALC_OP, "op"

    def scope_change(program, other, gained):
        # A filter can independently satisfy several slots. Require exactly one
        # predicate edit, keep the same scope elsewhere and apply only its weakest margin.
        if not isinstance(program, (Agg, Rank, Show, Breakdown)) or not gained:
            return None
        try:
            if replace(program, where=other.where) != other:
                return None
        except ValueError:
            return None
        added = set(other.where) - set(program.where)
        removed = set(program.where) - set(other.where)
        if len(added) > 1 and not removed:
            # Several missing conditions can be resolved together when they are
            # independent, all are required, and no existing predicate is lost.
            # Do not infer extra filters from an operator or a column alone.
            if not all(isinstance(c, (Equals, InYears, InPeriod)) and not getattr(c, "stated", False)
                       for c in added) or len({c.column for c in added}) != len(added):
                return None
            terms = {term for c in added for term in condition_coordinates(c)}
            members = {term for term in terms if slot_of(term) in (SLOT_VALUE, SLOT_PERIOD)}
            if len(members) != len(added) or not members <= gained or not gained <= terms or not members <= bindings.keys():
                return None
            return min(members, key=lambda term: (bindings[term], term))
        if len(added) != 1 or len(removed) > 1:
            return None
        condition = next(iter(added))
        if not gained.issubset(condition_coordinates(condition)):
            return None
        if removed:
            old = next(iter(removed))
            if type(old) is not type(condition) or getattr(old, "column", None) != getattr(condition, "column", None):
                return None
            if isinstance(condition, Compare) and condition.number != old.number:
                return None
        if isinstance(condition, Compare) and not removed:
            # The operator alone is insufficient evidence for a new threshold.
            return None
        evidence = [name for name in gained if slot_of(name) in
                    (SLOT_VALUE, SLOT_PERIOD, SLOT_LINE, SLOT_SECTION, SLOT_COMPARISON)]
        if isinstance(condition, OneOf):
            # One selected set must account for every member, not only the new one.
            if any(slot_of(t) == SLOT_VALUE and t not in bindings for t in condition_coordinates(condition)):
                return None
        if evidence and isinstance(condition, (Equals, OneOf, InPeriod, InYears, OnLine, InSection, Compare)):
            return min(evidence, key=lambda term: (bindings[term], term))
        return None

    for i, program in enumerate(programs):
        here = alignments[i]
        if i in existing or not here.missing or (representative is not None and i != representative):
            continue
        required = {slot_of(name): name for name in here.missing}
        edits = [(required[slot], field) for slot, field in alternatives(program) if slot in required]
        scope = any(slot in required for slot in (SLOT_VALUE, SLOT_PERIOD, SLOT_LINE, SLOT_SECTION, SLOT_COMPARISON))
        if not edits and not scope:
            continue
        witnesses = []
        for j, other in enumerate(programs):
            if type(other) is not type(program) or (answers[i] == answers[j] and i != representative):
                continue
            there = alignments[j]
            if there.overlapping or there.unsupported or there.missing or not set(here.supported).issubset(there.supported):
                continue
            gained = set(here.missing) - set(there.missing)
            if (isinstance(program, Agg) and not program.where and isinstance(other, Agg)
                    and not (program.cells or program.summaries or program.taken or program.magnitude)
                    and program.function != other.function and program.measure == other.measure
                    and program.function not in (COUNT, COUNT_DISTINCT) and other.function not in (COUNT, COUNT_DISTINCT)
                    and isinstance(other.measure, Col) and len(other.where) >= 1
                    and not (other.taken or other.cells or other.summaries or other.magnitude)
                    and SLOT_AGGREGATE in required and SLOT_MEASURE in {slot_of(x) for x in here.supported}):
                # A supported operation and a complete population can be absent
                # together. Preserve measure, table and every other modifier.
                op = required[SLOT_AGGREGATE]
                term = scope_change(replace(program, function=other.function), other, gained - {op})
                if term and op in gained:
                    witnesses.append((j, min((op, term), key=lambda t: (bindings[t], t))))
            if scope:
                term = scope_change(program, other, gained)
                if term:
                    witnesses.append((j, term))
            for term, field in edits:
                if term not in there.supported or gained != {term}:
                    continue
                if getattr(other, field) == getattr(program, field):
                    continue
                try:
                    if replace(program, **{field: getattr(other, field)}) != other:
                        continue
                except ValueError:
                    continue
                witnesses.append((j, term))
        if witnesses and len({(answers[j], term) for j, term in witnesses}) == 1:
            j, term = witnesses[0]
            if answers[i] != answers[j] or (i == representative and len(witnesses) == 1):
                conflicts[i] = CountConflict(j, bindings[term], slot_of(term))
    return conflicts


def count_conflicts(programs: Sequence[Program], answers: Sequence[str], options: Mapping[str, Mapping[str, str]],
                    fields: Mapping[str, Mapping[str, float]]) -> dict[int, CountConflict]:
    """The reading asks for rows, or for distinct values of one column. Check only plain counts with a concrete
    rival in the offer. Keep filters, table and summary treatment fixed. None on a numeric measure question is
    common for a text attribute, so compare named columns only when the shown field independently names it too."""
    distinct = [(i, p) for i, p in enumerate(programs) if isinstance(p, Agg) and p.function == COUNT_DISTINCT
                and isinstance(p.measure, Col) and not p.spellings and not p.magnitude]
    if not distinct:
        return {}

    def stated(slot: str) -> dict[str, float]:
        return {name.split(":", 1)[1]: fields[slot][option] for option, name in options.get(slot, {}).items()
                if option in fields.get(slot, {})}

    if stated(SLOT_FORM).get(AGG, 0) <= 0.5 or stated(SLOT_ANSWER_TYPE).get(A_COUNT, 0) <= 0.5:
        return {}
    aggregate = stated(SLOT_AGGREGATE)
    measure = stated(SLOT_MEASURE)
    shown = stated(SLOT_SHOWN)
    rows = aggregate.get(COUNT, 0) > 0.5
    if rows:
        # A named entity could require collapsing repeated rows, even without a distinct aggregate reading.
        keys = stated(SLOT_KEY)
        if not keys or not all(fields.get(slot, {}).get(NONE, 0) > 0.5 for slot in (SLOT_MEASURE, SLOT_SHOWN, SLOT_KEY)):
            return {}
        # Require a witness for the row grain. The strongest named key must have one distinct, nonblank
        # value per kept row. A repeated customer on an order sheet is not interchangeable with an order.
        target = max(keys, key=keys.get)
        if keys[target] <= sum(keys.values()) / 2:
            return {}
    elif aggregate.get(COUNT_DISTINCT, 0) <= 0.5 or not measure or not shown:
        return {}
    else:
        target = max(measure, key=measure.get)
        if measure[target] <= sum(measure.values()) / 2 or target not in shown or any(
                p >= shown[target] for name, p in shown.items() if name != target):
            return {}

    positions = {p: i for i, p in enumerate(programs) if isinstance(p, Agg)}
    operands = {p.measure.name: p.measure for _, p in distinct}
    conflicts = {}
    for i, program in distinct:
        if target not in operands or operands[target].table != program.table:
            continue
        by_column = replace(program, measure=operands[target])
        if rows:
            other = replace(program, function=COUNT, measure=None)
            if by_column not in positions or other not in positions or answers[positions[by_column]] != answers[positions[other]]:
                continue
            margin = aggregate[COUNT] - aggregate.get(COUNT_DISTINCT, 0)
        else:
            if program.measure.name not in measure:
                continue
            other = by_column
            margin = measure[target] - measure[program.measure.name]
        j = positions.get(other)
        if j is not None and answers[i] != answers[j] and margin > 0:
            conflicts[i] = CountConflict(j, margin)
    return conflicts


def shape_evidence(rows: tuple[tuple, ...], program: Program, expected: str | None) -> list[Evidence]:
    """The answer's shape against what the question expects. expected is a program answer type or a fine one, or None when nothing is known."""
    out: list[Evidence] = []
    if not rows:
        return [Evidence(EV_EMPTY, True)]
    first = rows[0]
    numbers = [number for number in map(_number, first) if number is not None]
    if len(rows) == 1 and len(first) == 1 and numbers and numbers[0] == 0:
        out.append(Evidence(EV_BARE_ZERO, True))
    if len(first) >= 4:
        out.append(Evidence(EV_ROW_DUMP, True))
    if expected is None:
        return out
    if isinstance(program, Check):           # a yes or no answers a yes-or-no question and nothing else
        out.append(Evidence(EV_SHAPE_AGREES, coarse_type(expected) == A_YES_NO))
        return out
    if isinstance(program, Breakdown):       # a row per group, or per unit: its shape is the question's or the sheet's own
        out.append(Evidence(EV_SHAPE_AGREES, True))
        return out
    if isinstance(program, Rank) and program.count > 1:     # "the 5 oldest" asks for that many rows, whatever their kind
        too_many = len(rows) > program.count
        if too_many:
            out.append(Evidence(EV_MANY_ROWS, True, f"{len(rows)} rows"))
        out.append(Evidence(EV_SHAPE_AGREES, not too_many))
        return out
    wants = coarse_type(expected)
    kinds = {_kind(cell) for row in rows[:SHAPE_ROWS] for cell in row} - {"null"}
    bad: str | None = None
    if wants in (A_NUMBER, A_COUNT, A_PERCENT):
        if len(rows) > 1:
            out.append(Evidence(EV_MANY_ROWS, True, f"{len(rows)} rows"))
            bad = EV_MANY_ROWS
        elif "number" not in kinds:
            bad = EV_WRONG_KIND
        elif wants in (A_NUMBER, A_PERCENT) and isinstance(program, Agg) and program.function == COUNT:
            bad = EV_ROW_COUNT_FOR_AMOUNT
        elif wants == A_COUNT and numbers and abs(numbers[0] - round(numbers[0])) > 1e-9:
            bad = EV_FRACTION_FOR_COUNT
        elif wants == A_PERCENT and numbers and abs(numbers[0]) > 100:
            bad = EV_TOO_LARGE_FOR_SHARE
    elif wants == A_DATE:
        if len(rows) > 3:
            bad = EV_MANY_ROWS
        elif "date" not in kinds and "text" not in kinds:
            bad = EV_WRONG_KIND
    elif wants == A_NAME:
        if len(rows) > 3:
            bad = EV_MANY_ROWS
        elif not kinds & {"text", "date"} and expected != A_CODE:
            bad = EV_WRONG_KIND
    elif wants == A_LIST:
        if "text" not in kinds and "date" not in kinds:
            bad = EV_WRONG_KIND
    if bad is not None and not any(item.name == bad for item in out):
        out.append(Evidence(bad, True))
    out.append(Evidence(EV_SHAPE_AGREES, bad is None))
    return out


def _label_agrees(line, program: Program) -> bool:
    """A printed line's label agrees with what a program keeps: it names one of the program's filter values, or, for a program with no filter, the compiler reads it as the table's own total (by the sheet's arithmetic and layout, not by its words)."""
    label = fold(line.label)
    words: list[str] = []
    for condition in conditions_of(program):
        if isinstance(condition, Equals) and isinstance(condition.value, str):
            words.append(fold(condition.value))
        elif isinstance(condition, InSection) and condition.years is not None:
            words.extend(condition.year_bands)
        elif isinstance(condition, (InSection, OnLine)):
            words.append(fold(condition.text))
        elif hasattr(condition, "text"):
            words.append(fold(condition.text))
    bands = fold(" ".join(line.section))
    if words:
        return any(word and (word in label or word in bands) for word in words)
    return line.role == TOTAL


def printed_tie_evidence(program: Program, value: float, tables: RequestTables) -> list[Evidence]:
    """Does this computed number sit exactly on a printed line of the column it adds? Only under answer_location.txt's conditions, and each line that matches is cited by address."""
    if not isinstance(program, Agg) or program.function != SUM or addresses_printed(program.where) or program.measure is None or program.taken is not None:
        return []
    out: list[Evidence] = []
    if value == 0 or significant_digits(value) < TIE_DIGITS:
        return out
    table = tables.catalog.table(program.table)
    columns = measure_columns(program.measure)
    if len(columns) != 1 or not isinstance(program.measure, Col):
        return out
    position = columns[0].position
    numbers = table.numbers[position]
    whole = sum(number for number, data in zip(numbers, table.is_data) if number is not None and data)
    for i, line in enumerate(table.lines):
        if line.role in PRINTED_ROLES and numbers[i] is not None and is_exact(numbers[i], value):
            if _label_agrees(line, program):
                cell = line.cells.get(position)
                out.append(Evidence(EV_PRINTED_TIE, True, cell.address if cell is not None else f"row {line.row}"))
                break
    if program.where and is_exact(whole, value) and significant_digits(whole) >= TIE_DIGITS:
        out.append(Evidence(EV_FILTER_DID_NOTHING, True, f"{len(numbers)} lines"))
    return out


def _repeated_lines(program: Program, tables: RequestTables) -> list[Evidence]:
    """A read that hits several lines takes the first, and says so."""
    if not isinstance(program, Show) or program.listing or not program.where:
        return []
    table = tables.catalog.table(program.table)
    index = index_of(table)
    mask = table.all_mask
    for condition in program.where:
        mask &= index.mask(condition)
    hits = bin(mask).count("1")
    return [Evidence(EV_REPEATED_LINES, True, f"{hits} lines")] if hits > 1 else []


def adds_across_members(program: Program, catalog) -> bool:
    """Whether a program adds lines across a family whose members repeat each other's lines (Family.adds_twice): the same figures would count twice. A condition on the member's own column reads one member and adds nothing twice."""
    if isinstance(program, Stated):
        return adds_across_members(program.figure, catalog)
    if isinstance(program, Calc):
        return adds_across_members(program.left, catalog) or adds_across_members(program.right, catalog)
    if isinstance(program, Check):
        return any(adds_across_members(side, catalog) for side in (program.left, program.right) if side is not None)
    table = catalog.table(program.table)
    if not table.adds_twice or isinstance(program, Show):
        return False
    if isinstance(program, (Agg, Breakdown)) and program.function not in (SUM, COUNT, COUNT_DISTINCT):
        return False
    if isinstance(program, Breakdown) and Col(table.id, 0) in program.groups:      # each member is its own group
        return False
    if isinstance(program, Rank) and program.entity == ENTITY_LINE:
        return False
    member = Col(table.id, 0)
    return not any(isinstance(condition, (Equals, Contains, InPeriod, InYears)) and condition.column == member for condition in program.where)


# How many lines a question's candidates may read in all. The first MIN_RUN always run. A hard, deterministic stop: time depends on the machine and so may not decide what runs.
LINES_READ = 600_000
MIN_RUN = 10


def _lines_of(program: Program, catalog) -> int:
    if isinstance(program, Stated):
        return _lines_of(program.figure, catalog)
    if isinstance(program, Calc):
        return _lines_of(program.left, catalog) + _lines_of(program.right, catalog)
    if isinstance(program, Check):
        return sum(_lines_of(side, catalog) for side in (program.left, program.right) if side is not None)
    return len(catalog.table(program.table).lines)


UNIT_FLOOR = 0.001     # a figure stated in a unit holds at least this much of it


def verify_one(scored: ScoredProgram, tables: RequestTables, expected: str | None) -> Verified:
    program = scored.program
    try:
        result = run(program, tables)
    except Exception as exc:                                         # a program of a valid form can still meet a value SQL refuses: it is a failed candidate, not a failed question
        return Verified(scored, None, (Evidence(EV_FAILED, True, type(exc).__name__),))
    evidence = [Evidence(EV_RAN, True)]
    rows = result.rows
    if isinstance(program, Stated) and program.power and rows and (value := _number(rows[0][0])) is not None and abs(value) < UNIT_FLOOR:
        # a figure restated in billions or trillions that holds no thousandth of one was not asked so: the sheet already
        # writes it in that unit, and the figure as it stands is the answer
        return Verified(scored, None, (Evidence(EV_FAILED, True, "below its unit"),))
    evidence.extend(shape_evidence(rows, program, expected))
    if expected is not None and rows:
        have = answer_type_of(program, tables.catalog.column_kind)
        wants = coarse_type(expected)
        evidence.append(Evidence(EV_TYPE_AGREES, have == wants or {have, wants} == {A_NUMBER, A_PERCENT} or {have, wants} == {A_NUMBER, A_COUNT}))
    if rows and len(rows) == 1 and len(rows[0]) == 1:
        value = _number(rows[0][0])
        if value is not None:
            evidence.extend(printed_tie_evidence(program, value, tables))
    evidence.extend(_repeated_lines(program, tables))
    if adds_across_members(program, tables.catalog):
        evidence.append(Evidence(EV_ADDS_TWICE, True))
    return Verified(scored, result, tuple(evidence))


def verify(programs, tables: RequestTables, expected: str | None = None, *, top: int = 50) -> tuple[Verified, ...]:
    """The first top programs, in order, each with its result and evidence, as far as the budget of lines read goes."""
    out = []
    read = 0
    for scored in list(programs)[:top]:
        read += _lines_of(scored.program, tables.catalog)
        if read > LINES_READ and len(out) >= MIN_RUN:
            break
        out.append(verify_one(scored, tables, expected))
    return tuple(out)


__all__ = ["Alignment", "align_programs", "scoped_order", "semantic_conflicts", "CountConflict", "count_conflicts", "Evidence", "LINES_READ", "MIN_RUN", "Verified", "adds_across_members", "is_exact", "printed_tie_evidence", "shape_evidence", "significant_digits", "verify", "verify_one"]
