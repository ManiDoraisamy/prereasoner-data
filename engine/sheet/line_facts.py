"""Line facts: line_facts(grid) reads each filled line of a tab into named coordinates, in the signal order the evidence gives: values, formulas, style, merges. No word of any language is read here: no domain's vocabulary."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from engine.sheet.grid import Grid
from engine.sheet.names import F_CURRENCY, FX_AGG_COLUMN, FX_AGG_ROW, FX_COLUMN_ARITH, FX_LINK, FX_LINK_COLUMN, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import parse_number, year_number

LABEL_VALUE = re.compile(r"^[^:]{2,40}:(\s|$)")
_STYLE_WINDOW = 8
_BELOW_WINDOW = 14


@dataclass(slots=True)
class LineFacts:
    """What one filled line shows: every field is a named coordinate of the line."""
    row: int
    filled: int
    text: int
    number: int
    date: int
    period: int
    error: int
    marker: int
    first_col: int
    last_col: int
    wordy: int                  # cells of six words or more
    longest: int                # characters in its longest text cell
    agg_column: int             # cells adding their own column
    agg_row: int                # cells adding their own row
    computed: int               # cells computed from their own column, not as a running series
    formula_major: bool         # aggregates make most of its figures
    formula_line: bool          # computed cells make most of its figures
    arith_ties: int             # figures equal to the sum of the cells above them
    block_ties: int             # figures equal to their column's sum since the last such line (_block_ties)
    group_ties: int             # figures equal to their column's sum over the other lines holding one of its texts (_group_ties)
    bold: float
    fill: float
    under: float
    bold_next: bool             # the mark is on most of its cells and on few of the lines after it
    fill_next: bool
    under_next: bool
    bold_prev: bool
    fill_prev: bool
    repeated: bool              # the same text in the same columns on another line
    real_figures: int           # numbers that are neither years nor a written index such as (1)
    sequence: bool              # 3+ numbers across, each one more than the last
    gap_above: bool
    gap_below: bool
    prev: int | None
    next: int | None
    wide_merge: int             # columns its widest merge spans
    label_value: bool           # a label: value line
    value_score: float          # how well its text names one-typed columns under it
    named: int                  # columns it names
    typed_below: float          # share of the lines under it, from the first typed line, that hold figures or dates
    overlap_below: float        # share of the columns filled under it that it covers
    over_figures: float         # share of its cells standing over a figure on the first line of figures under it


def _written_index(cell) -> bool:
    """A column index written as text, as (1) or (2): a label, though it parses as a number. A figure with its aside,
    "38 (100)", is a figure."""
    return isinstance(cell.raw, str) and abs(cell.value) < 100 and float(cell.value).is_integer() and parse_number(cell.raw) is not None


def _as_written(shapes, r: int, c: int) -> bool:
    """Whether a sum's arithmetic reads a figure by the value it shows: a typed figure, its column's sum, or a copy of one
    other cell, which computes nothing where it stands (a "TOTALS" line whose miles are =Q60, =R60, links to the tab's
    working area, under fifty-one states and five subtotals that are SUMs: read as a state, it ranked first among the
    western states, fresh dev FD-0426, 2026-12-14). A running balance, a line's arithmetic or any other formula computes
    its figure there, and is no block's total, whatever it equals."""
    shape = shapes.get((r, c))
    return shape is None or shape.kind in (FX_AGG_COLUMN, FX_LINK, FX_LINK_COLUMN)


def _style_share(grid: Grid, row: int) -> tuple[float, float, float]:
    counts = grid.tab.row_styles.get(row)
    if not counts or not counts[0]:
        return (0.0, 0.0, 0.0)
    return (counts[1] / counts[0], counts[2] / counts[0], counts[3] / counts[0])


BLOCK_TIE_CELLS = 3     # a block total sums at least this many nonzero cells: two small figures adding to a third is chance
PAIR_TIE_FIGURES = 4    # ...unless its line ties a sum of two cells on each of its nonzero figures, this many or more: Alaska and Hawaii under Pacific Noncontiguous
ROUNDED_SHARE = 0.001   # a total of published whole numbers may miss its sum by the cells' rounding, never by more than this share of itself
DECIMAL_SHARE = 0.02    # a total written with decimals, never by more than this share of itself
OVER_TIE_FIGURES = 2    # a total printed over its block ties on at least two figures: one small figure equal to the sum of the lines under it is chance (10 golds over 3, 1, 3 and 3)
NEAR_TIE_SHARE = 0.05   # a line at an end of the table within this share of the sum of every other line, in each of its figure columns...
NEAR_TIE_LINES = 10     # ...over at least this many other lines with a figure...
NEAR_TIE_FIGURES = 3    # ...on at least this many columns, and the largest figure of each: a published total that is no exact sum
NEAR_TIE_MOST = 0.9     # ...and on at least this share of its figures: a total's own rates of change add up to nothing
SUMMARY_SUMS = 2        # a line whose figures are each its block's sum or its block's mean, at least this many of them sums: the block's summary
LONG_TIE_CELLS = 8      # one figure that is to the cent the sum of this many nonzero cells or more...
LONG_TIE_SIZE = 10_000  # ...and at least this large is a total by itself: the line's other figures may be means or rates, which add up to nothing
SCREEN_SLACK = 1e-7     # _could_tie's allowance for a column summed in another order: this share of its cells' absolute sum
# The furthest a figure lies from its column's running sum and still ties it: sums_to's widest gap is DECIMAL_SHARE (or
# ROUNDED_SHARE) of the figure, or half a cent; short_by_withheld's NEAR_TIE_SHARE. _ties_one_way weighs no figure
# further: down a long table a running sum soon passes every figure, and every figure of every line was weighed.
_REACH = max(DECIMAL_SHARE, ROUNDED_SHARE, NEAR_TIE_SHARE)
_REACH_CENTS = 0.006
_NO_CELLS: frozenset[int] = frozenset()


