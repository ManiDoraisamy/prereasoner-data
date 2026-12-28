"""The verifier: run a decoder's top programs on the request's tables and say what each result shows, as named evidence. It decides nothing: the chooser (Phase 4) reads the evidence, today a caller may.

The evidence is design/answer_location.txt's. A shape and type check from the question alone flags wrong answers at almost no cost to right ones (section 5). A bare zero is no answer. A printed total ties a computed answer only when exact to 1e-6, nonzero, of 4+ significant digits, and the
line's label agrees with the program's filter: at the grader's 0.5% half of wrong sums "verify", at exact chance is 0.1-0.4%, and every long wrong sum that matched read the whole column (section 3). So a sum equal to a whole column's total when the program names a subset is a flag against it.
Agreement between siblings is worthless (sibling readers agree on 111 of 118 and it tells nothing), so no vote is here.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from engine.program.execute import Result, hold, run
from engine.program.index import index_of
from engine.program.language import (Agg, Breakdown, Calc, Check, Col, Contains, Equals, InPeriod, InPeriods, InYears, InSection, OnLine, Program, Rank, Stated, Show, addresses_printed, answer_type_of, columns_of,
                                     conditions_of, measure_columns, one_by_one)
from engine.program.names import ANY, EVERY, LONGEST_RUN, MAX, MIN, NO
from engine.program.names import GROUP_CALC
from engine.program.names import (A_CODE, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, COUNT, COUNT_DISTINCT, ENTITY_LINE, EV_ADDS_TWICE, EV_BARE_ZERO, EV_EMPTY, EV_FAILED, EV_FILTER_DID_NOTHING, EV_FRACTION_FOR_COUNT, EV_MANY_ROWS, EV_PRINTED_TIE, EV_RAN, EV_REPEATED_LINES, EV_ROW_COUNT_FOR_AMOUNT, EV_ROW_DUMP, EV_SHAPE_AGREES,
                                  EV_TOO_LARGE_FOR_SHARE, EV_TYPE_AGREES, EV_WRONG_KIND, SUM, coarse_type)
from engine.program.output import kept_lines
from engine.program.scoring import ScoredProgram
from engine.program.semantics import fold
from engine.program.store import RequestTables
from engine.program.units import sized_figures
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


def shape_evidence(rows: tuple[tuple, ...], program: Program, expected: str | None) -> list[Evidence]:
    """The answer's shape against what the question expects. expected is a program answer type or a fine one, or None when nothing is known."""
    out: list[Evidence] = []
    if not rows:
        return [Evidence(EV_EMPTY, True)]
    first = rows[0]
    numbers = [number for number in map(_number, first) if number is not None]
    if len(rows) == 1 and len(first) == 1 and numbers and numbers[0] == 0:
        out.append(Evidence(EV_BARE_ZERO, True))
    inside = isinstance(program, Rank) and program.each is not None     # the first few of every group: rows of each, its cell before them
    if len(first) - inside >= 4 and not one_by_one(program):     # several figures asked side by side are no line written out
        out.append(Evidence(EV_ROW_DUMP, True))
    if expected is None:
        return out
    if isinstance(program, Check):           # a yes or no answers a yes-or-no question and nothing else
        out.append(Evidence(EV_SHAPE_AGREES, coarse_type(expected) == A_YES_NO))
        return out
    if isinstance(program, Breakdown) or inside:       # a row per group, or per unit: its shape is the question's or the sheet's own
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
        elif wants == A_COUNT and numbers and abs(numbers[0] - round(numbers[0])) > 1e-9 and not getattr(program, "power", 0):     # "how many million people" is 30.291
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
    if not isinstance(program, Agg) or program.function != SUM or addresses_printed(program.where) or program.measure is None or program.taken is not None or program.absent is not None:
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


_SAID_ONCE = (COUNT, COUNT_DISTINCT, LONGEST_RUN, MIN, MAX)     # the figures a line kept twice does not change, and the counts of cells


