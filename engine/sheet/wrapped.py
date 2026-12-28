"""A list a sheet breaks into blocks side by side, laid out as the one list it is.

A page breaks a long list of few columns into two or three blocks beside each other, the header said again over each:
the states from Alabama to Missouri, and right of them Montana to Wyoming. compiler._one_list tells such blocks from
tables set beside each other; here the tab is laid out anew, the later blocks' lines after the first's, so that it is
compiled as any sheet is, its totals, its headings and its levels read over the whole list, and each cell is then given
back the address it stands at."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace

from engine.sheet.formulas import column_letter
from engine.sheet.model import Stray, TabModel
from engine.sheet.payload import TabPayload

Place = tuple[int, int]                                # (line, column), from 1
LaidLine = tuple[int, "Mapping[int, int] | None"]      # a line of the sheet, and the column each column of it goes to; None where every column stays


def laid_out(tab: TabPayload, lines: list[LaidLine]) -> tuple[TabPayload, dict[Place, Place]]:
    """The tab holding ``lines`` in their order, and where each of its cells stands in the sheet. A cell keeps its
    number format, its merge and its error; a formula stays only with a cell that does not move, whose references still
    hold. The host sends how far a line's first cell is indented, so a later block's lines take the indent most of the
    first block's have."""
    rows: list[list] = []
    stood: dict[Place, Place] = {}
    formats: dict[Place, str] = {}
    usual = Counter(tab.row_indents.get(r, 0) for r, place in lines if place is not None and _stays(place))
    deep = min(usual, key=lambda indent: (-usual[indent], indent), default=0)
    indents: dict[int, int] = {}
    for n, (r, place) in enumerate(lines, 1):
        out: list = []
        for c, raw in enumerate(tab.rows[r - 1] if r <= len(tab.rows) else (), 1):
            to = c if place is None else place.get(c)
            if to is None or raw is None or raw == "":
                continue
            out.extend([""] * (to - len(out)))
            out[to - 1] = raw
            stood[(n, to)] = (r, c)
            written = tab.format_exceptions.get((r, c), tab.formats.get(c))
            if written != tab.formats.get(to):
                formats[(n, to)] = written or "General"
        rows.append(out)
        indent = tab.row_indents.get(r, 0) if place is None or _stays(place) else deep
        if indent:
            indents[n] = indent
    merges = [merge for held in tab.merges if (merge := _merge(held, lines)) is not None]
    first = {r: n for n, (r, _) in reversed(list(enumerate(lines, 1)))}
    last = {r: n for n, (r, _) in enumerate(lines, 1)}
    top, left, bottom, right = tab.autofilter or (0, 0, 0, 0)
    return replace(tab, rows=rows, format_exceptions=formats, merges=merges, row_indents=indents,
                   error_cells=frozenset(at for at, source in stood.items() if source in tab.error_cells),
                   formulas={at: tab.formulas[at] for at, source in stood.items() if at == source and at in tab.formulas},
                   row_styles={n: tab.row_styles[r] for n, (r, _) in enumerate(lines, 1) if r in tab.row_styles},
                   hidden_rows=frozenset(n for n, (r, _) in enumerate(lines, 1) if r in tab.hidden_rows),
                   hidden_columns=tab.hidden_columns & {c for (_, c), source in stood.items() if source[1] == c},
                   autofilter=(first[top], left, last[bottom], right) if top in first and bottom in last else None), stood


def _stays(place: Mapping[int, int]) -> bool:
    return all(c == to for c, to in place.items())


def _merge(held: tuple[int, int, int, int], lines: list[LaidLine]) -> tuple[int, int, int, int] | None:
    """A merge where its first cell went, over as many of its columns as went with it and as many of its lines as
    follow each other there."""
    r1, c1, r2, c2 = held
    for n, (r, place) in enumerate(lines, 1):
        if r != r1 or place is not None and c1 not in place:
            continue
        down = 0
        while n + down < len(lines) and r1 < lines[n + down][0] <= r2 and lines[n + down][1] is place:
            down += 1
        across = [c if place is None else place[c] for c in range(c1, c2 + 1) if place is None or c in place]
        return n, min(across), n + down, max(across)
    return None


def at_home(model: TabModel, stood: Mapping[Place, Place]) -> TabModel:
    """The model of a tab laid out anew, or with labels set in another column (compiler._in_one_column), its cells and
    every address it gives those of the sheet; a line's number stays its place in the tab laid out."""
    written = {f"{column_letter(c)}{r}": f"{column_letter(at[1])}{at[0]}" for (r, c), at in stood.items()}

    def home(address: str) -> str:
        return written.get(address, address)

    for table in model.tables:
        table.wrapped = table.wrapped or any(stood.get((cell.row, cell.col), (cell.row, cell.col)) != (cell.row, cell.col) for line in (*table.lines, *table.printed) for cell in line.cells.values())
    seen: set[int] = set()
    cells = [cell for line in (*model.lines, *(line for table in model.tables for line in (*table.lines, *table.printed))) for cell in line.cells.values()]
    for cell in (*cells, *(note.value for note in model.notes if note.value is not None), *(one.cell for one in model.said)):
        if id(cell) not in seen:
            seen.add(id(cell))
            cell.row, cell.col = stood.get((cell.row, cell.col), (cell.row, cell.col))
    for note in model.notes:
        note.address = home(note.address)
    for table in model.tables:
        for column in table.columns:
            column.header_cells = tuple(home(address) for address in column.header_cells)
        table.strays = tuple(Stray(home(s.address), s.tab, s.row, s.position, s.kind, s.raw) for s in table.strays)
        context = table.context
        context.titles = tuple((home(address), text) for address, text in context.titles)
        context.as_of_address, context.unit_address = home(context.as_of_address), home(context.unit_address)
    return model