def _block_ties(grid: Grid) -> dict[int, int]:
    """For each line, how many of its nonzero figures equal (sums_to: to the cent, or within rounding for whole numbers) the
    sum of their column over a block of lines beside it, summing at least BLOCK_TIE_CELLS nonzero cells (two, where every
    nonzero figure of the line ties, PAIR_TIE_FIGURES or more): a printed total or subtotal by its arithmetic, in
    any language and whatever its label says. Three blocks count: the lines since the last such line (a subtotal under
    its block); every summed line since the top once a subtotal has closed a block (the total of a table whose
    subtotals leave lines outside them); and the same two read upward from the bottom, for a total printed over its
    block ("United States" over the states), where at least OVER_TIE_FIGURES figures must tie. A line that ties one way is
    no part of a sum the other way.
    Half of a line's figures must tie, or one long tie (_long_tie): a subtotal of cases beside a mean cost and a cost
    per case ties on its cases alone. A total printed at both ends of its block ("Totals" over the states and again
    under them) ties the lines between the two: each is the other's twin, and both are totals."""
    return _blocks(grid)[0]


AXIS_FIGURES = 3    # a line of at least this many numbers, all years in steps or all codes, is a header's axis
_CODE = re.compile(r"\s*0\d+\s*")     # a whole number written with a leading zero: a code ("001", "07"), no figure


def _a_code(cell) -> bool:
    """A number written as text with a leading zero ("001", "07"): a code or a label, as a ZIP code or a grade is, never a
    figure: a figure is not written with a zero before it, and a spreadsheet keeps the zero only in text."""
    return isinstance(cell.raw, str) and _CODE.fullmatch(cell.raw) is not None


def axis_lines(grid: Grid) -> frozenset[int]:
    """Lines whose numbers are a header's axis and no figures: AXIS_FIGURES numbers or more, read across, each a year
    one step from the last, the same step all along (1970, 1971 ... 2022 over fifty-one states, or 2000, 2005,
    2010), or each a code written with a leading zero ("K", "001" ... "012", "Total" over a state's enrollment by
    grade). The readings that add lines up skip them: a header's years entered every column's sum, and no total under
    them could tie (regress/sets/fresh_dev, the state emissions of 2026-11-30); the grades 001 to 012 did the same, so
    no year's "Total" line under its public and non-public lines read as their total, and "which sector had the larger
    kindergarten enrollment" answered "Total" (fresh dev FD-0644, 2026-12-14). A line of figures that happen to be
    four-digit numbers grows by no constant step, and a count 1, 2, 3, 4 may be figures."""
    out = set()
    for r in grid.filled:
        cells = [cell for _, cell in sorted(grid.rows[r].items()) if cell.kind == V_NUMBER]
        run = [cell.value for cell in cells]
        if len(run) < AXIS_FIGURES or any(not float(v).is_integer() for v in run):
            continue
        steps = {b - a for a, b in zip(run, run[1:])}
        if (len(steps) == 1 and 0 not in steps and all(year_number(v) for v in run)) or all(_a_code(cell) for cell in cells):
            out.add(r)
    return frozenset(out)


def _long_tie(total: float, value: float, cells: int) -> bool:
    """A figure of LONG_TIE_SIZE or more that is, to the cent, the sum of LONG_TIE_CELLS or more nonzero cells."""
    return cells >= LONG_TIE_CELLS and abs(value) >= LONG_TIE_SIZE and abs(total - value) < 0.005


def _blocks(grid: Grid) -> tuple[dict[int, int], dict[int, tuple[int, int]]]:
    """_block_ties, and for each line that ties its own block the first and last row of the lines it adds up. Read once
    and kept on the grid (Grid.blocks) until the compiler retypes a cell (compiler._type_column), the one change to
    what it reads once the grid is read."""
    if grid.blocks is None:
        grid.blocks = _read_blocks(grid)
    return grid.blocks


def _read_blocks(grid: Grid) -> tuple[dict[int, int], dict[int, tuple[int, int]]]:
    spans: dict[int, tuple[int, int]] = {}
    axes = axis_lines(grid)
    filled = [r for r in grid.filled if r not in axes]
    under = _ties_one_way(grid, filled, {}, 1, spans, headed=True)
    over = _ties_one_way(grid, list(reversed(filled)), under, OVER_TIE_FIGURES, spans)
    if not over:
        over = _over_a_foot(grid, under, spans, axes)
    over = {**_heads_over(grid, {**under, **over}, spans, axes), **over}
    ties = {**over, **under}
    ties.update(_totals_under_heads(grid, filled, ties, spans))
    ties.update(_near_ties(grid, ties, spans, axes))
    return ties, spans


FOOT_HEADS = 2    # a table's total at its foot is read over the totals printed over their blocks when at least this many tie


def _over_a_foot(grid: Grid, taken: dict[int, int], spans: dict[int, tuple[int, int]], axes: frozenset[int] = frozenset()) -> dict[int, int]:
    """Totals printed over their blocks above a total of the whole table at its foot (each census division over its
    states, "U.S. Total" under them all): read upward, the foot's figures enter every running sum first and no division
    ties its states. Read again without the last line of figures, at least FOOT_HEADS lines tie the blocks under them;
    they are totals when the foot ties their sum (sums_to over as many cells as there are heads, on OVER_TIE_FIGURES
    figures or more and half of its own), and the foot is the total of every block they head. Empty otherwise."""
    rows = [r for r in grid.filled if r not in taken and r not in axes and any(cell.kind == V_NUMBER for cell in grid.rows[r].values())]
    if len(rows) <= FOOT_HEADS:
        return {}
    foot = rows[-1]
    held: dict[int, tuple[int, int]] = {}
    heads = _ties_one_way(grid, [r for r in reversed(grid.filled) if r != foot and r not in axes], taken, OVER_TIE_FIGURES, held)
    if len(heads) < FOOT_HEADS:
        return {}
    numbers = {c: cell.value for c, cell in grid.rows[foot].items() if cell.kind == V_NUMBER}
    hits = 0
    for c, v in numbers.items():
        cells = [grid.rows[r][c].value for r in heads if c in grid.rows[r] and grid.rows[r][c].kind == V_NUMBER]
        unit = unit_of(max([places(x) for x in cells] + [places(v)]))
        if v and len(cells) == len(heads) and sums_to(tie_sum(cells), v, len(cells), unit):
            hits += 1
    if hits < OVER_TIE_FIGURES or hits * 2 < len(numbers):
        return {}
    spans.update(held)     # the foot adds up no block of its own, as a total of several blocks does not (block_spans)
    return {**heads, foot: hits}


