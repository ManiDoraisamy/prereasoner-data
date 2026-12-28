"""Line facts: line_facts(grid) reads each filled line of a tab into named coordinates, in the signal order the evidence gives: values, formulas, style, merges. No word of any language is read here: no domain's vocabulary."""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from engine.sheet.grid import Grid
from engine.sheet.names import F_CURRENCY, FX_AGG_COLUMN, FX_AGG_ROW, FX_COLUMN_ARITH, FX_LINK, FX_LINK_COLUMN, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import parse_number, sum_in_order, year_number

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


def _blocks(grid: Grid) -> tuple[dict[int, int], dict[int, tuple[int, int]], dict[int, tuple[int, int]]]:
    """_block_ties, for each line that ties its own block the first and last row of the lines it adds up, and the lines that
    may add up a few beside them (small_sums). Read once
    and kept on the grid (Grid.blocks) until the compiler retypes a cell (compiler._type_column), the one change to
    what it reads once the grid is read."""
    if grid.blocks is None:
        grid.blocks = _read_blocks(grid)
    return grid.blocks


@dataclass(frozen=True, slots=True)
class _Figures:
    """The figures of a grid's lines, read once for every way its blocks are read (_read_blocks). ``of``: {line: {column:
    its figure}}; ``at``: {line: its row in the arrays}; ``columns``: {column: its place there}; ``held``: the figures, 0
    where a line has none; ``filled``: where it has one; ``units``: the unit each is written in (unit_of), 0 of a zero."""
    of: dict[int, dict[int, float]]
    at: dict[int, int]
    columns: dict[int, int]
    held: np.ndarray
    filled: np.ndarray
    units: np.ndarray


def _figures_of(grid: Grid, as_written: bool = False) -> _Figures:
    """The _Figures of every line; ``as_written``: those a sum's arithmetic reads by the value they show (_as_written)."""
    shapes = grid.shapes or {}
    of = {r: {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER and (not as_written or _as_written(shapes, r, c))} for r in grid.filled}
    columns = {c: at for at, c in enumerate(sorted({c for held in of.values() for c in held}))}
    lines = [at for at, held in enumerate(of.values()) for _c in held]
    across = [columns[c] for held in of.values() for c in held]
    values = [v for held in of.values() for v in held.values()]
    held, filled, units = np.zeros((len(of), len(columns))), np.zeros((len(of), len(columns)), dtype=bool), np.zeros((len(of), len(columns)))
    held[lines, across], filled[lines, across], units[lines, across] = values, True, [unit_of(places(v)) if v else 0.0 for v in values]
    return _Figures(of, {r: at for at, r in enumerate(of)}, columns, held, filled, units)


def _read_blocks(grid: Grid) -> tuple[dict[int, int], dict[int, tuple[int, int]], dict[int, tuple[int, int]]]:
    spans: dict[int, tuple[int, int]] = {}
    axes = axis_lines(grid)
    filled = [r for r in grid.filled if r not in axes]
    read = _figures_of(grid)
    under = _ties_one_way(grid, read, filled, {}, 1, spans, headed=True)
    over = _ties_one_way(grid, read, list(reversed(filled)), under, OVER_TIE_FIGURES, spans)
    if not over:
        over = _over_a_foot(grid, read, under, spans, axes)
    rows = [r for r in filled if read.of[r]]
    written = _figures_of(grid, as_written=True) if grid.shapes else read
    over = {**_totals_alone(grid, written, rows, {**under, **over}, spans, _adds_under), **over}
    ties = {**over, **under}
    ties.update(_totals_under_heads(grid, read, filled, ties, spans))
    ties.update(_totals_alone(grid, written, rows[::-1], ties, spans, _adds_over, _under_a_heading(grid)))
    ties.update(_blocks_of_a_list(grid, rows, ties, spans))
    ties.update(_near_ties(grid, ties, spans, axes))
    return ties, spans, _small_sums(grid, ties, axes)


FOOT_HEADS = 2    # a table's total at its foot is read over the totals printed over their blocks when at least this many tie


def _over_a_foot(grid: Grid, read: _Figures, taken: dict[int, int], spans: dict[int, tuple[int, int]], axes: frozenset[int] = frozenset()) -> dict[int, int]:
    """Totals printed over their blocks above a total of the whole table at its foot (each census division over its
    states, "U.S. Total" under them all): read upward, the foot's figures enter every running sum first and no division
    ties its states. Read again without the last line of figures, at least FOOT_HEADS lines tie the blocks under them;
    they are totals when the foot ties their sum (sums_to over as many cells as there are heads, on OVER_TIE_FIGURES
    figures or more and half of its own), and the foot is the total of every block they head. Empty otherwise."""
    rows = [r for r in grid.filled if r not in taken and r not in axes and read.of[r]]
    if len(rows) <= FOOT_HEADS:
        return {}
    foot = rows[-1]
    if foot in grid.kept:
        return {}
    held: dict[int, tuple[int, int]] = {}
    heads = _ties_one_way(grid, read, [r for r in reversed(grid.filled) if r != foot and r not in axes], taken, OVER_TIE_FIGURES, held)
    if len(heads) < FOOT_HEADS:
        return {}
    numbers = {c: cell.value for c, cell in grid.rows[foot].items() if cell.kind == V_NUMBER}
    hits = 0
    for c, v in numbers.items():
        cells = [grid.rows[r][c].value for r in heads if c in grid.rows[r] and grid.rows[r][c].kind == V_NUMBER]
        unit = unit_of(max([places(x) for x in cells] + [places(v)]))
        if v and len(cells) == len(heads) and sums_to(sum_in_order(cells), v, len(cells), unit):
            hits += 1
    if hits < OVER_TIE_FIGURES or hits * 2 < len(numbers):
        return {}
    spans.update(held)     # the foot adds up no block of its own, as a total of several blocks does not (block_spans)
    return {**heads, foot: hits}


