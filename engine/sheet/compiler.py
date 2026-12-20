"""The sheet compiler: one tab's payload to its tables, with roles for every line and column.

Order of work on a tab: typed cells (grid.py), line roles (line_roles.py), regions (a header block and the lines under it, stacked tables split), blocks (side-by-side tables split), then one
table per block: header paths joined across rows with column letters kept, sections from bands and from sparse label columns, printed lines set apart with their label and scope, peer columns
recorded as an axis, stray cells set apart by kind, context from the title lines. A clean table comes out unchanged. Families across tabs are merged in families.py.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np

from engine.sheet.formulas import column_letter
from engine.sheet.grid import Grid, clean
from engine.sheet.line_facts import block_spans, places, sums_to, tie_sum, unit_of
from engine.sheet.line_roles import read_roles, repeats_line, spanned_columns
from engine.sheet.model import Axis, Cell, Column, Context, Line, Note, Stray, TabModel, Table
from engine.sheet.names import (AXIS_FLAG, AXIS_GROUP, AXIS_PERIOD, AXIS_SEQUENCE, BAND, BLANK, DATE, DERIVED, F_CURRENCY, F_DATE, F_GENERAL, F_NUMBER, F_PERCENT, FX_AGG_COLUMN, FX_AGG_ROW, FX_ROW_ARITH, FX_VOLATILE, HEADER, KEY, LABEL, MEASURE, MIXED, NOTE,
                                P_DAY, P_YEAR, PEER, PERIOD, PRINTED_ROLES, RECORD, ROW_TOTAL, S_DATA_LINE, S_FILLED_DOWN, S_GROUP_TIE, S_KEY_STATED, S_KEY_TIE, S_LEVEL_TIE, S_REPEATED_HEADER, S_RULE_LINE, S_STRAY_KEY, S_TOTAL_OTHER_BLOCK, SECTION_LABEL, SHEET_CHART, SPACER, STRAY_DATE,
                                STRAY_ERROR, STRAY_LABEL, STRAY_MARKER, STRAY_NOTE, STRAY_NUMBER_WITH_WORD, STRAY_REPEATED_HEADER, SUBTOTAL, TITLE, TOTAL, V_BLANK, V_BOOL, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT)
from engine.sheet.payload import INDENT_STEP, TabPayload
from engine.sheet.values import FIGURE_SHARE, Period, cell_figures, digit_period, figure_share, number_with_word, parse_period, quantity_of, section_year, split_year, year_number

_UNIT_IN_NAME = re.compile(r"\(([^()]{1,12})\)\s*$")
_DATE_IN_TEXT = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b")     # a date written in digits; a month in words is no date here
_DIGITS = re.compile(r"\d+")
_FILTER_RECENT = 30
_FIT_SHARE = 0.8
_ADJACENT_MOST = 0.7
_AXIS_TIE_SHARE = 0.8
_LINED_UP = 0.7
_STRAY_KEY_DATED = 0.7
_KEYS_ALONE = 0.6
_SIDE_LINES = 0.2   # a block across a gutter that the header names nothing of, on fewer than this share of the table's lines, is set beside it
_FLAG_VALUES = 3
_FLAG_LENGTH = 3
PART_MARK = "#"      # a part column's name: its column's name, the mark and the figure's place ("Score #1")
SECTION_MARK = "§"   # the heading a line stands under, as a name shows it: a sign, not a word a question could hold
MONTH_ALONE = "--"   # how the workbook's loading types a cell that names a month and no year: "--04" (engine/program/dates.py)
_SECTION_MONTHS_FEWEST = 3
_DIGIT_DATES_FEWEST = 8   # a column of numbers is dates written in digits when every one reads as a month or a day, this many or more
_PARTS_MOST = 3


@dataclass(slots=True)
class _Region:
    """A header block and the filled lines under it, down to the next table."""
    header_rows: list[int] = field(default_factory=list)
    body: list[int] = field(default_factory=list)
    repeats: list[list[int]] = field(default_factory=list)     # the repeated header blocks, each in row order
    titles: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Block:
    """One table's columns of a region: a range, plus key columns left of every block that each block shares."""
    first: int
    last: int
    shared: tuple[int, ...] = ()
    apart: bool = False      # set beside the table across a gutter, not a block of it (_column_groups)

    def holds(self, column: int) -> bool:
        return self.first <= column <= self.last or column in self.shared

    def span(self) -> list[int]:
        return [*self.shared, *range(self.first, self.last + 1)]


def _label_of(cell: Cell) -> str:
    """A cell as the words of a name: what the sheet wrote, so a question's word still meets it."""
    if cell.kind == V_NUMBER:
        if isinstance(cell.raw, str):
            return clean(cell.raw)
        return str(int(cell.value)) if float(cell.value).is_integer() else str(cell.value)
    if cell.kind == V_DATE or (cell.kind == V_PERIOD and cell.value == cell.period.start):
        return str(cell.value) if cell.value is not None else clean(str(cell.raw))
    return clean(str(cell.value if cell.value is not None else cell.raw))


def _names_of(grid: Grid, rows: list[int]) -> dict[int, str]:
    names: dict[int, str] = {}
    for r in rows:
        for c, cell in grid.rows[r].items():
            names[c] = _label_of(cell).lower()
    return names


def _repeats_block(grid: Grid, rows: list[int], names: dict[int, str]) -> bool:
    """Most of a later header block's cells say what the table's header says in the same columns."""
    if not names:
        return False
    here = _names_of(grid, rows)
    same = sum(1 for c, text in here.items() if names.get(c) == text)
    return same >= max(2, len(here) * 0.6)


def _repeated_lines(grid: Grid, block: list[int], region: _Region, roles: dict[int, tuple[str, tuple[str, ...]]]) -> int:
    """How many leading lines of a header block repeat the table's own header; 0 when the block opens a new table. A block whose first line repeats the header and whose later lines are lines of that table's data repeats only that far; later lines that name something else open a table of their own, however like the first line a units line is."""
    heads = [grid.rows[h] for h in region.header_rows]
    k = 0
    while k < len(block) and any(repeats_line(grid.rows[block[k]], h) for h in heads):
        k += 1
    if k:
        return k if all(_fits_body(grid, r, region, roles) for r in block[k:]) else 0
    return len(block) if _repeats_block(grid, block, _names_of(grid, region.header_rows)) else 0


def _kind_group(kind: str) -> str:
    return V_NUMBER if kind in (V_NUMBER, V_ERROR, V_MARKER) else V_DATE if kind in (V_DATE, V_PERIOD) else V_TEXT


def _fits_body(grid: Grid, r: int, region: _Region, roles: dict[int, tuple[str, tuple[str, ...]]]) -> bool:
    """A line called a header that holds figures, or a value spanning columns, and whose other cells fit the columns of the table open above it: a data line. A header names columns; this one's cells are what those columns hold, and a value spanning columns says one thing of each."""
    line = grid.rows[r]
    spanned = spanned_columns(line)
    if not spanned and not any(cell.kind == V_NUMBER and not year_number(cell.value) for cell in line.values()):
        return False
    own = {c: cell for c, cell in line.items() if c not in spanned}
    if not own:
        return False
    recent = [x for x in region.body if roles[x][0] == RECORD][-_FILTER_RECENT:]
    if len(recent) < 3:
        return False
    # A line styled as the lines around it are not is set apart by its author, whatever its cells hold.
    marks = _style_of(grid, r)
    if any(marks) and sum(1 for x in recent if _style_of(grid, x) == marks) * 2 < len(recent):
        return False
    fit = 0
    for c, cell in own.items():
        kinds = Counter(_kind_group(grid.rows[x][c].kind) for x in recent if c in grid.rows[x])
        if kinds and min(kinds, key=lambda k: (-kinds[k], k)) == _kind_group(cell.kind):
            fit += 1
    return fit >= _FIT_SHARE * len(own)


def _names_no_column(grid: Grid, block: list[int]) -> bool:
    """A later header block says the same thing down adjacent columns, on most of the columns past the first it fills: a
    header names each column apart from the one beside it (a line over the names repeats across the columns it spans,
    and the names under it differ), so lines that repeat one word across a record's figures ("f" where each figure is
    withheld, "yes" and "no" under each model's columns) are lines of the table above."""
    columns = sorted({c for r in block for c in grid.rows[r]})[1:]
    paths = {c: tuple(_label_of(grid.rows[r][c]).lower() if c in grid.rows[r] else "" for r in block) for c in columns}
    beside = sum(1 for c in columns if any(paths.get(c + step) == paths[c] for step in (-1, 1)))
    return len(columns) >= 2 and beside * 2 > len(columns)


def _names_its_columns(grid: Grid, header: list[int], block: list[int]) -> bool:
    """The header lines name at least two columns, and nearly every column the block's lines fill among them (a code line
    may name one column more: "INDEX" beside the codes of the columns named above it)."""
    named = {c for r in header for c in grid.rows[r]}
    filled = {c for r in block for c in grid.rows[r]}
    return len(named) >= 2 and len(filled & named) >= max(1, _FIT_SHARE * len(filled))


def _merged_down_to(grid: Grid, block: list[int], r: int) -> bool:
    """A cell of the block's lines is merged down to line r: one header cell written over every line it stands for
    ("characteristic" merged over the four lines of a header whose last holds "from" and "to"), so the lines it leaves
    blank between do not part them."""
    return any(grid.spans.get((r, c), (r, c))[0] in block for c in range(1, grid.width + 1))


def _regions(grid: Grid, roles: dict[int, tuple[str, tuple[str, ...]]]) -> list[_Region]:
    """Walk the filled lines: a new header block closes the table above it, unless it repeats that table's own header, its one line is a line of that table, or that table has no line yet (then it continues that header); lines with no header above them form a table of their own. A header line found to be data takes the record role here."""
    regions: list[_Region] = []
    current: _Region | None = None
    pending_titles: list[int] = []
    filled = grid.filled
    i = 0
    while i < len(filled):
        r = filled[i]
        role = roles[r][0]
        if role == HEADER:
            block = [r]
            while i + 1 < len(filled) and roles[filled[i + 1]][0] == HEADER and (filled[i + 1] - block[-1] <= 2 or _merged_down_to(grid, block, filled[i + 1])):
                i += 1
                block.append(filled[i])
            repeated = _repeated_lines(grid, block, current, roles) if current is not None and current.header_rows else 0
            if current is not None and current.header_rows and all(roles[x][0] == BAND for x in current.body) and not pending_titles and _names_its_columns(grid, current.header_rows, block):
                # Header lines with only blank lines or bands between them and nothing under the first, the later naming
                # no column the first leaves unnamed: one table's header (a units line, "-- Millions -- | -- Pounds --",
                # set two lines below the names it measures; a line of codes under the first section's band,
                # "Northeast" over "STATIONS | CMILES"). A title read as a header names no such columns. A band between
                # stays in the body: the first section.
                current.header_rows.extend(block)
            elif repeated:
                current.repeats.append(block[:repeated])
                for x in block[repeated:]:
                    roles[x] = (RECORD, (S_DATA_LINE,))
                    current.body.append(x)
            elif current is not None and ((len(block) == 1 or all(spanned_columns(grid.rows[x]) for x in block)) and all(_fits_body(grid, x, current, roles) for x in block)
                                          or current.header_rows and any(roles[x][0] == RECORD for x in current.body) and _names_no_column(grid, block)):
                for x in block:
                    roles[x] = (RECORD, (S_DATA_LINE,))
                    current.body.append(x)
            else:
                # A band directly over a header names the table under it, not the end of the one above.
                while current is not None and current.body and roles[current.body[-1]][0] == BAND:
                    pending_titles.insert(0, current.body.pop())
                current = _Region(header_rows=block, titles=pending_titles)
                pending_titles = []
                regions.append(current)
        elif role == TITLE:
            pending_titles.append(r)
        elif role == NOTE:
            if current is None:
                pending_titles.append(r)
            else:
                current.body.append(r)
        else:
            if current is None:
                current = _Region(titles=pending_titles)
                pending_titles = []
                regions.append(current)
            current.body.append(r)
        i += 1
    return regions


# The most the sums _Totals bounds can round away, per line summed and unit of the figures' size: a prefix sum, a
# difference of two and Python's own sum each round by at most n * 2**-53 of the magnitudes summed; this is over twice
# that, so a sum the bound sets apart is one the exact sum sets apart too.
_SUM_SLACK = 8e-16