def _lines_hit(program: Program, catalog) -> list[int]:
    """The lines a read of one cell by its conditions hits, by their place in the table; none of any other program."""
    if not isinstance(program, Show) or program.listing or not program.where:
        return []
    table = catalog.table(program.table)
    index = index_of(table)
    mask = table.all_mask
    for condition in program.where:
        mask &= index.mask(condition)
    return [i for i in range(len(table.lines)) if mask >> i & 1]


def _repeated_lines(program: Program, tables: RequestTables) -> list[Evidence]:
    """A read that hits several lines takes the first, and says so."""
    hits = len(_lines_hit(program, tables.catalog))
    return [Evidence(EV_REPEATED_LINES, True, f"{hits} lines")] if hits > 1 else []


def takes_one_of_several(program: Program, catalog) -> bool:
    """Whether a read of one cell takes the first of several lines that hold different values there."""
    hit = _lines_hit(program, catalog)
    if len(hit) < 2:
        return False
    table = catalog.table(program.table)
    return any(len({table.texts[column.position][i] for i in hit}) > 1 for column in program.shown if isinstance(column, Col) and column.position >= 0)


def takes_lines_for_cells(program: Program, catalog, counted: bool = True) -> bool:
    """Whether a program over a sheet laid out by its cells, where a line of the sheet stands on one for each of its cells
    (CatalogTable.first), takes the sheet's lines for cells, or its cells for lines. A count of the lines is one of the
    cells and says so (output.read_as): "how many medals did the French wines get" is the number of France's cells. It
    counts no line of the sheet that has no cell (CatalogTable.cells_at), and neither does "every cell"; whether there is
    one, or whether every one is so (none ``counted``), says nothing of the cells where it reads none of what is theirs.
    A cell that says in words there is none (CatalogTable.gaps) is one only to a question that asks of the cells by what
    they hold ("how many shifts have nobody on them"), or where it is all there is to show ("who is on the gate").
    What else reads no cell's own column, the heading it stands under, the cell or a part of it, gives a line's own cells
    again for each of its cells, and so does a figure of a number of the line's own over lines kept more than once: the
    days of leave in a register's last column, over the cells marked L, came to a person's days as many times as the
    person had such cells (an attendance register, 2026-12-25)."""
    if isinstance(program, Stated):
        return takes_lines_for_cells(program.figure, catalog)
    if isinstance(program, (Calc, Check)):
        counted = isinstance(program, Calc) or program.quantifier not in (ANY, NO, EVERY)
        return takes_lines_for_cells(program.left, catalog, counted) or program.right is not None and takes_lines_for_cells(program.right, catalog)
    table = catalog.table(program.table)
    if not table.first:
        return False
    if table.gaps and not any(getattr(condition, "column", None) == Col(program.table, table.cell_column) for condition in program.where):
        held = [table.folds[table.cell_column][i] in table.gaps for i in kept_lines(program, table, index_of(table))]
        if any(held) and not (all(held) and isinstance(program, Show) and Col(program.table, table.cell_column) in program.shown):
            return True
    if counted and isinstance(program, (Agg, Breakdown, Rank)) and program.function == COUNT:
        return table.cells_at is not None and any(table.folds[table.cells_at][i] is None for i in kept_lines(program, table, index_of(table)))
    if not any(table.is_cells_own(column.position) for column in columns_of(program) if column.position >= 0):
        return True
    if parts := one_by_one(program):     # each of the figures side by side takes them so, or one of them
        return any(takes_lines_for_cells(part, catalog, counted) for part in parts)
    if isinstance(program, Show) or program.function in _SAID_ONCE:
        return False
    figures = measure_columns(program.measure) if program.measure is not None else ()
    if figures and all(column.position >= 0 and table.is_cells_own(column.position) for column in figures):
        return False
    keys = program.groups if isinstance(program, Breakdown) else tuple(key for key in (getattr(program, "key", None), getattr(program, "also", None)) if key is not None)
    told = [position for position, column in enumerate(table.columns) if 0 <= column.col < table.first] + [key.position for key in keys if key.position >= 0]
    lines = [tuple(table.folds[position][i] for position in told) for i in kept_lines(program, table, index_of(table))]
    return len(set(lines)) < len(lines)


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
    if parts := one_by_one(program):
        return any(adds_across_members(part, catalog) for part in parts)
    if isinstance(program, (Agg, Breakdown)) and program.function not in (SUM, COUNT, COUNT_DISTINCT, GROUP_CALC):
        return False
    if isinstance(program, (Breakdown, Rank)) and program.function == GROUP_CALC and not any(figure.function in (SUM, COUNT) for figure in program.measure.figures):     # averages, highest and lowest alone
        return False
    if isinstance(program, Breakdown) and Col(table.id, 0) in program.groups:      # each member is its own group
        return False
    if isinstance(program, Rank) and program.each == Col(table.id, 0) and program.each_grain is None:      # and here, one is ranked in at a time
        return False
    if isinstance(program, Rank) and program.entity == ENTITY_LINE:
        return False
    member = Col(table.id, 0)
    one_member = lambda condition: isinstance(condition, (Equals, Contains, InPeriod, InPeriods, InYears)) and not getattr(condition, "negated", False) and not (isinstance(condition, InPeriod) and len(condition.span.months) > 1)     # noqa: E731
    return not any(one_member(condition) and condition.column == member for condition in program.where)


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


