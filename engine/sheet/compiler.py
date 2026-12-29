"""The sheet compiler: one tab's payload to its tables, with roles for every line and column.

Order of work on a tab: typed cells (grid.py), lists set side by side that end apart, each read as a tab of its own (beside.py), line roles (line_roles.py), regions (a header block and the
lines under it, stacked tables split), blocks (side-by-side tables split), then one table per block: header paths joined across rows with column letters kept, sections from bands and from sparse label columns, printed lines set apart with their label and scope, peer columns
recorded as an axis, stray cells set apart by kind, context from the title lines. A clean table comes out unchanged. Families across tabs are merged in families.py.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import numpy as np

from engine.numeric import hundredth
from engine.sheet.beside import alone, lists_beside
from engine.sheet.footnotes import carried_signs, codes_spelled, explained, said_around, signed_notes, signed_number
from engine.sheet.formulas import column_letter
from engine.sheet.grid import Grid, clean
from engine.sheet.line_facts import block_spans, places, small_sums, sums_to, unit_of, widest_gap
from engine.sheet.line_roles import read_roles, repeats_line, spanned_columns
from engine.sheet.lists import LINE, NUMBERS, QUOTES, ListForm, form_by, list_form, split_items
from engine.sheet.model import Axis, Cell, Column, Context, Line, Note, Said, Stray, TabModel, Table, TimesRead
from engine.sheet.names import (S_ALONE_STATED, S_TEXT_LINE, AXIS_FLAG, AXIS_GROUP, AXIS_PERIOD, AXIS_SEQUENCE, BAND, BLANK, DATE, DERIVED, F_CURRENCY, F_DATE, F_DURATION, F_GENERAL, F_NUMBER, F_PERCENT, FX_AGG_COLUMN, FX_AGG_ROW, FX_ROW_ARITH, FX_VOLATILE, HEADER, IN_HOURS, KEY, LABEL, MEASURE, MIXED, NOTE, OF_DAY,
                                P_DAY, P_MONTH, P_YEAR, PEER, PERIOD, PRINTED_ROLES, RECORD, ROW_TOTAL, S_ALONE_OVER_INDENTED, S_ARITHMETIC_TIE, S_DATA_LINE, S_FILLED_DOWN, S_GROUP_TIE, S_KEY_STATED, S_KEY_TIE, S_KIND_TIE, S_LEVEL_TIE, S_MAY_ADD_UP, S_BELOW_TABLE, S_OF_THE_LIST, S_PARTS_TIE, S_REPEATED_HEADER, S_RULE_LINE, S_STRAY_KEY, S_TOTAL_OTHER_BLOCK, S_WRITTEN_TIE, SECTION_LABEL, SHEET_CHART, SPACER, STRAY_DATE,
                                STRAY_ERROR, STRAY_LABEL, STRAY_MARKER, STRAY_NOTE, STRAY_NUMBER_WITH_WORD, STRAY_REPEATED_HEADER, SUBTOTAL, TITLE, TOTAL, V_BLANK, V_BOOL, V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT)
from engine.sheet.patterns import PATTERN_FEWEST, PLACE, written_with
from engine.sheet.payload import INDENT_LEVEL, INDENT_STEP, TabPayload
from engine.sheet.wrapped import LaidLine, at_home, laid_out
from engine.sheet.values import (DAY_DIGITS, DAY_SECONDS, FIGURE_SHARE, HOUR_SECONDS, POINT, TIME_SIGN, Period, Place, cell_marks, cell_places, clock_seconds, column_times, day_figures, day_first_period, days_first, digit_period, digits_in_groups, duration_seconds, figure_share, holds_time, iso_month,
                                 in_year, led_quantity, lettered_number, marked_number, marked_period, month_or_season, number_with_word, numbered_letters, parse_number, parse_period, quantity_of, same_unit, same_word, section_year, split_year,
                                 stamp_seconds, sum_in_order, time_written, twelve_hours, typed_period, unmarked, without_marks, year_number)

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
_SAME_KEYS = 0.2    # blocks side by side list the same things where more than this share of a block's keys stand in the blocks before it
_OUT_OF_ORDER = 0.2  # a list is in the order of a column where no more than this share of the cells that differ from the one before go the other way
_FLAG_VALUES = 3
_FLAG_LENGTH = 3
PART_MARK = "#"      # a part column's name: its column's name, the mark and the figure's place ("Score #1")
SECTION_MARK = "§"   # the heading a line stands under, as a name shows it: a sign, not a word a question could hold
NOTE_MARK = "note"   # the column of the notes another column's cells are signed with: "Country note" (_notes_told)
WORDS_MARK = "in words"      # the column of what another column's codes stand for: "Safe at night in words" (_codes_told)
MONTH_ALONE = "--"   # how the workbook's loading types a cell that names a month and no year: "--04" (engine/program/dates.py)
_SECTION_MONTHS_FEWEST = 3
_DIGIT_DATES_FEWEST = 8   # a column of numbers is dates written in digits when every one reads as a month or a day, this many or more
_PARTS_MOST = 3
_CODED_MOST = 12     # a table with more columns of spelled out codes gets none of their words: a month's roster holds 31
LINE_READS = (";", "|")   # the mark a line break between two items of a cell reads as (_read_lists): the first the column writes nowhere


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
    emptied: tuple[int, ...] = ()      # the columns of the range whose labels stand in its first (_in_one_column)

    def holds(self, column: int) -> bool:
        return self.first <= column <= self.last and column not in self.emptied or column in self.shared

    def span(self) -> list[int]:
        return [*self.shared, *(c for c in range(self.first, self.last + 1) if c not in self.emptied)]


def _label_of(cell: Cell) -> str:
    """A cell as the words of a name: what the sheet wrote, so a question's word still meets it."""
    if cell.kind == V_NUMBER:
        if isinstance(cell.raw, str):
            return clean(cell.raw)
        return str(int(cell.value)) if float(cell.value).is_integer() else str(cell.value)
    if cell.kind == V_DATE or (cell.kind == V_PERIOD and cell.value == cell.period.start):
        return str(cell.value) if cell.value is not None else clean(str(cell.raw))
    return clean(str(cell.value if cell.value is not None else cell.raw))


def _line_label(cells: Mapping[int, Cell]) -> str:
    """A line's own name: its texts, days and periods, left to right."""
    return " ".join(_label_of(cell) for _, cell in sorted(cells.items()) if cell.kind in (V_TEXT, V_DATE, V_PERIOD))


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
            if len(cells) >= 2 and abs(sum_in_order(x.value for x in cells) - cell.value) < 0.01:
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
    return len(cells) >= 2 and abs(sum_in_order(x.value for x in cells) - cell.value) < 0.01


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


def _out_of_order(cells: list[Cell]) -> int | None:
    """How many of the cells stand the other way round from the one before them, where the cells rise or fall from one to
    the next (all but _OUT_OF_ORDER of those that differ): days by their dates, numbers by their size, any other two by
    their words. None where they are in no order, or all alike."""
    ups = downs = 0
    for a, b in zip(cells, cells[1:]):
        if a.period is not None and b.period is not None and a.period.start and b.period.start:
            before, after = a.period.start, b.period.start
        elif a.kind == b.kind == V_NUMBER:
            before, after = a.value, b.value
        else:
            before, after = _label_of(a).casefold(), _label_of(b).casefold()
        ups, downs = ups + (before < after), downs + (before > after)
    wrong = min(ups, downs)
    return wrong if ups + downs and wrong <= _OUT_OF_ORDER * (ups + downs) else None


def _one_list(grid: Grid, cut: list[tuple[_Region, list[_Block]]], roles: dict[int, tuple[str, tuple[str, ...]]]) -> list[LaidLine] | None:
    """The tab's lines with a list broken into blocks side by side laid out as one (wrapped.laid_out), the list the
    first region of ``cut`` begins; None where it begins none. A page breaks a long list of few columns into blocks
    beside each other and says the header again over each. Read as a table each, a question was asked of a part of the
    list: "where does Ohio rank among the states by size of its economy" of half the states, "top 5 states by business
    R&D" of the first half's (the generated sweep, 2026-12-25; the header says one run of names again over 12 of
    WikiTableQuestions' 2,108 training and dev tables, each time over one list).

    The blocks are one list where the header says the same names over each and no title stands over a later one, each
    leads with names or days, or with numbers in order (years, ranks), no block is longer than the one before it, and
    few of its keys stand in those before: two lists of the same things ("men" and "women" by state) are two tables,
    and so are the figures of two products with no key of their own, and a stock kept in kg ("5000 kg") beside one kept
    by the piece ("2500"; a made-up sheet, 2026-12-25). A line of it read as a header, with no line and
    no title between ("LL | 1940 | LL1 | RIEN" under "L | 1939 | L1 | 1965"), is one of its lines, and so are those
    under it. The list goes on down each block; it reads across them where no column is in order down them alone and
    one is in a better order across ("1884 | 1886 | 1888" over "1889 | 1891 | 1892")."""
    region, blocks = cut[0]
    if len(blocks) < 2 or not region.header_rows or region.repeats or any(block.apart or block.shared for block in blocks):
        return None
    if any(c >= blocks[1].first for r in region.titles for c in grid.rows[r]):
        return None
    paths = [_header_paths(grid, region.header_rows, block.span()) for block in blocks]
    named = [[c for c in block.span() if path[c][0]] for block, path in zip(blocks, paths)]
    said = [[[word.casefold() for word in path[c][0]] for c in columns] for path, columns in zip(paths, named)]
    body = [r for r in region.body if roles[r][0] != NOTE]
    if len(named[0]) < 2 or any(names != said[0] for names in said[1:]) or not body:
        return None
    for below, _ in cut[1:]:
        lines = [*below.header_rows, *(r for r in below.body if roles[r][0] != NOTE)]
        if below.titles or below.repeats or len(below.header_rows) != 1 or lines[0] != body[-1] + 1 or not {c for r in lines for c in grid.rows[r]} <= {c for block in blocks for c in block.span()}:
            break
        body += lines
    columns = list(zip(*named))
    for held in columns:
        written = [(c, [grid.rows[r][c] for r in body if c in grid.rows[r]]) for c in held]
        if _units_apart([(cells, grid.marks.get(c), grid.amounts(c)) for c, cells in written if len(cells) >= _UNIT_CELLS]):
            return None
    orders = [(_out_of_order([grid.rows[r][c] for c in held for r in body if c in grid.rows[r]]),
               _out_of_order([grid.rows[r][c] for r in body for c in held if c in grid.rows[r]])) for held in columns]
    before: set[str] = set()
    longest = len(body)
    for key in columns[0]:
        cells = [grid.rows[r][key] for r in body if key in grid.rows[r]]
        names = {_label_of(cell).casefold() for cell in cells}
        if not cells or len(cells) > longest or len(names & before) > _SAME_KEYS * len(names):
            return None
        if sum(1 for cell in cells if cell.kind == V_NUMBER) * 2 > len(cells) and orders[0] == (None, None):
            return None
        before, longest = before | names, len(cells)
    # Each column goes under the first block's column of its name, and one the header names nothing of under the one as
    # far past the name before it, or right of every other: marks beside the figures ("i", "e"). Figures there, with
    # none in the first block, are reckoned from the blocks' lines side by side (=D2-B2), which are then no one list's.
    under: dict[tuple[int, int], int] = {}
    places: list[dict[int, int]] = []
    for block, held in zip(blocks, named):
        place, names_seen, past = {}, 0, 0
        for c in block.span():
            names_seen, past = (names_seen + 1, 0) if c in held else (names_seen, past + 1)
            at = (names_seen, past)
            if not places:
                under[at] = c
            elif at not in under and (cells := [grid.rows[r][c] for r in body if c in grid.rows[r]]):
                if any(cell.kind == V_NUMBER for cell in cells):
                    return None
                under[at] = max(under.values()) + 1
            if at in under:
                place[c] = under[at]
        places.append(place)
    reads_down = any(down is not None and across is None for down, across in orders)
    reads_across = not reads_down and any(across is not None and (down is None or across < down) for down, across in orders)
    rows = range(body[0], body[-1] + 1)
    laid = [(r, place) for r in rows for place in places] if reads_across else [(r, place) for place in places for r in rows]
    return [*((r, places[0] if r in region.header_rows else None) for r in range(1, body[0])),
            *((r, place) for r, place in laid if any(c in place for c in grid.rows.get(r, ())) or r not in grid.rows and place is places[0]),
            *((r, None) for r in range(body[-1] + 1, grid.last_row + 1))]


_STEPPED_LINES = 2        # a column of labels holds at least this many lines of figures, and a line over a group of others this many


def _in_one_column(grid: Grid, region: _Region, blocks: list[_Block], roles: dict[int, tuple[str, tuple[str, ...]]]) -> tuple[list[_Block], dict[tuple[int, int], tuple[int, int]]]:
    """The labels a table steps over its leading columns set in the first of them, each line indented by its step. A
    sheet says which line stands under which by the column a label begins in as others do by an indent: "Canada" in
    column A, "Gas" and "Power" under it in column B; an export of a profit and loss gives each level a column. Read as
    columns of their own, "which taxes collected less than $1 million" asked one of three label columns, each blank on
    the others' lines, and "Legal", back in column B, stood under the heading of column B whose lines are in column C
    (gv_il_dor, 2026-12-25; 48 layouts of 1,500 office workbooks).

    The labels are stepped where no line holds two of them, lines of figures stand under two of the columns or more and
    the header names one of them at most: "Region | State" are two columns, whatever they leave blank. A label set
    further in than the one over it stands under it where that one is a heading, as a line with no figure is over two
    others or more. Under a line of figures it does where such lines mostly stand over two others or more, twice at
    least: a column further in also holds the totals of the lines over them ("Full time", "Part time", then "Total
    employees" one column on). Where the first column holds nothing but labels alone and no name, those are the headings
    ("Canada" was a line of its own, with no figure), and the labels stay in the column they stand in.

    Returns the blocks, without the columns left empty, and where in the sheet each label moved stands."""
    lines = [r for r in region.body if roles[r][0] != NOTE]
    own = [at for at, block in enumerate(blocks) if not block.apart]
    if len(own) != 1:
        return blocks, {}
    span = blocks[own[0]].span()
    labels: dict[int, int] = {}      # a line -> the column its label stands in
    for c in span:
        held = [r for r in lines if c in grid.rows[r]]
        if any(r in labels or grid.rows[r][c].kind != V_TEXT for r in held):
            break
        labels.update((r, c) for r in held)
    if len(set(labels.values())) < 2:
        return blocks, {}
    beside = {r: [grid.rows[r][at].kind for at in span if at != c and at in grid.rows[r]] for r, c in labels.items()}
    figured = Counter(labels[r] for r, kinds in beside.items() if V_NUMBER in kinds)
    columns = [c for c in span if c <= max(labels.values())]
    paths = _header_paths(grid, region.header_rows, span)
    if len({tuple(paths[c][0]) for c in columns if paths[c][0]}) > 1:
        return blocks, {}
    order = [r for r in lines if r in labels]
    under: dict[int, int] = {}      # a line -> how many labels set further in follow it, up to the next that is not
    open_: list[int] = []
    for at in range(len(order) + 1):
        while open_ and (at == len(order) or labels[order[open_[-1]]] >= labels[order[at]]):
            last = open_.pop()
            under[order[last]] = at - last - 1
        open_.append(at)
    stepped = sum(n >= _STEPPED_LINES for n in figured.values()) >= 2
    alone = {c for c in columns if not paths[c][0]} - {labels[r] for r in order if beside[r]}      # the columns of nothing but headings
    for r in order:
        if roles[r][0] == RECORD and not beside[r] and (stepped and under[r] >= _STEPPED_LINES or labels[r] in alone and under[r]):
            roles[r] = (BAND, (S_ALONE_OVER_INDENTED,))
    if not stepped:
        return blocks, {}
    groups = [n for r, n in under.items() if n and beside[r]]
    whole = sum(n >= _STEPPED_LINES for n in groups)
    deepest = max(grid.indents.get(r, 0) for r in order)
    indents: dict[int, int] = {}
    stack: list[tuple[int, int]] = []      # the lines the next one may stand under, the innermost last: (line, its step)
    for r in order:
        while stack and labels[stack[-1][0]] >= labels[r]:
            stack.pop()
        above, step = stack[-1] if stack else (0, 0)
        if above and (roles[above][0] == BAND or beside[above] and 2 * whole > len(groups) and whole >= _STEPPED_LINES):
            step += 1
        stack.append((r, step))
        indents[r] = step * (deepest + INDENT_LEVEL) + grid.indents.get(r, 0)
    heads = [*region.header_rows, *(r for rows in region.repeats for r in rows)]
    return [*blocks[:own[0]], replace(blocks[own[0]], emptied=tuple(columns[1:])), *blocks[own[0] + 1:]], grid.gather([*region.titles, *heads, *order], columns, indents)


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


def _over_the_middle(grid: Grid, r: int, below: list[int], span: list[int]) -> dict[int, int]:
    """Each column of the groups that header line ``r`` names, with the column its group's label is written in, where the
    labels stand over the middle of their groups and not at their first columns; {} elsewhere. The columns below say
    it: their names repeat, the same names in every group, and every group is whole only when the groups begin to the
    left of their labels ("Balance", "Exports" and "Imports" each typed over the second of Total | Goods | Services:
    read from the label on, imports' total was served as the exports'). An empty column may stand between two groups."""
    line = grid.rows[r]
    labels = [c for c in span if c in line]
    steps = {b - a for a, b in zip(labels, labels[1:])}
    if len(steps) != 1 or min(steps) < 2 or any((r, c + 1) in grid.spans for c in labels):
        return {}
    size = steps.pop()
    names = {c: tuple(_label_of(grid.rows[x][c]).lower() for x in below if c in grid.rows[x]) for c in span}

    def whole(shift: int) -> bool:
        groups = [[names.get(c - shift + i, ()) for i in range(size)] for c in labels]
        named = [name for name in groups[0] if name]
        return len(set(named)) == len(named) >= 2 and groups[0][:len(named)] == named and all(group == groups[0] for group in groups)
    if whole(0):
        return {}
    shift = next((shift for shift in range(1, size) if whole(shift)), None)
    return {} if shift is None else {c - shift + i: c for c in labels for i in range(size) if names.get(c - shift + i)}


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
        grouped = _over_the_middle(grid, r, header_rows[at + 1:], span) if upper_is_sparse else {}
        for c in span:
            if (previous is not None and c != previous + 1) or (c in starts and c not in line) or (grouped and c not in grouped):
                held = None
            previous = c
            cell = line.get(grouped.get(c, c))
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