ALONE_MOST = 400         # a total read by the lines beside it alone is looked for over at most this many of them
CHANCE_MOST = 0.01       # ...and is one only where a table of its length would hold fewer such ties than this by chance
SAME_SHARE = 0.01        # lines that are the same share of a total in each of its columns, within this, add up in all of them or in none


def _tie_sizes(tied: list[int], own: Mapping[int, float], unit: Mapping[int, float], added: Sequence[Mapping[int, float]]) -> list[float]:
    """The sizes of the figures ``own`` of a line that equal the sums of the lines ``added`` each on its own account, in the
    unit each is written in (9.22 is 922 hundredths), the smallest first. A column that is a kept one's multiple all over
    the block (a paytable's five columns of credits), or the sum of the line's others (a total beside its parts), ties
    whenever they do and counts for nothing."""
    held: list[tuple[float, list[float | None]]] = []
    for c in sorted(tied, key=lambda c: (abs(own[c]), c)):
        over = [line[c] / own[c] if c in line else None for line in added]
        if not any(all((a is None) == (b is None) and (a is None or abs(a - b) <= 1e-6 * max(1.0, abs(a))) for a, b in zip(over, known)) for _size, known in held):
            held.append((abs(own[c]) / unit[c], over))
    sizes = [size for size, _over in held]
    if len(sizes) > 2 and abs(sizes[-1] - sum_in_order(sizes[:-1])) < 0.005:
        sizes.pop()
    return sizes


def _chance(lines: int, sizes: list[float]) -> float:
    """How many of ``lines`` lines would tie as one does by the accident of the table's length: a figure of size v ties a
    sum by chance about once in v lines, several at once once in their product. A count of cyclists by the hour, a
    total beside its two sidewalks, tied the next three hours' sums on 239 of its 60,000 lines."""
    return lines / math.prod(max(size, 1.0) for size in sizes)


CHANCE_TIES = 0.5        # a line with a name of its own, in the middle of its block, is a total where so many lines would hold fewer such ties than this by chance
DOUBTED_MOST = 24        # of so many doubted lines at most, on a sheet of so many lines, each is weighed by the totals that need it
DOUBTED_LINES = 2_000


def _no_chance(lines: int, tied: list[int], own: Mapping[int, float], unit: Mapping[int, float], added: Sequence[Mapping[int, float]]) -> bool:
    """Whether the ties of a line over its block are no accident of the table's length: by the size of each of its figures
    but one that is the sum of the others, and by those that tie each on its own account (_tie_sizes). "Flush" pays 5 for
    1, the sum of the hands under it, on each of a paytable's five columns, and "Straight" 4 (WikiTableQuestions
    203-csv/564, 2026-12-25)."""
    sizes = sorted(abs(own[c]) / unit[c] for c in tied)
    if len(sizes) > 2 and abs(sizes[-1] - sum_in_order(sizes[:-1])) < 0.005:
        sizes.pop()
    return _chance(lines, sizes) < CHANCE_MOST and _chance(lines, _tie_sizes(tied, own, unit, added)) < CHANCE_TIES


def _by_chance(grid: Grid, lines: int, r: int, after: int | None, tied: list[int], numbers: dict[int, float], written: dict[int, int], block: list[int]) -> float | None:
    """The product of the sizes of the ties of a line whose figures may equal the sums of the lines beside it by accident;
    None of any other line. "South Korea" won three bronzes, as many as India, Kazakhstan and Syria under it, and was no
    nation of the medal table (WikiTableQuestions 204-csv/320, 2026-12-25). Such a line writes a name of its own, stands
    among lines of figures (a total closes a block: ``after``, the next line read, is no line of figures beside it), and
    its ties are few and small (_chance)."""
    if after is None or abs(after - r) != 1 or not any(cell.kind == V_NUMBER for cell in grid.rows[after].values()) or not any(cell.kind == V_TEXT for cell in grid.rows[r].values()):
        return None
    unit = {c: unit_of(max(written.get(c, 0), places(numbers[c]))) or 1.0 for c in tied}
    if tied and min(abs(numbers[c]) / unit[c] for c in tied) * CHANCE_TIES > lines:
        return None     # its smallest tie alone is no chance
    sizes = _tie_sizes(tied, numbers, unit, [{c: cell.value for c, cell in grid.rows[line].items() if cell.kind == V_NUMBER} for line in block])
    return math.prod(max(size, 1.0) for size in sizes) if _chance(lines, sizes) >= CHANCE_TIES else None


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


@dataclass(frozen=True)
class _Tie:
    """A line's figures against the sums of the lines beside it."""
    own: dict[int, float]            # its nonzero figures
    figures: int                     # how many figures it holds, zeros among them
    tied: list[int]                  # the columns whose sum its figure is
    counted: dict[int, int]          # how many nonzero cells each column's sum adds
    unit: dict[int, float]           # the unit each column is written in
    added: list[dict[int, float]]    # the lines added, a total among them for its block
    lines: int                       # the table's lines of figures


