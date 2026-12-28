"""Which text columns of a table hold one sort of thing each, under headings that say whose, when or where it is.

A rota's names stand under its days, a register's marks under its dates, a meeting's winners under its cities. There a
heading is one of the things asked about ("on which days does Ann work?"), and what stands under all of them is one list
("how many shifts does Ann work?"), which no column of the sheet as it lies holds. "City" and "Department" of a list of
people are two facts. What the headings mean decides, so the workbook's loading asks it of each such column
(engine/program/closed.py peer_records); what the cells alone show is told here, before it asks (peer_candidates) and
after (peer_groups), and the sheet is laid out by the groups (engine/sheet/arranged.py by_cell)."""
from __future__ import annotations

import unicodedata
from collections.abc import Collection
from statistics import median

from engine.sheet.model import Cell, Column, Table
from engine.sheet.names import MIXED, SECTION_LABEL, V_BLANK, V_ERROR, V_MARKER, V_NUMBER, V_TEXT
from engine.sheet.values import FIGURE_SHARE, figure_share

_LINES_READ = 500        # of a longer table, its first lines tell
_CELLS_FEWEST = 2
_REPEATS = 0.9           # a column prints another's labels again where this share of the lines holding both hold one text ...
_REPEATED_FEWEST = 4     # ... and those are this many different ones: marks ("P", "X") meet on a line by chance


def says_something(cell: Cell | None) -> bool:
    """Whether a cell holds a word, a figure or a sign ("P", "8", "✓"), not a dash that says there is none."""
    return cell is not None and cell.kind not in (V_BLANK, V_MARKER, V_ERROR) and any(unicodedata.category(mark)[0] in "LNS" for mark in str(cell.raw))


def _said(cell: Cell) -> str:
    return " ".join(str(cell.raw).split()).casefold()


def _cells(table: Table, column: Column) -> dict[int, Cell]:
    """{a line's place: its cell} of the column's own cells that say something."""
    return {at: cell for at, line in enumerate(table.lines[:_LINES_READ]) if says_something(cell := line.cells.get(column.position)) and cell.row == line.row}


def peer_candidates(table: Table) -> list[Column]:
    """The columns whose cells may be of one sort with another's: columns of words or marks, two of them or more. Not one of
    figures whose words only say there is none ("ND" beside 12 and 40; "Suppressed"), nor one that prints the labels of
    another again beside its own block of figures ("Jan", "Feb" before each of five)."""
    held: dict[int, dict[int, str]] = {}
    for column in table.columns:
        if column.col < 0 or column.kind not in (V_TEXT, MIXED) or column.role == SECTION_LABEL:
            continue
        cells = _cells(table, column)
        numbers = sum(cell.kind == V_NUMBER for cell in cells.values())
        words = {_said(cell) for cell in cells.values() if cell.kind != V_NUMBER}
        if len(cells) >= _CELLS_FEWEST and words and (not numbers or len(words) > 1 and numbers * 2 < len(cells)):
            held[column.position] = {at: _said(cell) for at, cell in cells.items()}
    kept: list[Column] = []
    for column in table.columns:
        if column.position not in held:
            continue
        own = held[column.position]
        for other in kept:
            theirs = held[other.position]
            both = own.keys() & theirs.keys()
            same = {own[at] for at in both if own[at] == theirs[at]}
            if len(same) >= _REPEATED_FEWEST and sum(own[at] == theirs[at] for at in both) >= _REPEATS * len(both):
                break
        else:
            kept.append(column)
    return kept if len(kept) > 1 else []


def peer_groups(table: Table, read: Collection[int]) -> list[tuple[Column, ...]]:
    """The columns the loading reads as peers (``read``: their sheet columns), in the groups laid out, two columns or more
    each: those of words and those of figures apart ("Team 1" and "Team 2" beside "1st leg" and "2nd leg"), unless a cell
    of the one kind stands among the other too ("A", "1R" and "QF" of a player's years)."""
    peers = [column for column in peer_candidates(table) if column.col in read]
    words, figures = [], []
    said: dict[bool, set[str]] = {True: set(), False: set()}
    for column in peers:
        texts = [_said(cell) for cell in _cells(table, column).values()]
        of_figures = median(map(figure_share, texts)) >= FIGURE_SHARE
        (figures if of_figures else words).append(column)
        said[of_figures].update(texts)
    groups = [tuple(peers)] if said[True] & said[False] else [tuple(words), tuple(figures)]
    return [group for group in groups if len(group) > 1]


__all__ = ["peer_candidates", "peer_groups", "says_something"]