HEAD_BLOCK_MOST = 400    # a total printed over its block is looked for over at most this many lines under it
CHANCE_MOST = 0.01       # ...and is one only where a table of its length would hold fewer such ties than this by chance


def _no_chance(lines: int, figures: list[float]) -> bool:
    """Whether figures tying the sums of the lines under them is no accident of the table's length: a figure of size v
    (counted in the unit it is written in: 9.22 is 922 hundredths) ties a sum by chance about once in v lines, several
    at once once in their product, so a table of ``lines`` lines holds lines / product such ties. A count of cyclists by the hour, a total beside its two sidewalks, tied the next
    three hours' sums on 239 of its 60,000 lines. A figure that is the sum of the others on its own line (a total
    beside its parts) ties whenever they do and counts for nothing."""
    held = sorted(figures, reverse=True)
    if len(held) > 2 and abs(held[0] - tie_sum(held[1:])) < 0.005:
        held = held[1:]
    product = 1.0
    for value in held:
        product *= max(value, 1.0)
    return lines / product < CHANCE_MOST


def _between_pair(own: dict[int, float], tied: list[int], pair: list[dict[int, float]]) -> bool:
    """Whether each of a line's figures that does not add up its two lines lies between theirs, as a mean, a median or
    a share of the two does (a region's mean building size between its two divisions'); a figure a little past their
    sum is a sum that does not tie, and the line is no total of them."""
    for c, v in own.items():
        if c in tied:
            continue
        held = [line[c] for line in pair if c in line]
        if len(held) == 2 and not min(held) - 1e-9 <= v <= max(held) + 1e-9:
            return False
    return True


def _heads_over(grid: Grid, taken: dict[int, int], spans: dict[int, tuple[int, int]], axes: frozenset[int] = frozenset()) -> dict[int, int]:
    """Totals printed over their blocks, each read by the lines under it alone: a region over its states, a county over
    its unincorporated and incorporated parts, the incorporated part over its cities. The upward reading
    (_ties_one_way) sums every line since the last total it found, so a table whose foot holds lines of no block (a
    total of three commands beside loose lines under them) leaves every total above them untied. Here each line, from
    the last up, is tried as the total of the lines that follow it, down to the first line where its figures tie: at
    least OVER_TIE_FIGURES of them and half of its own, each a sum of BLOCK_TIE_CELLS nonzero cells or more, or every
    nonzero figure where there are PAIR_TIE_FIGURES (a block of two lines), or, in a block of two lines, at least
    OVER_TIE_FIGURES sums whose size makes them no chance while the line's other figures are its means, medians or
    shares (a census region over its two divisions: buildings and floorspace add up, the mean size and the share do
    not; fresh dev FD-0378..FD-0381, 2026-12-01, read only the region of three divisions as their total). A total already found under it stands for
    its whole block, so a total of totals ties their sum: alone, it adds up no block of its own and gets no span
    (block_spans). With loose lines beside them ("West" over "Mountain", itself over its two halves, and "Pacific",
    which heads none) its span is every line down to the last it adds up, and the compiler names its totals and loose
    lines under it (engine/sheet/compiler.py _lines_of_subtotals): given no span, "Pacific" and "Mountain" stood beside
    the four regions they are parts of (fresh dev FD-0372, 2026-12-04). A line the other readings took (taken) closes whatever stands over it. Where the line's largest
    figure is passed by a sum of figures none of which is negative, no later line can tie it and the reading stops.
    A tie a table of this length would hold by chance is none (_no_chance)."""
    shapes = grid.shapes or {}
    rows = [r for r in grid.filled if r not in axes and any(cell.kind == V_NUMBER for cell in grid.rows[r].values())]
    place = {r: at for at, r in enumerate(rows)}
    numbers = {r: {c: cell.value for c, cell in grid.rows[r].items()
                   if cell.kind == V_NUMBER and _as_written(shapes, r, c)} for r in rows}
    heads: dict[int, int] = {}
    ends: dict[int, int] = {}     # a total found here: the last line of its block
    for at in range(len(rows) - 3, -1, -1):
        head = rows[at]
        if head in taken:
            continue
        own = {c: v for c, v in numbers[head].items() if v}
        if len(own) < OVER_TIE_FIGURES:
            continue
        figures = sum(1 for cell in grid.rows[head].values() if cell.kind == V_NUMBER)
        largest = max(own, key=lambda c: (abs(own[c]), -c))
        total: dict[int, float] = {}
        counted: dict[int, int] = {}
        written: dict[int, int] = {c: places(v) for c, v in own.items()}     # the most decimal places each column is written with
        members, loose, signed, j = 0, False, own[largest] < 0, at + 1
        under: list[int] = []
        while j < len(rows) and members < HEAD_BLOCK_MOST:
            r = rows[j]
            if r in taken:
                break
            under.append(r)
            for c, v in numbers[r].items():
                total[c] = total.get(c, 0.0) + v
                if v:
                    counted[c] = counted.get(c, 0) + 1
                    written[c] = max(written.get(c, 0), places(v))
            signed = signed or numbers[r].get(largest, 0.0) < 0
            members += 1
            loose = loose or r not in heads     # a line under it that heads no block of its own
            last = ends.get(r, r)
            j = place[last] + 1
            if members >= 2:
                tied = [c for c, v in own.items() if counted.get(c, 0) >= 2
                        and sums_to(total.get(c, 0.0), v, counted[c], unit_of(written[c]))]
                hits = sum(1 for c in tied if counted[c] >= BLOCK_TIE_CELLS)
                if hits < OVER_TIE_FIGURES and len(tied) >= PAIR_TIE_FIGURES and len(tied) == len(own):
                    hits = len(tied)     # the sum of two lines on every one of many figures at once is no chance
                elif hits < OVER_TIE_FIGURES and members == 2 and len(tied) >= OVER_TIE_FIGURES and _between_pair(own, tied, [numbers[r] for r in under]):
                    hits = len(tied)     # a pair's sums on several figures, the rest means or shares: no chance by their size
                if hits >= OVER_TIE_FIGURES and hits * 2 >= figures and _no_chance(len(rows), [abs(own[c]) / (unit_of(written[c]) or 1.0) for c in tied]):
                    heads[head], ends[head] = hits, last
                    if loose:
                        spans[head] = (rows[at + 1], last)
                    break
            if not signed and total.get(largest, 0.0) > own[largest] * (1 + ROUNDED_SHARE) + 0.5:
                break
    return heads