def _unique_names(paths: dict[int, tuple[list[str], list[str]]], columns: list[int], letters: Mapping[int, str]) -> list[str]:
    """Each column's name: its header's words, or its letter, as an importer wrote it (Grid.letters) where one did."""
    seen: Counter = Counter()
    names = []
    for c in columns:
        base = " ".join(paths[c][0]) or letters.get(c) or column_letter(c)
        seen[base.lower()] += 1
        names.append(base if seen[base.lower()] == 1 else f"{base} [{column_letter(c)}]")
    return names


def _stray_kind(cell: Cell, header_name: str, mark: str) -> str | None:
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
    if number_with_word(text, mark) is not None:
        return STRAY_NUMBER_WITH_WORD
    if len(text) > 40 or len(text.split()) >= 6:
        return STRAY_NOTE
    return STRAY_LABEL


_UNIT_CELLS = 3     # fewer cells state no unit of a column


def _units_apart(blocks: list[tuple[list[Cell], str | None, bool]]) -> bool:
    """Whether the blocks' cells are of two kinds by their units: two of them state one unit throughout and not the same, or
    one does and another none at all. A block whose cells state theirs here and there tells nothing: "5 goals" and "3
    goals" over eight scorers set in two blocks of four, the second's "2 goals" and "1 goal" (a made-up sheet, 2026-12-26).
    Each block's cells beside its column's mark and whether its numbers are amounts (_quantities)."""
    units = [None if read is None else read[0] for cells, mark, amounts in blocks for read in (_quantities(cells, sum(cell.kind not in (V_MARKER, V_ERROR) for cell in cells), mark, amounts),)]
    stated = [unit for unit in units if unit is not None]
    return any(not same_word(unit, stated[0]) for unit in stated) or bool(stated) and any(
        unit is None and not any(cell.kind == V_TEXT and quantity_of(str(cell.value), mark or POINT) is not None for cell in cells) for unit, (cells, mark, _amounts) in zip(units, blocks))


def _read_all(texts: list[str], read: Callable[[str], Any], fewest: int) -> list:
    """What ``read`` says of each of a column's ``texts``, each different one read once; nothing at all once too few are left
    for ``fewest`` of them to say something. A column of 40,000 names is no column of amounts after its first fifth."""
    said: dict[str, Any] = {}
    out, none = [], 0
    for text in texts:
        if text not in said:
            said[text] = read(text)
        out.append(said[text])
        if said[text] is None:
            none += 1
            if len(texts) - none < fewest:
                return []
    return out


def _quantities(cells: list[Cell], counted: int, mark: str | None, amounts: bool) -> tuple[str, dict[str, float]] | None:
    """The one unit at least 4 in 5 of a column's counted cells state beside a number, and each of those texts' number, or
    None: after it ("1,370 tons"), in a word's forms too ("2 goals", "1 goal": values.same_word), as most cells write it, or
    a few letters before it or against it ("kr 1 913,20", "1,234円"). Different words after numbers ("10 Main St", "22 Oak
    Ave") are not a unit. Letters before a number name a thing as often ("T 12"), so they are a unit only where a cell of the
    column writes an amount (values.led_quantity) or its mark is known; amounts: whether nothing leaves open that they are
    (Grid.amounts)."""
    if len(cells) < _UNIT_CELLS:
        return None
    texts = Counter(str(cell.value) for cell in cells if cell.kind == V_TEXT)
    after, beside, left = {}, {}, texts.total()
    for text, held in texts.items():
        if left * 5 < counted * 4:      # too few are left that could be: a column of 40,000 names is none of amounts after its first fifth
            return None
        if (quantity := quantity_of(text, mark or POINT)) is not None:
            after[text] = quantity
        elif amounts and (led := led_quantity(text, mark or POINT)) is not None:
            beside[text] = led
        else:
            left -= held
    if mark is None and not any(amount for _, _, amount in beside.values()):
        beside = {}
    units: Counter[str] = Counter()
    for text, (_, unit, *_) in (*after.items(), *beside.items()):
        units[unit] += texts[text]
    if not units:
        return None
    unit = min(units, key=lambda one: (-units[one], one))
    numbers_of = {text: read[0] for text, read in (*after.items(), *beside.items()) if same_word(read[1], unit)}
    return (unit, numbers_of) if sum(texts[text] for text in numbers_of) * 5 >= counted * 4 else None


def _read_lettered(cells: list[Cell], numbers: int, counted: int, says: Mapping[str, int], mark: str) -> str | None:
    """Reads the text cells of a column whose numbers have letters after or before them as numbers, by what the workbook's loading
    read the letters to say (``says``: letters -> the power of ten a magnitude is, 0 for a unit; closed.suffix_records):
    in full where they are magnitudes ("€110.5M" is 110,500,000 and "€565K" 565,000), as the number itself where they are
    one unit ("2.4m", "kr 40"). The unit, "" for none, or None where 4 in 5 of its counted cells are not numbers so, or are
    of two units or of a unit and a magnitude, which stand on no one scale, or write one unit apart beside their numbers in 4
    of 5, which _quantities reads by itself. mark: what stands before their decimals. Before
    2026-12-25 a column of both "M" and "K" was text, or its fewer kind was left out of every figure."""
    held = [(cell, *found) for cell in cells if cell.kind == V_TEXT and (found := lettered_number(str(cell.value), mark)) is not None and found[1] in says]
    units = Counter(suffix.casefold().rstrip(".") for _cell, _number, suffix, _touches in held if not says[suffix])
    if not held or (numbers + len(held)) * 5 < counted * 4 or units and (units.total() < len(held) or not same_unit(units) or not any(touches for *_, touches in held) and len(held) * 5 >= counted * 4):
        return None
    for cell, number, suffix, _touches in held:
        cell.kind, cell.value = V_NUMBER, float(Decimal(repr(number)).scaleb(says[suffix]))
    return min(units, key=lambda unit: (-units[unit], unit), default="")


_PLACES_UNDER = 1000     # "#14" is a place among fewer than this many; a larger number after "#" is a line's own name