class _Totals:
    """A region's printed lines in body order, and their figures by column (zero where a line holds no number) with
    running sums, so a tie between a line and the sum of a run of the others (_read_on, _closes_table) is added up
    exactly only where those sums leave it possible."""

    def __init__(self, grid: Grid, lines: list[int]):
        self.lines = lines
        self.columns = sorted({c for r in lines for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER})
        self.place = {c: i for i, c in enumerate(self.columns)}
        self.figures = np.zeros((len(lines), len(self.columns)))
        self.held = np.zeros((len(lines), len(self.columns)), dtype=bool)
        for i, r in enumerate(lines):
            for c, cell in grid.rows[r].items():
                if cell.kind == V_NUMBER:
                    self.figures[i, self.place[c]] = cell.value
                    self.held[i, self.place[c]] = True
        # Row i of each: over lines[:i].
        self.sums = np.concatenate([np.zeros((1, len(self.columns))), np.cumsum(self.figures, axis=0)])
        self.sizes = np.concatenate([np.zeros((1, len(self.columns))), np.cumsum(np.abs(self.figures), axis=0)])
        self.counts = np.concatenate([np.zeros((1, len(self.columns)), dtype=np.int64), np.cumsum(self.held, axis=0, dtype=np.int64)])
        self.bound = _SUM_SLACK * (len(lines) + 4)
        # (line index, span) of each column-sum formula a printed line holds.
        self.spans = [(i, shape.span) for i, r in enumerate(lines) for c in grid.rows[r]
                      if (shape := grid.shapes.get((r, c))) is not None and shape.kind == FX_AGG_COLUMN and shape.span] if grid.shapes else []

    def may_tie(self, c: int, first: int, last: int, value: float) -> bool:
        """Whether column c's figures over lines[first:last] can sum to within a cent of value: False only where the
        running sums prove they can't."""
        i = self.place[c]
        if self.counts[last, i] - self.counts[first, i] < 2:
            return False
        total = float(self.sums[last, i] - self.sums[first, i])
        bound = self.bound * (float(self.sizes[last, i]) + abs(value))
        return not (np.isfinite(total) and np.isfinite(bound) and abs(total - value) >= 0.01 + bound)


def _closes_table(grid: Grid, totals: _Totals, k: int, since: int, records: list[int] = (), later: list[int] = ()) -> bool:
    """A printed line that totals every printed line above it, in a table no later printed line adds it into, closes its table: its formula reads them all, or it ties to their sum. One printed line closes nothing: it may be the first section's. A total some later line reads is a level of the same table: by its formula, or by
    its figures, the sum of this total and the printed lines between them (_read_on).
    With no printed line above it, a total that ties to the sum of every record above closes its table too where a
    later printed line states it again: the lines between re-cut the same records (the EPA's national totals sum their
    thirteen tier 1 categories, and under them wildfires, the total without them and the four sectors end at the same
    total, fresh dev FD-0400; a state's counties, its total, then its congressional districts and the total again). A
    total no later line repeats is a section's ("Total supply" over a balance sheet's use lines, FD-0438).
    The total is totals.lines[k] and the printed lines above it in its table totals.lines[since:k]; records and later
    (the records above it and the lines below it) are read only where no printed line stands above it."""
    r = totals.lines[k]
    printed = totals.lines[since:k]
    if not printed and _ties_records(grid, r, records) and any(_repeats(grid, x, r) for x in later):
        return True
    if any(i > k and span[0] <= r <= span[1] for i, span in totals.spans):
        return False
    if _read_on(grid, totals, k):
        return False
    for c, cell in grid.rows[r].items():
        shape = grid.shapes.get((r, c))
        if printed and shape is not None and shape.kind == FX_AGG_COLUMN and shape.span and all(shape.span[0] <= p <= shape.span[1] for p in printed):
            return True
        # A tie counts only as far as it can't be chance: exact, nonzero, four digits.
        if len(printed) >= 2 and cell.kind == V_NUMBER and abs(cell.value) >= 1000 and totals.may_tie(c, since, k, cell.value):
            cells = [grid.rows[p][c] for p in printed if c in grid.rows[p] and grid.rows[p][c].kind == V_NUMBER]
            if len(cells) >= 2 and abs(sum(x.value for x in cells) - cell.value) < 0.01:
                return True
    return False


def _read_on(grid: Grid, totals: _Totals, k: int) -> bool:
    """Whether a later printed line adds total totals.lines[k] into its own sum, with the printed lines between them
    (_ties): a court table's "criminal code" sums the four offence groups above it, and "total criminal code offences"
    under it is the criminal code and the traffic offences after it, so the criminal code is a level of the table, not
    its end; cut there, "total offences" stood in another table from the offences it adds up (HiTab dev, 2026-12-04).
    Each later line's figure is checked against the running sums first; _ties adds up only the ones they leave
    possible."""
    lines = totals.lines
    later = slice(k + 1, len(lines))
    figures = totals.figures[later]
    sums = totals.sums[later] - totals.sums[k]
    bound = totals.bound * (totals.sizes[later] + np.abs(figures))
    apart = np.isfinite(sums) & np.isfinite(bound) & (np.abs(sums - figures) >= 0.01 + bound)
    near = totals.held[later] & (np.abs(figures) >= 1000) & (totals.counts[later] - totals.counts[k] >= 2) & ~apart
    at, place = np.nonzero(near)
    return any(_ties(grid, lines[k + 1 + j], totals.columns[i], lines[k:k + 1 + j]) for j, i in zip(at.tolist(), place.tolist()))


def _ties(grid: Grid, r: int, c: int, rows: list[int]) -> bool:
    """Line r's figure in column c is the sum of the figures of rows there, two at least, to the cent, and of four
    digits: a tie that can't be chance."""
    cell = grid.rows[r].get(c)
    if cell is None or cell.kind != V_NUMBER or abs(cell.value) < 1000:
        return False
    cells = [grid.rows[p][c] for p in rows if c in grid.rows[p] and grid.rows[p][c].kind == V_NUMBER]
    return len(cells) >= 2 and abs(sum(x.value for x in cells) - cell.value) < 0.01


def _ties_records(grid: Grid, r: int, records: list[int]) -> bool:
    """A total over two records or more ties to their sum in some column."""
    return len(records) >= 2 and any(_ties(grid, r, c, records) for c in grid.rows[r])


def _repeats(grid: Grid, x: int, r: int) -> bool:
    """Later line x states total r's figures again: every figure of four digits r holds, x holds to the cent, two at
    least."""
    held = [(c, cell.value) for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER and abs(cell.value) >= 1000]
    again = grid.rows[x]
    return len(held) >= 2 and all(c in again and again[c].kind == V_NUMBER and abs(again[c].value - value) < 0.01 for c, value in held)


def _split_at_closing_totals(grid: Grid, regions: list[_Region], roles: dict[int, tuple[str, tuple[str, ...]]]) -> list[_Region]:
    """Records that resume after a table's closing total, with no header of their own, are another table on the same header."""
    out: list[_Region] = []
    for region in regions:
        current = region
        body = region.body
        at_totals = [at for at, r in enumerate(body) if roles[r][0] == TOTAL] if region.header_rows else []
        if at_totals:
            totals = _Totals(grid, [body[at] for at in at_totals])
            records_after = [0] * (len(body) + 1)     # the record lines in body[at:]
            for at in range(len(body) - 1, -1, -1):
                records_after[at] = records_after[at + 1] + (roles[body[at]][0] == RECORD)
            since = 0      # the printed lines above the next total in its table: totals.lines[since:k]
            for k, at in enumerate(at_totals):
                if records_after[at + 1] < 2:
                    continue
                r = body[at]
                alone = since == k
                if _closes_table(grid, totals, k, since, [x for x in current.body if x < r and roles[x][0] == RECORD] if alone else (), body[at + 1:] if alone else ()):
                    later = body[at + 1:]
                    keep = set(current.body) - set(later)
                    nearby = [rows for rows in current.repeats if rows[0] > r]
                    out.append(_Region(region.header_rows, [x for x in current.body if x in keep], [rows for rows in current.repeats if rows[0] < r], current.titles))
                    current = _Region(region.header_rows, later, nearby, [])
                    since = k + 1
        out.append(current)
    return out


def _title_lines(grid: Grid, region: _Region, holds=lambda column: True, header_rows: list[int] | None = None) -> list[int]:
    """The table's own header lines that title its first block: an upper line none of whose cells comes back in any repeat, while the lines under it do."""
    header_rows = region.header_rows if header_rows is None else header_rows
    names: dict[int, set[str]] = {}
    for h in header_rows:
        for c, cell in grid.rows[h].items():
            names.setdefault(c, set()).add(_label_of(cell).lower())
    titles: set[int] = set()
    for rows in region.repeats:
        for at, r in enumerate(rows):
            cells = [cell for c, cell in grid.rows[r].items() if holds(c)]
            new = [cell for cell in cells if _label_of(cell).lower() not in names.get(cell.col, ())]
            aligned = len(header_rows) - len(rows) + at
            if cells and len(new) == len(cells) and at + 1 < len(rows) and 0 <= aligned < len(header_rows) - 1:
                titles.add(header_rows[aligned])
    return sorted(titles)


def _blocks_under_titles(grid: Grid, region: _Region, columns: list[int]) -> list[_Block]:
    """Side-by-side blocks with no gutter between them: a title line with one cell per block, the names under each title repeating. COB PURCHASES over MW, Price and COB SALES over MW, Price are two tables."""
    for title in _title_lines(grid, region):
        starts = sorted(grid.rows[title])
        if len(starts) < 2:
            continue
        below = grid.rows[region.header_rows[-1]]
        ends = [nxt - 1 for nxt in starts[1:]] + [columns[-1]]
        spans = [[(c - first, _label_of(below[c]).lower()) for c in sorted(below) if first <= c <= last] for first, last in zip(starts, ends)]
        if spans[0] and all(span == spans[0] for span in spans):
            return [_Block(first, last, tuple(c for c in columns if c < starts[0])) for first, last in zip(starts, ends)]
    return []