def _totals_under_heads(grid: Grid, filled: list[int], ties: dict[int, int], spans: dict[int, tuple[int, int]]) -> dict[int, int]:
    """Totals printed under blocks that their own totals head: "violent offences" over its offences, "property
    offences" over its, then "criminal code", their sum, "total criminal code offences" the criminal code and the
    traffic offences, "total offences" that and the federal statutes. Read downward (_ties_one_way), each head entered
    the running sum beside the lines it heads, so every figure was counted twice and no total under them tied: the
    court tables of HiTab's dev questions answered "the most common charge" with a total and "the percentage of all
    cases" over a whole that held the totals among its lines (2026-12-04). Read again with each head standing for its
    block (_heads_over: a head over the lines of its span), the lines that tie the heads' and loose lines' sums are
    totals. Lines the other readings tied keep their reading; a total of several blocks adds up no block of its own and
    gets no span (block_spans)."""
    headed = {r for head, (first, last) in spans.items() if head in ties and head < first for r in filled if first <= r <= last}
    if not headed:
        return {}
    found = _ties_one_way(grid, filled, dict.fromkeys(headed, 1), 1)
    return {r: hits for r, hits in found.items() if r not in ties}


def _near_ties(grid: Grid, ties: dict[int, int], spans: dict[int, tuple[int, int]], axes: frozenset[int] = frozenset()) -> dict[int, int]:
    """The first or the last line of figures that is a published total of every other line without being their exact
    sum (a state count averaged over the year beside states counted otherwise: "Total" printed over fifty states,
    two to four percent from their sum in every column). Each nonzero figure is the largest of its column and within
    NEAR_TIE_SHARE of the column's sum over the other lines, on NEAR_TIE_FIGURES columns or more, over NEAR_TIE_LINES
    lines or more, and so on NEAR_TIE_MOST of the line's figures: "Total of states" under fifty-one lines, a state's
    emissions a year since 1970, beside its own changes in percent, which are rates and no sums (regress/sets/fresh_dev,
    2026-11-30: "the average across all states and DC" and "the top three states" took it among them). A line that
    ties exactly, or any line once another ties, is left to the exact rules."""
    shapes = grid.shapes or {}
    rows = [r for r in grid.filled if r not in axes and any(cell.kind == V_NUMBER for cell in grid.rows[r].values())]
    if len(rows) <= NEAR_TIE_LINES or any(r in ties for r in rows):
        return {}
    numbers = {r: {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER and _as_written(shapes, r, c)} for r in rows}
    out = {}
    for r in (rows[0], rows[-1]):
        own = {c: v for c, v in numbers[r].items() if v}
        others = [o for o in rows if o != r]
        if len(own) < NEAR_TIE_FIGURES or any(v < 0 for v in own.values()):
            continue
        near = 0
        for c, v in own.items():
            held = [numbers[o][c] for o in others if numbers[o].get(c)]
            total = tie_sum(held)
            if len(held) >= NEAR_TIE_LINES and v > max(held) and abs(total - v) <= NEAR_TIE_SHARE * v:
                near += 1
        if near >= NEAR_TIE_FIGURES and near >= NEAR_TIE_MOST * len(own):
            out[r] = near
            spans[r] = (min(others), max(others))
    return out


def block_spans(grid: Grid) -> dict[int, tuple[int, int]]:
    """For each line whose figures tie the block of lines beside it (_block_ties: the lines since the last such line,
    under it or over it), the first and last row of that block. A line that ties only the whole sum since the top, a
    total of several blocks, has none: it adds up no block of its own. A total printed over totals and loose lines
    beside them (_heads_over) spans every line under it down to the last it adds up."""
    return _blocks(grid)[1]


def _group_ties(grid: Grid, taken: dict[int, int]) -> dict[int, int]:
    """For each line, how many of its nonzero figures equal (sums_to) the sum of their column over the other lines holding
    the same text in one of its text columns, summing at least BLOCK_TIE_CELLS nonzero cells: a printed subtotal of a
    group, by its arithmetic and whatever its words, wherever it stands (a platform's line under the states of both
    platforms). At least OVER_TIE_FIGURES and half of its figures must tie, through one text column. Lines that tie a
    block (taken) are no part of a group's sum and need no group.

    A group's lines are screened together first (_could_tie): only a group holding a line that could tie is summed
    line by line, and only such lines are weighed. Summing and weighing every line of every group was 61% of a
    workbook's first compile, every make and class of 7,000 cars (EPA's automotive trends, 2026-12-18)."""
    shapes = grid.shapes or {}
    numbers: dict[int, dict[int, float]] = {}
    written_as: dict[int, dict[int, int]] = {}     # a line's nonzero figures' places and its count of figures, read once
    counts: dict[int, int] = {}
    groups: dict[tuple[int, str], list[int]] = {}
    for r in grid.filled:
        numbers[r] = {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER and _as_written(shapes, r, c)}
        for c, cell in grid.rows[r].items():
            if cell.kind == V_TEXT:
                groups.setdefault((c, str(cell.value)), []).append(r)
    columns = {c: at for at, c in enumerate(sorted({c for own in numbers.values() for c in own}))}
    line_at = {r: at for at, r in enumerate(numbers)}
    figures = np.zeros((len(line_at), len(columns)))     # every line's figures as numbers holds them, 0 where it has none
    for r, own in numbers.items():
        for c, v in own.items():
            figures[line_at[r], columns[c]] = v
    ties: dict[int, int] = {}
    for key in sorted(groups, key=lambda key: (key[0], key[1])):
        rows = [r for r in groups[key] if r not in taken]
        if len(rows) <= BLOCK_TIE_CELLS:
            continue
        could = _could_tie(figures[[line_at[r] for r in rows]])
        if not could.any():
            continue
        total: dict[int, float] = {}
        nonzero: dict[int, int] = {}
        written: dict[int, int] = {}
        for r in rows:
            held = written_as.get(r)
            if held is None:
                held = written_as[r] = {c: places(v) for c, v in numbers[r].items() if v}
            for c, v in numbers[r].items():
                total[c] = total.get(c, 0.0) + v
                if v:
                    nonzero[c] = nonzero.get(c, 0) + 1
                    written[c] = max(written.get(c, 0), held[c])
        for r, maybe in zip(rows, could):
            if not maybe:
                continue
            own = numbers[r]
            figured = counts.get(r)
            if figured is None:
                figured = counts[r] = sum(1 for cell in grid.rows[r].values() if cell.kind == V_NUMBER)
            hits = sum(1 for c, v in own.items() if v and nonzero.get(c, 0) - 1 >= BLOCK_TIE_CELLS
                       and sums_to(total[c] - v, v, nonzero[c] - 1, unit_of(written[c])))
            if hits >= OVER_TIE_FIGURES and hits * 2 >= figured and hits > ties.get(r, 0):
                ties[r] = hits
    return ties


