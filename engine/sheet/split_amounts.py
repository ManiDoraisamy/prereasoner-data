"""The one amount of a line, where a sheet writes it in one of several columns by which way it goes or which sort it is:
"Money out" or "Money in" of a bank's list, "Debit" or "Credit", a stock card's "Received" or "Issued", takings in "Cash",
"Card" or "Online".

"How many transactions were over 100?" counted those of the one column, 7 where there are 11 (a made-up statement,
2026-12-29): the largest and the average could be told of the two added up, but a bound was held to one of them. Which
columns hold one amount between them is read once at a workbook's loading (engine/program/closed.py split_record), of
those whose lines show that they may (``split_columns``); the compiler then adds that amount as a column of its own beside
them, "Money out or Money in", as it does a person's whole name (full_names.py): not one of the sheet's (col -1), each
cell the one its line fills."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from engine.sheet.model import Column, Family, Line, Table
from engine.sheet.names import AXIS_PERIOD, AXIS_SEQUENCE, F_PERCENT, MEASURE, RECORD, V_NUMBER

_FILLED_FEWEST = 3        # lines that fill one of the columns, at least
_BLANK_MOST = 2           # lines that fill none of them, at most: what an account opens and closes with, on each tab a table merges ...
_BLANK_SHARE = 0.2        # ... or, of a longer list, this share: a year's months one under another, each with its own


def headers_of(columns: Iterable[Column]) -> tuple[str, ...]:
    """What tells such columns of a workbook from others: their names, whatever their case."""
    return tuple(column.name.casefold() for column in columns)


def _amount(line: Line, column: Column) -> float:
    """A line's figure in a column, 0 where it has none: a sheet writes 0 beside an amount as often as it leaves it blank."""
    cell = line.cells.get(column.position)
    return cell.value if cell is not None and cell.kind == V_NUMBER else 0.0


def split_columns(table: Table, tabs: int = 1) -> list[tuple[Column, ...]]:
    """The columns of numbers side by side of which nearly every line of a table fills one, and none fills two: as many as
    stand together so, all in one unit so far as they state any; of such that share a column (a fee now and then before
    the two sides), those of the most lines. None where every line's is the same number, the 1 of the one of several
    groups it is in; where another column has each line's already, a total beside them; where one side is written below 0,
    whose lines no amount "over 100" would count; none of amounts in several currencies, which a column of their own
    tells apart (currencies.py); and none of the figures of several years, or of columns headed 1, 2, 3. tabs: how many
    tabs alike the table merges."""
    told_apart = {position for column in table.columns if column.currencies for position in column.of}
    told_apart.update(position for axis in table.axes if axis.kind in (AXIS_PERIOD, AXIS_SEQUENCE) for position in axis.positions)
    figures = [column for column in table.columns if column.col >= 0 and column.kind == V_NUMBER]
    sides = [column for column in figures if column.format_kind != F_PERCENT and column.position not in told_apart]
    fewest = max(_FILLED_FEWEST, len(table.lines) - max(_BLANK_MOST * tabs, int(_BLANK_SHARE * len(table.lines))))
    filled: dict[int, dict[int, float]] = {}

    def amounts(column: Column) -> dict[int, float]:
        """{a line's place: its figure} of the lines that fill a column."""
        if column.position not in filled:
            filled[column.position] = {at: amount for at, line in enumerate(table.lines) if (amount := _amount(line, column))}
        return filled[column.position]

    def first_beside(run: Sequence[Column], column: Column) -> int:
        """The place in a run of the first column from which on it goes with ``column``. Two columns side by side are both
        filled on the first line of most tables: the lines are read to the first such, and whole only where there is none."""
        if len({one.unit for one in (*run, column)} - {""}) > 1 or any(_amount(line, run[-1]) and _amount(line, column) for line in table.lines):
            return len(run)
        return max((at + 1 for at, one in enumerate(run) if not amounts(one).keys().isdisjoint(amounts(column))), default=0)

    runs: list[list[Column]] = [[]]
    for column in sides:
        beside = first_beside(runs[-1], column) if runs[-1] else 0
        if beside:
            runs.append(runs[-1][beside:])
        runs[-1].append(column)
    held: list[tuple[int, tuple[Column, ...]]] = []
    for run in runs:
        own = tuple(column for column in run if len(run) > 1 and amounts(column))
        each = {at: amount for column in own for at, amount in amounts(column).items()}
        if (len(own) > 1 and len(each) >= fewest and len(set(each.values())) > 1 and len({max(amounts(column).values()) > 0 for column in own}) == 1
                and not any(all(_amount(line, column) == each.get(at, 0.0) for at, line in enumerate(table.lines)) for column in figures if column not in own)):
            held.append((len(each), own))
    out: list[tuple[Column, ...]] = []
    for _lines, own in sorted(held, key=lambda one: -one[0]):
        if not any(column in other for other in out for column in own):
            out.append(own)
    return sorted(out, key=lambda own: own[0].position)


def _add(table: Table, columns: Sequence[Column]) -> None:
    """The amount of each line as a column of its table: the cell it fills of ``columns``, 0 where it writes that in each it
    fills; none on a printed line that fills two, the total of either side. A heading over all of them is named once
    ("Expenses Travel, Food or Office"), and one without a header, or headed as another of them, as its table names it
    ("Out or D")."""
    [over, *others] = {column.path[:-1] for column in columns}
    names = [column.path[-1] if column.path else column.name for column in columns]
    if others or len(set(names)) < len(names):
        over, names = (), [column.name for column in columns]
    name = " ".join((*over, f"{', '.join(names[:-1])} or {names[-1]}"))
    if any(column.name == name for column in table.columns):
        return
    position, filled, seen = len(table.columns), 0, set()
    for line in (*table.lines, *table.printed):
        cells = [cell for column in columns if (cell := line.cells.get(column.position)) is not None and cell.kind == V_NUMBER]
        held = [cell for cell in cells if cell.value] or cells[:1]
        if len(held) == 1:
            line.cells[position] = held[0]
            if line.role == RECORD:
                filled += 1
                seen.add(held[0].value)
    table.columns.append(Column(position=position, col=-1, letter="", name=name, path=(name,), role=MEASURE, kind=V_NUMBER, format_kind=columns[0].format_kind,
                                unit=next((column.unit for column in columns if column.unit), ""), filled=filled, distinct=len(seen),
                                sure=min(column.sure for column in columns), of=tuple(column.position for column in columns), either=True))


def add_split_amounts(tables: Sequence[Table], families: Sequence[Family], said: Collection[tuple[str, ...]]) -> None:
    """The one amount of each line beside the columns ``said`` to hold it between them (``headers_of``), of the tables of a
    workbook and of those that merge tabs alike, each by its own lines: a table with a line that fills two of them has none.
    A tab's stands in the merged table where that has one (Family.held)."""
    for table, tabs in (*((table, 1) for table in tables), *((family.table, len(family.members)) for family in families)):
        for columns in split_columns(table, tabs):
            if headers_of(columns) in said:
                _add(table, columns)
    own = {(table.tab, table.index): table for table in tables}
    for family in families:
        merged = {column.of: column.position for column in family.table.columns if column.either}
        for member, held in zip(family.members, family.held) if merged else ():
            for column in own[member].columns:
                if column.either and (at := merged.get(tuple(held[position] for position in column.of))) is not None:
                    held[column.position] = at


__all__ = ["add_split_amounts", "headers_of", "split_columns"]
