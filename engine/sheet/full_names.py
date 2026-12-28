"""A person's name written in two columns, the first name in one and the last name in the other, read as one name too.

"Who placed the most orders" over the columns First Name and Last Name was answered "Maria", 43 orders of three different
Marias, and "how many different customers have ordered" with the number of different first names (made-up sheets,
2026-12-25: 3 of 14 such questions right). Which columns hold the two parts is read once at a workbook's loading
(engine/program/closed.py names_record); the compiler adds the whole name as a column of its own beside them, as it does
the parts it cuts out of cells (compiler.py _part_columns): not one of the sheet's (col -1), each cell traced to the first
name's."""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from engine.sheet.model import Cell, Column, Table
from engine.sheet.names import KEY, LABEL, RECORD, V_TEXT

_PART_WORDS = 3           # a first or a last name is so many words at most ("Mary Ann", "de la Cruz") ...
_PART_CHARS = 24
_PART_SHARE = 0.9         # ... and holds no digit, in this share of a column's different cells ...
_PART_READ = 200          # ... of its first so many


def name_parts(table: Table) -> list[Column]:
    """The columns of a table that may each hold one part of a person's name: text columns of short words with no figure,
    two of them at least."""
    out = []
    for column in table.columns:
        if column.col < 0 or column.kind != V_TEXT or column.role not in (KEY, LABEL) or column.items is not None:
            continue
        texts: dict[str, None] = {}
        for line in table.lines:
            cell = line.cells.get(column.position)
            if cell is not None and cell.kind == V_TEXT:
                texts[str(cell.value)] = None
                if len(texts) == _PART_READ:
                    break
        short = sum(len(text) <= _PART_CHARS and len(text.split()) <= _PART_WORDS and any(map(str.isalpha, text)) and not any(map(str.isdigit, text)) for text in texts)
        if len(texts) > 1 and short >= _PART_SHARE * len(texts):
            out.append(column)
    return out if len(out) > 1 else []


def paired(first: Iterable[int], last: Iterable[int]) -> list[tuple[int, int]]:
    """Each column of first names with the column of last names that stands nearest to it, each column in one pair at
    most: a teacher's two columns beside a student's two make two people."""
    out: list[tuple[int, int]] = []
    held: set[int] = set()
    for one, other in sorted(((one, other) for one in first for other in last if one != other), key=lambda pair: (abs(pair[0] - pair[1]), min(pair))):
        if one not in held and other not in held:
            held.update((one, other))
            out.append((one, other))
    return sorted(out)


def add_full_names(table: Table, pairs: Sequence[tuple[int, int]]) -> None:
    """The whole name of each pair of sheet columns (a first name's, a last name's) as a column of the table, "First Name
    and Last Name", where the table has both: the two cells of a line, the first name's before the last name's, or the one
    of them it has. A line printed over or under others has one only where it has both."""
    by_col = {column.col: column for column in table.columns if column.col >= 0}
    for first, last in pairs:
        if first not in by_col or last not in by_col:
            continue
        parts = by_col[first], by_col[last]
        name = " and ".join(part.name for part in parts)
        if any(column.name == name for column in table.columns):
            continue
        position, filled, seen = len(table.columns), 0, set()
        for line in (*table.lines, *table.printed):
            cells = [cell for part in parts if (cell := line.cells.get(part.position)) is not None and cell.kind == V_TEXT]
            if not cells or line.role != RECORD and len(cells) < 2:
                continue
            full = " ".join(" ".join(str(cell.value).split()) for cell in cells)
            line.cells[position] = Cell(row=cells[0].row, col=cells[0].col, raw=full, kind=V_TEXT, value=full)
            if line.role == RECORD:
                filled += 1
                seen.add(full.casefold())
        table.columns.append(Column(position=position, col=-1, letter="", name=name, path=(name,), role=LABEL, kind=V_TEXT, filled=filled, distinct=len(seen),
                                    of=(parts[0].position, parts[1].position)))


__all__ = ["add_full_names", "name_parts", "paired"]