def _could_tie(figures: np.ndarray) -> np.ndarray:
    """For each line of a group (a row of ``figures``, 0 where the line has no figure), whether OVER_TIE_FIGURES of its
    nonzero figures could each equal the sum of their column over the group's other lines, as _group_ties weighs them:
    true for every line that ties, false only where sums_to must fail. sums_to misses a sum by less than 0.005, or by at
    most DECIMAL_SHARE (or ROUNDED_SHARE) of the figure and 1e-9 of its unit (at most 1); the screen allows all of that,
    and SCREEN_SLACK of the column's absolute sum for summing it in another order than the line-by-line sum."""
    held = figures != 0
    others = held.sum(axis=0) - 1
    gap = np.abs((figures.sum(axis=0) - figures) - figures)
    allowed = max(DECIMAL_SHARE, ROUNDED_SHARE) * np.abs(figures) + 0.006 + SCREEN_SLACK * np.abs(figures).sum(axis=0)
    return (held & (others >= BLOCK_TIE_CELLS) & (gap <= allowed)).sum(axis=1) >= OVER_TIE_FIGURES


PLACES_MOST = 6     # a figure of more decimal places than this was computed, not written: it ties only to the cent


@lru_cache(maxsize=65536)
def places(value: float) -> int:
    """The decimal places a figure is written with: its shortest form's (5.1 one, 3.15 two, 1e-05 five). Kept per value:
    the sums read a sheet's figures many times over, and numbers equal as keys (1 and 1.0, 0.0 and -0.0) write alike."""
    if float(value).is_integer():
        return 0
    mantissa, _, exponent = repr(float(value)).partition("e")
    return max(0, (len(mantissa.split(".")[1]) if "." in mantissa else 0) - int(exponent or 0))


def unit_of(most: int) -> float:
    """The unit figures of at most ``most`` decimal places are published in: 1, 0.1, 0.01..., none past PLACES_MOST."""
    return 10.0 ** -most if most <= PLACES_MOST else 0.0


def says_no_figure(cell) -> bool:
    """A cell standing where its column holds figures that holds no digit: a mark that the value is withheld or missing
    ("(D)", "Suppressed", "N/A", "-"), never a figure of its own."""
    return cell.kind in (V_TEXT, V_MARKER) and not any(ch.isdigit() for ch in str(cell.raw if cell.raw is not None else cell.value))


def short_by_withheld(total: float, value: float, withheld: int) -> bool:
    """A published total over cells the sheet withholds: the figures shown add up to less than it, by what the withheld
    cells hold, and by at most NEAR_TIE_SHARE of it ("Total Foreign" 44,263 over 22 countries, eight of them "W", whose
    shown figures add up to 44,143). Only where its column holds a withheld cell among the lines it adds up and no
    negative figure (``withheld`` is 0 otherwise: a column of gains and losses, or of a model's estimates, falls short
    of nothing): elsewhere a total ties to the cent or within rounding (sums_to)."""
    return withheld > 0 and value > 0 and 0 < value - total <= NEAR_TIE_SHARE * value


def _marks(line: dict, figured: dict[int, int]) -> list[int]:
    """The columns where a line writes a withheld mark (says_no_figure) in place of a figure: under the column's first
    figure (``figured``, never a header over it) and right of a text that names the line's record ("France", "W", "W"),
    so never a band of units over the lines under it ("| dollars |" between two blocks of means)."""
    named = min((c for c, cell in line.items() if cell.kind == V_TEXT), default=None)
    return [c for c, cell in line.items() if named is not None and c > named and figured.get(c, 0) and says_no_figure(cell)]


def tie_sum(values) -> float:
    """Stable across Python versions at the inclusive published rounding boundary.
    A nonrepresentable total supplies no evidence of an arithmetic tie."""
    try:
        return math.fsum(values)
    except (OverflowError, ValueError):
        return math.nan


def sums_to(total: float, value: float, cells: int, unit: float) -> bool:
    """A figure equals a sum of cells: to the cent; or within what rounding each published cell to its unit (``unit``:
    a whole number, a tenth, a hundredth, the unit of the most decimal places the cells and the figure are written
    with) can move the sum, half a unit a cell, the figure's own half included. A whole number never misses by more
    than ROUNDED_SHARE of the figure, so small counts still tie only exactly; a figure written with decimals is a
    rounded quantity (11.23 million homes of a published survey: 3.15 beside 0.99 and 2.15) and misses by at most
    DECIMAL_SHARE of itself (a coefficient of variation of 2.2 is within a tenth's rounding of 1.1 and 1.2 by chance)."""
    gap = abs(total - value)
    if gap < 0.005:
        return True
    allowed = min((cells + 1) / 2 * unit, (ROUNDED_SHARE if unit >= 1 else DECIMAL_SHARE) * abs(value))
    return gap <= allowed + 1e-9 * unit