def _adds_under(tie: _Tie) -> bool:
    """Whether a line is the total of the lines under it: at least OVER_TIE_FIGURES of its figures tie and half of them,
    each a sum of BLOCK_TIE_CELLS nonzero cells or more, or every nonzero figure where there are PAIR_TIE_FIGURES (a block
    of two lines), or, in a block of two lines, at least OVER_TIE_FIGURES sums whose size makes them no chance while the
    line's other figures are its means, medians or shares (a census region over its two divisions: buildings and
    floorspace add up, the mean size and the share do not; fresh dev FD-0378..FD-0381, 2026-12-01, read only the region of
    three divisions as their total). A tie a table of this length would hold by chance is none (_no_chance)."""
    hits = sum(1 for c in tie.tied if tie.counted[c] >= BLOCK_TIE_CELLS)
    if hits < OVER_TIE_FIGURES and len(tie.tied) >= PAIR_TIE_FIGURES and len(tie.tied) == len(tie.own):
        hits = len(tie.tied)     # the sum of two lines on every one of many figures at once is no chance
    elif hits < OVER_TIE_FIGURES and len(tie.added) == 2 and len(tie.tied) >= OVER_TIE_FIGURES and _between_pair(tie.own, tie.tied, tie.added):
        hits = len(tie.tied)     # a pair's sums on several figures, the rest means or shares: no chance by their size
    return hits >= OVER_TIE_FIGURES and hits * 2 >= tie.figures and _no_chance(tie.lines, tie.tied, tie.own, tie.unit, tie.added)


def _adds_over(tie: _Tie) -> bool:
    """Whether a line is the total of the lines right over it, where the lines since the last total are more than those
    (_ties_one_way has read them): half of its figures tie, and they say more than so many sums would hold by chance, any
    run of lines over any line being one. What does not speak for a sum of its own counts for nothing: the zeros a figure
    ends in ("250,000" says 25), the units its sum misses it by, a figure said twice ("250,000 | 250,000" under itself on a
    credit form's every line), one that adds up the others on its own line, and all but the least where each line is
    the same share of the total in every column ("$10,000 | 11,340" and "$20,000 | 22,680" over "$30,000 | 34,020", the
    steps of a tax table). Of 582 lines so read in 1,500 office workbooks 331 hold the formula of their sum; of the
    others one was read in each of 45 workbooks, and all but one were totals (2026-12-25)."""
    if len(tie.tied) * 2 < tie.figures:
        return False
    said: dict[int, float] = {}
    for c in tie.tied:
        digits = whole = round(abs(tie.own[c]) / tie.unit[c])
        while digits and digits % 10 == 0:     # as _digits, in the unit of its whole column
            digits //= 10
        said[whole] = max(digits / (2 * round(abs(sum_in_order([line.get(c, 0.0) for line in tie.added]) - tie.own[c]) / tie.unit[c]) + 1), 1.0)
    shares = [[line.get(c, 0.0) / tie.own[c] for c in tie.tied] for line in tie.added]
    if all(max(held) - min(held) <= SAME_SHARE for held in shares):
        said = {0: min(said.values())}
    elif len(said) > 2 and 2 * max(said) == sum(said):
        del said[max(said)]
    return tie.lines * (tie.lines - 1) / 2 / math.prod(said.values()) < CHANCE_MOST


def _under_a_heading(grid: Grid) -> frozenset[int]:
    """The lines right under a label alone on its line: each begins that heading's block and closes none over it."""
    return frozenset(r for above, r in zip(grid.filled, grid.filled[1:])
                     if len(grid.rows[above]) == 1 and next(iter(grid.rows[above].values())).kind == V_TEXT)


def _near_sums(lines: np.ndarray, own: np.ndarray, units: np.ndarray, fewest: int) -> np.ndarray:
    """How many of ``lines``, from the first on, may add up to a line's figures ``own``: each count at which ``fewest`` of
    them could tie the sums (sums_to's widest allowance), up to the one where the largest is passed by a sum of figures
    none of which is negative, after which no more can tie it. A screen: trying each count one by one took nine tenths of
    the reading of a long sheet's lines (2026-12-25)."""
    sums = np.cumsum(lines, axis=0)
    allowed = np.minimum(np.arange(2, len(lines) + 2)[:, None] / 2 * units, DECIMAL_SHARE * np.abs(own)) + _REACH_CENTS
    near = (np.abs(sums - own) <= allowed).sum(axis=1) >= fewest
    near[0] = False     # one line is no block
    largest = int(np.abs(own).argmax())
    if own[largest] > 0:
        passed = (sums[:, largest] > own[largest] * (1 + ROUNDED_SHARE) + 0.5) & ~np.logical_or.accumulate(lines[:, largest] < 0)
        if passed.any():
            near[int(passed.argmax()) + 1:] = False
    return np.flatnonzero(near) + 1