def _below_its_unit(program: Program, rows, catalog) -> bool:
    """Whether a figure told in a size, or the largest of a list's, holds no thousandth of one (UNIT_FLOOR): it was not
    asked so, the sheet already writes it in that unit, and the figure as it stands is the answer."""
    if not getattr(program, "power", 0):
        return False
    said = (True,) if isinstance(program, Stated) else sized_figures(program, catalog)     # the figures stand last in their row
    held = [abs(value) for row in rows for cell, one in zip(row[-len(said):], said) if one and (value := _number(cell)) is not None]
    return bool(held) and max(held) < UNIT_FLOOR


def verify_one(scored: ScoredProgram, tables: RequestTables, expected: str | None) -> Verified:
    program = scored.program
    try:
        result = run(program, tables)
    except Exception as exc:                                         # a program of a valid form can still meet a value SQL refuses: it is a failed candidate, not a failed question
        return Verified(scored, None, (Evidence(EV_FAILED, True, type(exc).__name__),))
    evidence = [Evidence(EV_RAN, True)]
    rows = result.rows
    if _below_its_unit(program, rows, tables.catalog):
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


def verify(programs, tables: RequestTables, expected: str | None = None, *, top: int = 50, ran: dict | None = None) -> tuple[Verified, ...]:
    """The first top programs, in order, each with its result and evidence, as far as the budget of lines read goes.
    ran: the verifications of one question's other list, by program and expected type; a program both lists hold is
    run once (engine/program/answer.py) and reads no line again, so it takes nothing of this list's budget and is listed
    past its end. Until 2026-12-25 it was charged again: over a table of 60,000 lines or more a later list ended at its
    tenth program even where an earlier one had run all ten, and what it alone held was never run."""
    listed, read = [], 0
    for scored in list(programs)[:top]:
        if ran is None or (scored.program, expected) not in ran:
            read += _lines_of(scored.program, tables.catalog)
            if read > LINES_READ and len(listed) >= MIN_RUN:
                continue
        listed.append(scored)
    hold([scored.program for scored in listed if ran is None or (scored.program, expected) not in ran], tables)
    out = []
    for scored in listed:
        held = ran.get((scored.program, expected)) if ran is not None else None
        if held is None:
            held = verify_one(scored, tables, expected)
            if ran is not None:
                ran[(scored.program, expected)] = held
        out.append(held if held.scored is scored else replace(held, scored=scored))
    return tuple(out)


__all__ = ["Evidence", "LINES_READ", "MIN_RUN", "Verified", "adds_across_members", "is_exact", "printed_tie_evidence", "shape_evidence", "significant_digits", "takes_lines_for_cells", "takes_one_of_several", "verify", "verify_one"]