def _summarizes(numbers: dict[int, float], tied: list[int], hits: int, fewest: int, running: dict[int, float], counted: dict[int, int],
                written: dict[int, int], running_cells: set[int]) -> bool:
    """Whether a line is its block's printed summary: half its figures or more its column's sum over the block (tied) or
    its column's mean, at least ``fewest`` of them sums of BLOCK_TIE_CELLS cells or more, as a total ties half its
    figures. The USDA's annual line under each year's four quarters adds the quarters' milk and milk per cow and
    averages their herd and feed value (its cow price is the year's own, no mean of the quarters'): two of five figures
    tie as sums, under the half a total needs, so the line stood as a fifth quarter and "the average milk per cow
    across the 4 quarters of 2020" averaged it in (fresh dev FD-0431, 2026-12-14). A mean is read within one unit of
    the figure's last place (the mean of rounded cells, itself rounded); the sums rule out chance."""
    if hits < fewest:
        return False
    means = [c for c, v in numbers.items() if v and c not in tied and c not in running_cells and counted.get(c, 0) >= BLOCK_TIE_CELLS
             and abs(running.get(c, 0.0) / counted[c] - v) <= unit_of(max(written.get(c, 0), places(v))) + 1e-9]
    return (hits + len(means)) * 2 >= len(numbers)


def _ties_one_way(grid: Grid, order: list[int], taken: dict[int, int], fewest: int, spans: dict[int, tuple[int, int]] | None = None, headed: bool = False) -> dict[int, int]:
    """The lines whose figures tie the block of lines before them in ``order``: the lines since the last tie, every
    summed line since the top once a subtotal has closed a block, and (headed: read downward) the lines since the last
    lone heading line, a band ("2014") standing alone in its line. Without the last, one block that does not tie (a
    year whose quarters are not published, "NA", so its annual line adds nothing up) left every later block summed
    with it, and no annual line under it tied (fresh dev FD-0431, 2026-12-14)."""
    ties: dict[int, int] = {}
    block: list[int] = []                   # the rows summed since the last tie
    local: dict[int, float] = {}            # (headed) the rows summed since the last lone heading line after the last tie
    local_counted: dict[int, int] = {}
    local_written: dict[int, int] = {}
    local_block: list[int] = []
    under_heading = False
    running: dict[int, float] = {}
    counted: dict[int, int] = {}
    whole: dict[int, float] = {}
    whole_counted: dict[int, int] = {}
    written: dict[int, int] = {}            # the most decimal places of each column's cells summed since the last tie
    whole_written: dict[int, int] = {}
    withheld: dict[int, int] = {}           # withheld marks (_marks) since the last tie
    whole_withheld: dict[int, int] = {}
    signed: set[int] = set()                # columns with a negative figure since the last tie
    whole_signed: set[int] = set()
    closed = False     # a subtotal has closed a block since the last total
    shapes = grid.shapes or {}
    first: tuple[int, dict[int, float]] | None = None     # the block's first line and its figures, read once a block (the twin)
    for r in order:
        if r in taken:
            continue
        numbers = {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER}
        # a cell its own formula computes other than as its column's sum (a running balance, a line's arithmetic) is no
        # block's total, whatever it equals; a formula sum is read as one by the formula rules
        running_cells = {c for c in numbers if not _as_written(shapes, r, c)} if shapes else _NO_CELLS
        # a figure further from its column's running sum than either rule allows (_REACH) is not weighed
        tied = [c for c, v in numbers.items() if v and c not in running_cells and counted.get(c, 0) >= 2
                and abs(running[c] - v) <= _REACH * abs(v) + _REACH_CENTS
                and (sums_to(running[c], v, counted[c], unit_of(max(written.get(c, 0), places(v))))
                     or short_by_withheld(running[c], v, 0 if c in signed else withheld.get(c, 0)))]
        hits = sum(1 for c in tied if counted[c] >= BLOCK_TIE_CELLS)
        if hits < fewest and len(tied) >= PAIR_TIE_FIGURES and len(tied) == sum(1 for c, v in numbers.items() if v and c not in running_cells):
            hits = len(tied)     # the sum of two lines on every one of many figures at once is no chance
        long = any(v and c not in running_cells and _long_tie(running.get(c, 0.0), v, counted.get(c, 0)) for c, v in numbers.items())
        if (hits >= fewest and hits * 2 >= len(numbers)) or long or _summarizes(numbers, tied, hits, max(fewest, SUMMARY_SUMS), running, counted, written, running_cells):
            ties[r] = max(hits, 1)
            if spans is not None and block:
                spans[r] = (min(block), max(block))
            running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
            local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], False
            continue
        if headed and len(grid.rows[r]) == 1:     # a lone heading line: a block of its own starts under it
            local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], True
        elif under_heading and local_block:
            tied_here = [c for c, v in numbers.items() if v and c not in running_cells and local_counted.get(c, 0) >= 2
                         and sums_to(local.get(c, 0.0), v, local_counted[c], unit_of(max(local_written.get(c, 0), places(v))))]
            hits_here = sum(1 for c in tied_here if local_counted[c] >= BLOCK_TIE_CELLS)
            if hits_here < fewest and len(tied_here) >= PAIR_TIE_FIGURES and len(tied_here) == sum(1 for c, v in numbers.items() if v and c not in running_cells):
                hits_here = len(tied_here)
            if (hits_here >= fewest and hits_here * 2 >= len(numbers)) or _summarizes(numbers, tied_here, hits_here, max(fewest, SUMMARY_SUMS), local, local_counted, local_written, running_cells):
                ties[r] = max(hits_here, 1)
                if spans is not None:
                    spans[r] = (min(local_block), max(local_block))
                running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
                local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], False
                continue
        # the block's first line printed again at its end: each ties the lines between them
        twin = None
        if len(block) > BLOCK_TIE_CELLS:
            if first is None or first[0] != block[0]:
                first = (block[0], {c: cell.value for c, cell in grid.rows[block[0]].items() if cell.kind == V_NUMBER})
            twin = first[1]
        if twin and twin == numbers:
            hits = sum(1 for c, v in numbers.items() if v and c not in running_cells and counted.get(c, 0) - 1 >= BLOCK_TIE_CELLS
                       and sums_to(running.get(c, 0.0) - v, v, counted[c] - 1, unit_of(max(written.get(c, 0), places(v)))))
            if hits >= max(fewest, OVER_TIE_FIGURES) and hits * 2 >= len(numbers):
                # The opening twin was accumulated as detail. Neither printed copy
                # contributes to a later total across blocks.
                for c, v in twin.items():
                    whole[c] -= v
                    if v:
                        whole_counted[c] -= 1
                ties[r] = ties[block[0]] = hits
                if spans is not None:
                    spans[r] = spans[block[0]] = (min(block[1:]), max(block[1:]))
                running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
                continue
        if closed:
            hits = sum(1 for c, v in numbers.items() if v and c not in running_cells and whole_counted.get(c, 0) >= BLOCK_TIE_CELLS
                       and (sums_to(whole.get(c, 0.0), v, whole_counted[c], unit_of(max(whole_written.get(c, 0), places(v))))
                            or short_by_withheld(whole.get(c, 0.0), v, 0 if c in whole_signed else whole_withheld.get(c, 0))))
            long = any(v and c not in running_cells and _long_tie(whole.get(c, 0.0), v, whole_counted.get(c, 0)) for c, v in numbers.items())
            if (hits >= fewest and hits * 2 >= len(numbers)) or long:
                ties[r] = max(hits, 1)
                running, counted, written, withheld, signed, block = {}, {}, {}, {}, set(), []     # the whole sum runs on: a wider total may follow ("states", "states and territories", "total")
                continue
        if numbers:
            block.append(r)
            if under_heading and len(grid.rows[r]) > 1:
                local_block.append(r)
                for c, v in numbers.items():
                    local[c] = local.get(c, 0.0) + v
                    if v:
                        local_counted[c] = local_counted.get(c, 0) + 1
                        local_written[c] = max(local_written.get(c, 0), places(v))
        for c in _marks(grid.rows[r], whole_counted):
            withheld[c] = withheld.get(c, 0) + 1
            whole_withheld[c] = whole_withheld.get(c, 0) + 1
        for c, v in numbers.items():
            if v < 0:
                signed.add(c)
                whole_signed.add(c)
            running[c] = running.get(c, 0.0) + v
            whole[c] = whole.get(c, 0.0) + v
            if v:
                counted[c] = counted.get(c, 0) + 1
                whole_counted[c] = whole_counted.get(c, 0) + 1
                shown = places(v)
                written[c] = max(written.get(c, 0), shown)
                whole_written[c] = max(whole_written.get(c, 0), shown)
    return ties