def _none_near(figures: np.ndarray, own: np.ndarray, units: np.ndarray, largest: np.ndarray, fewest: np.ndarray, room: np.ndarray) -> np.ndarray:
    """For each line of a sheet (its ``figures``, a row each), how many of the lines after it say that none of them, from
    the first on, may add up to its own figures (_near_sums finds no count), or 0 where some may (the other arguments:
    _side_by_side). The lines are read side by side, one more after each of them at a time, and each is let go where its
    own reading ends: a line alone took _near_sums a tenth of a millisecond, 16 of the 72 seconds that compiling 42,656
    reviews took (DataBench 061_Disneyland, 2026-12-27)."""
    none = np.zeros(len(figures), dtype=int)
    active = np.flatnonzero(own.any(axis=1) & (room >= 1))
    size = np.abs(figures)
    top = figures[np.arange(len(figures)), largest]
    sums = np.zeros((len(active), figures.shape[1]))
    falls = np.zeros(len(active), dtype=bool)         # whether a line added so far is below zero there
    count = 0
    while active.size:
        count += 1
        added = figures[active + count]
        sums += added
        at = (np.arange(active.size), largest[active])
        falls |= added[at] < 0
        near = np.zeros(active.size, dtype=bool)
        if count > 1:     # one line is no block
            allowed = np.minimum((count + 1) / 2 * units[active], DECIMAL_SHARE * size[active]) + _REACH_CENTS
            near = ((np.abs(sums - figures[active]) <= allowed) & own[active]).sum(axis=1) >= fewest[active]
        ends = room[active] <= count
        ends |= (top[active] > 0) & ~falls & (sums[at] > top[active] * (1 + ROUNDED_SHARE) + 0.5)
        none[active[ends & ~near]] = count
        going = ~(near | ends)
        active, sums, falls = active[going], sums[going], falls[going]
    return none