def _column_groups(grid: Grid, region: _Region, roles: dict[int, tuple[str, tuple[str, ...]]]) -> list[_Block]:
    """Side-by-side blocks: columns cut at blank gutters, each block with its own key column and a measure of its own or lines of its own; or names repeating in order (A B | A B) with any column left of them going with every block. One block when the region is one table. Every column used lands in a block."""
    rows = region.header_rows + region.body
    used: set[int] = set()
    for r in rows:
        used.update(grid.rows[r])
    if not used:
        return []
    columns = sorted(used)
    if not region.header_rows:
        return [_Block(columns[0], columns[-1])]
    groups: list[list[int]] = [[columns[0]]]
    for c in columns[1:]:
        if c == groups[-1][-1] + 1:
            groups[-1].append(c)
        else:
            groups.append([c])
    # A group across a gutter that the header names nothing of, filled on a few of the table's lines, is not the
    # table's: a small block set beside it, level with a line or two ("CMILES | PMILES" over the national totals, right
    # of two states' lines). It is a block of its own.
    named = {c for h in region.header_rows for c in grid.rows[h]}
    sides = [g for g in groups[1:] if not named.intersection(g)
             and sum(1 for r in region.body if any(c in grid.rows[r] for c in g)) < _SIDE_LINES * len(region.body)]
    apart = [_Block(g[0], g[-1], apart=True) for g in sides]
    groups = [g for g in groups if g not in sides]
    columns = [c for g in groups for c in g]
    whole = [_Block(columns[0], columns[-1]), *apart]
    record_rows = [r for r in region.body if roles[r][0] == RECORD]

    def lines_of(group: list[int]) -> set[int]:
        return {r for r in record_rows if any(c in grid.rows[r] for c in group)}

    def has_own_key(group: list[int]) -> bool:
        if len(group) < 2:
            return False
        lines = lines_of(group)
        if len(lines) < 2:
            return False
        lead = sum(1 for r in lines if (cell := grid.rows[r].get(group[0])) is not None and cell.kind in (V_TEXT, V_DATE, V_PERIOD))
        named = sum(1 for c in group if any(c in grid.rows[h] for h in region.header_rows))
        return lead * 10 >= len(lines) * 6 and named >= 2

    def has_measure(group: list[int]) -> bool:
        for c in group:
            cells = [grid.rows[r][c] for r in record_rows if c in grid.rows[r]]
            if len(cells) >= 2 and sum(1 for cell in cells if cell.kind == V_NUMBER) * 2 >= len(cells):
                return True
        return False

    def lines_up(a: list[int], b: list[int]) -> bool:
        here, there = lines_of(a), lines_of(b)
        return bool(here) and len(here & there) >= _LINED_UP * len(here)

    merged: list[list[int]] = []
    for group in groups:
        if merged and not has_own_key(group):
            merged[-1].extend(group)
        else:
            merged.append(list(group))
    # A block with no measure on the same lines as its neighbour is that neighbour's labels, across a spacer column.
    at = 0
    while len(merged) >= 2 and at < len(merged):
        neighbour = at - 1 if at else 1
        if not has_measure(merged[at]) and lines_up(merged[at], merged[neighbour]):
            merged[neighbour] = sorted(merged[neighbour] + merged[at])
            del merged[at]
            at = 0
            continue
        at += 1
    if len(merged) >= 2 and has_own_key(merged[0]):
        return [*(_Block(g[0], g[-1]) for g in merged), *apart]
    # Blocks that share the key columns left of them hold the same lines. Where the header names them apart ("women"
    # and "men", each over sample size, % and a confidence interval), its names are a level of one table's header,
    # which tells its columns apart (engine/program/index.py TableIndex.header_sets), not tables of their own. Blocks
    # each with a key column of its own (COB PURCHASES and COB SALES, each listing its deals) are lists of their own,
    # and blocks nothing names apart stay blocks (a family by their number, families.py).
    if titled := _blocks_under_titles(grid, region, columns):
        return whole if titled[0].shared else [*titled, *apart]
    names = _names_of(grid, region.header_rows)
    named = sorted(names)
    texts = [names[c] for c in named]
    for size in range(2, len(named) // 2 + 1):
        # All names alike is a run of peers, not blocks.
        if len(named) % size == 0 and len(set(texts[:size])) >= 2 and all(texts[k:k + size] == texts[:size] for k in range(0, len(named), size)):
            starts = [named[k] for k in range(0, len(named), size)]
            ends = [nxt - 1 for nxt in starts[1:]] + [columns[-1]]
            left = tuple(c for c in columns if c < starts[0])
            if left and _named_apart(grid, region.header_rows, starts, ends):
                return whole
            return [*(_Block(first, last, left) for first, last in zip(starts, ends)), *apart]
    return whole


def _named_apart(grid: Grid, header_rows: list[int], starts: list[int], ends: list[int]) -> bool:
    """A line of the header above the names each block repeats tells every block apart: their columns' header paths
    differ block from block ("women" over one run of sample size and %, "men" over the next)."""
    paths = _header_paths(grid, header_rows, list(range(starts[0], ends[-1] + 1)))
    runs = {tuple(tuple(paths[c][0]) for c in range(first, last + 1)) for first, last in zip(starts, ends)}
    return len(runs) == len(starts)


_NUMBERED_COLUMNS = 5     # a numbering line numbers at least this many columns


def _numbers_columns(grid: Grid, r: int, span: list[int]) -> bool:
    """Header line r numbers the columns: at least _NUMBERED_COLUMNS whole numbers, every cell it holds in the span,
    each one more than the one before for each column further right (1, 2, 3 ... under a statistics table's
    header)."""
    cells = sorted((c, cell) for c, cell in grid.rows[r].items() if c in span)
    if len(cells) < _NUMBERED_COLUMNS or any(cell.kind != V_NUMBER or cell.value != int(cell.value) for _, cell in cells):
        return False
    return all(b.value - a.value == d - c for (c, a), (d, b) in zip(cells, cells[1:]))


def _without_numbering(grid: Grid, header_rows: list[int], span: list[int]) -> list[int]:
    """The header lines that name the columns: a line that numbers them names none where the lines above it already give
    each column it numbers a name of its own (the IRS's excise taxes printed 1 to 42 under their years, and the years
    were read "2015 32", no year: fresh dev FD-0422, 2026-12-03). Where the lines above leave columns it numbers
    alike ("Week" over 1, 2, 3), the numbers are their names."""
    out = list(header_rows)
    for r in header_rows:
        if not _numbers_columns(grid, r, span):
            continue
        rest = [x for x in out if x != r]
        paths = _header_paths(grid, rest, span)
        numbered = [c for c in grid.rows[r] if c in span]
        named = [tuple(word.lower() for word in paths[c][0]) for c in numbered]
        if all(named) and len(set(named)) == len(named):
            out = rest
    return out


def _header_paths(grid: Grid, header_rows: list[int], span: list[int]) -> dict[int, tuple[list[str], list[str]]]:
    """Each column's name path and the addresses it came from: a merge gives its text to the columns it spans; on an upper line of a block, a label carries right over the columns the line below names, until the next label, and no further than its group: a label of a line above it starts another ("by quarter ending—" and its dates under "2008" stop where "2009" stands over its own column; carried on, every later year was named by 2008's last quarter, the IRS's excise taxes by fiscal year, 2026-12-02)."""
    paths: dict[int, tuple[list[str], list[str]]] = {c: ([], []) for c in span}
    inside = set(span)
    for at, r in enumerate(header_rows):
        line = grid.rows[r]
        lower = set()
        for below in header_rows[at + 1:]:
            lower.update(grid.rows[below])
        starts = set()
        for above in header_rows[:at]:
            starts.update(grid.rows[above])
        held: Cell | None = None
        upper_is_sparse = bool(lower) and len([c for c in line if c in inside]) < len([c for c in lower if c in inside])
        previous = None
        for c in span:
            if (previous is not None and c != previous + 1) or (c in starts and c not in line):
                held = None
            previous = c
            cell = line.get(c)
            if cell is None:
                source = grid.spans.get((r, c))
                if source is not None and source[0] == r:
                    cell = line.get(source[1])
                elif source is not None and source[0] in grid.rows:
                    cell = grid.rows[source[0]].get(source[1])
            if cell is not None:
                held = cell
            elif held is not None and upper_is_sparse and c in lower:
                cell = held
            else:
                held = None
            if cell is None:
                continue
            words = _label_of(cell)
            path, sources = paths[c]
            if not path or path[-1].lower() != words.lower():
                path.append(words)
                sources.append(cell.address)
    return paths


def _unique_names(paths: dict[int, tuple[list[str], list[str]]], columns: list[int]) -> list[str]:
    seen: Counter = Counter()
    names = []
    for c in columns:
        base = " ".join(paths[c][0]) or column_letter(c)
        seen[base.lower()] += 1
        names.append(base if seen[base.lower()] == 1 else f"{base} [{column_letter(c)}]")
    return names


def _stray_kind(cell: Cell, header_name: str) -> str | None:
    """What a cell is when it does not fit its column's type."""
    if cell.kind == V_ERROR:
        return STRAY_ERROR
    if cell.kind == V_MARKER:
        return STRAY_MARKER
    if cell.kind in (V_DATE, V_PERIOD):
        return STRAY_DATE
    if cell.kind == V_BOOL:
        return STRAY_LABEL
    if cell.kind == V_NUMBER:
        return STRAY_LABEL
    text = str(cell.value)
    if text.lower() == header_name.lower():
        return STRAY_REPEATED_HEADER
    if number_with_word(text) is not None:
        return STRAY_NUMBER_WITH_WORD
    if len(text) > 40 or len(text.split()) >= 6:
        return STRAY_NOTE
    return STRAY_LABEL


def _quantity_unit(cells: list[Cell], counted: int) -> str | None:
    """The one unit at least 4 in 5 of a column's counted cells state after a number ("1,370 tons"), or None. Different
    words after numbers ("10 Main St", "22 Oak Ave") are not a unit."""
    if len(cells) < 3:
        return None
    read: dict[str, tuple[float, str] | None] = {}      # each distinct text read once
    for cell in cells:
        if cell.kind == V_TEXT and (text := str(cell.value)) not in read:
            read[text] = quantity_of(text)
    units = Counter(quantity[1] for cell in cells if cell.kind == V_TEXT and (quantity := read[str(cell.value)]) is not None)
    if not units:
        return None
    unit, held = min(units.items(), key=lambda item: (-item[1], item[0]))
    return unit if held * 5 >= counted * 4 else None


def _type_column(column: Column, cells: list[Cell], strays: list[Stray], tab: str) -> bool:
    """A column's type by its majority, markers aside; cells of a typed column that do not fit are set apart by kind and stay on their lines.
    Whether a cell was retyped: read as a number of the column's unit, or as a date its digits write."""
    counts = Counter(cell.kind for cell in cells)
    column.filled = len(cells)
    column.distinct = len({str(cell.value) for cell in cells})
    counted = len(cells) - counts[V_MARKER] - counts[V_ERROR]
    if not cells:
        column.kind, column.role = V_BLANK, SPACER
        return False
    if counted <= 0:
        column.kind, column.role = V_TEXT, LABEL
        return False
    top = V_NUMBER if counts[V_NUMBER] * 2 >= counted and counts[V_NUMBER] else V_DATE if counts[V_DATE] * 2 >= counted and counts[V_DATE] else V_PERIOD if counts[V_PERIOD] * 2 >= counted and counts[V_PERIOD] else None
    unit = _quantity_unit(cells, counted) if top is None else None
    if unit is not None:     # "1,370 tons", "20 knots": numbers of one unit; each reads its number and shows the sheet's text
        for cell in cells:
            quantity = quantity_of(str(cell.value)) if cell.kind == V_TEXT else None
            if quantity is not None and quantity[1] == unit:
                cell.kind, cell.value = V_NUMBER, quantity[0]
        top, column.unit = V_NUMBER, unit
    dated = top == V_NUMBER and counts[V_NUMBER] == counted and _digit_dates(cells)
    top = dated or top
    if top is None:
        top_share = max(counts[V_TEXT], 0) * 2 >= counted
        column.kind = V_TEXT if top_share else MIXED
    else:
        column.kind = top
    if top in (V_NUMBER, V_DATE, V_PERIOD) and len(cells) >= 3:
        for cell in cells:
            if cell.kind != top and not (top in (V_DATE, V_PERIOD) and cell.kind in (V_DATE, V_PERIOD)):
                cell.stray = _stray_kind(cell, column.name)
                strays.append(Stray(cell.address, tab, cell.row, column.position, cell.stray, cell.raw))
    if top == V_NUMBER:
        numbers = [cell for cell in cells if cell.kind == V_NUMBER]
        shapes = Counter(cell.shape for cell in numbers)
        formats = Counter(cell.format_kind for cell in numbers)
        column.format_kind = min(formats, key=lambda f: (-formats[f], f))
        if shapes[FX_AGG_ROW] * 2 >= len(numbers):
            column.role = ROW_TOTAL
        elif shapes[FX_ROW_ARITH] * 2 >= len(numbers):
            column.role = DERIVED
        else:
            column.role = MEASURE
    elif top == V_DATE:
        column.role = DATE
    elif top == V_PERIOD:
        column.role = PERIOD
    else:
        column.role = KEY if column.distinct * 10 >= len(cells) * 9 else LABEL
    return unit is not None or bool(dated)


def _digit_dates(cells: list[Cell]) -> str | None:
    """A column of whole numbers that each write a month (202404) or each a day (20240115) in digits with no mark is a
    column of dates: its cells become those periods and print as the month or the day they are ("2024-04",
    "2024-01-15"), as a typed date prints. Only where every number of the column reads so, _DIGIT_DATES_FEWEST or more
    and three different ones or more: twelve counts all ending 01 to 12 under a year from 1800 to 2100 are no chance, one
    such number is. Returns the column's kind (V_PERIOD or V_DATE), or None. NOAA's monthly series write their months so
    ("Date" 189512, 189601, ...): no condition kept a year's months and "Date is above 12" was built (fresh dev,
    2026-11-29)."""
    numbers = [cell for cell in cells if cell.kind == V_NUMBER]
    if len(numbers) < _DIGIT_DATES_FEWEST or len({cell.value for cell in numbers}) < 3:
        return None
    periods = [digit_period(cell.value) for cell in numbers]
    if not all(periods) or len({period.kind for period in periods}) != 1:
        return None
    day = periods[0].kind == P_DAY
    for cell, period in zip(numbers, periods):
        written = period.start if day else period.start[:7]
        cell.kind, cell.value, cell.period, cell.raw = (V_DATE if day else V_PERIOD), written, period, written
        cell.format_kind = F_DATE if day else F_GENERAL
    return V_DATE if day else V_PERIOD


def _part_columns(columns: list[Column], records: list[Line], printed: list[Line]) -> list[Column]:
    """A text column whose cells write figures ("3–2", "W 55-7", "1996–97", "1st", "12.9 (55.2)") gets one number column
    per figure place that at least 4 in 5 of its counted data cells hold: "Score #1" holds each cell's first figure,
    "Score #2" its second (engine/sheet/values.py cell_figures: digits and marks only, no word; a code that only ends in
    a figure, "p1", holds none). Each part cell traces to
    the cell it was read from; the column itself is unchanged, and the parts are not the sheet's own columns (col -1).
    A column of prose that holds a figure ("Apollo 13", "10 Main St") gets none: its typical cell must be figures,
    FIGURE_SHARE of its marks digits."""
    parts: list[Column] = []
    names = {column.name for column in columns}
    shares: dict[str, float] = {}               # figure_share and cell_figures of each distinct text, read once
    read: dict[str, tuple[float, ...]] = {}

    def figures_in(text: str) -> tuple[float, ...]:
        if text not in read:
            read[text] = cell_figures(text)
        return read[text]
    for column in columns:
        if column.kind not in (V_TEXT, MIXED) or column.role == SECTION_LABEL:
            continue
        cells = [line.cells[column.position] for line in records if column.position in line.cells and line.cells[column.position].row == line.row]
        counted = [cell for cell in cells if cell.kind not in (V_MARKER, V_ERROR, V_BLANK)]
        texts = [str(cell.value) for cell in counted if cell.kind == V_TEXT]
        if len(counted) < 3 or not texts:
            continue
        for text in texts:
            if text not in shares:
                shares[text] = figure_share(text)
        if sorted(shares[text] for text in texts)[len(texts) // 2] < FIGURE_SHARE:
            continue
        held = [len(figures_in(str(cell.value))) if cell.kind == V_TEXT else 1 if cell.kind == V_NUMBER else 0 for cell in counted]
        for place in range(1, _PARTS_MOST + 1):
            if sum(count >= place for count in held) * 5 < len(counted) * 4:
                break
            name = f"{column.name} {PART_MARK}{place}"
            if name in names:
                continue
            position = len(columns) + len(parts)
            filled, seen = 0, set()
            for line in (*records, *printed):
                cell = line.cells.get(column.position)
                if cell is None or cell.row != line.row:
                    continue
                figures = figures_in(str(cell.value)) if cell.kind == V_TEXT else (float(cell.value),) if cell.kind == V_NUMBER and not isinstance(cell.value, bool) else ()
                if len(figures) < place:
                    continue
                value = figures[place - 1]
                line.cells[position] = Cell(row=cell.row, col=cell.col, raw=f"{value:g}" if abs(value) < 1e15 else str(value), kind=V_NUMBER, value=value)
                if line.role not in PRINTED_ROLES:
                    filled += 1
                    seen.add(value)
            names.add(name)
            parts.append(Column(position=position, col=-1, letter="", name=name, path=(*(column.path or (column.name,)), f"{PART_MARK}{place}"),
                                role=MEASURE, kind=V_NUMBER, format_kind=F_GENERAL, filled=filled, distinct=len(seen)))
        mark = _mark_part(column, counted, records, printed, len(columns) + len(parts), names) if any(held) else None
        if mark is not None:
            names.add(mark.name)
            parts.append(mark)
    return parts


def heading_years(lines: list[Line]) -> dict[tuple[str, int], int]:
    """{(tab, row): the one year a line stands under}: its heading's (section_year), else the year the last line above
    it in its table names when that line holds nothing but its label ("Year 2023" or 1992 over "January", a heading a
    sheet's flat CSV keeps as a line of its own, with no merge or style to set it apart), until a label-only line that
    names no year ("Annual Totals"). A label-only line itself stands under none."""
    out: dict[tuple[str, int], int] = {}
    held: int | None = None
    for line in sorted(lines, key=lambda line: (line.tab, line.row)):
        own = [cell for cell in line.cells.values() if cell.row == line.row]
        if len(own) == 1 and own[0].kind in (V_TEXT, V_NUMBER):
            value = own[0].value
            held = section_year((str(value),)) if own[0].kind == V_TEXT else int(value) if year_number(value) else None
            continue
        year = section_year(line.section) if line.section else None
        year = held if year is None else year
        if year is not None:
            out[(line.tab, line.row)] = year
    return out


def _section_months(columns: list[Column], records: list[Line], printed: list[Line], typed: Mapping[str, str]) -> list[Column]:
    """A label column whose cells name a month and no year, on lines under a heading that names one year ("Year 2024"
    over "January" to "December", "2026" over "January . . ."; heading_years), gets a period column: each such line's
    month in its heading's year (2024-04), the cell printing as the sheet wrote it ("April"). A condition then reads the
    months of a year or a run of them ("April through June of 2024"); a line of the column that names no single month
    (an annual line, "Jan. - Dec.") holds none, so the months are never counted with the line that adds them up. The
    month a cell names is the workbook loading's reading (typed: cell text -> "--MM", engine/program/dates.py). Only
    where _SECTION_MONTHS_FEWEST lines or more hold one. Named as part columns are, the column's name, PART_MARK and
    SECTION_MARK ("Period #§"); each cell traces to the label it was read from."""
    out: list[Column] = []
    if not typed:
        return out
    years = heading_years([*records, *printed])
    names = {column.name for column in columns}
    for column in columns:
        if column.col < 0 or column.kind not in (V_TEXT, MIXED):
            continue
        found: list[tuple[Line, Cell, str]] = []
        for line in (*records, *printed):
            cell = line.cells.get(column.position)
            if cell is None or cell.row != line.row or cell.kind != V_TEXT:
                continue
            month = typed.get(clean(str(cell.value)))
            year = years.get((line.tab, line.row)) if month and month.startswith(MONTH_ALONE) else None
            if year is not None:
                found.append((line, cell, f"{year}-{month[len(MONTH_ALONE):]}"))
        name = f"{column.name} {PART_MARK}{SECTION_MARK}"
        if len(found) < _SECTION_MONTHS_FEWEST or name in names:
            continue
        position = len(columns) + len(out)
        filled, seen = 0, set()
        for line, cell, month in found:
            line.cells[position] = Cell(row=cell.row, col=cell.col, raw=cell.raw, kind=V_PERIOD, value=cell.value, period=parse_period(month))
            if line.role not in PRINTED_ROLES:
                filled += 1
                seen.add(month)
        names.add(name)
        out.append(Column(position=position, col=-1, letter="", name=name, path=(*(column.path or (column.name,)), SECTION_MARK),
                          role=PERIOD, kind=V_PERIOD, format_kind=F_GENERAL, filled=filled, distinct=len(seen)))
    return out


_OPENING_LETTERS = re.compile(r"^\W*([^\W\d_]+)")     # the run of letters, of any script, a cell opens with
_MARKS_MOST = 3


def _mark_part(column: Column, counted: list[Cell], records: list[Line], printed: list[Line], position: int, names: set[str]) -> Column | None:
    """A column of figure cells that open with a few letters the lines share gets them as a text part: "Result #" holds
    "W" of "W 13–7" and "L" of "L 28–3", what each game's result was, beside "Result #1" and "Result #2", its scores; a
    cell with no figure ("Bye") holds its own letters. Only where at least 4 in 5 counted cells open with letters, at
    least two different ones (lines told apart, not one word every line writes) and no more than _MARKS_MOST or one for
    every five such cells, and each held by two cells on average (a mark lines share, not a name, a month, a place or a
    code each line writes)."""
    name = f"{column.name} {PART_MARK}"
    opening = [m.group(1) for cell in counted if cell.kind == V_TEXT and (m := _OPENING_LETTERS.match(str(cell.value)))]
    distinct = {word.casefold() for word in opening}
    if name in names or len(opening) * 5 < len(counted) * 4 or not 2 <= len(distinct) <= min(max(_MARKS_MOST, len(opening) // 5), len(opening) // 2):
        return None
    filled, seen = 0, set()
    for line in (*records, *printed):
        cell = line.cells.get(column.position)
        if cell is None or cell.row != line.row or cell.kind != V_TEXT or not (m := _OPENING_LETTERS.match(str(cell.value))):
            continue
        line.cells[position] = Cell(row=cell.row, col=cell.col, raw=m.group(1), kind=V_TEXT, value=m.group(1))
        if line.role not in PRINTED_ROLES:
            filled += 1
            seen.add(m.group(1).casefold())
    return Column(position=position, col=-1, letter="", name=name, path=(*(column.path or (column.name,)), PART_MARK),
                  role=LABEL, kind=V_TEXT, format_kind=F_GENERAL, filled=filled, distinct=len(seen))


def _unit_of(column: Column) -> str:
    if column.format_kind == F_CURRENCY:
        return "$"
    if column.format_kind == F_PERCENT:
        return "%"
    m = _UNIT_IN_NAME.search(column.name)
    return m.group(1) if m else ""


def _ties_to_others(member: Column, others: list[Column], records: list[Line]) -> bool:
    """A member whose value is the sum of the members before it, on most lines where it holds a nonzero figure: it adds up its axis, so it is no peer of what it adds."""
    if len(others) < 2:
        return False
    nonzero = tied = 0
    for line in records:
        cell = line.cells.get(member.position)
        if cell is None or cell.kind != V_NUMBER or not cell.value:
            continue
        nonzero += 1
        total = sum(c.value for o in others if (c := line.cells.get(o.position)) is not None and c.kind == V_NUMBER)
        tied += abs(total - cell.value) < 0.01
    return nonzero >= 3 and tied >= _AXIS_TIE_SHARE * nonzero


_ROW_TOTAL_MEMBERS = 4     # a printed row total adds at least this many figure columns beside it


def _adds_up(total: Column, others: list[Column], records: list[Line]) -> list[Column]:
    """The columns of ``others`` that ``total`` adds up, none when it is no total of them. It is their sum on most
    lines where it holds a nonzero figure (_AXIS_TIE_SHARE of at least three): of all of them, or of all but one, the
    same one on those lines, while at least _ROW_TOTAL_MEMBERS are added. Or it is their mean, of all that hold a
    figure on the line: a printed average of its line ("Average FY 2023" after twelve months) is a summary of the
    columns beside it as a total is."""
    nonzero = whole = mean = 0
    without: Counter = Counter()
    for line in records:
        cell = line.cells.get(total.position)
        if cell is None or cell.kind != V_NUMBER or not cell.value:
            continue
        nonzero += 1
        held = {o.position: c.value for o in others if (c := line.cells.get(o.position)) is not None and c.kind == V_NUMBER}
        over = sum(held.values()) - cell.value
        whole += abs(over) < 0.01
        mean += len(held) >= _ROW_TOTAL_MEMBERS and abs(sum(held.values()) / len(held) - cell.value) < 0.005
        for position, value in held.items():
            if value and abs(over - value) < 0.01:
                without[position] += 1
    if nonzero < 3:
        return []
    if len(others) >= _ROW_TOTAL_MEMBERS and max(whole, mean) >= _AXIS_TIE_SHARE * nonzero:
        return list(others)
    if len(others) > _ROW_TOTAL_MEMBERS and without:
        left_out, lines = min(without.items(), key=lambda item: (-item[1], item[0]))
        if lines >= _AXIS_TIE_SHARE * nonzero:
            return [column for column in others if column.position != left_out]
    return []


def _printed_row_totals(columns: list[Column], records: list[Line]) -> None:
    """A figure column that prints the sum, or the mean, of the run of figure columns beside it, with no formula and
    whatever its header says: all of the run, or for a sum all but one of them ("United States (excludes Washington, DC)" before fifty states
    and Washington, DC; "which state collected the most" read the United States as the largest state, 2026-11-28). It
    stands at an end of its run. It is marked ROW_TOTAL: it adds up its peers and is none of them."""
    runs: list[list[Column]] = []
    run: list[Column] = []
    for column in columns:
        if column.kind == V_NUMBER and column.role == MEASURE:
            run.append(column)
        elif column.role == SPACER or not column.filled:
            continue
        else:
            runs.append(run)
            run = []
    runs.append(run)
    for run in runs:
        if len(run) <= _ROW_TOTAL_MEMBERS:
            continue
        for total, others in ((run[0], run[1:]), (run[-1], run[:-1])):
            added = _adds_up(total, others, records)
            if added:
                total.role, total.adds = ROW_TOTAL, tuple(column.position for column in added)
                break


def _true_members(members: list[Column], records: list[Line]) -> list[Column]:
    """An axis's members, without those that print a total of the others: one that ties to those before it. It is marked as what it is."""
    kept: list[Column] = []
    for column in members:
        if _ties_to_others(column, kept, records):
            column.role, column.adds = ROW_TOTAL, tuple(member.position for member in kept)
        else:
            kept.append(column)
    return kept


def _format_family(column: Column) -> str:
    return F_NUMBER if column.format_kind in (F_GENERAL, F_NUMBER) else column.format_kind


def _flag_axes(columns: list[Column], records: list[Line], taken: set[int]) -> list[Axis]:
    """Runs of 3+ text columns marking the same few short values, Y and N across: peers a question counts over. Spacers do not break a run."""
    axes: list[Axis] = []
    run: list[Column] = []
    seen: set[str] = set()

    def close() -> None:
        if len(run) >= 3:
            axes.append(Axis(AXIS_FLAG, "", tuple(c.position for c in run)))

    for column in columns:
        if column.role == SPACER:
            continue
        values = {str(line.cells[column.position].value) for line in records if column.position in line.cells}
        flag = column.position not in taken and column.kind == V_TEXT and 1 <= len(values) <= _FLAG_VALUES and all(len(v) <= _FLAG_LENGTH for v in values)
        if flag and run and values & seen and len(values | seen) <= _FLAG_VALUES:
            run.append(column)
            seen |= values
        else:
            close()
            run, seen = ([column], set(values)) if flag else ([], set())
    close()
    return axes


def _axes(columns: list[Column], header_grain: dict[int, str | None], sequence_numbers: dict[int, float], records: list[Line]) -> tuple[Axis, ...]:
    """Peer columns: 3+ number columns of one grain in a run named by periods (a month with nothing in it yet is still a month), or a sequence 1, 2, 3; else 3+ number columns of one format under one group label, or beside a column named total; else text columns marking the same few values. A member that prints a total of the others is no peer."""
    axes: list[Axis] = []
    taken: set[int] = set()
    numeric = [c for c in columns if c.kind == V_NUMBER]
    runs: list[list[Column]] = []
    since: list[Column] = []      # the run's members since its last total column
    for column in columns:
        if column.kind not in (V_NUMBER, V_BLANK) or not header_grain.get(column.position):
            continue
        between = columns[runs[-1][-1].position + 1:column.position] if runs else []
        # a figure column between two members that adds up the members since the run's last such column ("Q1" after three
        # months, whatever its header says) is the run's total, not a break: marked so, it stays out of the axis
        totals = [c for c in between if c.kind == V_NUMBER and c.filled and _ties_to_others(c, since, records)]
        if runs and all(c.role == SPACER or c.position in {x.position for x in runs[-1]} or not c.filled or c in totals for c in between):
            for c in totals:
                c.role, c.adds = ROW_TOTAL, tuple(member.position for member in since)
            runs[-1].append(column)
            since = [column] if totals else since + [column]
        else:
            runs.append([column])
            since = [column]
    for run in runs:
        grains = Counter(header_grain[c.position] for c in run)
        for grain in sorted(grains, key=lambda g: min(c.position for c in run if header_grain[c.position] == g)):
            members = _true_members([c for c in run if header_grain[c.position] == grain], records)
            if len(members) >= 3:
                shared = {tuple(c.path[:-1]) for c in members}
                axes.append(Axis(AXIS_PERIOD, " ".join(shared.pop()) if len(shared) == 1 else "", tuple(c.position for c in members)))
                taken.update(c.position for c in members)
    run: list[Column] = []
    for column in numeric:
        value = sequence_numbers.get(column.position)
        if value is not None and column.position not in taken and (not run or value == sequence_numbers[run[-1].position] + 1):
            run.append(column)
        else:
            if len(run) >= 3:
                axes.append(Axis(AXIS_SEQUENCE, "", tuple(c.position for c in run)))
                taken.update(c.position for c in run)
            run = [column] if value is not None and column.position not in taken else []
    if len(run) >= 3:
        axes.append(Axis(AXIS_SEQUENCE, "", tuple(c.position for c in run)))
        taken.update(c.position for c in run)
    groups: dict[str, list[Column]] = {}
    for column in numeric:
        if len(column.path) >= 2 and column.position not in taken:
            groups.setdefault(column.path[0].lower(), []).append(column)
    for key in sorted(groups, key=lambda k: groups[k][0].position):
        members = _true_members(groups[key], records)
        if len(members) >= 3 and len({_format_family(c) for c in members}) == 1:
            axes.append(Axis(AXIS_GROUP, members[0].path[0], tuple(c.position for c in members)))
            taken.update(c.position for c in members)
    flags = _flag_axes(columns, records, taken)
    axes.extend(flags)
    taken.update(p for axis in flags for p in axis.positions)
    for column in columns:
        if column.position in taken and column.role != ROW_TOTAL:
            column.role = PEER
    return tuple(sorted(axes, key=lambda a: a.positions[0]))


def _as_of_in(text: str) -> Period | None:
    for m in _DATE_IN_TEXT.finditer(text):
        period = parse_period(m.group(0))
        if period is not None and period.start is not None:
            return period
    return None


def _context(grid: Grid, tab: str, title_rows: list[int]) -> Context:
    """Tab name, title lines, as-of date, unit: a date or unit of a nearer line wins, then the tab's name gives the date. A cell that reads the clock says when the file was last recalculated, not what the table is as of: it is no context."""
    titles = []
    as_of, as_of_address, unit, unit_address = None, "", "", ""
    for r in title_rows:
        for cell in grid.rows[r].values():
            if cell.shape == FX_VOLATILE:
                continue
            text = _label_of(cell)
            titles.append((cell.address, text))
            if cell.kind in (V_DATE, V_PERIOD) and cell.period is not None and cell.period.start is not None:
                as_of, as_of_address = cell.period, cell.address
            elif cell.kind == V_TEXT:
                if (found := _as_of_in(text)) is not None:
                    as_of, as_of_address = found, cell.address
    if as_of is None:
        as_of = parse_period(tab) or _as_of_in(tab)
        if as_of is not None and as_of.start is None:
            as_of = None
    return Context(tab=tab, titles=tuple(titles), as_of=as_of, as_of_address=as_of_address, unit=unit, unit_address=unit_address)


def _sparse_label_columns(columns: list[Column], records: list[Line]) -> list[int]:
    """Positions of label columns filled only now and then, the blanks under each label being the same thing: among the first three columns with no full column to their left, label cells on under half the lines, the first record labelled, own cells mostly apart (a solid block ending early is no sparse label), and no last run far past the runs before it (lines after a list's last value are not of that value)."""
    out: list[int] = []
    n = len(records)
    if n < 3:
        return out
    for column in columns[:3]:
        cells = [line.cells.get(column.position) for line in records]
        own = [at for at, cell in enumerate(cells) if cell is not None]
        if len(own) * 2 >= n:
            break
        if len(own) < 2 or cells[0] is None or not all(cells[at].kind in (V_TEXT, V_DATE, V_PERIOD) for at in own):
            continue
        gaps = [b - a for a, b in zip(own, own[1:])]
        tail = n - own[-1]
        if sum(1 for g in gaps if g == 1) > _ADJACENT_MOST * len(gaps) or tail * 2 > n or tail > 2 * max(gaps):
            continue
        out.append(column.position)
    return out


def _fill_down(position: int, records: list[Line], printed: list[Line]) -> int:
    """A sparse label fills down inside its section and up to the next printed line; the filled cell is the source cell, so it still traces to where it was written. Where labelled lines hold figures, a line with none is a continuation of the line above and takes no label. Returns how many lines were filled."""
    labelled = [line for line in records if position in line.cells]
    figures = sum(1 for line in labelled if any(cell.kind == V_NUMBER for cell in line.cells.values()))
    need_figure = figures * 2 >= len(labelled)
    held = None
    held_section = None
    rows_of_printed = sorted(line.row for line in printed)
    pointer = 0
    filled = 0
    for line in records:
        while pointer < len(rows_of_printed) and rows_of_printed[pointer] < line.row:
            held = None
            pointer += 1
        if line.section != held_section:
            held, held_section = None, line.section
        cell = line.cells.get(position)
        if cell is not None:
            held = cell
        elif held is not None and (not need_figure or any(c.kind == V_NUMBER for c in line.cells.values())):
            line.cells[position] = held
            line.signals = (*line.signals, S_FILLED_DOWN)
            filled += 1
    return filled


def _printed_kinds(printed: list[Line], last_record_row: int) -> None:
    """Totals from subtotals: the last printed line under every record, or one whose formula reads other printed lines, is the total. A line that sums one group of the records is that group's subtotal wherever it stands."""
    rows = {line.row for line in printed}
    for at, line in enumerate(printed):
        reads_printed = line.scope is not None and any(line.scope[0] <= r <= line.scope[1] for r in rows if r != line.row)
        if (S_GROUP_TIE in line.signals or S_KEY_TIE in line.signals or S_KEY_STATED in line.signals) and not reads_printed:
            line.role = SUBTOTAL
        elif reads_printed or (at == len(printed) - 1 and line.row > last_record_row):
            line.role = TOTAL
        else:
            line.role = SUBTOTAL


_SUBTOTAL_LINES = 2     # a subtotal names a block of at least this many lines


def _bands_of(line: Line) -> tuple[str, ...]:
    """A line's sections printed over it as bands, without those the subtotals adding it gave it (Line.summed)."""
    return line.section[:len(line.section) - int(line.summed)]


def _lines_of_subtotals(records: list[Line], printed: list[Line], grid: Grid) -> None:
    """A subtotal names the lines it adds up: its label is their innermost section, under the bands they and it stand
    under ("Central Region--Total" printed over six states: each state is under it, and "the states of the Central
    Region" reads them; no band says so, the subtotal does; "Northeast" printed over New England and Middle Atlantic
    in the band "Census region and division": each division stands under the band, then under Northeast). A total of
    blocks names the printed lines it adds, and the lines under them stand under it too ("Appalachia Total" over
    "Appalachia Central", "Northern" and "Southern", each over its states), as do the loose lines it adds beside them
    ("West" over "Mountain", itself over its two halves, and "Pacific": its parts are the lines of its span that stand
    in no block of a total under it). These are the levels of the sheet's
    hierarchy: "the census regions" are the lines directly under the band, "the sub-regions of Appalachia" those
    directly under its total (engine/program/language.py Under). The names a subtotal gives are counted in Line.summed:
    a condition names them, but none is a heading an answer shows for the line ("which state" is not "United States,
    total"). Which lines a printed line adds: the rows its formulas read (Line.scope), else the block its figures tie
    to (line_facts.block_spans). A label another printed line of the table repeats ("Subtotal" under every block)
    names no block; a part standing under other bands than its subtotal is no part it names."""
    subtotals = [line for line in printed if line.role == SUBTOTAL and line.label]
    if not subtotals:
        return
    said = Counter(" ".join(line.label.split()).casefold() for line in printed if line.label)
    spans: dict[int, tuple[int, int]] | None = None
    printed_rows = {line.row for line in printed}
    by_row = {line.row: line for line in (*records, *printed)}
    named: list[tuple[int, int, Line, list[Line], bool]] = []
    spanned: dict[int, tuple[int, int]] = {}
    for line in subtotals:
        span = line.scope
        if span is None:
            spans = block_spans(grid) if spans is None else spans
            span = spans.get(line.row)
        if span is None or said[" ".join(line.label.split()).casefold()] > 1:
            continue
        inside = [by_row[r] for r in range(span[0], span[1] + 1) if r in by_row and r != line.row]
        blocks = any(member.row in printed_rows for member in inside)
        named.append((span[1] - span[0], line.row, line, inside, blocks))
        spanned[line.row] = span
    for _, _, line, inside, blocks in sorted(named, key=lambda item: (item[0], item[1])):     # the innermost first
        bands = _bands_of(line)
        members = [member for member in inside if _bands_of(member) == bands and (blocks or member.row not in printed_rows)]
        heads = [member for member in members if member.row in printed_rows]
        inner = [spanned[member.row] for member in heads if member.row in spanned]
        parts = [member for member in members if not any(first <= member.row <= last for first, last in inner)]
        if (max(len(heads), len(parts)) if blocks else len(members)) < _SUBTOTAL_LINES:
            continue
        for member in members:
            at = len(member.section) - int(member.summed)
            member.section, member.summed = (*member.section[:at], line.label, *member.section[at:]), int(member.summed) + 1


_LEVEL_LINES = 2      # a line adds up the lines indented under it when at least this many of them hold a figure in its column


def _indent_of(grid: Grid, line: Line) -> int:
    """How far a table's line is indented (engine/sheet/payload.py rowIndents): its row's, where the line's own first
    cell is the row's first filled cell. A block set beside another holds none of its own: the row's indent is the
    first block's label's."""
    own = [cell.col for cell in line.cells.values() if cell.row == line.row]
    return grid.tab.row_indents.get(line.row, 0) if own and min(own) == min(grid.rows[line.row]) else 0


def _level_name(line: Line) -> str:
    """What a line names the lines indented under it: its first cell, the label that carries the indent."""
    cells = sorted((cell for cell in line.cells.values() if cell.row == line.row), key=lambda cell: cell.col)
    return _label_of(cells[0]) if cells else ""


def _leads_with_number(line: Line) -> bool:
    cells = sorted((cell for cell in line.cells.values() if cell.row == line.row), key=lambda cell: cell.col)
    return bool(cells) and cells[0].kind == V_NUMBER


def _adds_lines(total: Line, lines: list[Line]) -> bool:
    """Whether a line's figures are the sums of the lines indented under it: each to the cent, or within what rounding
    each published cell to its unit can move the sum (half a unit a cell, the figure's own included), on half of its
    nonzero figures or more. The sheet says which lines it stands over, so two lines are enough and a figure of any
    size ties: the caps that keep a chance tie out of a blind reading (line_facts.sums_to) guard nothing here
    ("Health care" 137 over 9 and 129 thousand buildings, each rounded)."""
    own = {position: cell.value for position, cell in total.cells.items() if cell.kind == V_NUMBER and cell.value}
    hits = 0
    for position, value in own.items():
        held = [line.cells[position].value for line in lines if position in line.cells and line.cells[position].kind == V_NUMBER]
        if len(held) < _LEVEL_LINES:
            continue
        unit = unit_of(max(places(figure) for figure in (*held, value)))
        gap = abs(sum(held) - value)
        hits += gap < 0.005 or gap <= (len(held) + 1) / 2 * unit * (1 + 1e-9)
    return hits > 0 and hits * 2 >= len(own)


def _levels_by_indent(records: list[Line], printed: list[Line], grid: Grid) -> tuple[list[Line], list[Line]]:
    """The sheet's own statement of its hierarchy: a label indented under another stands under it (the row indents a
    host sends, engine/sheet/payload.py). Under one band, a line stands under the nearest line above it that begins
    INDENT_STEP characters or more to its left, and under every line that one stands under: "West" over "Mountain"
    and "Pacific", "Mountain" over "Mountain North" and "Mountain South". Each names the lines under it as a subtotal
    names the lines it adds (_lines_of_subtotals, Line.summed): "the divisions of the West" reads them, and "the census
    regions" are the lines directly under the band, the West's divisions no longer among them. The figures say which
    lines add up only where they tie, and a total of one total and one loose line (the West), figures rounded past a
    tie, or a breakdown printed among the fields it is broken down by ties nothing a blind reading finds; the indent
    says it of every line. A line a subtotal outside this chain already names keeps that reading. A number under a
    number is no level: a column of numbers set flush right with spaces ("100" over "  9") is indented by its digits.
    Where a line printed over the block it adds (its formulas' rows, else line_facts.block_spans) has lines indented
    directly under it after that block that do not add up to it as well (_adds_lines; a second breakdown does, as the
    fields after "All fields"' citizenship lines), those are its "of which" lines, some of it beside its breakdown, and
    none stands under it: "All research space" adds the twelve fields under it, and "Medical school space" and
    "Research animal space", indented as they are, are space of every field; "the S&E fields under all research space"
    are the twelve (fresh dev FD-0572, 2026-12-14).

    A record whose figures are the sums of the lines directly under it (_adds_lines: all of them, or those that head
    lines of their own, or those that head none) is their subtotal: printed, never added with them. One whose figures
    are not (lines that are some of it, "of which"; choices of which more than one applies; a rate) stays a record.
    Where the lines that head lines of their own add up to it and so do those that head none, it is printed over its
    parts and over its breakdown both ("Science and engineering" over its three citizenship lines and over its fields,
    each over its own three): the breakdown's lines are sums over the parts, printed as it is, or a sum of the
    table's records counted every doctorate once a level."""
    lines = sorted((*records, *printed), key=lambda line: line.row)
    indents = {line.row: _indent_of(grid, line) for line in lines}
    if not any(indents.values()):
        return records, printed
    over: dict[int, list[Line]] = {}        # a line's row -> the lines it stands under, the outermost first
    stack: list[tuple[int, Line]] = []
    bands: tuple[str, ...] | None = None
    for line in lines:
        if _bands_of(line) != bands:
            stack, bands = [], _bands_of(line)
        while stack and stack[-1][0] + INDENT_STEP > indents[line.row]:
            stack.pop()
        over[line.row] = [] if stack and _leads_with_number(line) and _leads_with_number(stack[-1][1]) else [parent for _, parent in stack]
        stack.append((indents[line.row], line))
    ends: dict[int, int] = {}               # a printed line's row -> the last row of the block it adds, where "of which" lines follow it
    spans: dict[int, tuple[int, int]] | None = None
    for parent in lines:
        span = parent.scope
        if span is None and parent.role in PRINTED_ROLES:
            spans = block_spans(grid) if spans is None else spans
            span = spans.get(parent.row)
        if span is None or span[0] <= parent.row:
            continue
        after = [line for line in lines if line.row > span[1] and over[line.row] and over[line.row][-1] is parent]
        if after and not _adds_lines(parent, after):
            ends[parent.row] = span[1]
    under: dict[int, list[Line]] = {}       # a line's row -> the lines directly under it
    for line in lines:
        chain = [parent for parent in over[line.row] if line.row <= ends.get(parent.row, line.row)]
        if not chain or not all(_level_name(parent) for parent in chain):
            continue
        under.setdefault(chain[-1].row, []).append(line)
        at = len(line.section) - int(line.summed)
        known = {text for parent in chain for text in (parent.label, _level_name(parent))}
        if all(text in known for text in line.section[at:]):
            line.section, line.summed = (*line.section[:at], *(_level_name(parent) for parent in chain)), len(chain)
    moved: set[int] = set()
    for line in lines:
        direct = under.get(line.row)
        if not direct:
            continue
        heads = [member for member in direct if member.row in under]
        loose = [member for member in direct if member.row not in under]
        both = bool(heads) and bool(loose) and _adds_lines(line, heads) and _adds_lines(line, loose)
        for member in ([line] if both or _adds_lines(line, direct) or _adds_lines(line, heads) or _adds_lines(line, loose) else []) + (loose if both else []):
            if member.role == RECORD:
                member.role, member.signals = SUBTOTAL, (*member.signals, S_LEVEL_TIE)
                moved.add(member.row)
    if not moved:
        return records, printed
    return [line for line in records if line.row not in moved], sorted([*printed, *(line for line in records if line.row in moved)], key=lambda line: line.row)


_KEY_NUMBERS = 100        # a column of whole numbers holding at most this many distinct values may be a key (a year, a code)
_KEY_TOTAL_LINES = 3      # a value marks totals on at least this many lines...
_KEY_TOTAL_SHARE = 0.8    # ...when at least this share of them, among those with a figure and two lines to add, tie
_KEY_TOTAL_MEMBERS = 2    # a total adds at least this many lines


def _key_totals(columns: list[Column], records: list[Line], printed: list[Line],
                stated: Mapping[int, Mapping[str, float]] | None = None) -> tuple[set[int], dict[int, str], set[int]]:
    """Lines of a long table that add up the lines agreeing with them on every other key: an age group's "Total" over
    the other age groups of each year, region, race and sex; a county's line over its towns of each year. By the
    arithmetic alone, whatever the words: a printed subtotal of each group, never a line to add, count or rank with
    the lines it adds (2026-11-30: "the average deaths per age group", "the top two age brackets" and the sums over a
    county's towns took the Total among them). Returns the rows of the records that are such totals, and
    {row: section} for the records a total names (below).

    The keys are those of the text columns, the columns of dates and years and the whole-number columns of at most
    _KEY_NUMBERS values (codes) that the others need to tell the lines apart, each dropped in turn, the most values
    first, when the rest tell them apart as well: a column of few whole numbers so dropped is a count (a town's few
    permits beside its county's code), and a figure only where the table has no other; a column of flags beside each
    figure tells no line apart and splits no group. For a key column and a value of it on at least _KEY_TOTAL_LINES lines, a line holding the value ties when
    half of its nonzero figures, and at least one, equal (line_facts.sums_to) the sum over the records that hold
    another value and the same values in every other key, but those the column fixes (each of its values one value
    there: an age group's own code). At least _KEY_TOTAL_MEMBERS records are added, and the value marks totals when at
    least _KEY_TOTAL_SHARE of its lines tie; only the lines that tie are taken. A value on more than half the lines
    names no total. A line printed already (a subtotal its block's arithmetic found) is tested beside the records and
    never added.

    Where several text values of one column mark totals (at least _KEY_TOTAL_LINES of them: the county names, not one
    "Total"), each total names the records it adds: its value is their section, as a subtotal's label names its block
    (_lines_of_subtotals), and "the towns of Arapahoe County in 2010" reads them.

    stated: {position: values} of the key columns whose reading at the workbook's loading says which of their values
    stand for several of the others (engine/program/closed.py group_records): a rate's "Total" among its age groups, a
    state's line among its counties, where no sum can show it (2026-12-16: "the average fertility rate across age
    groups" took the Total among them). A record holding such a value, on at most half the lines, is a subtotal too
    where at least _KEY_TOTAL_MEMBERS records holding a value not so stated agree with it on every other key; alone in
    its group it stays a record (a birth rate that no age group breaks down). It names no record. Their rows are the
    third set returned."""
    texts: list[int] = []
    wholes: list[int] = []
    others: list[int] = []
    for column in columns:
        cells = [line.cells[column.position] for line in records if column.position in line.cells]
        if not cells:
            continue
        if (column.role in (KEY, LABEL) and all(cell.kind == V_TEXT for cell in cells)) or all(cell.kind in (V_DATE, V_PERIOD) for cell in cells):
            texts.append(column.position)
        elif all(cell.kind == V_NUMBER for cell in cells):
            numbers = {cell.value for cell in cells}
            if all(float(n).is_integer() for n in numbers) and len(numbers) <= _KEY_NUMBERS:
                (texts if all(year_number(n) for n in numbers) else wholes).append(column.position)
            else:
                others.append(column.position)
    if not texts + wholes or not others + wholes:
        return set(), {}, set()
    lines = records + printed
    adds = np.arange(len(lines)) < len(records)
    codes = {position: _codes(lines, position) for position in texts + wholes}

    def told_apart(positions: list[int]) -> int:
        """How many records the positions tell apart."""
        return np.unique(np.stack([codes[p][0][: len(records)] for p in positions], axis=1), axis=0).shape[0] if positions else 1

    keys = texts + wholes
    apart = told_apart(keys)
    for position in sorted(keys, key=lambda p: (-len(np.unique(codes[p][0][: len(records)])), p)):
        rest = [p for p in keys if p != position]
        if told_apart(rest) == apart:
            keys = rest
    figures = others or [p for p in wholes if p not in keys]
    if not keys or not figures:
        return set(), {}, set()
    taken, named, said = _key_totals_by(lines, adds, codes, keys, figures, stated or {})
    return ({lines[i].row for i in taken if adds[i]}, {lines[i].row: name for i, name in named.items()},
            {lines[i].row for i in said if adds[i]})


def _codes(lines: list[Line], position: int) -> tuple[np.ndarray, list]:
    """A column as integer codes over the lines, a blank cell its own code, and the value of each code."""
    ids: dict = {}
    held = np.fromiter((ids.setdefault(None if (cell := line.cells.get(position)) is None else cell.value, len(ids)) for line in lines),
                       dtype=np.int64, count=len(lines))
    return held, list(ids)


def _key_totals_by(lines: list[Line], adds: np.ndarray, codes: dict[int, tuple[np.ndarray, list]], keys: list[int],
                   figures: list[int], stated: Mapping[int, Mapping[str, float]]) -> tuple[set[int], dict[int, str], set[int]]:
    """_key_totals over the lines (adds: the records, which alone are added). The lines a line would add are its
    group's records (the same values in every other key) less those holding its own value: each group's sums, and
    each value's sums within it, are counted once for every line (numpy), and a line's members are their difference.
    Returns the indices of the lines that tie, {index: section} for the records a total names, and the indices of the
    lines holding a stated value beside the records it stands for (stated: _key_totals) that did not tie."""
    def value(line: Line, position: int):
        cell = line.cells.get(position)
        return None if cell is None else cell.value

    numbers = [[v if isinstance(v := value(line, f), (int, float)) else None for f in figures] for line in lines]
    matrix = np.array([[np.nan if n is None else float(n) for n in row] for row in numbers], dtype=float).reshape(len(lines), len(figures))
    present = ~np.isnan(matrix)
    plain = np.where(present, matrix, 0.0)
    written = np.array([[places(n) if n is not None else 0 for n in row] for row in numbers], dtype=np.int64).reshape(len(lines), len(figures))
    adding = adds.astype(float)
    half = len(lines) / 2

    def counted(group: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Per code: its records, and per figure their sum and their numbers."""
        def each(weights: np.ndarray) -> np.ndarray:
            return np.stack([np.bincount(group, weights=weights[:, i] * adding, minlength=size) for i in range(len(figures))], axis=1)
        return np.bincount(group, weights=adding, minlength=size), each(plain), each(present.astype(float))

    def combined(columns: list[np.ndarray]) -> np.ndarray:
        """One code per distinct combination of the columns' codes."""
        if not columns:
            return np.zeros(len(lines), dtype=np.int64)
        return np.unique(np.stack(columns, axis=1), axis=0, return_inverse=True)[1].reshape(-1)

    taken: set[int] = set()
    named: dict[int, str] = {}
    said: set[int] = set()
    for key in keys:
        held_codes, held_values = codes[key]
        lines_of = np.bincount(held_codes, minlength=len(held_values))
        values = stated.get(key) or ()
        saying = [at for at, held in enumerate(held_values) if isinstance(held, str) and held in values and lines_of[at] <= half]
        if not saying and not any(_KEY_TOTAL_LINES <= lines_of[at] <= half for at, held in enumerate(held_values) if held is not None):
            continue
        fixed = {other for other in keys if other != key
                 and np.unique(held_codes * len(codes[other][1]) + codes[other][0]).size == len(held_values)}
        group_of = combined([codes[other][0] for other in keys if other != key and other not in fixed])
        pair_of = combined([group_of, held_codes])
        groups, pairs = int(group_of.max()) + 1, int(pair_of.max()) + 1
        group_lines, group_sums, group_numbers = counted(group_of, groups)
        pair_lines, pair_sums, pair_numbers = counted(pair_of, pairs)
        members = group_lines[group_of] - pair_lines[pair_of]
        added = group_sums[group_of] - pair_sums[pair_of]
        cells = group_numbers[group_of] - pair_numbers[pair_of]
        most = np.zeros((groups, len(figures)), dtype=np.int64)     # the most decimal places each figure of each group is written with
        np.maximum.at(most, group_of, written)
        own = present & (plain != 0)
        # only a figure within the widest gap sums_to allows can tie; sums_to decides each of those
        near = own & (cells > 0) & (np.abs(added - plain) <= np.maximum(0.005, (cells + 1) / 2 + 1e-9))
        hits = np.zeros(len(lines), dtype=np.int64)
        for at, i in zip(*np.nonzero(near)):
            hits[at] += bool(sums_to(float(added[at, i]), float(plain[at, i]), int(cells[at, i]), unit_of(int(most[group_of[at], i]))))
        own_count = own.sum(axis=1)
        considered = (members >= _KEY_TOTAL_MEMBERS) & (own_count > 0)
        tie = considered & (hits > 0) & (hits * 2 >= own_count)
        considered_of = np.bincount(held_codes, weights=considered.astype(float), minlength=len(held_values))
        tied_of = np.bincount(held_codes, weights=tie.astype(float), minlength=len(held_values))
        marking = [at for at, held in enumerate(held_values)
                   if held is not None and _KEY_TOTAL_LINES <= lines_of[at] <= half and considered_of[at] >= _KEY_TOTAL_LINES
                   and tied_of[at] >= _KEY_TOTAL_SHARE * considered_of[at]]
        totals = tie & np.isin(held_codes, marking)
        taken.update(int(i) for i in np.nonzero(totals)[0])
        if saying:
            says = np.isin(held_codes, saying)
            beside = np.bincount(group_of, weights=adding * ~says, minlength=groups)[group_of]
            said.update(int(i) for i in np.nonzero(says & ~totals & (beside >= _KEY_TOTAL_MEMBERS))[0])
        names = [at for at in marking if isinstance(held_values[at], str)]
        if len(names) < _KEY_TOTAL_LINES:
            continue
        order = np.argsort(group_of, kind="stable")
        bounds = np.searchsorted(group_of[order], np.arange(groups + 1))
        for i in np.nonzero(totals & np.isin(held_codes, names))[0]:
            for j in order[bounds[group_of[i]]:bounds[group_of[i] + 1]]:
                if adds[j] and held_codes[j] != held_codes[i]:
                    named.setdefault(int(j), held_values[held_codes[i]])
    return taken, named, said - taken


def _rate_heading(records: list[Line], printed: list[Line]) -> bool:
    """A unit row above additive amounts. Require distinct percent columns,
    an explicit label and an independent footer tying the details without it."""
    if len(records) < 4 or not printed or printed[-1].row <= records[-1].row:
        return False
    first = records[0]
    if not first.label or first.hidden:
        return False
    rates = [i for i, cell in first.cells.items() if cell.kind == V_NUMBER]
    if len(rates) < 2 or any(first.cells[i].format_kind != F_PERCENT for i in rates):
        return False
    ties = 0
    for i in rates:
        foot = printed[-1].cells.get(i)
        if not foot or foot.kind != V_NUMBER or foot.format_kind == F_PERCENT or not foot.value:
            continue
        detail = [line.cells[i] for line in records[1:] if i in line.cells and line.cells[i].kind == V_NUMBER]
        if len(detail) < 2 or any(cell.format_kind == F_PERCENT for cell in detail):
            continue
        if math.isclose(tie_sum(cell.value for cell in detail), foot.value, rel_tol=1e-12, abs_tol=1e-8):
            ties += 1
    return ties >= 2


def _stray_key_lines(columns: list[Column], records: list[Line]) -> set[int]:
    """Lines whose key cell is text where the key column otherwise holds dates, beside figures: statistics printed under the data, whatever their word. The first filled column is the key."""
    for column in columns:
        cells = [line.cells[column.position] for line in records if column.position in line.cells]
        if not cells:
            continue
        dated = sum(1 for cell in cells if cell.kind in (V_DATE, V_PERIOD))
        if dated < 5 or dated < _STRAY_KEY_DATED * len(cells):
            return set()
        return {line.row for line in records if (cell := line.cells.get(column.position)) is not None and cell.kind == V_TEXT and any(other.kind == V_NUMBER for other in line.cells.values())}
    return set()


def _text_of(cells: list[Cell]) -> str:
    return " ".join(dict.fromkeys(_label_of(cell) for cell in cells))


def _style_of(grid: Grid, row: int) -> tuple[bool, bool, bool]:
    counts = grid.tab.row_styles.get(row)
    if not counts or not counts[0]:
        return (False, False, False)
    return (counts[1] * 2 >= counts[0], counts[2] * 2 >= counts[0], counts[3] * 2 >= counts[0])


def _first_band(grid: Grid, region: _Region, block: _Block, roles: dict) -> int | None:
    """When a table has bands, the lone title directly over its header, styled like them, is its first band: the first section sits above the header, where it reads as a title, or as the header's own upper line; or it sits inside the header, a lone line in the bands' column between the names and a line under them ("Northeast" between "Vehicle-Miles (Millions)" and "CMILES")."""
    bands = [r for r in region.body if roles[r][0] == BAND]
    if not bands or not region.header_rows:
        return None
    band_columns = {c for r in bands for c in grid.rows[r]}
    inner = [h for h in region.header_rows[1:-1] if len(grid.rows[h]) == 1 and set(grid.rows[h]) <= band_columns]
    if inner:
        title = inner[-1]
    elif len(region.header_rows) >= 2 and len(grid.rows[region.header_rows[0]]) == 1:
        title = region.header_rows[0]
    elif region.titles and region.header_rows[0] - region.titles[-1] <= 3:
        title = region.titles[-1]
    else:
        return None
    cells = [cell for c, cell in grid.rows[title].items() if block.holds(c)]
    if len(cells) != 1 or len(grid.rows[title]) != 1 or cells[0].kind != V_TEXT or len(str(cells[0].value)) > 60:
        return None
    return title if _style_of(grid, title) == _style_of(grid, bands[0]) else None


def _repeat_sections(grid: Grid, region: _Region, block: _Block, header_rows: list[int]) -> tuple[dict[int, str], list[int]]:
    """What a repeated header block says that the table's header does not. Returns {first row of the block: the words that are that block's section} and the table's own header lines that title its first block."""
    names: dict[int, set[str]] = {}
    for h in header_rows:
        for c, cell in grid.rows[h].items():
            names.setdefault(c, set()).add(_label_of(cell).lower())
    def own(c: int) -> bool:
        return block.holds(c) and c not in block.shared

    sections: dict[int, str] = {}
    for rows in region.repeats:
        differing = [cell for r in rows for c, cell in grid.rows[r].items() if own(c) and _label_of(cell).lower() not in names.get(c, ())]
        if differing:
            sections[rows[0]] = _text_of(differing)
    return sections, _title_lines(grid, region, own, header_rows)


def _keys_over_keys(grid: Grid, region: _Region, block: _Block, roles: dict) -> set[int]:
    """In a side-by-side list of keys, few of them with a figure beside them, those few head the keys under them: a person and an extension over the accounts they cover. Bands belong to a block: each list has its own."""
    span = [c for c in block.span() if c not in block.shared]
    if not span or len(span) > 3:
        return set()
    key = span[0]
    with_figure: set[int] = set()
    alone = 0
    for r in region.body:
        cells = grid.rows[r]
        if roles[r][0] != RECORD or key not in cells or cells[key].kind != V_TEXT:
            continue
        if any(cells[c].kind == V_NUMBER for c in span[1:] if c in cells):
            with_figure.add(r)
        elif not any(c in cells for c in span[1:]):
            alone += 1
    total = len(with_figure) + alone
    return with_figure if len(with_figure) >= 2 and total and alone >= _KEYS_ALONE * total else set()


def _table_of(grid: Grid, tab: str, index: int, block_number: int, region: _Region, block: _Block, roles: dict, tab_titles: list[int],
              groups: Mapping[int, Mapping[str, float]] | None = None) -> Table | None:
    """One table: the region's lines cut to one block's columns."""
    holds = block.holds
    header_rows = [r for r in region.header_rows if any(holds(c) for c in grid.rows[r])]
    own_header: set[int] = set()
    if block.apart and not header_rows:
        # A block set beside the table names its own columns: its first line, all words over lines of figures.
        filled = [r for r in sorted(region.body) if any(holds(c) for c in grid.rows[r])]
        top = [cell for c, cell in grid.rows[filled[0]].items() if holds(c)] if filled else []
        if top and all(cell.kind == V_TEXT for cell in top) and any(cell.kind == V_NUMBER for r in filled[1:] for c, cell in grid.rows[r].items() if holds(c)):
            header_rows, own_header = [filled[0]], {filled[0]}
    columns_used = {c for r in header_rows + region.body for c in grid.rows[r] if holds(c)}
    if not columns_used:
        return None
    repeat_sections, title_rows = _repeat_sections(grid, region, block, header_rows)
    first_band = None if title_rows else _first_band(grid, region, block, roles)
    if first_band in header_rows:
        header_rows = [r for r in header_rows if r != first_band]
    name_rows = [r for r in header_rows if r not in title_rows]
    span = block.span()
    paths = _header_paths(grid, _without_numbering(grid, name_rows, span), span)
    ordered = sorted(c for c in span if c in columns_used or paths[c][0])
    names = _unique_names(paths, ordered)
    hidden_columns = grid.tab.hidden_columns
    columns = [Column(position=i, col=c, letter=column_letter(c), name=names[i], path=tuple(paths[c][0]), header_cells=tuple(paths[c][1]), hidden=c in hidden_columns) for i, c in enumerate(ordered)]
    position = {c: i for i, c in enumerate(ordered)}
    tall: dict[tuple[int, int], Cell] = {}
    for r1, c1, r2, c2 in grid.tab.merges:
        # A tall merge names the lines it covers. A number under one is one figure: repeating it would add it once per line.
        if r2 > r1 and holds(c1) and (source := grid.rows.get(r1, {}).get(c1)) is not None and source.kind != V_NUMBER and r2 - r1 <= 4096:
            for r in range(r1 + 1, r2 + 1):
                tall[(r, c1)] = source
    tall_rows: dict[int, list[tuple[int, Cell]]] = {}
    for (rr, c), source in tall.items():
        tall_rows.setdefault(rr, []).append((c, source))
    hidden_rows = grid.tab.hidden_rows
    records: list[Line] = []
    printed: list[Line] = []
    bands: list[tuple[int, str]] = []
    section: tuple[str, ...] = ()
    previous_band = False
    if title_rows:
        # The first block's title is its section; the repeats name the blocks after it.
        cells = [cell for r in title_rows for c, cell in grid.rows[r].items() if holds(c) and c not in block.shared]
        section = (_text_of(cells),)
        bands.append((title_rows[0], section[0]))
    elif first_band is not None:
        section = (_text_of([cell for c, cell in grid.rows[first_band].items() if holds(c)]),)
        bands.append((first_band, section[0]))
    # Where a band titles a repeat of the header ("Table 5b - Not seasonally adjusted" over the header again), each block
    # has a title: the first block's is its band over the header ("Table 5a ..."), and the bands under a block's header
    # stand under its title ("2025" over its months), so a condition on either keeps them. With no titled repeat the
    # first band is the first section, and the bands after it are its peers ("NEWCO" ... "ESTATE").
    body = sorted(region.body)
    titled_repeat = any((above := [x for x in body if x < rows[0]]) and roles[above[-1]][0] == BAND for rows in region.repeats)
    titled = section if titled_repeat else ()
    repeat_rows = {r for rows in region.repeats for r in rows}
    key_heads = _keys_over_keys(grid, region, block, roles) if block_number else set()
    # The bands open over the line being read, each with how far it is indented: a band indented under another stands
    # under it though lines came between ("Fuels:" over its lines, then "Alternative fuels:" indented under it).
    open_bands: list[tuple[int, str]] = []
    for r in sorted({*region.body, *repeat_rows} - own_header):
        if r in repeat_rows:
            # A repeated block's differing words open its section, unless a band directly above it already did: its words are then only a column's other name.
            if r in repeat_sections and not previous_band:
                section = (repeat_sections[r],)
                bands.append((r, section[0]))
            if titled_repeat and (previous_band or r in repeat_sections):
                section = titled = section[-1:]
            previous_band, open_bands = False, []
            continue
        role, signals = roles[r]
        cut = {position[c]: cell for c, cell in grid.rows[r].items() if holds(c)}
        over = tall_rows.get(r, ())
        if not cut and not any(holds(c) for c, _ in over):
            continue
        for c, source in over:
            if c in position and position[c] not in cut:
                cut[position[c]] = source
        if role == TOTAL and block_number:
            # In a block of side-by-side tables the line's role follows the block's own cells.
            own = list(cut.values())
            if not any(cell.shape == FX_AGG_COLUMN for cell in own):
                role, signals = RECORD, (S_TOTAL_OTHER_BLOCK,)
        hidden = r in hidden_rows
        if r in key_heads:
            text = _text_of([cell for _, cell in sorted(cut.items()) if cell.kind == V_TEXT and cell.col not in block.shared])
            section = (text,)
            bands.append((r, text))
            previous_band, open_bands = False, []
            continue
        if role == BAND:
            text = " ".join(_label_of(cell) for _, cell in sorted(cut.items()))
            indent = grid.tab.row_indents.get(r, 0) if cut and min(cell.col for cell in cut.values()) == min(grid.rows[r]) else 0
            if not previous_band:     # the bands this one is not indented under are closed: all of them, where no label is indented
                while open_bands and open_bands[-1][0] + INDENT_STEP > indent:
                    open_bands.pop()
                section = (*titled, *(name for _, name in open_bands))
            section = (*section, text)
            open_bands.append((indent, text))
            bands.append((r, text))
            previous_band = True
            continue
        previous_band = False
        if role == NOTE:
            continue
        line = Line(tab=tab, row=r, role=role, cells=cut, signals=signals, hidden=hidden, section=section)
        line.label = " ".join(_label_of(cell) for _, cell in sorted(cut.items()) if cell.kind in (V_TEXT, V_DATE, V_PERIOD))
        if role in PRINTED_ROLES:
            spans = [grid.shapes[(r, cell.col)].span for cell in cut.values() if (r, cell.col) in grid.shapes and grid.shapes[(r, cell.col)].kind == FX_AGG_COLUMN and grid.shapes[(r, cell.col)].span]
            if spans:
                line.scope = (min(s[0] for s in spans), max(s[1] for s in spans))
            printed.append(line)
            if section and re.search(rf"\b{re.escape(section[-1])}\b", line.label, re.I):
                section, open_bands = section[:-1], open_bands[:-1]
        else:
            records.append(line)
    stray_keys = _stray_key_lines(columns, records)
    if stray_keys:
        moved = [line for line in records if line.row in stray_keys]
        records = [line for line in records if line.row not in stray_keys]
        for line in moved:
            line.role, line.signals = TOTAL, (*line.signals, S_STRAY_KEY)
        printed = sorted(printed + moved, key=lambda line: line.row)
    fill = [at for at in _sparse_label_columns(columns, records) if _fill_down(at, records, printed)]
    strays: list[Stray] = []
    for column in columns:
        cells = [line.cells[column.position] for line in records if column.position in line.cells and line.cells[column.position].row == line.row]
        if _type_column(column, cells, strays, tab):
            grid.blocks = None      # a retyped cell: line_facts reads the grid's blocks afresh
        if column.position in fill:
            column.role = SECTION_LABEL
        column.unit = _unit_of(column) or column.unit
    strays.sort(key=lambda s: (s.row, s.position))
    stated = {column.position: groups[column.col] for column in columns if column.col in groups} if groups else {}
    key_totals, key_names, key_stated = _key_totals(columns, records, printed, stated or None)
    if key_totals or key_stated:
        moved = [line for line in records if line.row in key_totals or line.row in key_stated]
        records = [line for line in records if line.row not in key_totals and line.row not in key_stated]
        for line in moved:
            line.role, line.signals = SUBTOTAL, (*line.signals, S_KEY_TIE if line.row in key_totals else S_KEY_STATED)
        printed = sorted(printed + moved, key=lambda line: line.row)
    for line in records:
        if line.row in key_names and not line.section:
            line.section, line.summed = (key_names[line.row],), True
    columns = columns + _part_columns(columns, records, printed)
    columns = columns + _section_months(columns, records, printed, grid.typed)
    header_grain: dict[int, str | None] = {}
    sequence: dict[int, float] = {}
    for column in columns:
        cell = grid.rows[name_rows[-1]].get(column.col) if name_rows else None
        if cell is not None:
            period = cell.period or (parse_period(str(cell.value)) if cell.kind == V_TEXT else None)
            year = (cell.kind == V_NUMBER and year_number(cell.value)) or (cell.kind == V_TEXT and split_year(str(cell.value)) is not None)
            header_grain[column.position] = period.kind if period is not None else P_YEAR if year else None
            if cell.kind == V_NUMBER and float(cell.value).is_integer():
                sequence[column.position] = cell.value
    _printed_row_totals(columns, records)
    axes = _axes(columns, header_grain, sequence, records)
    last_record = records[-1].row if records else 0
    _printed_kinds(printed, last_record)
    _lines_of_subtotals(records, printed, grid)
    records, printed = _levels_by_indent(records, printed, grid)
    if not records and not printed and not header_rows:
        return None
    rows_seen = [line.row for line in records] + [line.row for line in printed]
    title_lines = list(dict.fromkeys(tab_titles + region.titles))
    context = _context(grid, tab, title_lines)
    near_titles = [text for address, text in context.titles if region.titles and int(_DIGITS.search(address).group()) == region.titles[-1]]
    name = near_titles[0] if near_titles and len(near_titles[0]) <= 80 else tab
    repeated = tuple(r for rows in region.repeats for r in rows)
    return Table(tab=tab, index=index, name=name, columns=columns, lines=records, printed=printed, header_rows=tuple(header_rows),
                 first_row=min(rows_seen) if rows_seen else (header_rows[-1] if header_rows else 0), last_row=max(rows_seen) if rows_seen else (header_rows[-1] if header_rows else 0),
                 context=context, bands=tuple(sorted(bands)), axes=axes, strays=tuple(strays), repeated_header_rows=repeated, block=block_number,
                 stated=stated if key_stated else {})


def _notes_of(grid: Grid, tab: str, rows: list[int]) -> list[Note]:
    """Label: value lines outside tables: "Label: value" in one cell, "Label:" and the next cell, or a two-cell line of a short label and a value."""
    notes = []
    for r in rows:
        cells = list(grid.rows[r].values())
        for at, cell in enumerate(cells):
            if cell.kind != V_TEXT:
                continue
            text = str(cell.value)
            label, colon, rest = text.partition(":")
            if colon and 2 <= len(label) <= 40 and rest.strip():
                value = Cell(cell.row, cell.col, cell.raw, V_TEXT, rest.strip())
                notes.append(Note(tab, r, label.strip(), value, cell.address))
            elif colon and not rest.strip() and 2 <= len(label) <= 40 and at + 1 < len(cells):
                notes.append(Note(tab, r, label.strip(), cells[at + 1], cell.address))
        if len(cells) == 2 and cells[0].kind == V_TEXT and ":" not in str(cells[0].value) and len(str(cells[0].value)) <= 40 and cells[1].kind in (V_NUMBER, V_DATE, V_PERIOD):
            notes.append(Note(tab, r, str(cells[0].value), cells[1], cells[0].address))
    return notes


def _same_header(a: str, b: str) -> bool:
    """Whether two headers name one column, case, spaces and punctuation apart (a table's canonical name for a header)."""
    return "".join(ch for ch in a.casefold() if ch.isalnum()) == "".join(ch for ch in b.casefold() if ch.isalnum())


def key_values(table: Table) -> dict[int, list[str]]:
    """{sheet column: its distinct values, in line order} of the table's columns a value of which may stand for several
    of the others (_key_totals' stated): a key or label column of a table holding numbers whose cells on the records
    are all text, of more than _KEY_TOTAL_MEMBERS values, one of them on _KEY_TOTAL_LINES lines or more and at most
    half of them. A label that appears once may also introduce a line of rates above additive amounts if
    two independent printed totals support excluding it. The same group question decides in both cases
    (engine/program/closed.py group_records)."""
    if not any(column.kind == V_NUMBER for column in table.columns):
        return {}
    rates = bool(table.header_rows and table.lines and table.lines[0].row == table.header_rows[-1] + 1
                 and _rate_heading(table.lines, table.printed))
    out: dict[int, list[str]] = {}
    for column in table.columns:
        if column.col < 0 or column.role not in (KEY, LABEL):
            continue
        cells = [line.cells[column.position] for line in table.lines if column.position in line.cells]
        if not cells or any(cell.kind != V_TEXT or not isinstance(cell.value, str) for cell in cells):
            continue
        counts: dict[str, int] = {}
        for cell in cells:
            counts[cell.value] = counts.get(cell.value, 0) + 1
        if len(counts) > _KEY_TOTAL_MEMBERS and (rates or any(_KEY_TOTAL_LINES <= count <= len(table.lines) / 2 for count in counts.values())):
            out[column.col] = list(counts)
    return out


def compile_tab(tab: TabPayload, typed: Mapping[str, str] | None = None, groups: Mapping[int, Mapping[str, float]] | None = None,
                roles: dict[int, tuple[str, tuple[str, ...]]] | None = None) -> TabModel:
    """One tab's model. typed: text cells read as days or months when the workbook was loaded (grid.read_cell). groups:
    {sheet column: {value: probability}} of the tab's key columns whose reading at the workbook's loading says they
    stand for several of the column's other values (_key_totals' stated), each with the reading's probability.

    roles: the line roles (read_roles) of this very grid, kept across the compiles of one workbook's loading
    (compile_workbook): empty, it is filled with the roles read here; filled, they are taken as read and the lines are
    not read again. Reading the lines is most of a compile and reads no group, so a tab compiled again for its groups
    alone costs its tables, not a second compile (2026-12-17: EPA's 324,392 cells compiled in 12.6 s, and again with
    a stated line in 25.4)."""
    if tab.sheet_type == SHEET_CHART:
        return TabModel(tab.name, tab.sheet_type, tab.hidden, [], [], [])
    grid = Grid(tab, typed)
    if roles:
        roles = dict(roles)     # the regions below set lines' roles in place: the kept reading stays as read
    else:
        read = read_roles(grid)
        if roles is not None:
            roles.update(read)
        roles = read
    regions = _split_at_closing_totals(grid, _regions(grid, roles), roles)
    tab_titles = regions[0].titles if regions else []
    tables: list[Table] = []
    for region in regions:
        blocks = _column_groups(grid, region, roles)
        for number, block in enumerate(blocks, 1 if sum(not b.apart for b in blocks) > 1 else 0):
            table = _table_of(grid, tab.name, len(tables), number, region, block, roles, tab_titles, groups)
            if table is not None:
                tables.append(table)
    for table in tables:       # a unit the conversation states for a column ("this is in euros") is the column's unit
        for column in table.columns:
            stated = next((unit for header, unit in tab.units.items() if _same_header(header, column.name)), None)
            if stated:
                column.unit = stated
    repeated = {r for region in regions for rows in region.repeats for r in rows}
    lines: list[Line] = []
    for r in range(1, grid.last_row + 1):
        cells = grid.rows.get(r)
        if cells is None:
            lines.append(Line(tab.name, r, BLANK, hidden=r in tab.hidden_rows))
        elif r in grid.rule_lines:
            lines.append(Line(tab.name, r, BLANK, dict(cells), (S_RULE_LINE,), hidden=r in tab.hidden_rows))
        else:
            role, signals = roles[r]
            signals = (*signals, S_REPEATED_HEADER) if r in repeated else signals
            lines.append(Line(tab.name, r, role, dict(cells), signals, hidden=r in tab.hidden_rows))
    note_rows = [r for r in grid.filled if roles[r][0] in (TITLE, NOTE)]
    # A tab line takes the role its table gave it, so a side-by-side block's own reading does not hide; rows in no table keep theirs.
    by_row: dict[int, Line] = {}
    for table in tables:
        for printed in table.printed:
            by_row.setdefault(printed.row, printed)
    for line in lines:
        held = by_row.get(line.row)
        if line.role in (SUBTOTAL, TOTAL) and held is None:
            line.role = TOTAL
        elif held is not None and (line.role in (SUBTOTAL, TOTAL) or S_STRAY_KEY in held.signals):
            line.role = held.role
    return TabModel(tab.name, tab.sheet_type, tab.hidden, lines, tables, _notes_of(grid, tab.name, note_rows), tuple(sorted(tab.hidden_columns)), tab.style_read)