def _arith_ties(grid: Grid) -> dict[int, int]:
    """For each line, how many of its figures equal the sum of two or more nonzero cells directly above them in their column, with no formula needed."""
    columns: dict[int, list[tuple[int, float]]] = {}
    for r in grid.filled:
        for c, cell in grid.rows[r].items():
            if cell.kind == V_NUMBER:
                columns.setdefault(c, []).append((r, cell.value))
    tied: Counter = Counter()
    for c in sorted(columns):
        prefix = {0: 0}
        total, nonzero = 0.0, 0
        for r, v in columns[c]:
            if v:
                want = round((total - v) * 100)
                for k in (want - 1, want, want + 1):
                    j = prefix.get(k)
                    if j is not None and nonzero - j >= 2:
                        tied[r] += 1
                        break
            total += v
            if v:
                nonzero += 1
            prefix[round(total * 100)] = nonzero
    return tied


_KINDS = (V_NUMBER, V_DATE, V_PERIOD, V_TEXT)
_KIND_AT = {V_NUMBER: 0, V_ERROR: 0, V_DATE: 1, V_PERIOD: 2}     # a cell's kind as _value_scores counts it, its place in _KINDS; any other kind counts as text


class _Under:
    """The cells of the filled lines filled[start:end], column by column, moved down the tab as the lines are read: how
    many of each kind (_KINDS), and the text cells' values."""

    def __init__(self, grid: Grid):
        self.grid = grid
        self.start = self.end = 0
        self.kinds: dict[int, list[int]] = {}
        self.values: dict[int, Counter] = {}

    def _move(self, row: int, step: int) -> None:
        for c, cell in self.grid.rows[row].items():
            kinds = self.kinds.get(c)
            if kinds is None:
                kinds = self.kinds[c] = [0, 0, 0, 0]
            kinds[_KIND_AT.get(cell.kind, 3)] += step
            if cell.kind == V_TEXT:
                values = self.values.get(c)
                if values is None:
                    values = self.values[c] = Counter()
                values[cell.value] += step
                if not values[cell.value]:
                    del values[cell.value]

    def cover(self, start: int, end: int) -> None:
        """Hold filled[start:end], start and end no lower than held: slide down where the two overlap, else read the
        lines afresh."""
        filled = self.grid.filled
        if start >= self.end:
            self.kinds, self.values = {}, {}
            self.start = self.end = start
        for x in filled[self.start:start]:
            self._move(x, -1)
        for x in filled[self.end:end]:
            self._move(x, 1)
        self.start, self.end = start, end