def _read_marked(cells: list[Cell], numbers: int, counted: int, notes: Mapping[str, str] | None, mark: str) -> int:
    """Reads the text cells of a column that write a number with marks set on it ("43*", "2=", "#14", "18th":
    values.marked_number, its decimals after ``mark``) or with the sign of one of the tab's ``notes`` ("13.1 e" over "e Estimated.":
    footnotes.signed_number) as those numbers, each still showing what the sheet wrote, where the column is one of numbers:
    half its counted cells or more are plain ones, or 4 in 5, three or more, are plain or marked. How many were read.
    Before 2026-12-25 each was a stray its column's figures left out: the two riders tied at "2=" had no place, and a
    chart's peaks written "#14" were text that nothing could rank. A column written "#" throughout holds places only where none
    reaches _PLACES_UNDER: an order export's "#1001", "#1002" name its orders (messy "orders")."""
    texts = [cell for cell in cells if cell.kind == V_TEXT]
    signed = explained([str(cell.value) for cell in texts], notes)
    read = _read_all([str(cell.value) for cell in texts], lambda text: marked_number(text, mark) or (signed_number(text, notes, mark) if text in signed else None),
                     0 if numbers * 2 >= counted else -(-counted * 4 // 5) - numbers)
    marked = [(cell, reading) for cell, reading in zip(texts, read) if reading is not None]
    if not marked:
        return 0
    if numbers * 2 < counted and (counted < 3 or (numbers + len(marked)) * 5 < counted * 4
                                  or any(str(cell.value).startswith("#") and reading.value >= _PLACES_UNDER for cell, reading in marked)):
        return 0
    for cell, reading in marked:
        cell.kind, cell.value, cell.format_kind = V_NUMBER, reading.value, F_PERCENT if reading.percent else cell.format_kind
    return len(marked)


def _signs_left_out(numbers: list[Cell]) -> list[Cell]:
    """The cells of a column of percents that write their figure without its sign ("50" and "38" among "45%", "62%" and
    "71%"): where two of its numbers or more, and half of them at least, are written in percent, and every other is above 1
    and at most 100, or 0. "What is the average rate" of those five was 17.96 for 53.2, likely correct (the outside review,
    2026-12-26). An amount among percents, or a fraction, says the column holds two kinds of figure, and is left as it is."""
    bare = [cell for cell in numbers if cell.format_kind != F_PERCENT]
    signed = len(numbers) - len(bare)
    return bare if signed >= max(2, len(bare)) and all(cell.value == 0 or 1 < cell.value <= 100 for cell in bare) else []


def _type_column(column: Column, cells: list[Cell], strays: list[Stray], tab: str, says: Mapping[str, int] | None = None, notes: Mapping[str, str] | None = None,
                 mark: str | None = None, amounts: bool = True,
                 printed: Sequence[Cell] = ()) -> bool:
    """A column's type by its majority, markers aside; cells of a typed column that do not fit are set apart by kind and
    stay on their lines. ``says``: what the workbook's loading read the letters beside its numbers to say (_read_lettered);
    ``notes``: what the signs that the tab's notes explain mean (_read_marked).
    ``mark``, ``amounts``: how its numbers are written, where its cells or its workbook's say (_quantities). ``printed``: the
    column's cells on its printed lines, which write their figures as its lines do and are read so too, and say with them
    what unit it writes: "1115 kg" under "900 kg" and "215 kg" is the figure 1115 (made-up lists, 2026-12-26).
    Whether a cell was retyped: read as a number of the column's unit or in full, as the number under its marks, or as a
    date its digits write."""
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
    scaled = _read_lettered(cells, counts[V_NUMBER], counted, says, mark or POINT) if says and top in (None, V_NUMBER) else None
    if scaled is not None:
        top, column.unit = V_NUMBER, scaled
    stated = _quantities([*cells, *printed], counted + sum(cell.kind not in (V_MARKER, V_ERROR) for cell in printed), mark, amounts) if top is None else None
    if stated is None and printed and top is None:      # the lines' own under a total written in another ("1.2 t" under kilograms)
        stated = _quantities(cells, counted, mark, amounts)
    if stated is not None:     # "1,370 tons", "20 knots": numbers of one unit; each reads its number and shows the sheet's text
        column.unit, numbers_of = stated
        for cell in (*cells, *printed):
            if cell.kind == V_TEXT and str(cell.value) in numbers_of:
                cell.kind, cell.value = V_NUMBER, numbers_of[str(cell.value)]
        top = V_NUMBER
    marked = _read_marked(cells, counts[V_NUMBER], counted, notes, mark or POINT) if top in (None, V_NUMBER) and stated is None else 0
    for cell in printed if scaled is not None or marked else ():
        if cell.kind == V_TEXT and (found := (lettered_number if scaled is not None else marked_number)(str(cell.value), mark or POINT)) is not None:
            if marked:
                cell.kind, cell.value, cell.format_kind = V_NUMBER, found.value, F_PERCENT if found.percent else cell.format_kind
            elif found[1] in says:
                cell.kind, cell.value = V_NUMBER, float(Decimal(repr(found[0])).scaleb(says[found[1]]))
    top = V_NUMBER if marked else top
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
                cell.stray = _stray_kind(cell, column.name, mark or POINT)
                strays.append(Stray(cell.address, tab, cell.row, column.position, cell.stray, cell.raw))
    bare = _signs_left_out([cell for cell in cells if cell.kind == V_NUMBER]) if top == V_NUMBER else []
    for cell in bare:
        cell.value, cell.format_kind = hundredth(cell.value), F_PERCENT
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
    return scaled is not None or stated is not None or marked > 0 or bool(dated) or bool(bare)


def _months_beside(cells: list[Cell]) -> bool:
    """A text that may be a month or a season ("2011-12", values.month_or_season) is a month in a column that writes
    months so: at least as many of its cells are months of that form no season is ("2011-10", "2011-11"). A series
    written "2011-01" to "2011-12" read its December as a line with a key of another kind, a total left out of every
    sum, and each year from 2001 to 2011 lost one month so; a column of seasons ("2010-11", "2011-12") holds no such
    month and stays texts (2026-12-25). Whether a cell was retyped."""
    either = [(cell, period) for cell in cells if cell.kind == V_TEXT and month_or_season(str(cell.value)) and (period := typed_period(str(cell.value))) is not None]     # the calendar has no year 0
    if not either or sum(cell.kind == V_PERIOD and cell.period is not None and cell.period.kind == P_MONTH and iso_month(str(cell.value)) for cell in cells) < len(either):
        return False
    for cell, period in either:
        cell.kind, cell.period = V_PERIOD, period
    return True


def _marked_dates(cells: list[Cell]) -> bool:
    """A date with a mark set on it ("11/09/2013*": values.marked_period) is that date in a column half of whose cells or
    more write one, marked or not, and still shows the mark, which says something of its line. Left a text, it was no
    day at all: a season's games that a note marks were all of December's, and "how many games were played in December
    2013" was answered 0 for 6 (the generated sweep, 2026-12-25). Whether a cell was retyped."""
    texts, days = [cell for cell in cells if cell.kind == V_TEXT], sum(cell.kind in (V_DATE, V_PERIOD) for cell in cells)
    marked = [(cell, period) for cell, period in zip(texts, _read_all([str(cell.value) for cell in texts], marked_period, -(-len(cells) // 2) - days)) if period is not None]
    if not marked or (len(marked) + days) * 2 < len(cells):
        return False
    for cell, period in marked:
        cell.kind, cell.period, cell.format_kind = (V_DATE, period, F_DATE) if period.kind == P_DAY else (V_PERIOD, period, F_GENERAL)
    return True


def _days_in_order(cells_of: list[list[Cell]], typed: Mapping[str, str]) -> bool:
    """The days each column writes in digits with the year last ("16/05/2026", "04/05/2026"), with no year ("16/5") or as
    the ends of a range are read in one order, the one its cells show (values.days_first), or, where none of them shows it, the one the table's other such columns show: a
    sheet writes its days one way. Each cell was read by itself, month first wherever it could be: a list of May's
    orders held 16 May beside 5 April, and "how many were placed in May" missed every one of the month's first twelve
    days, with no warning (13 of the 29 such columns of WikiTableQuestions' tables are day first, 2026-12-25). A cell the
    other order alone can read keeps it, and so does one the loading read (``typed``: engine/program/dates.py reads a
    column by the same rule). A range is one only with its days read in the right order ("10/05/2022 -
    16/05/2022" ends before it starts, month first). Whether a cell was retyped."""
    days = [[(cell, text, figures) for cell in cells if cell.kind in (V_DATE, V_PERIOD, V_TEXT) and isinstance(cell.raw, str) and DAY_DIGITS.search(cell.raw) and clean(cell.raw) not in typed
             and (figures := day_figures(text := unmarked(cell.raw))) and (cell.period is not None or len(figures) == 2)] for cells in cells_of]
    orders = [days_first(each for _cell, _text, figures in column for each in figures) for column in days]
    shown = {order for order in orders if order is not None}
    retyped = False
    for column, order in zip(days, orders):
        if not (shown == {True} if order is None else order):
            continue
        for cell, text, _figures in column:
            if (period := day_first_period(text)) is not None and period != cell.period:
                if cell.period is None:
                    cell.kind, cell.format_kind = V_PERIOD, F_GENERAL
                else:     # a marked day shows its text
                    cell.value = period.start if cell.value == cell.period.start else cell.value
                cell.period, retyped = period, True
    return retyped


_FROM_YEAR = re.compile(r"(\d{4})\s*-")


def _open_spans(cells: list[Cell]) -> bool:
    """A bare year with a hyphen after it ("2003-" under "1990–2001") is a span of years with no end yet, as one with a dash
    before it is a span with no start ("–1954": values.parse_number), in a column that writes no other number: it stays the
    text it is, and its first figure is that year. Beside other numbers the hyphen is the sign some exports write after a
    figure below zero ("1,250.00-", "2010-"). Read as -2003, the holder still in office had come "after 1945" in no list:
    8 for 9 (WikiTableQuestions csv/201-csv/10.csv, 2026-12-25). Whether a cell was retyped."""
    numbers = [cell for cell in cells if cell.kind == V_NUMBER]
    if not numbers or not all(isinstance(cell.raw, str) and (year := _FROM_YEAR.fullmatch(cell.raw.strip())) and year_number(int(year.group(1))) for cell in numbers):
        return False
    for cell in numbers:
        cell.kind, cell.value, cell.format_kind = V_TEXT, clean(cell.raw), F_GENERAL
    return True


def _seconds_alone(cells: list[Cell]) -> bool:
    """A figure under sixty is a time of that many seconds in a column that writes its longer times to a part of a second
    ("57.73" beside "1:01.20": values.column_times), and stays the text it is. As figures, the runs over a minute were the
    strays of their column: the slowest was the last one under it, and "how many runs were under 3 minutes 5 seconds" had
    nothing to count (14 columns of WikiTableQuestions' open tables write their times so, 2026-12-25). Whether a cell was
    retyped."""
    numbers = [cell for cell in cells if cell.kind == V_NUMBER]
    if not 0 < len(numbers) < len(cells) or not all(0 <= cell.value < 60 for cell in numbers) or all(float(cell.value).is_integer() for cell in numbers):
        return False
    texts = [str(cell.value) if cell.kind != V_NUMBER else clean(cell.raw) if isinstance(cell.raw, str) else f"{round(cell.value, 3):g}" for cell in cells]
    times = column_times(texts, duration_seconds)
    if any(seconds is None for cell, seconds in zip(cells, times) if cell.kind == V_NUMBER) or sum(seconds is not None for seconds in times) * 5 < len(cells) * 4:
        return False
    for cell, text in zip(cells, texts):
        if cell.kind == V_NUMBER:
            cell.kind, cell.value, cell.format_kind = V_TEXT, text, F_GENERAL
    return True


_WITHOUT_YEAR = (2001, 2004, 2003)     # the years such days may stand in: a common year, one with a February 29, and one whose next year has it


def _days_without_year(columns: list[Column], records: list[Line], printed: list[Line], typed: Mapping[str, str]) -> bool:
    """The days a column writes without a year ("February 21", "Mar 30†", "9/14"), as the workbook's loading read them
    (``typed``: cell text -> "--MM-DD", engine/program/dates.py), stand in a year, so that they are ordered, kept before
    or after a day, grouped by month and counted between as any dates are: the year their heading names ("2024" over
    "March 5": heading_years), or else one of no meaning (Column.no_year), each day shown as the sheet writes it. Where
    the lines follow the calendar and pass once from its end to its beginning, the days on the far side are the next
    year's: a season from August to May ends in May. As texts, a season's races had no month and no order: "how many
    races are run before July" was answered 1 for 8, and the busiest month was a tie of every day (the generated sweep,
    2026-12-25). Whether a cell was retyped."""
    if not any(day.startswith(MONTH_ALONE) for day in typed.values()):
        return False
    lines = sorted((*records, *printed), key=lambda line: line.row)
    years: dict[tuple[str, int], int] | None = None
    retyped = False
    for column in columns:
        held = [(line, cell) for line in lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind == V_DATE]
        if not held or not all(typed.get(clean(str(cell.raw)), "").startswith(MONTH_ALONE) for _line, cell in held):
            continue
        years = heading_years(lines) if years is None else years
        under = [years.get((line.tab, line.row)) for line, _cell in held]
        column.no_year = None in under
        if column.no_year:
            days = [(cell.period.month, cell.period.day) for _line, cell in held]
            falls, rises = ([at for at in range(1, len(days)) if (days[at] < days[at - 1] if way else days[at] > days[at - 1])] for way in (True, False))
            passed = falls[0] if len(falls) == 1 < len(rises) and days[-1] < days[0] else None      # down the lines into the next year
            began = rises[0] if len(rises) == 1 < len(falls) and days[-1] > days[0] else None       # or up them, the latest first
            later = [passed is not None and at >= passed or began is not None and at < began for at in range(len(days))]
            first = next((year for year in _WITHOUT_YEAR if all(in_year(cell.period, year + after) for (_line, cell), after in zip(held, later))), _WITHOUT_YEAR[0])
            under = [first + after for after in later]
        for (_line, cell), year in zip(held, under):
            if (period := in_year(cell.period, year)) is not None:
                cell.period, retyped = period, True
                cell.value = cell.value if column.no_year else period.start
    return retyped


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


def _read_lists(columns: list[Column], records: list[Line], printed: list[Line], read: Mapping[int, str], several: Mapping[int, str]) -> None:
    """How the cells of each text column list several things (Column.items): as they show it themselves (lists.list_form),
    or by the mark the workbook's loading read them to list by (``read``: sheet column -> mark; closed.py listing_records).
    An item to a line of the cell reads set apart by a mark the column writes nowhere: a line break reads as a space, and
    "Ann Lee", "Bo Day" on two lines of one cell were the one name "Ann Lee Bo Day" to the question, the answer and every
    count (WikiTableQuestions csv/202-csv/218.csv, 2026-12-25). A break between two facts of one thing ("2.7 in" over
    "230 kpixel", "Hall" over "(Elm)") lists nothing, and stays the sheet's layout. Of a column of whole numbers with a mark
    between them the loading's reading alone says that they are several (``several``: Grid.several)."""
    for column in columns:
        column.numbers = several.get(column.col, "")
        if column.kind not in (V_TEXT, MIXED):
            continue
        cells = [cell for line in (*records, *printed) if (cell := line.cells.get(column.position)) is not None and cell.kind == V_TEXT and isinstance(cell.raw, str)]
        texts = [cell.raw for cell in cells]
        between = column.numbers.removeprefix(NUMBERS)
        form = ListForm(between, numbers=True) if between else list_form(texts)
        if form is None and column.col in read:
            form = form_by(texts, read[column.col])
        if form is not None and form.mark == LINE:
            mark = next((mark for mark in LINE_READS if not any(mark in text for text in texts)), None)
            if mark is None:
                continue
            form = replace(form, mark=mark, breaks=True)
            for cell in cells:
                cell.raw = cell.value = f"{mark} ".join(split_items(cell.raw, LINE))
        column.items = form


def _read_marks(columns: list[Column], records: list[Line]) -> None:
    """The marks that tell some of each column's cells from the others (Column.marks, values.cell_marks): "@ Elm" among a
    season's opponents, "c. 1850" among years, "43*" among scores. None in prose and in a column of lists."""
    for column in columns:
        if column.role == SECTION_LABEL or column.items is not None:
            continue
        cells = [cell for line in records if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind not in (V_BLANK, V_MARKER, V_ERROR)]
        said = {raw: clean(raw) for raw in dict.fromkeys(cell.raw for cell in cells if isinstance(cell.raw, str))}
        texts = [said[cell.raw] for cell in cells if isinstance(cell.raw, str)]
        if texts and sorted(map(len, texts))[len(texts) // 2] <= _PLACES_WITHIN:
            column.marks = cell_marks(texts, len(cells) - len(texts))


_PLACE_CELLS = 3           # a figure's place that a word names or a bracket sets apart is a column where this many cells hold it
_ASIDES_MOST = 2           # the figures of a bracket after a place that are columns ("36–8 (24–7)")
_PLACES_WITHIN = 90        # a cell of more characters is prose: its figures stand in no fixed place


def _named_places(filled: list[tuple[Place, ...]], fewest: int) -> tuple[list[str], dict[str, str]]:
    """The words the places of a column's cells go by, and the one each written word goes by: "miles" for the "mile" of "1
    mile" too (each word of the two the same, or one that the other goes on by a letter or two), "L" for the "L flat" of
    "2.0 L flat" where no cell writes both ("8 episodes; 16 episodes total" writes two). A word names a place where 4 in
    5 of the cells (``filled``, those that write a figure), and ``fewest`` or more, write it, once each, and with it every
    other word that one cell in ten writes, _PLACE_CELLS at the least, as many as a column has places, those most cells
    write; none the cells write beside years alone ("2014 World Cup"), which count nothing."""
    written = [Counter(place.word.casefold() for place in places if place.word) for places in filled]
    words = Counter(word for cell in written for word in cell)
    together = {(a, b) for cell in written if len(cell) > 1 for a in cell for b in cell if a != b}
    reps: dict[str, str] = {}
    for word in sorted(words, key=lambda word: (-words[word], word)):
        parts = word.split()

        def alike(rep: str) -> bool:
            held = rep.split()
            if (word, rep) in together:
                return False
            if len(held) != len(parts):
                return all(a == b for a, b in zip(parts, held))
            return all(map(same_word, parts, held))
        reps[word] = next((rep for rep in dict.fromkeys(reps.values()) if alike(rep)), word)
    support: Counter = Counter()
    counting: set[str] = set()
    for cell in filled:
        held = Counter(reps[place.word.casefold()] for place in cell if place.word)
        support.update(word for word, times in held.items() if times == 1)
        counting.update(reps[place.word.casefold()] for place in cell if place.word and not year_number(place.value))
    named = sorted((word for word, n in support.items() if word in counting and n >= _PLACE_CELLS and n * 10 >= len(filled)), key=lambda word: (-support[word], word))
    if not named or support[named[0]] * 5 < len(filled) * 4 or support[named[0]] < fewest:
        return [], reps
    return named[:_PARTS_MOST + _ASIDES_MOST], reps


_MORE_FIGURES = re.compile(r"(?:\D*+\d++){40}")      # ten figures and more, their thousands and decimals counted apart


def _opening(text: str) -> str:
    """A cell's text as far as the figures in its places go (_PARTS_MOST and _ASIDES_MOST), where it writes figures and
    marks alone until then, no bracket, and nowhere a time: of a column of 500 figures a cell each was read, and its first
    three are parts (DataBench 063_Influencers, 2026-12-27)."""
    many = _MORE_FIGURES.match(text) if len(text) > _PLACES_WITHIN and ":" not in text else None
    if many is None or "(" in many.group() or any(map(str.isalpha, many.group())):
        return text
    return many.group()


def _fixed_places(held: list[tuple[Place, ...]], figures: bool, own: bool) -> tuple[list[tuple[str, int]], dict[str, str]]:
    """The places of a column's cells that are columns of their own, in order, each (its word, 0) or ("", k) for the
    k-th figure of a cell, and the word each written word goes by (_named_places). ``held``: each counted cell's places.
    A place goes by its word where one word stands in most cells that write a figure, half the counted ones or more,
    whatever share of the cell is digits. ``figures``: the typical cell is figures, and every place 4 in 5 of the counted
    cells hold is a column. Elsewhere one is where a mark sets it apart from the words in 4 in 5 (Place.apart: "1843
    (completed)", "Ann Lee (18)"). The figures a bracket holds after such a place ("1 - 0 (10)", "36–8 (24–7)") are places
    where _PLACE_CELLS cells hold them, two at the most. ``own``: the first figure is the column's own number, no part."""
    filled = [places for places in held if len(places) > own]
    if len(filled) < _PLACE_CELLS:
        return [], {}
    beside = [places[own:] for places in filled]
    named, reps = _named_places(beside, _PLACE_CELLS if own else max(_PLACE_CELLS, -(-len(held) // 2)))

    def bare(place: Place) -> bool:
        return not place.word or reps[place.word.casefold()] not in named
    order: dict[str, list[int]] = {}
    for cell in beside:
        for k, place in enumerate(cell, own + 1):
            if not bare(place):
                order.setdefault(reps[place.word.casefold()], []).append(k)
    out = [(sorted(at)[len(at) // 2], word, 0) for word, at in order.items()]
    asides, taken = 0, own
    for k in range(own + 1, _PARTS_MOST + _ASIDES_MOST + 1):
        holding = [places for places in filled if len(places) >= k]
        if k <= _PARTS_MOST and not asides and not own and (len(holding) if figures else sum(places[k - 1].apart for places in holding)) * 5 >= len(held) * 4:
            taken = True
        elif taken and asides < _ASIDES_MOST and len(holding) >= _PLACE_CELLS and (
                asides or own or sum(places[k - 2].closed == "(" for places in holding) * 5 >= len(holding) * 4):
            asides += 1
        else:
            break
        if sum(bare(places[k - 1]) for places in holding) * 2 >= len(holding):
            out.append((k, "", k if not asides else -k))
    return [(word, k) for _at, word, k in sorted(out, key=lambda place: (place[0], place[1]))][:_PARTS_MOST + _ASIDES_MOST], reps


def _part_columns(columns: list[Column], records: list[Line], printed: list[Line], marks: Mapping[int, str]) -> list[Column]:
    """A column whose cells write figures in fixed places gets one number column per place (_fixed_places; what a cell's
    places are, engine/sheet/values.py cell_places: digits, marks and the words beside them). A place goes by the word the
    cells write beside it, "Length miles" and "Length km" of "3 miles (4.8 km)", and without one by its number: "Score
    #1" holds each cell's first figure of "3–2", "W 55-7" or "12.9 (55.2)", "Score #2" its second. A number column's cells
    read as their first figure: the one a bracket holds beside it ("200 mi (320 km)", "41(11)") is a place too, in a table
    with no more than _PARTS_MOST such columns (a climate table prints every month twice, in two units, and says so once).
    Each part cell traces to the cell it was read from; the column itself is unchanged, and the parts are not the sheet's
    own columns (col -1). A column of prose that holds a figure ("Apollo 13", "10 Main St") gets none. Until 2026-12-25
    only cells of FIGURE_SHARE digits had parts: "What's the average length, in km" of "3 miles (4.8 km)" was served from
    the coordinates (WikiTableQuestions csv/203-csv/41.csv). marks: sheet column -> the mark before its numbers' decimals (Grid.marks);
    in one the loading read as one thing told by several whole numbers (Column.numbers) none stands so: "3,1" is three goals
    to one, and had the three alone."""
    parts: list[Column] = []
    names = {column.name for column in columns}
    shares: dict[str, float] = {}               # figure_share of each distinct text, read once

    def written(cell: Cell) -> str | None:
        """The text a cell's places are read from: a text cell's own, a number's where a bracket stands beside it."""
        if cell.kind == V_TEXT:
            return cell.raw if isinstance(cell.raw, str) else str(cell.value)
        return cell.raw if cell.kind == V_NUMBER and isinstance(cell.raw, str) and "(" in cell.raw else None

    def places_in(cell: Cell, read: Mapping[str, tuple[Place, ...]]) -> tuple[Place, ...]:
        held = read.get(written(cell), ())
        return (Place(float(cell.value)), *held[1:]) if cell.kind == V_NUMBER and not isinstance(cell.value, bool) else held
    chosen: list[tuple[Column, list[Cell], bool, list[tuple[str, int]], dict[str, str], dict[str, tuple[Place, ...]]]] = []
    for column in columns:
        own, mark = column.kind == V_NUMBER, "" if column.numbers else marks.get(column.col, POINT)
        if not own and column.kind not in (V_TEXT, MIXED) or column.role == SECTION_LABEL or column.items is not None and column.items.numbers:     # "101,102": two rooms, no first and second figure of a cell
            continue
        cells = [cell for line in records if (cell := line.cells.get(column.position)) is not None and cell.row == line.row]
        counted = [cell for cell in cells if cell.kind not in (V_MARKER, V_ERROR, V_BLANK) and (cell.kind != V_TEXT or any(map(str.isalnum, str(cell.value))))]     # "—" says there is none
        texts = [str(cell.value) for cell in counted if cell.kind == V_TEXT]
        if len(counted) < 3 or not own and not texts or own and not any(cell.kind == V_NUMBER and written(cell) for cell in counted):
            continue
        for text in texts:
            if text not in shares:
                shares[text] = figure_share(text)
        typical = sorted(texts, key=lambda text: shares[text])[len(texts) // 2] if texts and not own else ""
        figures = not own and shares[typical] >= FIGURE_SHARE
        if not own and not figures and (sorted(map(len, texts))[len(texts) // 2] > _PLACES_WITHIN or sum(shares[text] > 0 for text in texts) * 2 < len(counted)):     # half the cells hold a figure (_fixed_places)
            continue
        if not own and (times_in(column, records) or digits_in_groups(texts)):       # the figure of "57.39" beside "1:00.09" is that time, and a telephone number holds none
            continue
        distinct = dict.fromkeys(text for line in (*records, *printed) if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and (text := written(cell)) is not None)
        numbered = numbered_letters(distinct)
        read = {text: cell_places(_opening(text), numbered, mark) for text in distinct}
        # a cell of words that writes a time says nothing of where the others write their figure: "Ann Lee (USA) 8:33.95" among "Bo Day (USA) 11.03"
        held = [places_in(cell, read) for cell in counted if cell.kind == V_NUMBER or not own and (figures or not holds_time(str(cell.value)))]
        places, reps = _fixed_places(held, figures, own)
        if column.items is not None and column.items.mark == QUOTES and len(places) < 2:     # "[101]", "[101, 202]": the first a list holds has no place of its own
            places = []
        if places or figures:
            chosen.append((column, counted, figures, places, reps, read))
    doubled = sum(column.kind == V_NUMBER for column, *_ in chosen) > _PARTS_MOST
    for column, counted, figures, places, reps, read in chosen:
        if column.kind == V_NUMBER and doubled:
            continue
        for word, k in places:
            found: list[tuple[Line, Cell, Place]] = []
            for line in (*records, *printed):
                cell = line.cells.get(column.position)
                if cell is None or cell.row != line.row or column.kind == V_NUMBER and cell.kind != V_NUMBER:     # a number column's stray holds no bracket beside its number
                    continue
                held = places_in(cell, read)
                named = [place for place in held if word and place.word and reps.get(place.word.casefold()) == word]
                if len(named) == 1 or not word and len(held) >= abs(k):     # a cell that writes the word twice holds no one figure of it
                    found.append((line, cell, named[0] if word else held[abs(k) - 1]))
            spelled = Counter(place.word for _line, _cell, place in found if place.word.casefold() == word)
            label = min(spelled, key=lambda text: (-spelled[text], text)) if word else f"{PART_MARK}{abs(k)}"
            name = f"{column.name} {label}"
            if name in names:
                continue
            names.add(name)
            position, percent = len(columns) + len(parts), all(place.word == "%" for _line, _cell, place in found)
            for line, cell, place in found:
                raw = f"{place.value * 100:g}%" if percent else f"{place.value:g}" if abs(place.value) < 1e15 else str(place.value)
                line.cells[position] = Cell(row=cell.row, col=cell.col, raw=raw, kind=V_NUMBER, value=place.value, format_kind=F_PERCENT if percent else F_GENERAL)
            seen = [place.value for line, _cell, place in found if line.role not in PRINTED_ROLES]
            path = (name,) if k < 0 else (*(column.path or (column.name,)), label)      # a bracket's figure is no peer of the figures before it
            parts.append(Column(position=position, col=-1, letter="", name=name, path=path, role=MEASURE, kind=V_NUMBER, of=(column.position,),
                                format_kind=F_PERCENT if percent else F_GENERAL, unit=label if word else "", filled=len(seen), distinct=len(set(seen))))
        marked = _mark_part(column, counted, records, printed, len(columns) + len(parts), names) if figures and any(places_in(cell, read) for cell in counted) else None
        if marked is not None:
            names.add(marked.name)
            parts.append(marked)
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
            line.cells[position] = Cell(row=cell.row, col=cell.col, raw=cell.raw, kind=V_PERIOD, value=cell.value, period=typed_period(month))
            if line.role not in PRINTED_ROLES:
                filled += 1
                seen.add(month)
        names.add(name)
        out.append(Column(position=position, col=-1, letter="", name=name, path=(*(column.path or (column.name,)), SECTION_MARK), of=(column.position,),
                          role=PERIOD, kind=V_PERIOD, format_kind=F_GENERAL, filled=filled, distinct=len(seen)))
    return out


TIMES_FEWEST = 3           # a column writes times where this many of its cells do, and half of them or more


def times_in(column: Column, lines: list[Line]) -> dict[int, float]:
    """{row: the time its cell writes, in the smallest unit it writes ("4:08" is 248, "2:05:31" 7,531)} of a column that
    writes times: TIMES_FEWEST or more of its cells and half of them or more, markers and errors aside ("OFF" on some
    lines of a rota is no time, and leaves it one). Empty for any other. A column whose times are hours and minutes
    (Column.times OF_DAY, IN_HOURS) holds them in seconds (values.clock_seconds), and so does one of times by the
    twelve-hour clock."""
    if column.kind not in (V_TEXT, MIXED):
        return {}
    cells = [(line.row, cell) for line in lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind not in (V_BLANK, V_MARKER, V_ERROR)]
    texts = [(row, str(cell.value)) for row, cell in cells if cell.kind == V_TEXT and str(cell.value)[:1].isdigit()]     # a name's column is left here
    if len(texts) < TIMES_FEWEST or len(texts) * 2 < len(cells) or not any(TIME_SIGN.search(text) for _row, text in texts):
        return {}
    read = clock_seconds if column.times in (OF_DAY, IN_HOURS) or any(map(twelve_hours, dict.fromkeys(text for _row, text in texts))) else duration_seconds
    out = {row: seconds for (row, _text), seconds in zip(texts, column_times([text for _row, text in texts], read)) if seconds is not None}
    return out if len(out) >= TIMES_FEWEST and len(out) * 2 >= len(cells) else {}


def _read_times(columns: list[Column], records: list[Line], said: Mapping[int, TimesRead]) -> dict[int, dict[int, float]]:
    """What the times of each column that writes them say (Column.times): times of day where they stand by the twelve-hour
    clock, lengths of time in hours where the sheet's own format counts hours past a day ("[h]:mm"), and what the
    workbook's loading read of any other (``said``, by sheet column): "4:08" is an hour of the day, hours worked or a
    race's minutes, and its cells alone do not tell. {position: {row: its time}} of those columns (_times_in)."""
    out: dict[int, dict[int, float]] = {}
    for column in columns:
        if not (held := times_in(column, records)):
            continue
        cells, before = [line.cells[column.position] for line in records if line.row in held], column.times
        if sum(twelve_hours(str(cell.value)) is not None for cell in cells) * 2 > len(cells):
            column.times = OF_DAY
        elif sum(cell.format_kind == F_DURATION for cell in cells) * 2 > len(cells):
            column.times = IN_HOURS
        elif column.col in said:
            column.times = said[column.col].say
        out[column.position] = held if column.times == before else times_in(column, records)
    return out


def _times_added_up(columns: list[Column], records: list[Line], held: dict[int, dict[int, float]]) -> set[int]:
    """The rows of the records whose times are those of the lines over them added up, whatever their words: "Total | | |
    26:40" under a week's hours. Times are texts to the lines' own arithmetic (line_facts), so such a line was one more
    shift: it doubled every total of the hours and was the longest shift of all (made-up timesheets, 2026-12-25). Every
    time the line writes is its column's sum since the last such line, over TIMES_FEWEST lines or more that hold one
    above zero; and it leaves blank a column all those lines fill, or two of its times are sums, or it closes the table.
    held: the times of each column that writes them (_read_times)."""
    out: set[int] = set()
    since, added, timed, filled = 0, Counter(), Counter(), Counter()     # the lines since the last such line; of each column, their times added up, how many are above zero, and the cells they hold
    for at, line in enumerate(records) if held else ():
        own = {position: times[line.row] for position, times in held.items() if line.row in times}
        if (own and all(timed[position] >= TIMES_FEWEST and abs(added[position] - seconds) < 0.5 for position, seconds in own.items())
                and (len(own) > 1 or at == len(records) - 1 or any(column.position not in line.cells and filled[column.position] == since for column in columns))):
            line.label = " ".join(_label_of(cell) for position, cell in sorted(line.cells.items()) if cell.kind in (V_TEXT, V_DATE, V_PERIOD) and position not in own)
            out.add(line.row)
            since, added, timed, filled = 0, Counter(), Counter(), Counter()
            continue
        since += 1
        for position, seconds in own.items():
            added[position] += seconds
            timed[position] += seconds > 0
        filled.update(line.cells.keys())
    return out


def stamps_in(column: Column, lines: list[Line]) -> dict[int, float]:
    """{row: the moment its cell writes, its day and the time of day after it, in seconds} of a column of days that writes a
    time beside half its days or more, TIMES_FEWEST or more of them, one past midnight at least: a day typed as a
    date-time shows 00:00:00 and says nothing of the hour. Empty for any other."""
    if column.kind != V_DATE or column.no_year:
        return {}
    days = [(line.row, cell) for line in lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind == V_DATE and cell.period is not None and cell.period.start is not None]
    out = {row: dt.date.fromisoformat(cell.period.start).toordinal() * DAY_SECONDS + seconds for row, cell in days if (seconds := stamp_seconds(cell.raw)) is not None}
    return out if len(out) >= TIMES_FEWEST and len(out) * 2 >= len(days) and any(moment % DAY_SECONDS for moment in out.values()) else {}


def _moments(column: Column, lines: list[Line]) -> dict[int, float]:
    """{row: the time of day its cell writes, in seconds} of a column of them."""
    held = [(line.row, str(cell.value)) for line in lines if (cell := line.cells.get(column.position)) is not None and cell.kind == V_TEXT]
    return {row: seconds for (row, _text), seconds in zip(held, column_times([text for _row, text in held], clock_seconds)) if seconds is not None}


def add_lengths(table: Table, said: Mapping[int, TimesRead]) -> None:
    """The lengths between two columns of times as columns of the table's own (_lengths_between), added to it as compiled:
    nothing else of a table reads them, so a tab of which the loading says only when what a column ends began is not
    compiled again for them (compile_workbook)."""
    table.columns.extend(_lengths_between(table.columns, table.lines, table.printed, said))


def _lengths_between(columns: list[Column], records: list[Line], printed: list[Line], said: Mapping[int, TimesRead]) -> list[Column]:
    """A column whose times say when what began at another column's times ended (TimesRead.since) gets the lengths between
    the two as a column of their own, named by both ("OUT − IN"), each cell traced to the end's: "how long was the
    longest shift" over a rota of starts and ends asks for a figure no cell holds. An end before its start is the next
    day's ("22:00" to "6:00" is 8:00); where neither column ever reaches 13:00, nor writes an hour 0, the clock counts
    twelve hours, and "9:00" to "5:00" is 8:00 as well. Between two columns that write the day too (stamps_in) an end is no other
    day's than it says, and one before its start gives the line no length: "which job took the longest", four hours or
    eight, was counted in days, all 0 but the one that ran past midnight (made-up jobs, 2026-12-26). None where the sheet
    has a column of those lengths itself, as times or as a number of hours."""
    out: list[Column] = []
    at = {column.col: column for column in columns if column.col >= 0}
    for end in columns:
        start = at.get(said[end.col].since) if end.col in said else None
        if start is None:
            continue
        lines = [*records, *printed]
        dated = start.kind == end.kind == V_DATE
        if not dated and (start.times != OF_DAY or end.times != OF_DAY):
            continue
        began, ended = (stamps_in if dated else _moments)(start, lines), (stamps_in if dated else _moments)(end, lines)
        ends = [(line, line.cells[end.position], began[line.row], ended[line.row]) for line in lines if line.row in began and line.row in ended and not (dated and ended[line.row] < began[line.row])]
        if len(ends) < TIMES_FEWEST:
            continue
        moments = [moment for _line, _cell, first, last in ends for moment in (first, last)]
        clock = DAY_SECONDS // 2 if max(moments) < 13 * HOUR_SECONDS and min(moments) >= HOUR_SECONDS else DAY_SECONDS
        lengths = [(line, cell, last - first if last >= first else last - first + clock) for line, cell, first, last in ends]
        if any(_holds_lengths(column, lengths) for column in columns):
            continue
        position, whole = len(columns) + len(out), any(length % 60 for _line, _cell, length in lengths)
        for line, cell, length in lengths:
            written = time_written(length, whole)
            line.cells[position] = Cell(row=cell.row, col=cell.col, raw=written, kind=V_TEXT, value=written, format_kind=F_DURATION)
        name = f"{end.name} − {start.name}"
        out.append(Column(position=position, col=-1, letter="", name=name, path=(name,), role=LABEL, kind=V_TEXT, format_kind=F_GENERAL, times=IN_HOURS, of=(end.position, start.position),
                          filled=sum(1 for line, _cell, _length in lengths if line.role not in PRINTED_ROLES), distinct=len({length for _line, _cell, length in lengths})))
    return out


def _holds_lengths(column: Column, lengths: list[tuple[Line, Cell, float]]) -> bool:
    """Whether a column writes these lengths of time itself, on 4 in 5 or more of the lines where it holds one: as times
    ("7:45") or as a number of hours ("7.75")."""
    held = [(cell, length) for line, _end, length in lengths if (cell := line.cells.get(column.position)) is not None]
    if len(held) < TIMES_FEWEST:
        return False
    others = 0
    for cell, length in held:
        seconds = cell.value * 3600 if cell.kind == V_NUMBER else clock_seconds(str(cell.value)) if cell.kind == V_TEXT else None
        others += seconds is None or not abs(seconds - length) < 60
        if others * 5 > len(held):
            return False
    return True


_OPENING_LETTERS = re.compile(r"^\W*([^\W\d_]+)")     # the run of letters, of any script, a cell opens with
_OPENING_WORDS = re.compile(r"^\W*([^\W\d_]+(?:[ .'’-]+[^\W\d_]+)*)(?![^\W_])")     # and the words before its first figure or its first mark
_MARKS_MOST = 3


def _mark_part(column: Column, counted: list[Cell], records: list[Line], printed: list[Line], position: int, names: set[str]) -> Column | None:
    """A column of figure cells that open with a few letters the lines share gets them as a text part: "Result #" holds
    "W" of "W 13–7" and "L" of "L 28–3", what each game's result was, beside "Result #1" and "Result #2", its scores; a
    cell with no figure ("Bye") holds its own letters. Only where at least 4 in 5 counted cells open with letters, at
    least two different ones (lines told apart, not one word every line writes) and no more than _MARKS_MOST or one for
    every five such cells, and each held by two cells on average (a mark lines share, not a name, a month, a place or a
    code each line writes). All the words before the figure where they are so shared ("Port Ann" of "Port Ann 45°25′N":
    its first word alone was the part until 2026-12-25, so no question of a town of two words found one), else the first
    ("Lost" of "Lost to Reds 3–2")."""
    name = f"{column.name} {PART_MARK}"
    texts = [str(cell.value) for cell in counted if cell.kind == V_TEXT]
    for pattern in (_OPENING_WORDS, _OPENING_LETTERS):
        opening = [m.group(1) for text in texts if (m := pattern.match(text))]
        distinct = {word.casefold() for word in opening}
        if len(opening) * 5 >= len(counted) * 4 and 2 <= len(distinct) <= min(max(_MARKS_MOST, len(opening) // 5), len(opening) // 2):
            break
    else:
        return None
    if name in names:
        return None
    filled, seen = 0, set()
    for line in (*records, *printed):
        cell = line.cells.get(column.position)
        if cell is None or cell.row != line.row or cell.kind != V_TEXT or not (m := pattern.match(str(cell.value))):
            continue
        line.cells[position] = Cell(row=cell.row, col=cell.col, raw=m.group(1), kind=V_TEXT, value=m.group(1))
        if line.role not in PRINTED_ROLES:
            filled += 1
            seen.add(m.group(1).casefold())
    return Column(position=position, col=-1, letter="", name=name, path=(*(column.path or (column.name,)), PART_MARK), of=(column.position,),
                  role=LABEL, kind=V_TEXT, format_kind=F_GENERAL, filled=filled, distinct=len(seen))


_WORDS_FEWEST = 5          # words in one place of a column's cells are a column where this many text cells ...
_WORDS_SHARE = 0.8         # ... and this share of them write them there
_SHARED_FEWEST = 2         # ... and cells that differ share them: this many more kinds of cell than of words ...
_SHARED_PART = 0.15        # ... and this share of the cells for the name a bracket follows, which a cell without one is too
_IN_BRACKET = re.compile(r"^([^()]*[^\s()])\s*\(([^()]+)\)(?:(?![()])[\W\d_])*$")      # a cell's words before its one bracket, behind which it writes figures or nothing, and those in it
_AFTER_COMMA = re.compile(r"^(.*[^\s,])\s*,(?!\d)\s*([^,()]*[^\s,()])(?:\s*\([^()]*\))?$")      # those around its last comma, a bracket behind them aside


def _shared_words(texts: list[str], marks: tuple[tuple[str, str], ...]) -> list[tuple[str, dict[str, str]]]:
    """(where a cell writes them, {cell text: the words there}) for each place in which a column's cells write a second
    fact in words, "{}" for the column's name: what follows the last comma ("Elm Park, OH": "{}, #" holds "OH"), what the
    bracket a cell ends in holds ("2004(Rovers)": "{} (#)" holds "Rovers"), its figures behind it or none ("Ann Lee (USA)
    11.03": "USA"), and the name before it ("Ann Lee (18)": "{} #" holds "Ann Lee"). The first two in _WORDS_SHARE of the
    cells, by two cells on average and by cells that differ (the code of "Sweden (SWE)" says what its name does). Words
    that stand elsewhere in the cells as well, before a comma or in a cell of their own, are no such fact ("Bo Day" of
    "Ann Lee, Bo Day", "Bo Day, Cy Roe" and "Bo Day": names listed, engine/sheet/lists.py). The name where cells of one
    name differ in the bracket alone, or in having one ("Ann Lee"), or in a mark of the column (``marks``, Column.marks):
    "Elm" of "@ Elm" and "Elm", one team at home and away."""
    out: list[tuple[str, dict[str, str]]] = []
    different = list(dict.fromkeys(texts))
    bare = {text: without_marks(text, marks) for text in different}
    after = {text: m.group(2) for text in different if (m := _AFTER_COMMA.match(bare[text]))}
    before = {" ".join(piece.split()).casefold() for text in different for piece in (text[:text.rindex(after[text])] if text in after else text).split(",")}
    bracket = {text: m for text in different if (m := _IN_BRACKET.match(bare[text]))}
    for place, read in (("{}, " + PART_MARK, after), ("{} (" + PART_MARK + ")", {text: m.group(2).strip() for text, m in bracket.items()})):
        read = {text: words for text, words in read.items() if any(map(str.isalpha, words)) and not any(map(str.isdigit, words))}
        filled, kinds = sum(text in read for text in texts), {words.casefold() for words in read.values()}
        if filled < max(_WORDS_FEWEST, _WORDS_SHARE * len(texts)) or not 2 <= len(kinds) <= filled // 2 or len(read) < len(kinds) + _SHARED_FEWEST:
            continue
        if read is not after or 2 * len(kinds & before) < len(kinds):
            out.append((place, read))
    named = {text: bracket[text].group(1) if text in bracket else name for text, name in bare.items()}
    kinds_of = lambda names: len({name.casefold() for name in names})     # noqa: E731
    if (sum(text in bracket for text in texts) >= _WORDS_FEWEST and all(any(map(str.isalpha, name)) for name in named.values()) and kinds_of(named.values()) > 1
            and kinds_of(different) - kinds_of(named.values()) >= max(_SHARED_FEWEST, _SHARED_PART * len(texts))):
        out.append(("{} " + PART_MARK, named))
    elif marks and kinds_of(bare.values()) > 1 and kinds_of(different) - kinds_of(bare.values()) >= _SHARED_FEWEST:
        out.append(("{} " + PART_MARK, bare))
    return out


def _word_parts(columns: list[Column], records: list[Line], printed: list[Line]) -> list[Column]:
    """A text column whose cells write a second fact in one place, in words the lines share (_shared_words), gets it as a
    text column, as _part_columns does the figures of its cells: a question of the lines of one, of how many there are
    and of which holds most then reads it whole. None in prose and in a column of lists (engine/sheet/lists.py). Until
    2026-12-25 only cells of figures gave up their words ("W 13-7"): "total tries for each club he played for" over
    "2004(Rovers)" was a total for each season (WikiTableQuestions csv/203-csv/34.csv), and "how many of these areas
    spread into more than one state" over "Elm-Oak, OH-IN" found 1 for 49."""
    parts: list[Column] = []
    names = {column.name for column in columns}
    for column in columns:
        if column.col < 0 or column.kind not in (V_TEXT, MIXED) or column.role == SECTION_LABEL:
            continue
        held = [(line, str(cell.raw)) for line in (*records, *printed) if (cell := line.cells.get(column.position)) is not None and cell.row == line.row and cell.kind == V_TEXT]
        if column.items is not None or not column.marks and sum("," in text or "(" in text for _line, text in held) < _WORDS_FEWEST:
            continue
        held = [(line, clean(text)) for line, text in held]
        texts = [text for line, text in held if line.role not in PRINTED_ROLES and any(map(str.isalnum, text))]
        if len(texts) < _WORDS_FEWEST or sorted(map(len, texts))[len(texts) // 2] > _PLACES_WITHIN:
            continue
        if not column.marks and sum("," in text or "(" in text for text in texts) < _WORDS_FEWEST:
            continue
        for place, read in _shared_words(texts, column.marks):
            name = place.format(column.name)
            if name in names:
                continue
            names.add(name)
            position, words = len(columns) + len(parts), []
            for line, text in held:
                if text in read:
                    cell = line.cells[column.position]
                    line.cells[position] = Cell(row=cell.row, col=cell.col, raw=read[text], kind=V_TEXT, value=read[text])
                    words.extend([read[text]] if line.role not in PRINTED_ROLES else [])
            parts.append(Column(position=position, col=-1, letter="", name=name, path=(name,), role=LABEL, kind=V_TEXT, format_kind=F_GENERAL, of=(column.position,),
                                filled=len(words), distinct=len({word.casefold() for word in words}), items=list_form(words)))
    return parts


def _signed_text(column: Column, line: Line) -> str | None:
    """What a cell that may carry a note's sign says; a number column's stray word ("Total 2/") is no figure of it."""
    cell = line.cells.get(column.position)
    return cell.raw if cell is not None and isinstance(cell.raw, str) and (column.kind != V_NUMBER or cell.kind == V_NUMBER) else None


def _signs_carried(columns: list[Column], records: list[Line], printed: list[Line], bands: Sequence[tuple[int, str]],
                   notes: Mapping[str, str]) -> tuple[list[tuple[Column, dict[str, list[str]]]], dict[str, tuple[str, ...]]]:
    """What carries the signs the notes of the tab explain (footnotes.explained): (each column whose cells do, with {a
    cell's text: its notes}, {a note's words: what carries its sign}): the headers, the headings and the cells, each as
    the sheet writes it, a figure by its line's label."""
    signed: list[tuple[Column, dict[str, list[str]]]] = []
    of: dict[str, dict[str, None]] = {}
    lines = (*records, *printed) if notes else ()
    for text, held in explained([*(part for column in columns if column.col >= 0 for part in column.path), *(label for _row, label in bands)], notes).items():
        for words in held:
            of.setdefault(words, {})[text] = None
    for column in columns if notes else ():
        read = explained([text for line in lines if (text := _signed_text(column, line)) is not None], notes) if column.col >= 0 else {}
        if not read:
            continue
        signed.append((column, read))
        for line in lines:
            text = _signed_text(column, line)
            for words in read.get(text, ()):
                of.setdefault(words, {})[line.label if column.kind == V_NUMBER and line.label else text] = None
    return signed, {words: tuple(held) for words, held in of.items()}


def _notes_told(columns: list[Column], records: list[Line], printed: list[Line], signed: list[tuple[Column, dict[str, list[str]]]],
                notes: Mapping[str, str]) -> list[tuple[str, Column, dict[int, str]]]:
    """The notes of each line, for a column whose cells carry signs that notes of the tab explain (_signs_carried), as
    _told_columns takes them: "Country note" holds "2004 data." on the line of "Belgium \\3" where "\\3 2004 data." stands
    under the table. A number column has them in a table with no more than _PARTS_MOST that would (a sign beside every
    estimate of a wide table says little of a line). Until 2026-12-25 a sign was read as no part of the sheet at all:
    "Which countries' numbers are really from 2004?" named all 29 of them (sa_12s1345, the generated sweep)."""
    told = []
    for column, read in signed:
        texts = {line.row: text for line in (*records, *printed) if (text := _signed_text(column, line)) is not None}
        if len(read) < len(set(texts.values())) or len({tuple(held) for held in read.values()}) > 1:      # one note on every line tells no line from another
            told.append((f"{carried_signs(column.name, notes)[0].rstrip(' :')} {NOTE_MARK}", column, {row: " ".join(read[text]) for row, text in texts.items() if text in read}))
    doubled = sum(column.kind == V_NUMBER for _name, column, _words in told) > _PARTS_MOST
    return [one for one in told if not doubled or one[1].kind != V_NUMBER]


def _code_text(cell: Cell | None) -> str:
    """What a cell that may hold a code says: "KX", or "1" where it is the number 1; nothing for a blank, a no-value mark or an error."""
    if cell is None or cell.kind in (V_BLANK, V_MARKER, V_ERROR, V_BOOL):
        return ""
    return cell.raw.strip() if isinstance(cell.raw, str) else f"{cell.value:g}" if cell.kind == V_NUMBER else ""


def _codes_told(columns: list[Column], records: list[Line], printed: list[Line], said: Sequence[Said]) -> list[tuple[str, Column, dict[int, str]]]:
    """The words of each line's code, for a column of codes that the tab's titles and notes spell out
    (footnotes.codes_spelled), as _told_columns takes them: "Safe at night in words" holds "strongly agree" where the cell
    is 1 and "1 = strongly agree" stands under the table. A column holds codes where 4 in 5 of its records' different
    values are spelled out, two or more, and every number of it is: a count is no code for being one of the legend's numbers.
    ``said`` leaves out the notes a sign of the table points to: under a heading "Children (1)", "1: Includes adopted
    children." is a footnote and no code of the ones of a count. None in a table with more than _CODED_MOST such columns.
    "Which region has the most people who strongly agree it is safe at night?" counted the lines of 5, the code of those
    who strongly disagree, at likely correct (a made-up survey, 2026-12-25)."""
    spelled, told = codes_spelled(said, [column.name for column in columns if column.col >= 0]), []
    for column in columns:
        codes = spelled.get(column.name) if column.col >= 0 else None
        texts = {line.row: text for line in (*records, *printed) if (text := _code_text(line.cells.get(column.position)))} if codes else {}
        different = {texts[line.row] for line in records if line.row in texts}
        held = different & set(codes or ())
        if len(held) >= 2 and len(held) * 5 >= len(different) * 4 and all(text in held or parse_number(text) is None for text in different):
            told.append((f"{column.name} {WORDS_MARK}", column, {row: codes[text] for row, text in texts.items() if text in held}))
    return told if len(told) <= _CODED_MOST else []


def _told_columns(columns: list[Column], records: list[Line], printed: list[Line], told: Sequence[tuple[str, Column, dict[int, str]]]) -> list[Column]:
    """A text column for each of what the lines around the table say of the cells of one of its columns (_notes_told,
    _codes_told: a name, that column, {a line's row: the words}), so a condition, a count and a listing read it as they do
    a cell. Its cells trace to the ones it is said of."""
    names, out = {column.name for column in columns}, []
    for name, column, words in told:
        if name in names:
            continue
        names.add(name)
        position, held = len(columns) + len(out), []
        for line in (*records, *printed):
            if line.row in words:
                cell = line.cells[column.position]
                line.cells[position] = Cell(row=cell.row, col=cell.col, raw=words[line.row], kind=V_TEXT, value=words[line.row])
                held.extend([words[line.row]] if line.role not in PRINTED_ROLES else [])
        out.append(Column(position=position, col=-1, letter="", name=name, path=(), role=LABEL, kind=V_TEXT, format_kind=F_GENERAL, of=(column.position,),      # no path: it is none of the header's names, so tabs of one schema stay one family
                          filled=len(held), distinct=len({text.casefold() for text in held})))
    return out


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
        total = sum_in_order(c.value for o in others if (c := line.cells.get(o.position)) is not None and c.kind == V_NUMBER)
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
        over = sum_in_order(held.values()) - cell.value
        whole += abs(over) < 0.01
        mean += len(held) >= _ROW_TOTAL_MEMBERS and abs(sum_in_order(held.values()) / len(held) - cell.value) < 0.005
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


def _printed_row_totals(columns: list[Column], records: list[Line], told: Mapping[int, Sequence[int]]) -> None:
    """A figure column that prints the sum, or the mean, of the run of figure columns beside it, with no formula and
    whatever its header says: all of the run, or for a sum all but one of them ("United States (excludes Washington, DC)" before fifty states
    and Washington, DC; "which state collected the most" read the United States as the largest state, 2026-11-28). It
    stands at an end of its run. It is marked ROW_TOTAL: it adds up its peers and is none of them. So is a column
    ``told`` of (compile_tab's totals), however few it adds up: a team's lead laid out beside her three people was added
    to them, and the deals came to 24 for 12 (the review of 2026-12-28)."""
    place = {column.col: column.position for column in columns if column.col >= 0}
    for column in columns:
        if column.col in told and column.kind == V_NUMBER and column.role == MEASURE:
            column.role, column.adds = ROW_TOTAL, tuple(place[col] for col in told[column.col] if col in place)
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
        if len(column.path) >= 2 and column.position not in taken and not (column.col < 0 and column.unit):     # a cell's figures in several units are no peers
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


def _printed_kinds(printed: list[Line], last_record_row: int, spans: Mapping[int, tuple[int, int]]) -> None:
    """Totals from subtotals: the last printed line under every record, or one whose formula reads other printed lines, is
    the total. A line that sums one group of the records is that group's subtotal wherever it stands, the last too where
    its figures add up its own block (the rows its formula reads, else ``spans``, line_facts.block_spans) and a line before
    it another: "Team B", 11 under Cy's 5 and Dee's 6, below "Team A" under its two, was the total of them all, and "who
    is in Team B" Dee alone; and so was "Fruit", =SUM of the two lines over it, below "Vegetables" of the two over that
    (made-up lists, 2026-12-26)."""
    rows = {line.row for line in printed}
    adds = {**spans, **{line.row: line.scope for line in printed if line.scope is not None}}
    for at, line in enumerate(printed):
        reads_printed = line.scope is not None and any(line.scope[0] <= r <= line.scope[1] for r in rows if r != line.row)
        if not reads_printed and any(signal in line.signals for signal in (S_GROUP_TIE, S_KEY_TIE, S_KEY_STATED, S_WRITTEN_TIE)):
            line.role = SUBTOTAL
        elif not reads_printed and _own_block(line.row, rows, adds):
            line.role = SUBTOTAL
        elif reads_printed or (at == len(printed) - 1 and line.row > last_record_row):
            line.role = TOTAL
        else:
            line.role = SUBTOTAL


def _own_block(row: int, printed: Collection[int], spans: Mapping[int, tuple[int, int]]) -> bool:
    """Whether a printed line adds up lines that hold no other printed one, and another adds up lines that are none of them."""
    own = spans.get(row)
    return own is not None and not any(own[0] <= r <= own[1] for r in printed if r != row) and any(
        (held := spans.get(r)) is not None and (held[1] < own[0] or own[1] < held[0]) for r in printed if r != row)


_SUBTOTAL_LINES = 2     # a subtotal names a block of at least this many lines


def _bands_of(line: Line) -> tuple[str, ...]:
    """A line's sections printed over it as bands, without those the subtotals adding it gave it (Line.summed)."""
    return line.section[:len(line.section) - int(line.summed)]


def _lines_of_subtotals(records: list[Line], printed: list[Line], grid: Grid) -> dict[int, list[Line]]:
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
    names no block; a part standing under other bands than its subtotal is no part it names. Returns {a line's row: the
    subtotals that name it, the innermost first}."""
    added_by: dict[int, list[Line]] = {}
    subtotals = [line for line in printed if line.role == SUBTOTAL and line.label]
    if not subtotals:
        return added_by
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
            added_by.setdefault(member.row, []).append(line)
    return added_by


_WRITTEN_SHARE = 0.8  # labels written one way are totals where at least this share of them add up the lines of their name
_WRITTEN_WITHIN = 2_000     # a pivot prints its groups' totals from its first lines on: none so written in as many, and the rest is not read
_WRITTEN_CHARS = 80   # and a longer text is no label


def _adds_these(total: Line, lines: list[Line], stated: bool = False) -> bool:
    """Whether half a line's nonzero figures or more, and one at least, are the sums of the lines (line_facts.sums_to);
    of one line alone, every figure is that line's own, unless its name is stated to stand for others: a town's year and
    county code are its neighbour's too, and "DENVER COUNTY" holds its one city's figures but for the permits it counts
    itself. One line's own figure has no rounding of a sum in it: 1974 is not the total of 1973, one whole number away (a
    pitcher's second start "Moore (2)" under his first, "Moore", was the first's total once the seasons read as numbers,
    WikiTableQuestions csv/203-csv/281.csv, 2026-12-25)."""
    own = {position: cell.value for position, cell in total.cells.items() if cell.kind == V_NUMBER and cell.value}
    hits = 0
    for position, value in own.items():
        held = [line.cells[position].value for line in lines if position in line.cells and line.cells[position].kind == V_NUMBER]
        hits += bool(held) and sums_to(sum_in_order(held), value, len(held) if len(lines) > 1 else 0, unit_of(max(places(figure) for figure in (*held, value))))
    return hits > 0 and (hits * 2 >= len(own) if stated or len(lines) > 1 else hits == len(own))


def _written_totals(records: list[Line]) -> set[int]:
    """The rows of the records that are a pivot's totals, one printed under each group of lines: the label is the name
    the group's lines hold in that column and words every such total has ("795 Total" under the line of code 795, "Ohio
    Subtotal"), and the figures are the sums of the group's lines. A group of one line has a total too, which no block
    of two lines ties: a sheet of 25 diagnoses, each printed with the totals of its code and of its rank, counted 75
    lines, and added up came to three times its discharges (fresh dev FD-0273). PATTERN_FEWEST totals or more written
    one way, _WRITTEN_SHARE of them adding up. A total writes a word beside the name, no other text, and leaves blank a
    label its lines hold (the diagnosis its code stands for): "7= | South Africa" with the medals of "7 | Kenya", and
    "Gigantamax Pikachu | Electric" with the figures of "Pikachu | Electric", are records."""
    ways: dict[tuple[int, str], list[tuple[Line, str, list[Line]]]] = {}
    above: dict[int, list[Line]] = {}       # position -> the lines since the last label so written there, the nearest last
    for at, line in enumerate(records):
        if at == _WRITTEN_WITHIN and not any(len(held) >= PATTERN_FEWEST for held in ways.values()):
            return set()
        written = None
        texts = [position for position, cell in line.cells.items() if cell.kind == V_TEXT]
        cell = line.cells[texts[0]] if len(texts) == 1 else None      # a total writes no other text
        if cell is not None and cell.row == line.row and isinstance(cell.value, str) and len(cell.value) <= _WRITTEN_CHARS:
            position = texts[0]
            named = next((held for held in reversed(above.get(position, ())) if position in held.cells), None)
            name = _label_of(named.cells[position]) if named is not None else ""
            way = written_with(cell.value, name, fewest=1) if name else None
            if way is not None and any(ch.isalpha() for ch in way.replace(PLACE, "")):
                run = [held for held in above[position] if position not in held.cells or _label_of(held.cells[position]) == name]
                if any(other != position and said.kind == V_TEXT and other not in line.cells for held in run for other, said in held.cells.items()):
                    written = (position, way, name, run)
        if written is not None:
            position, way, name, run = written
            ways.setdefault((position, way), []).append((line, name, run))
            above[position] = []
            continue
        for position in line.cells:
            above.setdefault(position, [])
        for held in above.values():
            held.append(line)
    out: set[int] = set()
    for held in ways.values():
        if len({name for _line, name, _run in held}) < PATTERN_FEWEST:
            continue
        adding = [line.row for line, _name, run in held if run and _adds_these(line, run)]
        if len(adding) >= _WRITTEN_SHARE * len(held):
            out.update(adding)
    return out


_PARTS_EVIDENCE = 2.0  # the powers of ten a total of parts ties, at least: a share of 0.0042 is three others' by rounding


def _totals_of_parts(records: list[Line], printed: list[Line]) -> tuple[list[Line], list[Line]]:
    """A line over parts that other totals of the table have too is their total, though it has one part alone: "Alaska"
    over its one kind of mine, "Surface", where "Alabama" and thirteen states more add up a "Surface" and an
    "Underground". The parts are the labels standing under two totals or more; the line is one whose label is none of
    them, printed right over a run of such lines its figures add up."""
    under: dict[str, set[str]] = {}
    for line in (*records, *printed):
        if line.summed and line.label:
            under.setdefault(line.label.casefold(), set()).add(line.section[-1])
    parts = {label for label, heads in under.items() if len(heads) >= 2}
    if not parts:
        return records, printed
    lines = sorted((*records, *printed), key=lambda line: line.row)
    moved: set[int] = set()
    for at, line in enumerate(lines):
        if line.role != RECORD or S_OF_THE_LIST in line.signals or not line.label or line.label.casefold() in parts:
            continue
        run = []
        for after in lines[at + 1:]:
            if after.role != RECORD or after.label.casefold() not in parts or after.section != line.section or after.summed != line.summed:
                break
            run.append(after)
        if run and len({after.label.casefold() for after in run}) == len(run) and _adds_these(line, run) and _tied_evidence(line, run, (), copies=True) >= _PARTS_EVIDENCE:
            line.role, line.signals = SUBTOTAL, (*line.signals, S_PARTS_TIE)
            moved.add(line.row)
            for after in run:
                after.section, after.summed = (*after.section, line.label), int(after.summed) + 1
    if not moved:
        return records, printed
    return [line for line in records if line.row not in moved], sorted([*printed, *(line for line in records if line.row in moved)], key=lambda line: line.row)


_KIND_VALUES = 12     # a column of at most this many values can tell kinds of line apart ("Filter": 1 a county, 4 a town)
_KIND_LINES = 3       # one of its values marks totals when it stands on this many lines set apart already, at least
_KIND_MARKED = 0.5    # half of the lines that hold it
_KIND_RUN = 400       # the lines a marked line adds up are looked for within this many beside it
_KIND_ENDS = 8        # a total over every line of one kind stands within this many lines of the table's head or end
_KIND_EVIDENCE = 4.2  # the powers of ten its tied figures hold between them, at least: "7 | 3 | 3 | 1" is two other matches' by chance
_BLOCK_EVIDENCE = 3.0  # less where the lines are the ones right beside it, or where a value beside it marks totals already
_ALL_EVIDENCE = 2.5   # and where they are every other line of the table: one sum tried, not one of many


def _tied_evidence(total: Line, lines: list[Line], read: Collection[int], code: int | None = None, copies: bool = False) -> float:
    """How much a line's figures that are the sums of the lines say: each its power of ten, a round number's zeros
    aside, a figure the line repeats once; a year says nothing, nor a figure read out of another's cell (the columns
    ``read``) that copies it. A figure that one of the lines alone holds is a copy, no sum, and says nothing either way
    unless ``copies`` (a line known to be a total may add up one). 0 where fewer than half of its figures are such sums,
    or one alone of several (the column ``code`` aside): a tournament's 150,000 is three others' 50,000 by chance."""
    written = {cell.value for position, cell in total.cells.items() if position not in read}
    own = tied = 0
    figures: set[float] = set()
    for position, cell in total.cells.items():
        value = cell.value
        if cell.kind != V_NUMBER or not value or position == code or year_number(value) or (position in read and value in written):
            continue
        held = [line.cells[position].value for line in lines if position in line.cells and line.cells[position].kind == V_NUMBER]
        if not copies and sum(bool(figure) for figure in held) == 1:
            continue
        own += 1
        if held and sums_to(sum_in_order(held), value, len(held), unit_of(max(places(figure) for figure in (*held, value)))):
            tied += 1
            figures.add(value)
    if not tied or tied * 2 < own or tied < min(2, own):
        return 0.0
    return sum(min(max(math.log10(abs(value)), 0.0), len(f"{abs(value):.15g}".replace(".", "").strip("0"))) for value in figures)


def _totals_of_kind(columns: list[Column], records: list[Line], printed: list[Line]) -> tuple[list[Line], list[Line]]:
    """A column that tells kinds of line apart tells the totals: where one of its values stands on _KIND_LINES lines set
    apart as totals, half of the lines that hold it, the others holding it are totals where their figures add up the
    records beside them, be it one record alone ("Ferry County" over its one town, where "Filter" is 1 on 30 counties
    already set apart: fresh dev FD-0266 counted 9 counties among their towns). A column of whole numbers is such a code
    where the total's own is not the sum of its lines': a count of medals is a figure. And a line at the table's head or
    end whose figures add up every record of one kind ("Unincorporated State Total"), or every record, is a total."""
    lines = sorted((*records, *printed), key=lambda line: line.row)
    if len(records) < _KIND_LINES:
        return records, printed
    kinds: dict[int, dict] = {}
    for column in columns:
        held: dict = {}
        for line in lines:
            if (cell := line.cells.get(column.position)) is not None:
                held.setdefault(cell.value, []).append(line)
                if len(held) > _KIND_VALUES:
                    break
        if 2 <= len(held) <= _KIND_VALUES and (column.role in (KEY, LABEL, SECTION_LABEL) or all(isinstance(v, (int, float)) and float(v).is_integer() for v in held)):
            kinds[column.position] = held
    read = {column.position for column in columns if column.col < 0}
    moved: set[int] = set()

    def set_apart(line: Line) -> None:
        line.role, line.signals = SUBTOTAL, (*line.signals, S_KIND_TIE)
        moved.add(line.row)

    index = {line.row: at for at, line in enumerate(lines)}
    marked = [(position, value, held) for position, by in kinds.items() for value, held in by.items()
              if (apart := sum(line.role != RECORD for line in held)) >= _KIND_LINES and _KIND_MARKED * len(held) <= apart < len(held)]
    again = bool(marked)
    while again:
        again = False
        for position, value, held in marked:
            rows = {line.row for line in held}
            for line in held:
                if line.role != RECORD or S_OF_THE_LIST in line.signals:
                    continue
                for step in (1, -1):      # the lines a total adds stand under it, or over it
                    run: list[Line] = []
                    at = index[line.row] + step
                    while 0 <= at < len(lines) and lines[at].row not in rows and len(run) < _KIND_RUN:
                        if lines[at].role == RECORD:
                            run.append(lines[at])
                            codes = [member.cells[position].value for member in run if position in member.cells]
                            if (_tied_evidence(line, run, read, position, copies=True) >= (_BLOCK_EVIDENCE if len(run) > 1 else _KIND_EVIDENCE)
                                    and not (isinstance(value, (int, float)) and all(isinstance(code, (int, float)) for code in codes) and sum(codes) == value)):
                                break
                        at += step
                    else:
                        continue
                    set_apart(line)
                    again = True
                    for member in run:
                        first = len(member.section) - int(member.summed)
                        member.section, member.summed = (*member.section[:first], line.label, *member.section[first:]), int(member.summed) + 1
                    break
    ends = [line for at, line in enumerate(lines) if line.role == RECORD and S_OF_THE_LIST not in line.signals and (at < _KIND_ENDS or at >= len(lines) - _KIND_ENDS)]
    place = {position: at for at, position in enumerate(sorted({position for line in lines for position in line.cells}))}
    figures, counted = np.zeros((len(lines), len(place))), np.zeros((len(lines), len(place)), dtype=bool)      # each line's numbers, a column each
    for at, line in enumerate(lines):
        for position, cell in line.cells.items():
            if cell.kind == V_NUMBER:
                figures[at, place[position]], counted[at, place[position]] = cell.value, True
    sums: dict[tuple, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}     # a group's records -> their sum in each column, the sum of their sizes, their number

    def near(line: Line, group: tuple, held: list[Line]) -> bool:
        """Whether a figure of the line lies near enough to the sum of the group's other records to be it: _tied_evidence
        reads every one of them for every line it tries, which was a quarter of the compiling of a list of 4,000 lines
        (2026-12-25), and a figure further off than sums_to ever allows ties nothing."""
        if group not in sums:
            of = [index[member.row] for member in held if member.role == RECORD]
            sums[group] = figures[of].sum(axis=0), np.abs(figures[of]).sum(axis=0), counted[of].sum(axis=0)
        own = not group or (cell := line.cells.get(group[0])) is not None and cell.value == group[1]
        for position, cell in line.cells.items():
            if cell.kind == V_NUMBER and cell.value and (among := int(sums[group][2][place[position]])):
                total, size = (float(added[place[position]]) for added in sums[group][:2])
                gap = abs(total - (cell.value if own else 0.0) - cell.value)
                if gap <= widest_gap(cell.value, among) + 1e-9 * (size + 1.0):
                    return True
        return False

    for line in ends:
        for position, value, held in ((position, value, held) for position, by in kinds.items() for value, held in by.items()):
            if not near(line, (position, value), held):
                continue
            members = [member for member in held if member.role == RECORD and member is not line]
            if len(members) < _KIND_LINES:
                continue
            beside = sorted(index[member.row] for member in members)
            block = beside[-1] - beside[0] == len(beside) - 1 and (index[line.row] in (beside[0] - 1, beside[-1] + 1))
            if _tied_evidence(line, members, read, position) >= (_BLOCK_EVIDENCE if block else _KIND_EVIDENCE):
                set_apart(line)
                sums.clear()
                break
    for line in ends:
        if not near(line, (), lines):
            continue
        members = [member for member in lines if member.role == RECORD and member is not line]
        if line.role == RECORD and len(members) >= _KIND_LINES and _tied_evidence(line, members, read) >= _ALL_EVIDENCE:
            set_apart(line)
            sums.clear()
    if not moved:
        return records, printed
    return [line for line in records if line.row not in moved], sorted([*printed, *(line for line in records if line.row in moved)], key=lambda line: line.row)


_LEVEL_LINES = 2      # a line adds up the lines indented under it when at least this many of them hold a figure in its column


def _indent_of(grid: Grid, line: Line) -> int:
    """How far a table's line is indented (Grid.indents): its row's, where the line's own first
    cell is the row's first filled cell. A block set beside another holds none of its own: the row's indent is the
    first block's label's."""
    own = [cell.col for cell in line.cells.values() if cell.row == line.row]
    return grid.indents.get(line.row, 0) if own and min(own) == min(grid.rows[line.row]) else 0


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
        gap = abs(sum_in_order(held) - value)
        hits += gap < 0.005 or gap <= (len(held) + 1) / 2 * unit * (1 + 1e-9)
    return hits > 0 and hits * 2 >= len(own)


def _greater(line: Line, other: Line) -> bool:
    """Whether a line's figures are greater than another's in more columns than they are smaller: it is no part of it."""
    gaps = [cell.value - other.cells[position].value for position, cell in line.cells.items()
            if cell.kind == V_NUMBER and position in other.cells and other.cells[position].kind == V_NUMBER]
    return sum(gap > 0 for gap in gaps) > sum(gap < 0 for gap in gaps)


def _heads(grid: Grid, head: Line, line: Line) -> bool:
    """Whether a line stands in the block another's figures add (its formulas' rows, else line_facts.block_spans)."""
    span = head.scope or block_spans(grid).get(head.row)
    return span is not None and span[0] <= line.row <= span[1]


def _levels_by_indent(records: list[Line], printed: list[Line], grid: Grid, headings: Collection[int], added_by: Mapping[int, list[Line]]) -> tuple[list[Line], list[Line]]:
    """The sheet's own statement of its hierarchy: a label indented under another stands under it (the row indents a
    host sends, engine/sheet/payload.py). Under one band, a line stands under the nearest line above it that begins
    INDENT_STEP characters or more to its left, and under every line that one stands under: "West" over "Mountain"
    and "Pacific", "Mountain" over "Mountain North" and "Mountain South". A total set right of the lines it adds stands
    under none of them ("Total costs" under "Supplies", 2026-12-25). The total that adds a line up (added_by, of
    _lines_of_subtotals) is over it too, indented or not: "Total private construction" adds "Residential" and
    "Nonresidential", set level with it, and "Office", indented under "Nonresidential", stood under that alone, as the
    public offices did under theirs (2026-12-25). Each names the lines under it as a subtotal names the lines it adds
    (_lines_of_subtotals, Line.summed): "the divisions of the West" reads them, and "the census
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
    # The lines open over the next one, by the bands they stand under (a heading's lines, and the lines it stands among)
    # and by the column they begin in: a line with no label begins with its first figure, and says nothing of the levels.
    stacks: dict[tuple[tuple[str, ...], int], list[tuple[int, Line]]] = {}
    passed = sorted(headings, reverse=True)
    for line in lines:
        bands, column = _bands_of(line), min((cell.col for cell in line.cells.values() if cell.row == line.row), default=0)
        level = float("inf")
        while passed and passed[-1] < line.row:     # no line stands under one that a heading set level with that one came after
            level = min(level, grid.indents.get(passed.pop(), 0))
        stacks = {held: [open_ for open_ in stack if open_[0] + INDENT_STEP <= (min(level, indents[line.row]) if held[1] == column else level)]
                  for held, stack in stacks.items() if bands[:len(held[0])] == held[0]}
        stack = stacks.setdefault((bands, column), [])
        # a number under a number is no level, and a total set right of the lines it adds is no part of the last of them
        over[line.row] = [parent for _, parent in stack if not (_leads_with_number(line) and _leads_with_number(parent)) and not (line.role in PRINTED_ROLES and _heads(grid, line, parent))]
        if any(map(str.isalnum, _level_name(line))):     # a label of dots alone names no lines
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
    named: dict[int, tuple[Line, tuple[str, ...]]] = {}      # a line's row -> a line it stands under, and the names from that one's down
    known: dict[int, set[str]] = {}         # a line's row -> the labels it stands under by its figures or by its indent
    for line in lines:
        chain = [parent for parent in over[line.row] if line.row <= ends.get(parent.row, line.row)]
        own = line.section[len(line.section) - int(line.summed):]
        known[line.row] = set(own)
        adding = added_by.get(line.row, [])
        if adding:
            named[line.row] = (adding[-1], own)
        if chain and all(_level_name(parent) for parent in chain):
            parent = chain[-1]
            under.setdefault(parent.row, []).append(line)
            by_indent = known[parent.row] | {held.label for held in chain}
            # A total that adds both says that neither is part of the other, whatever a slip of the indent says: "Anguilla",
            # typed a step right of "United States", is counted with it in "North America". So it does where it adds the
            # other within a subtotal, unless the line may be some of it: the blunt instrument is counted beside the
            # firearms, "type not reported" among them, and "El Salvador" is of "Other Central America" right over it.
            others = added_by.get(parent.row, [])
            beside = (bool(adding) and parent.role == RECORD and adding[0] in others and not _heads(grid, parent, line)
                      and (others[0] is adding[0] or _greater(line, parent)))
            if known[line.row] <= by_indent and not beside:
                named[line.row] = (parent, (_level_name(parent),))
            known[line.row] |= by_indent

    def names_over(line: Line, seen: frozenset[int]) -> tuple[str, ...]:
        if line.row not in named or line.row in seen:
            return ()
        outer, names = named[line.row]
        return (*names_over(outer, seen | {line.row}), *names)

    stood = {line.row: names_over(line, frozenset()) for line in lines}
    for line in lines:
        line.section, line.summed = (*_bands_of(line), *stood[line.row]), len(stood[line.row])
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
    # the last or the first of the outermost lines of a band, under or over the others and adding them up, is their total:
    # "Information industries, total" over its seven groups, each over lines of its own that stood between them. Where
    # both do, one line of figures among lines of zeros, it is the last ("Hedges | 10", "Transport | 0", "Storage | 0",
    # "Result | 10"). Where a line printed among them adds some of them, their total is found.
    outer: dict[tuple[str, ...], list[Line]] = {}
    for line in lines:
        if not over[line.row]:
            outer.setdefault(_bands_of(line), []).append(line)
    for held in outer.values():
        if any(_heads(grid, line, other) for line in held if line.role in PRINTED_ROLES for other in held if other is not line):
            continue
        for end, others in ((held[-1], held[:-1]), (held[0], held[1:])):
            if end.role == RECORD and end.row not in moved and end.row not in under and len(others) > _LEVEL_LINES and _adds_lines(end, others):
                end.role, end.signals = SUBTOTAL, (*end.signals, S_LEVEL_TIE)
                moved.add(end.row)
                break
    if not moved:
        return records, printed
    return [line for line in records if line.row not in moved], sorted([*printed, *(line for line in records if line.row in moved)], key=lambda line: line.row)


_KEY_NUMBERS = 100        # a column of whole numbers holding at most this many distinct values may be a key (a year, a code)
_KEY_TOTAL_LINES = 3      # a value marks totals on at least this many lines...
_KEY_TOTAL_SHARE = 0.8    # ...when at least this share of them, among those with a figure and two lines to add, tie
_KEY_TOTAL_MEMBERS = 2    # a total adds at least this many lines


_KIND_SHARE = 0.9         # a key or a figure column: one of whose cells, markers aside, at least this share is of its kind


def _typed_cells(column: Column, lines: list[Line]) -> list[Cell]:
    """A column's cells on the lines, without the marks a sheet writes for a figure it holds back or does not have."""
    return [line.cells[column.position] for line in lines if column.position in line.cells and line.cells[column.position].kind not in (V_MARKER, V_ERROR)]


def _of_kind(cells: list[Cell], *kinds: str) -> bool:
    """Whether a column's cells are of a kind, all but a few: a count held back as "<11" among 7,866 lines made the
    column no figure, and "All" stayed among the states it adds (2026-12-25)."""
    return sum(cell.kind in kinds for cell in cells) >= _KIND_SHARE * len(cells)


def _key_totals(columns: list[Column], records: list[Line], printed: list[Line],
                stated: Mapping[int, Mapping[str, float]] | None = None,
                marked: dict[int, tuple[str, ...]] | None = None) -> tuple[set[int], dict[int, tuple[str, ...]], set[int], set[int]]:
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
    its group it stays a record (a birth rate that no age group breaks down). A value that stands for several lines
    somewhere stands for the one line beside it elsewhere: "Total Electric Industry" over a state's one kind of provider
    says that line again, and left among the records it was averaged with it (the EIA's prices by state and kind of
    provider: 1,130 such lines of 4,605, the generated sweep, 2026-12-25). Where _KEY_TOTAL_LINES or more texts of a
    column are stated ("Adams County", "Asotin County"), one a group and not one "Total", each names the lines it adds
    up (_name_by_stated). Their rows are the third set returned, the rows of those that name others the fourth.
    marked: where given, takes {position: the text values the arithmetic shows to mark totals of the column}."""
    texts: list[int] = []
    wholes: list[int] = []
    others: list[int] = []
    for column in columns:
        cells = _typed_cells(column, records)
        if not cells:
            continue
        if (column.role in (KEY, LABEL) and _of_kind(cells, V_TEXT)) or _of_kind(cells, V_DATE, V_PERIOD):
            texts.append(column.position)
        elif column.kind == V_NUMBER:
            # a figure column, its cells that hold no figure ("Suppressed" on 2,010 of 7,866 lines) added as none; a key
            # only where nearly every line holds one of its numbers
            numbers = {cell.value for cell in cells if cell.kind == V_NUMBER}
            if _of_kind(cells, V_NUMBER) and all(float(n).is_integer() for n in numbers) and len(numbers) <= _KEY_NUMBERS:
                (texts if all(year_number(n) for n in numbers) else wholes).append(column.position)
            else:
                others.append(column.position)
    if not texts + wholes or not others + wholes:
        return set(), {}, set(), set()
    lines = records + printed
    adds = np.arange(len(lines)) < len(records)
    codes = {position: _codes(lines, position) for position in texts + wholes}

    def told_apart(positions: list[int]) -> int:
        """How many records the positions tell apart."""
        return len(np.unique(_as_one([codes[p][0][: len(records)] for p in positions]))) if positions else 1

    keys = texts + wholes
    apart = told_apart(keys)
    # a column one of whose values stands for others names the lines, whatever the figures beside it tell apart too (ten
    # provinces and "all provinces", each with a percentage of its own): it is dropped last
    for position in sorted(keys, key=lambda p: (p in (stated or {}), -len(np.unique(codes[p][0][: len(records)])), p)):
        rest = [p for p in keys if p != position]
        if told_apart(rest) == apart:
            keys = rest
    figures = others or [p for p in wholes if p not in keys]
    if not keys or not figures:
        return set(), {}, set(), set()
    heads: set[int] = set()
    taken, named, said = _key_totals_by(lines, adds, codes, keys, figures, stated or {}, heads, {} if marked is None else marked)
    return ({lines[i].row for i in taken if adds[i]}, {lines[i].row: names for i, names in named.items()},
            {lines[i].row for i in said if adds[i]}, {lines[i].row for i in heads})


_CODES_MOST = 2 ** 62      # the numbers a line's codes may come to as one


def _as_one(columns: list[np.ndarray]) -> np.ndarray:
    """The codes several columns hold of each line as one number a line, equal and in order where the lines' codes are:
    compared column by column, telling a list's lines apart took a tenth of its compiling."""
    one, many = np.zeros(len(columns[0]), dtype=np.int64), 1
    for held in columns if len(one) else ():
        low, high = int(held.min()), int(held.max())
        if many * (high - low + 1) > _CODES_MOST:      # numbered afresh
            one, many = np.unique(one, return_inverse=True)[1].reshape(-1).astype(np.int64), len(one)
        one, many = one * (high - low + 1) + (held.astype(np.int64) - low), many * (high - low + 1)
    return one


def _codes(lines: list[Line], position: int) -> tuple[np.ndarray, list]:
    """A column as integer codes over the lines, a blank cell its own code, and the value of each code."""
    ids: dict = {}
    held = np.fromiter((ids.setdefault(None if (cell := line.cells.get(position)) is None else cell.value, len(ids)) for line in lines),
                       dtype=np.int64, count=len(lines))
    return held, list(ids)


def _key_totals_by(lines: list[Line], adds: np.ndarray, codes: dict[int, tuple[np.ndarray, list]], keys: list[int],
                   figures: list[int], stated: Mapping[int, Mapping[str, float]], heads: set[int],
                   marked: dict[int, tuple[str, ...]]) -> tuple[set[int], dict[int, tuple[str, ...]], set[int]]:
    """_key_totals over the lines (adds: the records, which alone are added). The lines a line would add are its
    group's records (the same values in every other key) less those holding its own value: each group's sums, and
    each value's sums within it, are counted once for every line (numpy), and a line's members are their difference.
    Returns the indices of the lines that tie, {index: sections} for the lines a total names, and the indices of the
    lines holding a stated value beside the records it stands for (stated: _key_totals) that did not tie; ``heads``
    takes the lines of the stated values that name others, ``marked`` each key column's text values that mark totals."""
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
        return np.unique(_as_one(columns), return_inverse=True)[1].reshape(-1)

    taken: set[int] = set()
    named: dict[int, tuple[str, ...]] = {}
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
        # a value written as those are ("BROOMFIELD COUNTY" beside "ADAMS COUNTY" and 60 more) is one of them over the
        # one line it stands for too, which alone no arithmetic tells from a neighbour's equal figures
        alone = (members >= 1) & (own_count > 0) & (hits > 0) & (hits * 2 >= own_count)
        alone_of = np.bincount(held_codes, weights=alone.astype(float), minlength=len(held_values))
        alike = [at for at in _written_alike(held_values, marking) if alone_of[at] >= max(_KEY_TOTAL_LINES, _KEY_TOTAL_SHARE * lines_of[at])]
        totals = tie & np.isin(held_codes, marking) | alone & np.isin(held_codes, [*marking, *alike])
        taken.update(int(i) for i in np.nonzero(totals)[0])
        if saying:
            says = np.isin(held_codes, saying)
            beside = np.bincount(group_of, weights=adding * ~says, minlength=groups)[group_of]
            # several names, one a group ("Adams County", "Asotin County"), not one "Total": each stands for the lines
            # beside it, one line or more, and names them as a total that ties does
            each = sum(isinstance(held_values[at], str) for at in saying) >= _KEY_TOTAL_LINES
            stood = says & ~totals & (beside >= (1 if each else _KEY_TOTAL_MEMBERS))
            stood |= says & ~totals & (beside >= 1) & np.isin(held_codes, np.unique(held_codes[stood | says & totals]))
            for at in saying:
                # "COLORADO STATE" of county code 0, a code no other line has: the code says the state again, and leaves
                # its line alone in its group. Its lines stand beside every line that agrees with them on the keys left.
                holding = held_codes == at
                if (stood & holding).any():
                    continue
                shared = [other for other in keys if other != key and other not in fixed]
                again = [other for other in shared if not np.isin(codes[other][0][holding], codes[other][0][~holding]).any()]
                if again:
                    wider = combined([codes[other][0] for other in shared if other not in again])
                    stood |= holding & ~totals & (np.bincount(wider, weights=(~says).astype(float))[wider] >= _KEY_TOTAL_MEMBERS)
            said.update(int(i) for i in np.nonzero(stood)[0])
            if each:
                _name_by_stated(np.nonzero(stood)[0], lines, says, adds, group_of, figures, held_codes, held_values, named, heads)
        names = [at for at in (*marking, *alike) if isinstance(held_values[at], str)]
        if names:
            marked[key] = tuple(held_values[at] for at in names)
        if len(names) < _KEY_TOTAL_LINES:
            continue
        order = np.argsort(group_of, kind="stable")
        bounds = np.searchsorted(group_of[order], np.arange(groups + 1))
        for i in np.nonzero(totals & np.isin(held_codes, names))[0]:
            for j in order[bounds[group_of[i]]:bounds[group_of[i] + 1]]:
                if adds[j] and held_codes[j] != held_codes[i]:
                    named.setdefault(int(j), (held_values[held_codes[i]],))
    return taken, named, said - taken


def _written_alike(values: list, marking: list[int]) -> list[int]:
    """The values that end in the word PATTERN_FEWEST or more of the marking ones end in, where most that do are marking."""
    last = {at: value.split()[-1].casefold() for at, value in enumerate(values) if isinstance(value, str) and len(value.split()) > 1}
    of, marked = Counter(last.values()), Counter(last[at] for at in marking if at in last)
    return [at for at, word in last.items() if at not in marking and marked[word] >= PATTERN_FEWEST and marked[word] * 2 > of[word]]


def _name_by_stated(stood: np.ndarray, lines: list[Line], says: np.ndarray, adds: np.ndarray, group_of: np.ndarray, figures: list[int],
                    held_codes: np.ndarray, held_values: list, named: dict[int, tuple[str, ...]], heads: set[int]) -> None:
    """In each group with lines holding a stated value (``stood``), the names they give the lines they add up. The one
    whose figures are the sums of the group's plain records names those ("Incorporated Adams County" over its towns);
    the largest that adds up the other stated ones, with the plain records or without them, stands over every other line
    of the group ("Adams County" over its unincorporated and its incorporated part, and the towns of that)."""
    order = np.argsort(group_of, kind="stable")
    bounds = np.searchsorted(group_of[order], np.arange(int(group_of.max()) + 2))
    by_group: dict[int, list[int]] = {}
    for i in stood:
        by_group.setdefault(int(group_of[i]), []).append(int(i))
    for group, held in by_group.items():
        members = [int(j) for j in order[bounds[group]:bounds[group + 1]]]
        plain = [j for j in members if adds[j] and not says[j]]
        size = {i: sum(float(lines[i].cells[f].value) for f in figures if f in lines[i].cells and lines[i].cells[f].kind == V_NUMBER) for i in held}
        ranked = sorted(held, key=lambda i: (-size[i], i))
        inner = next((i for i in reversed(ranked) if _adds_these(lines[i], [lines[j] for j in plain], stated=True)), None)
        outer = ranked[0]
        others = [i for i in held if i != outer]
        if outer == inner or not others or not (_adds_these(lines[outer], [lines[i] for i in others], stated=True) or _adds_these(lines[outer], [lines[i] for i in (*others, *plain)], stated=True)):
            outer = None
        for head, under in ((outer, (*others, *plain)), (inner, tuple(plain))):
            if head is None:
                continue
            heads.add(head)
            for j in under:
                if j != head and held_codes[j] != held_codes[head]:
                    named[j] = (*named.get(j, ()), held_values[held_codes[head]])


def _spacers(columns: list[Column], records: list[Line], printed: list[Line]) -> set[int]:
    """The rows of the records that hold nothing but marks for no value, beside the number the sheet gives each of its
    lines ("9 | . | . | . | ." between two counties): spacer lines a program printed, no record of the table. A record is
    named by more than that number where such a line is one: of a list named by its number alone ("2 | - | -" between weeks
    1 and 3) it is a record nothing is known of, and "how many weeks are listed" counts it (made-up sheets, 2026-12-25).
    The number is a line's place, 1 on the first: from any other on it numbers things, and "2020 | - | -" is a year the
    cup was not held (the review of 2026-12-26). Whether it numbers things or the lines of a print its header says, which
    the loading asks (blank_lines): "4 | - | -" under "Lane" is a lane with no swimmer, and stays (S_OF_THE_LIST)."""
    lines = sorted((*records, *printed), key=lambda line: line.row)
    running = set()
    for column in columns:
        numbers = [cell.value for line in lines if (cell := line.cells.get(column.position)) is not None and cell.kind == V_NUMBER]
        if len(numbers) == len(lines) >= 3 and numbers[0] == 1 and all(after - before == 1 for before, after in zip(numbers, numbers[1:])):
            running.add(column.position)
    if not running:
        return set()
    naming = [column.position for column in columns if column.position not in running
              and sum((cell := line.cells.get(column.position)) is not None and cell.kind in (V_TEXT, V_DATE, V_PERIOD) for line in lines) * 2 > len(lines)]
    return {line.row for line in records if S_OF_THE_LIST not in line.signals and (held := [cell for position, cell in line.cells.items() if position not in running])
            and len(held) >= 2 and all(cell.kind == V_MARKER for cell in held) and any(position in line.cells for position in naming)}


def _stray_key_lines(columns: list[Column], records: list[Line]) -> set[int]:
    """Lines whose key cell is text where the key column otherwise holds dates, beside figures: statistics printed under the data, whatever their word. The first filled column is the key.
    A line that fills the table's text columns as its records do is a record whose date is not written ("TBD", "n/a"
    in a date column): a statistic names nothing in them. Until 2026-12-23 such a record was read as a printed total
    and left every count: a sheet of 8,020 reviews, one dated "NaT", answered 8,019 to "how many reviews are there"."""
    for column in columns:
        cells = [line.cells[column.position] for line in records if column.position in line.cells]
        if not cells:
            continue
        dated = sum(1 for cell in cells if cell.kind in (V_DATE, V_PERIOD))
        if dated < 5 or dated < _STRAY_KEY_DATED * len(cells):
            return set()
        texts = [other.position for other in columns if other.position != column.position
                 and sum(1 for line in records if (held := line.cells.get(other.position)) is not None and held.kind == V_TEXT) >= _STRAY_KEY_DATED * len(records)]

        def a_record(line: Line) -> bool:
            return bool(texts) and all((held := line.cells.get(position)) is not None and held.kind == V_TEXT for position in texts)
        return {line.row for line in records if (cell := line.cells.get(column.position)) is not None and cell.kind == V_TEXT
                and any(other.kind == V_NUMBER for other in line.cells.values()) and not a_record(line)}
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
    """What a repeated header block says that the table's header does not. Returns {first row of the block: the words that
    are that block's section} and the table's own header lines that title its first block. The header line that said other
    words printed again without them ends that section: the block after it is under the first block's title, or under
    nothing (""). A tractor's tests at high, low and high engine speed ran on under "Engine LS" (sb_56953, 2026-12-25).
    The names alone printed again under a block's title end no title."""
    names: dict[int, set[str]] = {}
    for h in header_rows:
        for c, cell in grid.rows[h].items():
            names.setdefault(c, set()).add(_label_of(cell).lower())
    def own(c: int) -> bool:
        return block.holds(c) and c not in block.shared

    title_rows = _title_lines(grid, region, own, header_rows)
    title = {(c, _label_of(cell).lower()) for h in title_rows for c, cell in grid.rows[h].items()}
    sections: dict[int, str] = {}
    other = 0     # the lowest header line in which the last block said other words, counted from the header's foot
    for rows in region.repeats:
        lines = [{c: cell for c, cell in grid.rows[r].items() if own(c)} for r in rows]
        differing = [[cell for c, cell in line.items() if _label_of(cell).lower() not in names.get(c, ())] for line in lines]
        if any(differing):
            sections[rows[0]] = _text_of([cell for cells in differing for cell in cells])
            other = min(len(rows) - at for at, cells in enumerate(differing) if cells)
        elif 0 < other <= len(rows):
            sections[rows[0]] = _text_of([cell for line in lines for c, cell in line.items() if (c, _label_of(cell).lower()) in title])
            other = 0
    return sections, title_rows


def _says(label: str, heading: str) -> bool:
    """Whether a label holds a heading's words: "TOTAL EMPLOYEE EXPENSE" of "Employee Expense", "Total assets" of "Assets:"."""
    words = re.sub(r"^\W+|\W+$", "", heading)
    return bool(words) and re.search(rf"\b{re.escape(words)}\b", label, re.I) is not None


def _heading_ends(grid: Grid, region: _Region, block: _Block, roles: dict) -> dict[int, int]:
    """Where a heading says by its indent how far it stands: the line under it is indented under it, and a later line
    begins at the heading's own place or left of it. Returns {the heading's row: the last row under it}. "Light trucks:"
    stands over "..Pickup", "..Utility", "..Van" and "..Other", and "Large truck" and "Bus" after them are kinds beside
    it; they stood under it, as every line down to the next heading did, in 166 of 2,658 open tables (2026-12-25). Two
    kinds of line at the heading's place are still of its block, with the lines before them: one whose label is found so
    under another heading too ("total" after the violent offences and after the property offences, each over its own), and
    a printed total of lines under the heading (line_facts.block_spans), the first of them before any line beside it; a
    total of them that says the heading's name is, wherever it is set ("TOTAL EMPLOYEE EXPENSE" far right of "Employee
    Expense" and of a line come back to it). A total of no one block and a line whose label is a mark alone ("..", "|")
    say neither. A total set in alone says nothing of its heading, as a printer sets a total in ("..Total" under "Border",
    over "Southwest", "Coastal" and "Northern")."""
    if not grid.indents:
        return {}
    placed = {r: (min(own), grid.indents.get(r, 0) if min(own) == min(grid.rows[r]) else 0)
              for r in sorted(region.body) if roles[r][0] != NOTE and (own := [c for c in grid.rows[r] if block.holds(c)])}
    rows = list(placed)

    def label(r: int) -> str:
        return _label_of(grid.rows[r][placed[r][0]]).casefold()

    back: dict[int, list[int]] = {}     # a heading's row -> the lines after it at its place or left of it, down to the next heading there
    named: dict[int, list[int]] = {}    # a heading's row -> the printed lines set right of it that say its name
    said: dict[tuple[tuple[int, int], str], set[str]] = {}      # a heading's place and the label of such a line -> the headings it is found after
    for at, r in enumerate(rows[:-1]):
        inside = (placed[r][0], placed[r][1] + INDENT_STEP)
        if roles[r][0] != BAND or placed[rows[at + 1]][0] != inside[0] or placed[rows[at + 1]] < inside:
            continue
        last = min((repeat[0] for repeat in region.repeats if repeat[0] > r), default=grid.last_row + 1)
        back[r], named[r] = [], []
        for x in rows[at + 2:]:
            if x > last or placed[x] < inside and roles[x][0] == BAND:
                break
            if placed[x] < inside and any(map(str.isalnum, label(x))):
                back[r].append(x)
                said.setdefault((placed[r], label(x)), set()).add(label(r))
            elif roles[x][0] in PRINTED_ROLES and _says(label(x), label(r)):
                named[r].append(x)
    ends: dict[int, int] = {}
    for r, lines in back.items():
        if lines and placed[lines[0]] == placed[r] and all(roles[x][0] in PRINTED_ROLES for x in rows if r < x < lines[0]):
            continue
        spans = {x: block_spans(grid).get(x) for x in (*lines, *named[r]) if roles[x][0] in PRINTED_ROLES}
        kept: list[int] = []
        beside = grid.last_row + 1      # the first line beside the heading
        level = set(lines)
        for x in sorted({*lines, *named[r]}):
            span = spans.get(x)
            if x in level and len(said[(placed[r], label(x))]) > 1 or span and r < span[0] < min(x, beside + 1):
                kept.append(x)
            elif x in level:
                beside = min(beside, x)
        after = [x for x in lines if x > max(kept, default=r) and spans.get(x, x) is not None]
        if after:
            ends[r] = after[0] - 1
    return ends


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
              groups: Mapping[int, Mapping[str, float]] | None = None, lists: Mapping[int, str] | None = None,
              suffixes: Mapping[int, Mapping[str, int]] | None = None, said: Sequence[Said] = (), times: Mapping[int, TimesRead] | None = None,
              totals: Mapping[int, Sequence[int]] | None = None) -> Table | None:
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
    names = _unique_names(paths, ordered, grid.letters)
    hidden_columns = grid.tab.hidden_columns
    columns = [Column(position=i, col=c, letter=column_letter(c), name=names[i], path=tuple(paths[c][0]), header_cells=tuple(paths[c][1]), hidden=c in hidden_columns, sent=grid.letters.get(c, ""))
               for i, c in enumerate(ordered)]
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
    # The bands open over the line being read, each with how far it is indented and the last row it stands over, where its
    # indent says it: a band indented under another stands under it though lines came between ("Fuels:" over its lines,
    # then "Alternative fuels:" indented under it).
    open_bands: list[tuple[int, str, int]] = []
    band_ends = _heading_ends(grid, region, block, roles)
    for r in sorted({*region.body, *repeat_rows} - own_header):
        if r in repeat_rows:
            # A repeated block's differing words open its section, unless a band directly above it already did: its words are then only a column's other name.
            if r in repeat_sections and not previous_band:
                section = (repeat_sections[r],) if repeat_sections[r] else ()
                bands += [(r, text) for text in section]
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
            indent = grid.indents.get(r, 0) if cut and min(cell.col for cell in cut.values()) == min(grid.rows[r]) else 0
            # The bands this one is not indented under are closed: all of them, where no label is indented. One right above
            # it is closed only where set further in than it, and so are then those before it: "Counterparty" and
            # "Guarantor" under "Eligible parties", then "Collateral threshold" level with that one, over its own lines.
            near = previous_band
            while open_bands and open_bands[-1][0] + (-INDENT_STEP if near else INDENT_STEP - 1) >= indent:
                open_bands.pop()
                near = False
            section = (*titled, *(name for _, name, _ in open_bands), text)
            open_bands.append((indent, text, band_ends.get(r, grid.last_row)))
            bands.append((r, text))
            previous_band = True
            continue
        previous_band = False
        if role == NOTE:
            continue
        ended = next((at for at, (_, _, last) in enumerate(open_bands) if r > last), None)
        if ended is not None:
            open_bands = open_bands[:ended]
            section = (*titled, *(name for _, name, _ in open_bands))
        line = Line(tab=tab, row=r, role=role, cells=cut, signals=signals, hidden=hidden, section=section)
        line.label = _line_label(cut)
        if role in PRINTED_ROLES:
            spans = [grid.shapes[(r, cell.col)].span for cell in cut.values() if (r, cell.col) in grid.shapes and grid.shapes[(r, cell.col)].kind == FX_AGG_COLUMN and grid.shapes[(r, cell.col)].span]
            if spans:
                line.scope = (min(s[0] for s in spans), max(s[1] for s in spans))
            printed.append(line)
            # A total that says the heading's name closes it, unless it is printed over its own lines: "OECD Americas" over
            # the United States, Canada and Mexico is the first line under "OECD".
            if section and _says(line.label, section[-1]) and (line.scope or block_spans(grid).get(r) or (r,))[0] <= r:
                section, open_bands = section[:-1], open_bands[:-1]
        else:
            records.append(line)
    cells_of = [[line.cells[column.position] for line in (*records, *printed) if column.position in line.cells] for column in columns]
    named = [*records, *printed]      # each by its own cells, until a total is given another name
    retyped = [read(cells) for cells in cells_of for read in (_months_beside, _marked_dates, _open_spans, _seconds_alone)]
    retyped += [_days_in_order(cells_of, grid.typed), _days_without_year(columns, records, printed, grid.typed)]
    if any(retyped):
        grid.blocks = None      # line_facts reads the grid's blocks afresh
        for line in named:      # "05/03/2024 | Bo" of a sheet that writes the day first is the line of 2024-03-05
            line.label = _line_label(line.cells)
    stray_keys = _stray_key_lines(columns, records)
    if stray_keys:
        moved = [line for line in records if line.row in stray_keys]
        records = [line for line in records if line.row not in stray_keys]
        for line in moved:
            line.role, line.signals = TOTAL, (*line.signals, S_STRAY_KEY)
        printed = sorted(printed + moved, key=lambda line: line.row)
    fill = [at for at in _sparse_label_columns(columns, records) if _fill_down(at, records, printed)]
    strays: list[Stray] = []
    notes = signed_notes(said, max((line.row for line in (*records, *printed)), default=0))
    worded: dict[int, set[int]] = {}      # {line: the columns whose text of it was read as a number or a day}
    for column in columns:
        held, foot = ([(line, cell) for line in lines if (cell := line.cells.get(column.position)) is not None and cell.row == line.row] for lines in (records, printed))
        texts = [(line, cell) for line, cell in (*held, *foot) if cell.kind == V_TEXT]
        if _type_column(column, [cell for _line, cell in held], strays, tab, (suffixes or {}).get(column.col), notes, grid.marks.get(column.col), grid.amounts(column.col), [cell for _line, cell in foot]):
            grid.blocks = None      # a retyped cell: line_facts reads the grid's blocks afresh
            for line, cell in texts:
                if cell.kind != V_TEXT:
                    worded.setdefault(id(line), set()).add(column.position)
        if column.position in fill:
            column.role = SECTION_LABEL
        column.unit = _unit_of(column) or column.unit
    for line in named:      # "Ann | 1,370 tons" is the line of Ann
        if id(line) in worded:
            line.label = _line_label({at: cell for at, cell in line.cells.items() if at not in fill or cell.row == line.row})
    if worded:      # amounts written with their unit are figures only now: "1115 kg" under 900 kg and 215 kg may be their total too
        sums = {*small_sums(grid), *block_spans(grid)}
        for line in records:
            if line.row in sums and S_MAY_ADD_UP not in line.signals:
                line.signals = (*line.signals, S_MAY_ADD_UP)
    strays.sort(key=lambda s: (s.row, s.position))
    spacers = _spacers(columns, records, printed)
    if spacers:
        records = [line for line in records if line.row not in spacers]
    written = _written_totals(records)
    if written:
        moved = [line for line in records if line.row in written]
        records = [line for line in records if line.row not in written]
        for line in moved:
            line.role, line.signals = SUBTOTAL, (*line.signals, S_WRITTEN_TIE)
        printed = sorted(printed + moved, key=lambda line: line.row)
    added = _times_added_up(columns, records, _read_times(columns, records, times or {})) - grid.kept
    if added:
        moved = [line for line in records if line.row in added]
        records = [line for line in records if line.row not in added]
        for line in moved:
            line.role, line.signals = SUBTOTAL, (*line.signals, S_ARITHMETIC_TIE)
        printed = sorted(printed + moved, key=lambda line: line.row)
    stated = {column.position: groups[column.col] for column in columns if column.col in groups} if groups else {}
    marked: dict[int, tuple[str, ...]] = {}
    key_totals, key_names, key_stated, key_heads = _key_totals(columns, records, printed, stated or None, marked)
    key_totals = key_totals - grid.kept
    if key_totals or key_stated:
        moved = [line for line in records if line.row in key_totals or line.row in key_stated]
        records = [line for line in records if line.row not in key_totals and line.row not in key_stated]
        for line in moved:
            line.role, line.signals = SUBTOTAL, (*line.signals, S_KEY_TIE if line.row in key_totals else S_KEY_STATED)
        printed = sorted(printed + moved, key=lambda line: line.row)
    for line in (*records, *printed):
        if line.row in key_names and not line.section:
            line.section, line.summed = key_names[line.row], len(key_names[line.row])
    _read_lists(columns, records, printed, lists or {}, grid.several)
    _read_marks(columns, records)
    columns = columns + _part_columns(columns, records, printed, grid.marks)
    columns = columns + _word_parts(columns, records, printed)
    columns = columns + _section_months(columns, records, printed, grid.typed)
    signed, carried = _signs_carried(columns, records, printed, bands, notes)
    columns = columns + _told_columns(columns, records, printed, [*_notes_told(columns, records, printed, signed, notes), *_codes_told(columns, records, printed, [one for one in said if one.text not in carried])])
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
    _printed_row_totals(columns, records, totals or {})
    axes = _axes(columns, header_grain, sequence, records)
    last_record = records[-1].row if records else 0
    _printed_kinds(printed, last_record, block_spans(grid) if printed and len(printed) > 1 else {})
    added_by = _lines_of_subtotals(records, [line for line in printed if line.row not in key_heads], grid)
    records, printed = _levels_by_indent(records, printed, grid, [r for r, _ in bands], added_by)
    records, printed = _totals_of_parts(records, printed)
    records, printed = _totals_of_kind(columns, records, printed)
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
                 context=context, bands=tuple(sorted(bands)), axes=axes, strays=tuple(strays), repeated_header_rows=repeated, spacers=tuple(sorted(spacers)), block=block_number,
                 stated=stated if key_stated else {}, totals=marked, signed=carried)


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
            if colon and 2 <= len(label) <= 40 and rest.strip() and duration_seconds(text) is None:     # "26:40" is a time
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
    """List potential group labels by sheet column, in their original order.

    Ask about text keys and labels even when each value occurs once. A rate row can have
    a unique label and still describe the amounts below it. Treating the rate as an
    ordinary record would change counts and averages. See closed.group_records.
    """
    if not any(column.kind == V_NUMBER for column in table.columns):
        return {}
    out: dict[int, list[str]] = {}
    for column in table.columns:
        if column.col < 0 or column.role not in (KEY, LABEL):
            continue
        cells = _typed_cells(column, table.lines)
        if not cells or not _of_kind(cells, V_TEXT):
            continue
        counts: dict[str, int] = {}
        for cell in cells:
            if cell.kind == V_TEXT and isinstance(cell.value, str):
                counts[cell.value] = counts.get(cell.value, 0) + 1
        if len(counts) > _KEY_TOTAL_MEMBERS:
            out[column.col] = list(counts)
    return out


def _shows_its_header(grid: Grid, roles: dict[int, tuple[str, tuple[str, ...]]]) -> bool:
    """Whether a list's lines hold the header of its records: the first line read as one stands over more of them than
    stand over it, and the word it begins with is no value of its column. "NAME | PID1 | Clm 12500n2l" stood over the
    runners of a sheet's first race, and a line like it over each race after: it heads its block, not the sheet. Of 2,547
    lists of real tables with a header, the header's first word stands on a record under it in two (2026-12-25)."""
    top = min((r for r, (role, _signals) in roles.items() if role == HEADER), default=None)
    if top is None:
        return False
    named, records = grid.rows[top], [r for r, (role, _signals) in roles.items() if role == RECORD]
    first = min(named)
    if named[first].kind == V_TEXT and any(first in grid.rows[r] and _text_of([grid.rows[r][first]]).casefold() == _text_of([named[first]]).casefold()
                                           and not repeats_line(grid.rows[r], named) for r in records):
        return False
    return sum(r > top for r in records) > sum(r < top for r in records)


def _list_roles(part: Grid, level: frozenset[int] = frozenset()) -> dict[int, tuple[str, tuple[str, ...]]]:
    """The line roles of one list. Under an importer's line ("Column A | Column B": Grid.letters) the sheet's own lines
    are read first, and where they show the list's header the importer's line is none of its lines. Read as the header
    whatever stood under it, it left the sheet's own ("Country | INR | USD", under a line of totals) among the records
    and its title and unit in a table of their own: of 275 tabs as the web app sends them 38 begin with such a line, and
    30 of those show their own header (the generated sweep, 2026-12-25)."""
    if part.letters:
        bare = part.without_letters()
        read = read_roles(bare, level)
        if _shows_its_header(bare, read):
            return read
    return read_roles(part, level)


def _roles_of(lists: list[Grid], grid: Grid) -> list[dict[int, tuple[str, tuple[str, ...]]]]:
    """The line roles of each list of a tab, each list's lines read as if it stood alone. A list with no header of its
    own takes the line level with another's (line_roles.read_roles); where none has one, as in lists of words alone,
    the tab's lines read whole say which line heads them."""
    if len(lists) == 1:
        return [_list_roles(grid)]
    read = [_list_roles(part) for part in lists]

    def heads(roles: list[dict[int, tuple[str, tuple[str, ...]]]]) -> frozenset[int]:
        return frozenset(r for held in roles for r, (role, _signals) in held.items() if role == HEADER)
    level = heads(read) or heads([_list_roles(grid)])
    return [held if heads([held]) else _list_roles(part, level) for part, held in zip(lists, read)]


def lone_labels(tab: TabModel) -> list[Line]:
    """The lines of a tab that hold one text alone, over a line with figures, and that nothing the sheet shows sets apart:
    each a heading of the lines under it or a line of the list with nothing beside its name, which its own words tell
    (engine/program/closed.py heading_record). A statement uploaded as plain text keeps neither the style nor the gap
    that sets its headings apart ("Operating activities" and "Investing activities", each over its lines)."""
    lines = [line for line in tab.lines if line.cells]
    alone = {line.row for line in lines if line.role == RECORD and S_TEXT_LINE in line.signals and len(line.cells) == 1 and all(cell.kind == V_TEXT for cell in line.cells.values())}
    out = []
    for at, line in enumerate(lines):
        if line.row in alone:
            under = next((other for other in lines[at + 1:] if other.row not in alone), None)
            if under is not None and under.role == RECORD and any(cell.kind == V_NUMBER for cell in under.cells.values()):
                out.append(line)
    return out


def last_labels(tab: TabModel) -> list[Line]:
    """The lines right under a table, no blank line between, that hold one text alone in the column that names its lines, no
    longer than the longest of those names: each a line of the list with nothing beside its name yet, or a note. "Eve",
    new and with no score, was a note, and "how many people are listed" 4 for 5, very likely correct (a made-up list,
    2026-12-26); "October", "November" and "December" close the trade statistics of a year that is not over. 22 of 258
    swept tables and 1 of 1,687 open web tables end so, most in a note."""
    at = {line.row: line for line in tab.lines if line.cells}
    out: list[Line] = []
    for table in tab.tables:
        named = next((column for column in table.columns if column.kind == V_TEXT and column.col >= 0), None)
        if named is None or not table.lines:
            continue
        longest = max((len(str(cell.raw).strip()) for line in table.lines if (cell := line.cells.get(named.position)) is not None), default=0)
        under = max(line.row for line in (*table.lines, *table.printed)) + 1
        while (line := at.get(under)) is not None and line.role == NOTE and S_BELOW_TABLE in line.signals and list(line.cells) == [named.col] and line.cells[named.col].kind == V_TEXT \
                and len(str(line.cells[named.col].raw).strip()) <= longest:
            out.append(line)
            under += 1
    return out


def blank_lines(tab: TabModel) -> list[tuple[Table, list[tuple[Line, Column, Cell]]]]:
    """The tables of a tab that leave out lines of marks beside their number (_spacers), each with those lines, the column
    that numbers them and the cell of the number: the blank lines of a print, "9 | . | . | ." between two counties, or
    things the list numbers with nothing entered beside them. Lanes 1 to 8 with nobody in lane 4 were 7 lanes, very likely
    correct, and "which lane is empty" none (the review of 2026-12-28). One of 1,002 open workbooks holds such lines."""
    at = {line.row: line for line in tab.lines if line.cells}
    out = []
    for table in tab.tables:
        named = {column.col: column for column in table.columns if column.col >= 0}
        held = [next(((at[row], named[c], cell) for c, cell in sorted(at[row].cells.items()) if c in named and cell.kind == V_NUMBER), None) for row in table.spacers if row in at]
        if any(held):
            out.append((table, [one for one in held if one is not None]))
    return out


def _summed_there(summed: Mapping[tuple[int, int], tuple[int, int]], stood: Mapping[tuple[int, int], tuple[int, int]]) -> dict[tuple[int, int], tuple[int, int]]:
    """``summed`` of a tab (compile_tab) on the sheet its wrapped list is laid out on (``stood``: each cell there -> its
    place on the tab): the same cells, each with the rows its own block's lines stand on there."""
    there = {home: at for at, home in stood.items()}
    out = {}
    for (row, col), (first, last) in summed.items():
        rows = [there[(r, col)][0] for r in range(first, last + 1) if (r, col) in there]
        if (row, col) in there and rows:
            out[there[(row, col)]] = (min(rows), max(rows))
    return out


def compile_tab(tab: TabPayload, typed: Mapping[str, str] | None = None, groups: Mapping[int, Mapping[str, float]] | None = None,
                roles: dict[int, dict[int, tuple[str, tuple[str, ...]]]] | None = None, lists: Mapping[int, str] | None = None,
                suffixes: Mapping[int, Mapping[str, int]] | None = None, times: Mapping[int, TimesRead] | None = None, kept: Collection[tuple[int, int]] = (),
                headings: Collection[tuple[int, int]] = (), summed: Mapping[tuple[int, int], tuple[int, int]] | None = None, grid: Grid | None = None,
                totals: Mapping[int, Sequence[int]] | None = None) -> TabModel:
    """One tab's model. typed: text cells read as days or months when the workbook was loaded (grid.read_cell). groups:
    {sheet column: {value: probability}} of the tab's key columns whose reading at the workbook's loading says they
    stand for several of the column's other values (_key_totals' stated), each with the reading's probability. lists:
    {sheet column: mark} of the columns that reading says list several things to a cell (_read_lists). suffixes: {sheet
    column: {letters: power of ten}} of the columns whose numbers have letters beside them that it reads as a magnitude,
    or as a unit at 0 (_read_lettered). times: {sheet column: what it read of the times the column writes} (_read_times,
    add_lengths). kept: (row, column) of cells whose lines it reads as lines of the list, whatever their figures add
    up to (tied.py), though they hold a name alone (last_labels), or nothing but marks beside their number (blank_lines): none is a total by its figures alone (S_OF_THE_LIST). headings: the places of the lone labels it
    reads as headings of the lines under them (lone_labels). summed: {(row, column) of a cell whose line it reads as standing
    for the lines beside it together: the first and the last row of those} (tied.py).

    roles: the line roles (read_roles) of this very grid, of each of its lists by its place (one, but where lists stand
    side by side: beside.py), kept across the compiles of one workbook's loading (compile_workbook): empty, it is filled
    with the roles read here; filled, they are taken as read and the lines are not read again, as those of a sheet the
    engine laid out itself are (arranged.py known_roles). Reading the lines is most
    of a compile and reads no group, so a tab compiled again for its groups alone costs its tables, not a second compile
    (2026-12-17: EPA's 324,392 cells compiled in 12.6 s, and again with a stated line in 25.4).

    grid: the tab's cells, where the caller has read them (compile_workbook).

    totals: {a sheet column that is a total of others: their sheet columns}, of a sheet the engine laid out with a table's
    lines across, whose totals are the lines the table sets apart (arranged.py Layout.totals)."""
    if tab.sheet_type == SHEET_CHART:
        return TabModel(tab.name, tab.sheet_type, tab.hidden, [], [], [])
    grid = Grid(tab, typed, kept, summed=summed) if grid is None else grid
    columns = lists_beside(grid.without_letters())
    apart = [Grid(alone(tab, first, last), typed, kept, grid.told, summed) for first, last in columns] if len(columns) > 1 else [grid]
    if roles and len(roles) == len(apart):
        read = [{r: role for r, role in roles[at].items() if r in part.rows} for at, part in enumerate(apart)]     # the regions below set lines' roles in place: the kept reading stays as read
    else:
        read = _roles_of(apart, grid)
        if roles is not None:
            roles.update((at, dict(held)) for at, held in enumerate(read))
    apart = [part if 1 in held else part.without_letters() for part, held in zip(apart, read)]
    for part, held in zip(apart, read):
        held.update((r, (RECORD if S_BELOW_TABLE in held[r][1] else held[r][0], (*(signal for signal in held[r][1] if signal != S_BELOW_TABLE), S_OF_THE_LIST))) for r in part.kept if r in held)
        held.update((r, (RECORD, (*held[r][1], S_MAY_ADD_UP))) for r in small_sums(part) if r in held and held[r][0] == RECORD)
        held.update((r, (BAND, (S_ALONE_STATED,))) for r, c in headings if r in held and c in part.rows.get(r, ()))
    tables: list[Table] = []
    notes: list[Note] = []
    said: list[Said] = []
    repeated: set[int] = set()
    moved: dict[tuple[int, int], tuple[int, int]] = {}      # where a label moved to the first of its table's columns stands
    for place, (part, held) in enumerate(zip(apart, read), 1):
        before = len(tables)
        regions = _split_at_closing_totals(part, _regions(part, held), held)
        cut = [(region, _column_groups(part, region, held)) for region in regions]
        listed = next(filter(None, (_one_list(part, cut[at:], held) for at in range(len(cut)))), None) if len(apart) == 1 else None
        if listed is not None:      # its lines are read afresh: one line of the sheet holds a line of each block
            laid, stood = laid_out(tab, listed)
            stays = {to for (_line, to), (_row, c) in stood.items() if to == c}      # the first block's columns, which the later ones go under
            own, adds = {at for at, home in stood.items() if home in kept}, _summed_there(summed or {}, stood)
            joined = Grid(laid, typed, own, {c: mark for c, mark in grid.told.items() if c in stays}, adds)
            still = {to for (_line, to), (_row, c) in stood.items() if c in grid.open}      # of a column the workbook's cells settled (grid.read_alike) nothing is open here
            for c in joined.open.keys() - still:
                del joined.open[c]
            return at_home(compile_tab(laid, typed, groups, lists=lists, suffixes=suffixes, times=times, kept=own,
                                       headings={at for at, home in stood.items() if home in headings}, summed=adds, grid=joined), stood)
        tab_titles = regions[0].titles if regions else []
        around = [r for r in part.filled if held[r][0] in (TITLE, NOTE)]
        said.extend(said_around((held[r][0], [cell for _column, cell in sorted(part.rows[r].items())]) for r in around))
        for region, blocks in cut:
            blocks, stood = _in_one_column(part, region, blocks, held)
            moved.update(stood)
            for number, block in enumerate(blocks, 1 if sum(not b.apart for b in blocks) > 1 else 0):
                table = _table_of(part, tab.name, len(tables), number, region, block, held, tab_titles, groups, lists, suffixes, said, times, totals)
                if table is not None:
                    tables.append(table)
        own = tables[before:]
        if len(apart) > 1 and len(own) == 1 and not own[0].block:
            own[0].block = place     # lists of one schema side by side are one table's blocks (families.py)
        for table in own:
            if before and not table.context.titles:
                table.context = tables[0].context     # the tab's title stands over its first list
        repeated.update(r for region in regions for rows in region.repeats for r in rows)
        notes.extend(_notes_of(part, tab.name, around))
    for table in tables if times else ():
        add_lengths(table, times)
    for table in tables:       # a unit the conversation states for a column ("this is in euros") is the column's unit
        for column in table.columns:
            stated = next((unit for header, unit in tab.units.items() if any(_same_header(header, name) for name in column.called)), None)
            if stated:
                column.unit = stated
    lines: list[Line] = []
    for r in range(1, grid.last_row + 1):
        cells = grid.rows.get(r)
        line_role = next((held[r] for held in read if r in held), None)     # its leftmost list's
        if cells is None:
            lines.append(Line(tab.name, r, BLANK, hidden=r in tab.hidden_rows))
        elif line_role is None:
            lines.append(Line(tab.name, r, BLANK, dict(cells), (S_RULE_LINE,), hidden=r in tab.hidden_rows))
        else:
            role, signals = line_role
            signals = (*signals, S_REPEATED_HEADER) if r in repeated and S_REPEATED_HEADER not in signals else signals
            lines.append(Line(tab.name, r, role, dict(cells), signals, hidden=r in tab.hidden_rows))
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
    for part in apart:
        for cell, r in part.moved:
            cell.row = r
    said = [replace(one, of=tuple(dict.fromkeys(name for table in tables for name in table.signed.get(one.text, ())))) if one.sign else one for one in said]
    model = TabModel(tab.name, tab.sheet_type, tab.hidden, lines, tables, notes, tuple(sorted(tab.hidden_columns)), tab.style_read, tuple(said),
                     marks=grid.told, open=grid.open)
    return at_home(model, moved) if moved else model
