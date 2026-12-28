"""Lists set side by side on one tab: which of its columns are read together.

A tab's lines are read whole: a header line names every column, a record's cells are one thing's. Lists set side by side,
blank columns between them, share their lines by accident, and each runs to a length of its own. Read as one table they
were neither, and the lines one of them holds under the other's last were read as notes and stood in no table: of 1,102
words beside a list of 3,707, 2,605 were lost, and of seventeen companies beside a count of four, thirteen (forum
sheets, 2026-12-25). Which columns are one list is read before any line is, from where the lists end.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from engine.sheet.grid import Grid
from engine.sheet.model import Cell
from engine.sheet.names import V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.payload import TabPayload

_FEWEST = 3           # lines, or entries of a column, that show a habit
_FILLED = 0.8         # a list is written without gaps: at least this share of the lines from its first to its last hold it
_ALIKE = 0.8          # of a line's cells, those that hold what its columns hold elsewhere
_APART = 0.9          # of a column's entries, those no other is like: they name its lines
_NAME_LONGEST = 60    # characters of a name; a remark runs longer


def _kind(cell: Cell) -> str:
    return V_NUMBER if cell.kind in (V_NUMBER, V_ERROR, V_MARKER) else V_DATE if cell.kind in (V_DATE, V_PERIOD) else V_TEXT


def _entry(cell: Cell) -> tuple[str, str]:
    return _kind(cell), str(cell.value).strip().casefold()


def _habits(lines: list[dict[int, Cell]]) -> dict[int, Counter]:
    """What each column holds on these lines: its kinds of cell, counted."""
    kinds: dict[int, Counter] = {}
    for cells in lines:
        for c, cell in cells.items():
            kinds.setdefault(c, Counter())[_kind(cell)] += 1
    return kinds


def _as_usual(cells: dict[int, Cell], kinds: dict[int, Counter]) -> int:
    """How many of a line's cells hold the kind their column mostly holds."""
    return sum(1 for c, cell in cells.items() if c in kinds and kinds[c][_kind(cell)] * 2 >= sum(kinds[c].values()))