def _value_scores(grid: Grid, row: int, under: _Under) -> tuple[float, int]:
    """How well this line names what sits under it (under: the next lines, _BELOW_WINDOW at most): its text over columns the next lines fill with one kind of cell. A line of figures scores nothing."""
    below = under.end - under.start
    if not below:
        return (0.0, 0)
    score, named, numbers = 0.0, 0, 0
    for c, cell in grid.rows[row].items():
        if cell.kind in (V_NUMBER, V_ERROR):
            numbers += 1
            continue
        kinds = under.kinds.get(c)
        present = sum(kinds) if kinds is not None else 0
        if present < max(2, below // 4):
            continue
        top_count = max(kinds)
        if top_count / present < 0.5:
            continue
        top = min(kind for kind, n in zip(_KINDS, kinds) if n == top_count)
        weight = 1.0 if top != V_TEXT else 0.55
        if cell.kind == V_DATE:
            weight *= 0.9 if top == V_NUMBER else 0.2
        elif cell.kind == V_TEXT and len(str(cell.value)) > 60:
            weight *= 0.4
        if cell.kind == V_TEXT and top == V_TEXT and cell.value in under.values.get(c, ()):
            weight *= 0.3
        score += weight * top_count / present
        named += 1
    return (score - 1.2 * numbers, named)


def _repeats(grid: Grid) -> set[int]:
    """Lines of 2+ text cells and no figures whose text in the same columns sits on another line, exactly or at 70% for 3+ cells. A value on many lines says nothing."""
    exact: Counter = Counter()
    keys: dict[int, tuple] = {}
    pool: list[tuple[int, set]] = []
    for r in grid.filled:
        line = grid.rows[r]
        cells = [(c, str(cell.value).lower()) for c, cell in line.items() if cell.kind == V_TEXT]
        numbers = sum(1 for cell in line.values() if cell.kind == V_NUMBER)
        if len(cells) >= 2 and numbers == 0:
            keys[r] = tuple(cells)
            exact[keys[r]] += 1
        if len(cells) >= 3 and numbers * 3 <= len(line):
            pool.append((r, set(cells)))
    out = {r for r, key in keys.items() if exact[key] >= 2}
    if len(pool) > 3000:
        return out
    by_cell: dict[tuple, list[int]] = {}
    for i, (_, cells) in enumerate(pool):
        for cell in sorted(cells):
            by_cell.setdefault(cell, []).append(i)
    for i, (r, cells) in enumerate(pool):
        overlap: Counter = Counter()
        for cell in cells:
            bucket = by_cell[cell]
            if len(bucket) <= 60:
                overlap.update(j for j in bucket if j != i)
        for j, shared in overlap.items():
            if shared >= 3 and shared >= 0.7 * max(len(cells), len(pool[j][1])):
                out.add(r)
                out.add(pool[j][0])
    return out


def line_facts(grid: Grid) -> dict[int, LineFacts]:
    """The named coordinates of every filled line."""
    filled = grid.filled
    shapes = grid.shapes
    ties = _arith_ties(grid)
    blocks = _block_ties(grid)
    groups = _group_ties(grid, blocks)
    repeats = _repeats(grid)
    style = {r: _style_share(grid, r) for r in filled}
    position = {r: i for i, r in enumerate(filled)}
    typed_line = {r: any(cell.kind in (V_NUMBER, V_DATE, V_ERROR, V_MARKER) for cell in grid.rows[r].values()) for r in filled}
    figured_line = {r: any(cell.kind == V_NUMBER for cell in grid.rows[r].values()) for r in filled}
    under = _Under(grid)      # the lines under the line read, for _value_scores

    def apart(row: int, attr: int, step: int) -> bool:
        if style[row][attr] < 0.5:
            return False
        at = position[row]
        near = filled[at + 1:at + 1 + _STYLE_WINDOW] if step > 0 else filled[max(0, at - _STYLE_WINDOW):at]
        return bool(near) and sum(style[x][attr] for x in near) / len(near) <= 0.25

    facts: dict[int, LineFacts] = {}
    for at, r in enumerate(filled):
        line = grid.rows[r]
        cells = list(line.values())
        kinds = Counter(cell.kind for cell in cells)
        texts = [str(cell.value) for cell in cells if cell.kind == V_TEXT]
        numbers = [cell for cell in cells if cell.kind == V_NUMBER]
        agg_column = agg_row = computed = 0
        if shapes:
            for c in line:
                shape = shapes.get((r, c))
                if shape is None:
                    continue
                if shape.kind == FX_AGG_COLUMN:
                    agg_column += 1
                elif shape.kind == FX_AGG_ROW:
                    agg_row += 1
                elif shape.kind in (FX_COLUMN_ARITH, FX_LINK_COLUMN):
                    computed += 1
        figures = max(1, len(numbers))
        columns = list(line)
        prev_row = filled[at - 1] if at else None
        next_row = filled[at + 1] if at + 1 < len(filled) else None
        run = [cell.value for cell in numbers]
        sequence = len(run) >= 3 and run[0] in (0.0, 1.0) and all(b - a == 1 for a, b in zip(run, run[1:]))
        real_figures = 0 if sequence else sum(1 for cell in numbers if not ((year_number(cell.value) and cell.format_kind != F_CURRENCY) or _written_index(cell)))
        wide = grid.wide_merge.get(r)
        later = filled[at + 1:at + 1 + _BELOW_WINDOW]
        score, named = (0.0, 0)
        if kinds[V_TEXT] + kinds[V_DATE] + kinds[V_PERIOD] >= 2 and len(numbers) * 3 <= len(cells):
            under.cover(at + 1, at + 1 + len(later))
            score, named = _value_scores(grid, r, under)
        typed = [typed_line[x] for x in later[:8]]
        typed_share = 0.0
        if True in typed:
            tail = typed[typed.index(True):]
            typed_share = sum(tail) / len(tail)
        below_columns: set[int] = set()
        for x in later[:5]:
            below_columns.update(grid.rows[x])
        overlap = len(below_columns.intersection(line)) / len(below_columns) if below_columns else 0.0
        over_figures = 0.0
        for x in later:
            if figured_line[x]:
                below = grid.rows[x]
                over_figures = sum(1 for c in line if c in below and below[c].kind == V_NUMBER) / len(line)
                break
        facts[r] = LineFacts(
            row=r, filled=len(cells), text=kinds[V_TEXT], number=len(numbers), date=kinds[V_DATE], period=kinds[V_PERIOD], error=kinds[V_ERROR], marker=kinds[V_MARKER],
            first_col=columns[0], last_col=columns[-1], wordy=sum(len(t.split()) >= 6 for t in texts), longest=max((len(t) for t in texts), default=0),
            agg_column=agg_column, agg_row=agg_row, computed=computed,
            formula_major=agg_column > 0 and (agg_column + agg_row) * 2 >= figures,
            formula_line=bool(numbers) and computed + agg_column > 0 and (agg_column + agg_row + computed) * 2 >= figures,
            arith_ties=ties.get(r, 0), block_ties=blocks.get(r, 0), group_ties=groups.get(r, 0), bold=style[r][0], fill=style[r][1], under=style[r][2],
            bold_next=apart(r, 0, 1), fill_next=apart(r, 1, 1), under_next=apart(r, 2, 1), bold_prev=apart(r, 0, -1), fill_prev=apart(r, 1, -1),
            repeated=r in repeats, real_figures=real_figures, sequence=sequence, gap_above=prev_row is None or prev_row != r - 1, gap_below=next_row is None or next_row != r + 1,
            prev=prev_row, next=next_row, wide_merge=wide[1] - wide[0] + 1 if wide else 0, label_value=any(LABEL_VALUE.match(t) for t in texts),
            value_score=score, named=named, typed_below=typed_share, overlap_below=overlap, over_figures=over_figures)
    return facts