def _totals_alone(grid: Grid, read: _Figures, rows: list[int], taken: dict[int, int], spans: dict[int, tuple[int, int]], adds_up: Callable[[_Tie], bool],
                  never: frozenset[int] = frozenset()) -> dict[int, int]:
    """Totals each read by the lines beside it alone, those after it in ``rows``. Read down the sheet, a total printed
    over its block (_adds_under): a region over its states, a county over its unincorporated and incorporated parts, the
    incorporated part over its cities. Read up it, one printed under its block (_adds_over): "MA Subtotal" under its four
    plans and "Other Subtotal" under its three, below the total of them all. The other reading (_ties_one_way) sums
    every line since the last total it found, so a line of no block among them (three commands' total at the table's
    foot, a grand total printed first) leaves every total after it untied.

    Here each line, from the last of ``rows`` back, is tried as the total of the lines that follow it, ALONE_MOST at most,
    and adds up those that the most of its figures tie, the fewest lines of as many: "Pilot Total w/o Student" tied the
    seven lines over it in 60 of 76 years, and with "Recreational (only)", a licence of later years, in all. A total
    found stands for its whole block, so a total of totals ties their sum: alone, it adds up no block of its own and gets
    no span (block_spans). With loose lines beside them ("West" over "Mountain", itself over its two halves, and
    "Pacific", which heads none) its span is every line to the last it adds up, and the compiler names its totals and
    loose lines under it (engine/sheet/compiler.py _lines_of_subtotals): given no span, "Pacific" and "Mountain" stood
    beside the four regions they are parts of (fresh dev FD-0372, 2026-12-04). A line the other readings took (taken)
    closes whatever stands beyond it. No line of ``never`` is tried, nor one of the grid's kept."""
    never = never | grid.kept
    numbers = read.of
    if not read.columns or not rows:
        return {}
    found: dict[int, int] = {}
    ends: dict[int, int] = {}                             # a total found here: the last line of its block
    after: list[int] = []                                 # the lines a total may add, the nearest last: a total found for its block
    none = _none_near(*_side_by_side(grid, read, rows, taken, never))
    plain = 0                                             # so many of the last of ``after`` are the rows right after this one
    for place, head in zip(range(len(rows) - 1, -1, -1), reversed(rows)):
        if head in taken:
            after.clear()
            plain = 0
            continue
        own = {c: v for c, v in numbers[head].items() if v} if head not in never else {}
        if own and len(after) >= 2 and not 0 < none[place] <= plain:
            held = sum(1 for cell in grid.rows[head].values() if cell.kind == V_NUMBER)
            lines = read.held[np.ix_([read.at[r] for r in after[:-ALONE_MOST - 1:-1]], [read.columns[c] for c in own])]
            block: list[int] = []                         # the lines it adds up, the nearest first
            for count in _near_sums(lines, np.array(list(own.values())), np.array([unit_of(places(v)) for v in own.values()]), (held + 1) // 2):
                members = after[:-int(count) - 1:-1]
                added = [numbers[r] for r in members]
                counted = {c: sum(1 for line in added if line.get(c)) for c in own}
                written = {c: max(places(v), *(places(line.get(c, 0.0)) for line in added)) for c, v in own.items()}     # the most decimal places each column is written with
                tied = [c for c, v in own.items() if counted[c] >= 2
                        and sums_to(sum_in_order([line.get(c, 0.0) for line in added]), v, counted[c], unit_of(written[c]))]
                if len(tied) > found.get(head, 0) and adds_up(_Tie(own, held, tied, counted, {c: unit_of(written[c]) or 1.0 for c in tied}, added, len(rows))):
                    found[head], block = len(tied), members
            if block:
                ends[head] = ends.get(block[-1], block[-1])
                if any(r not in found for r in block):     # a line beside it that is no total of a block of its own
                    spans[head] = (min(block[0], ends[head]), max(block[0], ends[head]))
                del after[-len(block):]
                plain = 0
        after.append(head)
        plain += 1
    return found


def _side_by_side(grid: Grid, read: _Figures, rows: list[int], taken: Collection[int], never: Collection[int]) -> tuple[np.ndarray, ...]:
    """What _none_near reads of ``rows``: their figures, a row each; which of them are a line's own, weighed against the
    sums of the lines after it (no zero, none of a line no total is looked for at); the unit each is written in; the place
    of its largest; how many of them must be near; and how many lines after it may be added, none past the next ``taken``."""
    at = [read.at[r] for r in rows]
    figures = read.held[at]
    own = figures != 0
    own[[place for place, r in enumerate(rows) if r in taken or r in never]] = False
    largest, fewest, room = np.zeros(len(rows), dtype=int), np.zeros(len(rows), dtype=int), np.zeros(len(rows), dtype=int)
    after = 0
    for place in range(len(rows) - 1, -1, -1):
        r, held = rows[place], read.of[rows[place]]
        after = 0 if r in taken else min(after, ALONE_MOST)
        room[place] = after
        after += r not in taken
        if held:
            largest[place] = read.columns[max(held, key=lambda c: abs(held[c]))]
        fewest[place] = (sum(1 for cell in grid.rows[r].values() if cell.kind == V_NUMBER) + 1) // 2
    return figures, own, read.units[at], largest, fewest, room


def _in_blocks(figures: Sequence[float]) -> list[tuple[int, int]] | None:
    """The places of the figures that head a block of two others or more, their sum, with the last of its block, where
    such blocks part the whole run and nothing is left over; None where they do not. No figure is below zero."""
    heads, at = [], 0
    while at < len(figures):
        head, added, total, to = figures[at], [], 0.0, at + 1
        if head <= 0:
            return None
        most, adds_up = places(head), False
        while to < len(figures) and not adds_up:
            if total > head + widest_gap(head, len(added)):
                return None
            if figures[to]:
                added.append(figures[to])
                total += figures[to]
                most = max(most, places(figures[to]))
            to += 1
            adds_up = len(added) > 1 and abs(total - head) <= widest_gap(head, len(added)) and sums_to(sum_in_order(added), head, len(added), unit_of(most))
        if not adds_up:
            return None
        while to < len(figures) and not figures[to]:
            to += 1
        heads.append((at, to - 1))
        at = to
    return heads if len(heads) > 1 else None


def _blocks_of_a_list(grid: Grid, rows: list[int], ties: dict[int, int], spans: dict[int, tuple[int, int]]) -> dict[int, int]:
    """Totals that between them part a whole list into blocks: each line of them the sum of the lines under it, or over
    it, up to the next, and no line left over, but perhaps the grand total of them all at the list's top or foot. One
    figure alone says little of one such line, and the readings above ask for more: "Kim Shaw", 2,113, over "Ann Low"
    and "Bo Ray", and "Lee Hart", 2,422, over two more of her own were lines of the list, and its total was twice the
    team's (made-up lists, 2026-12-26; the engine before it too). All the blocks together are no accident where so many
    figures would part a list so less often than CHANCE_MOST. A list is the lines of figures between two lines that hold
    texts alone, a lone heading aside, with no line the other readings took; half of a line's figures or more must be the
    sums."""
    lists: list[list[int]] = [[]]
    held = set(rows)
    for r in grid.filled:
        if r in held:
            lists[-1].append(r)
        elif len(grid.rows[r]) > 1:
            lists.append([])
    found: dict[int, int] = {}
    shapes = grid.shapes or {}
    for run in lists:
        if len(run) < 2 * (1 + 2) or any(r in ties or r in grid.kept for r in run):
            continue
        parted: dict[tuple, list[int]] = {}
        columns = [c for c in grid.rows[run[0]] if all((cell := grid.rows[r].get(c)) is not None and cell.kind == V_NUMBER and cell.value >= 0 and _as_written(shapes, r, c) for r in run)]
        for c in columns:
            figures = [grid.rows[r][c].value for r in run]
            half = sum_in_order(figures) / 2      # a grand total is as much as its blocks' heads, which are as much as the lines
            for way in (1, -1):
                lines, values = run[::way], figures[::way]
                for whole in (None, 0, len(run) - 1):
                    if whole is not None and abs(values[whole] * 1.5 - half) > widest_gap(half, len(run)):
                        continue
                    kept = [at for at in range(len(run)) if at != whole]
                    blocks = _in_blocks([values[at] for at in kept])
                    if blocks:
                        heads = tuple((lines[kept[at]], lines[kept[last]]) for at, last in blocks)
                        parted.setdefault((heads, lines[whole] if whole is not None else None), []).append(c)
        for (heads, whole), tied in parted.items():
            said = math.prod(max(size, 1.0) for head, _last in heads for size in [_digits(grid.rows[head][tied[0]].value)])
            if len(columns) * 6 / said >= CHANCE_MOST or any(len(tied) * 2 < sum(1 for cell in grid.rows[head].values() if cell.kind == V_NUMBER) for head, _last in heads):
                continue
            for head, last in heads:
                members = [r for r in run if min(head, last) <= r <= max(head, last) and r != head]
                found[head], spans[head] = len(tied), (min(members), max(members))
            if whole is not None:
                found[whole] = len(tied)
            break
    return found


def _digits(value: float) -> int:
    """What a figure says: in the unit it is written in, the zeros it ends in aside ("250,000" says 25)."""
    digits = round(abs(value) / (unit_of(places(value)) or 1.0))
    while digits and digits % 10 == 0:
        digits //= 10
    return digits


def _totals_under_heads(grid: Grid, read: _Figures, filled: list[int], ties: dict[int, int], spans: dict[int, tuple[int, int]]) -> dict[int, int]:
    """Totals printed under blocks that their own totals head: "violent offences" over its offences, "property
    offences" over its, then "criminal code", their sum, "total criminal code offences" the criminal code and the
    traffic offences, "total offences" that and the federal statutes. Read downward (_ties_one_way), each head entered
    the running sum beside the lines it heads, so every figure was counted twice and no total under them tied: the
    court tables of HiTab's dev questions answered "the most common charge" with a total and "the percentage of all
    cases" over a whole that held the totals among its lines (2026-12-04). Read again with each head standing for its
    block (a head over the lines of its span), the lines that tie the heads' and loose lines' sums are
    totals. Lines the other readings tied keep their reading; a total of several blocks adds up no block of its own and
    gets no span (block_spans)."""
    headed = {r for head, (first, last) in spans.items() if head in ties and head < first for r in filled if first <= r <= last}
    if not headed:
        return {}
    found = _ties_one_way(grid, read, filled, dict.fromkeys(headed, 1), 1)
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
        if r in grid.kept:
            continue
        own = {c: v for c, v in numbers[r].items() if v}
        others = [o for o in rows if o != r]
        if len(own) < NEAR_TIE_FIGURES or any(v < 0 for v in own.values()):
            continue
        near = 0
        for c, v in own.items():
            held = [numbers[o][c] for o in others if numbers[o].get(c)]
            total = sum_in_order(held)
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
    beside them (_totals_alone) spans every line under it down to the last it adds up."""
    return _blocks(grid)[1]


SMALL_SUM = 30      # a line that nothing but a name says to be a total is one of at most this many lines


def small_sums(grid: Grid) -> dict[int, tuple[int, int]]:
    """The lines whose figures are the sums of all the lines right over them, or right under them, two or more, up to the next total,
    lone label or blank line, where the readings above leave the line one of the list: each with the first and the last row
    of those lines. So few figures add up by chance as well: "Total", 11 under Ann's 7 and Bob's 4, and "Plums", 7 under 3
    apples and 4 pears. What the line is called tells, which the workbook's loading asks (tied.py); until it says so the
    line stays one of the list. "What is the average size" of two teams of two, each with its total under it, was that of
    six people (made-up lists, 2026-12-26). 36 of 1,945 open tables hold such a line; a line's own running number (1, 2, 3)
    is no figure."""
    return _blocks(grid)[2]


def _small_sums(grid: Grid, ties: dict[int, int], axes: frozenset[int]) -> dict[int, tuple[int, int]]:
    found: dict[int, tuple[int, int]] = {}
    for order in (grid.filled, grid.filled[::-1]):
        since: list[tuple[int, dict[int, float]]] = []      # the lines of figures since the last total, lone label or blank line, their figures by column
        last = None
        for r in order:
            if last is not None and abs(r - last) > 1:
                since = []
            last = r
            if len(since) > SMALL_SUM and len(grid.rows[r]) > 1 and r not in ties:
                continue
            numbers = {} if r in axes or r in ties or r in found else {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER}
            if not numbers:
                since = []
            elif r not in grid.kept and _adds_these_few(grid, r, numbers, [line for _r, line in since]):
                found[r] = (min(since[0][0], since[-1][0]), max(since[0][0], since[-1][0]))
                since = []
            else:
                since.append((r, numbers))
    return found


def _adds_these_few(grid: Grid, r: int, numbers: dict[int, float], lines: list[dict[int, float]]) -> bool:
    """Whether a line with a name adds up ``lines`` in every nonzero figure it writes, two cells or more of them in one at least."""
    if not 2 <= len(lines) <= SMALL_SUM or not any(cell.kind == V_TEXT for cell in grid.rows[r].values()):
        return False
    several = False
    for c, value in numbers.items():
        held = [line[c] for line in lines if c in line]
        run = [*held, value]
        if not value or not _as_written(grid.shapes or {}, r, c) or len(run) > 2 and len({b - a for a, b in zip(run, run[1:])}) == 1 and abs(run[1] - run[0]) == 1:
            continue      # none, one its own line computes, or a running number
        held = [figure for figure in held if figure]
        if not held or not sums_to(sum_in_order(held), value, len(held), unit_of(max(places(figure) for figure in (*held, value)))):
            return False
        several = several or len(held) > 1
    return several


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


def widest_gap(value: float, cells: int) -> float:
    """How far a sum of so many cells may ever lie from a figure that is it (sums_to), whatever unit they are written in."""
    return max(0.005, min((cells + 1) / 2, max(ROUNDED_SHARE, DECIMAL_SHARE) * abs(value)))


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


def _ties_one_way(grid: Grid, read: _Figures, order: list[int], taken: dict[int, int], fewest: int, spans: dict[int, tuple[int, int]] | None = None, headed: bool = False) -> dict[int, int]:
    """The lines whose figures tie the block of lines before them in ``order`` (_read_ties), a line whose ties may be an
    accident (_by_chance) only where the sheet bears it out: such lines together tie more than chance would have it
    (three quarters' totals of 6, 15 and 24 each over its months), or a total that is no accident adds up only without
    it (the year's, of the months). Every other is a line of the table's own, and the ties are read again so."""
    lines = sum(1 for held in read.of.values() if held)
    doubted: dict[int, float] = {}
    held: dict[int, tuple[int, int]] = {}
    ties = _read_ties(grid, read, order, taken, fewest, held, headed, lines, doubted)
    if doubted and math.comb(lines, len(doubted)) >= CHANCE_TIES * math.prod(doubted.values()):
        sure = set(ties) - set(doubted)
        weighed = len(doubted) <= DOUBTED_MOST and len(order) <= DOUBTED_LINES and bool(sure)
        borne = {r for r in doubted if weighed and not sure <= set(_read_ties(grid, read, order, taken, fewest, {}, headed, lines, None, frozenset(doubted) - {r}))}
        if borne != set(doubted):
            held = {}
            ties = _read_ties(grid, read, order, taken, fewest, held, headed, lines, None, frozenset(borne))
    if spans is not None:
        spans.update(held)
    return ties


LOOKED_AHEAD = 60        # a sheet of more totals than this is read line by line from there on
_ADDED_APART = 1e-9      # two sums of the same figures added in another order differ by less than this share of their sizes


def _last_to_weigh(read: _Figures, rows: np.ndarray, apart: np.ndarray, lone: np.ndarray, sure: np.ndarray, first: int | None, block: tuple[dict, dict],
                   whole: tuple[dict, dict] | None, local: tuple[dict, dict] | None) -> int:
    """The place of the last of ``rows`` that _read_ties may find to tie, or to be one its name says is a total (``sure``),
    where no line before it is found one: a figure of it comes near what its column adds up to (_REACH) over the lines
    since the last total (``block``: their sums and counts so far), over every line (``whole``, once a total is found), or
    since the last heading line of its own (``lone``; ``local``: where one is open already); or it writes the figures of the
    ``first`` line of the block again. -1 where none is. The lines set ``apart`` are read past. Reading a long list on behind
    it finds nothing: down 42,656 reviews every line was weighed four times against sums that had long passed it."""
    figures = np.where(apart[:, None], 0.0, read.held[rows])
    if not figures.size:
        return int(np.flatnonzero(sure)[-1]) if sure.any() else -1
    size, filled = np.abs(figures), figures != 0
    before, sizes, many = np.zeros_like(figures), np.zeros_like(figures), np.zeros(figures.shape, dtype=int)
    before[1:], sizes[1:], many[1:] = np.cumsum(figures[:-1], axis=0), np.cumsum(size[:-1], axis=0), np.cumsum(filled[:-1], axis=0)
    reach = _REACH * size + _REACH_CENTS

    def near(sums: np.ndarray, cells: np.ndarray, apart: np.ndarray, times: int = 1) -> np.ndarray:
        return filled & (cells >= 2) & (np.abs(sums - times * figures) <= reach + _ADDED_APART * apart)

    def begun(so_far: tuple[dict, dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        sums, cells = (np.array([held.get(c, 0) for c in read.columns]) for held in so_far)
        return before + sums, many + cells, sizes + np.abs(sums)
    since = begun(block)
    weighed = near(*since).any(axis=1) | sure
    for so_far in (whole, local):
        if so_far is not None:
            weighed |= near(*begun(so_far)).any(axis=1)
    if lone.any():
        above = np.concatenate(([-1], np.maximum.accumulate(np.where(lone, np.arange(len(rows)), -1))[:-1]))     # the last heading line over each line
        under = above >= 0
        weighed[under] |= near(before - before[above + 1], many - many[above + 1], sizes)[under].any(axis=1)
    if first is not None:
        again = ~apart & (read.filled[rows] == read.filled[read.at[first]]).all(axis=1) & (figures == read.held[read.at[first]]).all(axis=1)
        weighed |= again & (near(*since, times=2).sum(axis=1) >= OVER_TIE_FIGURES)
    found = np.flatnonzero(weighed)
    return int(found[-1]) if found.size else -1


def _read_ties(grid: Grid, read: _Figures, order: list[int], taken: dict[int, int], fewest: int, spans: dict[int, tuple[int, int]], headed: bool, lines: int,
               doubted: dict[int, float] | None, borne: frozenset[int] = frozenset()) -> dict[int, int]:
    """The lines whose figures tie the block of lines before them in ``order``: the lines since the last tie, every
    summed line since the top once a subtotal has closed a block, and (headed: read downward) the lines since the last
    lone heading line, a band ("2014") standing alone in its line. Without the last, one block that does not tie (a
    year whose quarters are not published, "NA", so its annual line adds nothing up) left every later block summed
    with it, and no annual line under it tied (fresh dev FD-0431, 2026-12-14). A line whose ties may be an accident
    (_by_chance, of the sheet's ``lines`` lines of figures) is written to ``doubted`` with the size of its ties and read as
    a total; without ``doubted`` only one of ``borne`` is. A line of the grid's kept is none, whatever it ties."""
    def stands(r: int, after: int | None, tied: list[int], numbers: dict[int, float], written: dict[int, int], block: list[int]) -> bool:
        size = _by_chance(grid, lines, r, after, tied, numbers, written, block)
        if size is not None and doubted is not None:
            doubted[r] = size
        return size is None or doubted is not None or r in borne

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
    rows = np.array([read.at[r] for r in order], dtype=int)
    apart = np.array([r in taken for r in order], dtype=bool)
    lone = np.array([headed and len(grid.rows[r]) == 1 for r in order], dtype=bool) & ~apart
    sure = np.array([r in grid.summed for r in order], dtype=bool) & ~apart
    last, begins, looked = -1, 0, 0       # the last line that may be found a total, read afresh from where the sums begin again
    for at, r in enumerate(order):
        if at == begins:
            looked += 1
            last = len(order) if looked > LOOKED_AHEAD else at + _last_to_weigh(
                read, rows[at:], apart[at:], lone[at:], sure[at:], block[0] if block else next((other for other in order[at:] if other not in taken and read.of[other]), None),
                (running, counted), (whole, whole_counted) if closed else None, (local, local_counted) if under_heading else None)
        if at > last:
            break
        if r in taken:
            continue
        if r in grid.summed:     # its name says so (tied.py)
            ties[r], spans[r], closed, begins = 1, grid.summed[r], True, at + 1
            running, counted, written, withheld, signed, block = {}, {}, {}, {}, set(), []
            local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], False
            continue
        numbers = read.of[r]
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
        after = order[at + 1] if at + 1 < len(order) else None
        ties_here = (hits >= fewest and hits * 2 >= len(numbers)) or _summarizes(numbers, tied, hits, max(fewest, SUMMARY_SUMS), running, counted, written, running_cells)
        adds_up = long or ties_here and stands(r, after, tied, numbers, written, block)
        if adds_up and r not in grid.kept:
            ties[r], begins = max(hits, 1), at + 1
            if block:
                spans[r] = (min(block), max(block))
            running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
            local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], False
            continue
        if headed and len(grid.rows[r]) == 1:     # a lone heading line: a block of its own starts under it
            local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], True
        elif under_heading and local_block and r not in grid.kept:
            tied_here = [c for c, v in numbers.items() if v and c not in running_cells and local_counted.get(c, 0) >= 2
                         and sums_to(local.get(c, 0.0), v, local_counted[c], unit_of(max(local_written.get(c, 0), places(v))))]
            hits_here = sum(1 for c in tied_here if local_counted[c] >= BLOCK_TIE_CELLS)
            if hits_here < fewest and len(tied_here) >= PAIR_TIE_FIGURES and len(tied_here) == sum(1 for c, v in numbers.items() if v and c not in running_cells):
                hits_here = len(tied_here)
            if ((hits_here >= fewest and hits_here * 2 >= len(numbers)) or _summarizes(numbers, tied_here, hits_here, max(fewest, SUMMARY_SUMS), local, local_counted, local_written, running_cells)) \
                    and stands(r, after, tied_here, numbers, local_written, local_block):
                ties[r], begins = max(hits_here, 1), at + 1
                spans[r] = (min(local_block), max(local_block))
                running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
                local, local_counted, local_written, local_block, under_heading = {}, {}, {}, [], False
                continue
        # the block's first line printed again at its end: each ties the lines between them
        twin = None
        if len(block) > BLOCK_TIE_CELLS and not grid.kept.intersection((r, block[0])):
            if first is None or first[0] != block[0]:
                first = (block[0], read.of[block[0]])
            twin = first[1]
        if twin and twin == numbers:
            hits = sum(1 for c, v in numbers.items() if v and c not in running_cells and counted.get(c, 0) - 1 >= BLOCK_TIE_CELLS
                       and sums_to(running.get(c, 0.0) - v, v, counted[c] - 1, unit_of(max(written.get(c, 0), places(v)))))
            if hits >= max(fewest, OVER_TIE_FIGURES) and hits * 2 >= len(numbers):
                ties[r] = ties[block[0]] = hits
                spans[r] = spans[block[0]] = (min(block[1:]), max(block[1:]))
                begins = at + 1
                # the top twin entered the whole sum as a line before it was found a total: a foot total under it adds
                # the block's lines once, not its total beside them
                for c, v in twin.items():
                    whole[c] = whole.get(c, 0.0) - v
                    if v:
                        whole_counted[c] = whole_counted.get(c, 0) - 1
                running, counted, written, withheld, signed, closed, block = {}, {}, {}, {}, set(), True, []
                continue
        if closed:
            tied = [c for c, v in numbers.items() if v and c not in running_cells and whole_counted.get(c, 0) >= BLOCK_TIE_CELLS
                    and (sums_to(whole.get(c, 0.0), v, whole_counted[c], unit_of(max(whole_written.get(c, 0), places(v))))
                         or short_by_withheld(whole.get(c, 0.0), v, 0 if c in whole_signed else whole_withheld.get(c, 0)))]
            long = any(v and c not in running_cells and _long_tie(whole.get(c, 0.0), v, whole_counted.get(c, 0)) for c, v in numbers.items())
            if long or len(tied) >= fewest and len(tied) * 2 >= len(numbers) and stands(r, after, tied, numbers, whole_written, order[:at]):
                ties[r], begins = max(len(tied), 1), at + 1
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
        if adds_up:     # a line of the list though it adds up those above it ("Rent", as much as the three bills over it): what follows may be a block of its own
            local, local_counted, local_written, local_block, under_heading, begins = {}, {}, {}, [], True, at + 1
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
        return bool(near) and sum_in_order(style[x][attr] for x in near) / len(near) <= 0.25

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
            arith_ties=ties.get(r, 0) if r not in grid.kept else 0, block_ties=blocks.get(r, 0), group_ties=groups.get(r, 0) if r not in grid.kept else 0, bold=style[r][0], fill=style[r][1], under=style[r][2],
            bold_next=apart(r, 0, 1), fill_next=apart(r, 1, 1), under_next=apart(r, 2, 1), bold_prev=apart(r, 0, -1), fill_prev=apart(r, 1, -1),
            repeated=r in repeats, real_figures=real_figures, sequence=sequence, gap_above=prev_row is None or prev_row != grid.begins.get(r, r) - 1, gap_below=next_row is None or grid.begins.get(next_row, next_row) != r + 1,
            prev=prev_row, next=next_row, wide_merge=wide[1] - wide[0] + 1 if wide else 0, label_value=any(LABEL_VALUE.match(t) for t in texts),
            value_score=score, named=named, typed_below=typed_share, overlap_below=overlap, over_figures=over_figures)
    return facts