class _Side:
    """A run of a tab's columns and the lines that fill it."""

    def __init__(self, grid: Grid, first: int, last: int, lines: list[int]):
        self.grid, self.first, self.last, self.lines = grid, first, last, lines
        self.top, self.end = lines[0], lines[-1]

    def with_right(self, right: _Side) -> _Side:
        return _Side(self.grid, self.first, right.last, sorted({*self.lines, *right.lines}))

    def cells(self, row: int) -> dict[int, Cell]:
        return {c: cell for c, cell in self.grid.rows.get(row, {}).items() if self.first <= c <= self.last}

    def column(self, c: int) -> list[tuple[int, Cell]]:
        return [(r, cell) for r in self.lines if (cell := self.grid.rows[r].get(c)) is not None]

    def without_gaps(self) -> bool:
        return len(self.lines) >= max(_FEWEST, _FILLED * (self.end - self.top + 1))

    def goes_on_under(self, other: _Side) -> list[int]:
        """Its lines under the other's last one, down to its first gap, that hold what its lines beside the other do: the
        same kinds of cell in the same columns, half as many of them or more, no text over twice as long; none, where
        most of those lines hold something else. A note under a table is one long text, and a total one figure where a
        record holds five. One blank line between two records is no gap; in a list of one column it is."""
        beside = [cells for r in self.lines if other.top <= r <= other.end and (cells := self.cells(r))]
        if not beside:
            return []
        kinds = _habits(beside)
        width = sorted(map(len, beside))[len(beside) // 2]
        longest: dict[int, int] = {}
        for cells in beside:
            for c, cell in cells.items():
                longest[c] = max(longest.get(c, 0), len(str(cell.raw)))

        def like(cells: dict[int, Cell]) -> bool:
            short = {c: cell for c, cell in cells.items() if cell.kind != V_TEXT or len(str(cell.raw)) <= 2 * longest.get(c, 0)}
            return _as_usual(short, kinds) >= _ALIKE * len(cells) and len(cells) * 2 >= width
        under: list[int] = []
        for r in self.lines:
            if r <= other.end:
                continue
            if r - (under[-1] if under else other.end) > (2 if width > 1 else 1):
                break
            under.append(r)
        on = [r for r in under if like(self.cells(r))]
        return on if len(on) * 2 >= len(under) else []

    def begins_beside_a_record(self, left: _Side, records: list[int]) -> bool:
        """Its first line stands level with one of the left list's records, not with its header, as no column of a
        table does; one column alone must show a header of its own there too: a word over days or figures ("Dates to
        exclude", 2026-12-25), for a column the header leaves unnamed begins where its first figure is."""
        beside = left.cells(self.top)
        if self.top <= left.top or not beside:
            return False
        if _as_usual(beside, _habits([left.cells(r) for r in records])) < _ALIKE * len(beside):
            return False
        if self.last > self.first:
            return True
        cells = [cell for _r, cell in self.column(self.first)]
        return cells[0].kind == V_TEXT and sum(1 for cell in cells[1:] if _kind(cell) != V_TEXT) >= _ALIKE * (len(cells) - 1)

    def heading(self) -> str | None:
        """What its first column is called: the first text it holds, where that is among its first lines."""
        return next((_entry(cell)[1] if cell.kind == V_TEXT else None for r, cell in self.column(self.first) if r in self.lines[:_FEWEST]), None)

    def holds_entries_of(self, left: _Side) -> bool:
        """A column of it lists, no two alike, what a column of the left list holds, most of it on other lines than its
        own: the people of a roster who are on duty, a summary's categories beside the lines it sums up. Days are read
        as no entries (an order's day shipped is another order's day placed), and figures only where they name the left
        list's lines: no two alike, and no count of them (a rank is some line's number too)."""
        entries = {c: [(r, _entry(cell)) for r, cell in self.column(c) if _kind(cell) != V_DATE] for c in range(self.first, self.last + 1)}
        entries = {c: held for c, held in entries.items() if len(held) >= _FEWEST and len({entry for _r, entry in held}) >= _APART * len(held)}
        if not entries:
            return False
        wanted = {entry for held in entries.values() for _r, entry in held}
        for d in range(left.first, left.last + 1):
            column = [(r, _entry(cell)) for r, cell in left.column(d)]
            rows: dict[tuple[str, str], list[int]] = {}
            for r, entry in column:
                if entry in wanted:
                    rows.setdefault(entry, []).append(r)
            for held in entries.values():
                found = [(r, entry) for r, entry in held if entry in rows]
                if (len(found) >= max(_FEWEST, _ALIKE * len(held)) and sum(1 for r, entry in found if any(x != r for x in rows[entry])) * 2 >= len(found)
                        and (all(kind != V_NUMBER for _r, (kind, _text) in found) or left.names_lines_by_number(d))):
                    return True
        return False

    def names_lines_by_number(self, c: int) -> bool:
        """The figures of a column tell its lines apart, and are more than a count of them."""
        values = [cell.value for _r, cell in self.column(c) if cell.kind == V_NUMBER]
        counts = sum(1 for one, next_ in zip(values, values[1:]) if next_ - one == 1)
        return len(set(values)) >= _APART * len(values) and counts < _ALIKE * (len(values) - 1)

    def names_its_lines(self) -> bool:
        """Its first column holds, under its first line, a name for every line, no two alike, beside other columns."""
        names = [cell for r, cell in self.column(self.first) if r != self.top]
        texts = [_entry(cell)[1] for cell in names if cell.kind == V_TEXT and len(str(cell.raw)) <= _NAME_LONGEST]
        return (self.last > self.first and len(names) >= max(_FEWEST, _ALIKE * (len(self.lines) - 1)) and len(texts) >= _APART * len(names)
                and len(set(texts)) >= _APART * len(texts))


def _a_list_of_its_own(right: _Side, left: _Side) -> bool:
    """Whether the columns right of a blank column are no part of the table left of them. The two end apart: one goes on
    for _FEWEST lines or more under the other's last, with lines like those before. A table's right columns do not go
    on without its left ones, which name its records; they may well end first (a figure not yet known for the last
    lines), so where the right one ends first it is a list only by what it holds: it begins beside a record, is named
    as the left list is, holds the entries of one of its columns, or names its own lines."""
    if right.end > left.end:
        return left.without_gaps() and len(right.goes_on_under(left)) >= _FEWEST
    if right.end == left.end or not right.without_gaps():
        return False
    records = left.goes_on_under(right)
    if len(records) < _FEWEST:
        return False
    heading = right.heading()
    return (right.begins_beside_a_record(left, records) or (heading is not None and heading == left.heading())
            or right.holds_entries_of(left) or right.names_its_lines())


def lists_beside(grid: Grid) -> list[tuple[int, int]]:
    """The first and last column of each list of a tab, left to right; one, where its columns are one table's (or
    tables' set side by side that end together, which the compiler's _column_groups tells apart)."""
    used: set[int] = set()
    for r in grid.filled:
        used.update(grid.rows[r])
        if len(used) == grid.width:
            break
    columns = sorted(used)
    starts = [c for c in columns if c - 1 not in used]
    if len(starts) < 2:
        return [(columns[0], columns[-1])] if columns else []
    run_of: dict[int, int] = {}
    for c in columns:
        run_of[c] = run_of.get(c - 1, c)
    lines: dict[int, list[int]] = {first: [] for first in starts}
    for r in grid.filled:
        for first in {run_of[c] for c in grid.rows[r]}:
            lines[first].append(r)
    lists: list[_Side] = []
    for first in starts:
        if not lines[first]:
            continue
        side = _Side(grid, first, max(c for c in columns if run_of[c] == first), lines[first])
        if lists and not _a_list_of_its_own(side, lists[-1]):
            lists[-1] = lists[-1].with_right(side)
        else:
            lists.append(side)
    return [(side.first, side.last) for side in lists]


def alone(tab: TabPayload, first: int, last: int) -> TabPayload:
    """The tab holding only the cells of its columns ``first`` to ``last``, each at its own address."""
    def own(column: int) -> bool:
        return first <= column <= last

    rows = [[value if own(c) else "" for c, value in enumerate(row[:last], 1)] for row in tab.rows]
    leads = {r for r, row in enumerate(tab.rows, 1) if r in tab.row_indents and own(next((c for c, value in enumerate(row, 1) if value not in ("", None)), 0))}
    return replace(tab, rows=rows, error_cells=frozenset(at for at in tab.error_cells if own(at[1])), merges=[merge for merge in tab.merges if own(merge[1])],
                   formulas={at: text for at, text in tab.formulas.items() if own(at[1])},
                   row_indents={r: indent for r, indent in tab.row_indents.items() if r in leads},
                   autofilter=tab.autofilter if tab.autofilter and own(tab.autofilter[1]) else None)
