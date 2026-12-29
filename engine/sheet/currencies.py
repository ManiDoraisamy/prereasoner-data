"""The currency of each line's amounts, where the cells of one column write several: "£840.00" on one line, "€910.00" on
the next, or a tab in pounds beside one alike in euros, which are read as one table too (families.py). A cell writes one
in its text, or shows one beside its number by its format alone (model.Cell.wrote).

Added up and ranked as bare numbers they came to figures of no currency: five quotes, three in pounds and two in euros,
"add up to 4,625", and the lowest was the pound quote of 765 though the euro one of 910 is the lower at the day's rate, each
at very likely correct (made-up sheets, 2026-12-29). What a sign stands for in a workbook is read once at its loading
(engine/program/closed.py money_records): "$" is the dollar of one of many countries. The compiler then adds the currency as
a column of its own beside the sheet's, as it does the parts it cuts out of cells (compiler.py _part_columns): not one of
the sheet's (col -1), each cell traced to its line's amount. A figure over such amounts is given for each currency
(engine/program/decoder.py), and each amount is read in another at its own rate (engine/program/connected.py)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from engine.sheet.model import Cell, Column, Family, Line, Table
from engine.sheet.names import LABEL, RECORD, V_NUMBER, V_TEXT
from engine.sheet.values import CURRENCY_CODES, money_marks, money_written

HEADER = "Currency"
UNSAID = "not stated"      # the currency of an amount written in none, where neither its header nor its column's unit says one


def _stated(table: Table, column: Column) -> str:
    """The mark of the currency an amount of the column is in where its own cell writes none: its header's, or, of a table of
    one tab, its unit's or that of the line over the table; empty where none says one."""
    told = money_written(column.name)
    if told or len({line.tab for line in table.lines}) > 1:     # of tabs alike, each may state its own
        return told
    code = column.unit.casefold()
    return money_written(column.unit) or (code.upper() if code in CURRENCY_CODES else money_written(table.context.unit))


def _marks(table: Table, column: Column) -> dict[int, tuple[Cell, str]]:
    """{a line's place among the table's, its printed lines last: (its cell in a column of numbers, the mark of the currency
    that writes, or its header states; empty where nothing does)}; nothing where all its lines but the printed write one."""
    held = {at: cell for at, line in enumerate((*table.lines, *table.printed)) if (cell := line.cells.get(column.position)) is not None and cell.kind == V_NUMBER}
    marks = dict(zip(held, money_marks([cell.wrote for cell in held.values()])))
    every = {mark for at, mark in marks.items() if at < len(table.lines)}
    if every <= {""}:
        return {}
    own = _stated(table, column) if "" in every else ""
    return {at: (cell, marks[at] or own) for at, cell in held.items()} if len((every | {own}) - {""}) > 1 else {}


def written_in_several(table: Table, most: int) -> dict[int, dict[str, list[Line]]]:
    """{the position of each column of numbers whose amounts are written in several currencies: {the mark of each: the first
    ``most`` lines whose amount writes it}}. Numbers of no mark beside those of one are in one currency, as far as the
    sheet says."""
    out: dict[int, dict[str, list[Line]]] = {}
    for column in table.columns:
        for at, (_cell, mark) in _marks(table, column).items() if column.col >= 0 and column.kind == V_NUMBER else ():
            lines = out.setdefault(column.position, {}).setdefault(mark, [])
            if at < len(table.lines) and len(lines) < most:
                lines.append(table.lines[at])
    return out


def _names_currencies(table: Table) -> bool:
    """Whether a column of the sheet's own says each line's currency: its cells are ISO 4217 codes, two of them or more."""
    for column in table.columns:
        if column.kind == V_TEXT:
            held = {str(cell.value).strip().casefold() for line in table.lines if (cell := line.cells.get(column.position)) is not None}
            if len(held) > 1 and held <= CURRENCY_CODES:
                return True
    return False


def _names_a_currency(unit: str) -> bool:
    return bool(money_written(unit)) or unit.casefold() in CURRENCY_CODES


def _add(table: Table, codes: Mapping[str, str]) -> None:
    """The currency of each line's amounts as a column of the table, one for the columns whose cells write several and say
    the same on every line: the ISO 4217 code the loading read the amount's mark to stand for (``codes``), the mark as
    written where it read none, or UNSAID. None where a column's marks all stand for one currency ("$" beside "US$"), and
    none beside a column of the sheet's own that names each line's. Such a column has no unit of its own: the dollars its
    header or its cells' format names are those of some of its lines."""
    apart: list[tuple[list[int], dict[int, tuple[Cell, str]]]] = []
    for column in table.columns:
        read = {at: (cell, codes.get(mark, mark) or UNSAID) for at, (cell, mark) in (_marks(table, column) if column.col >= 0 and column.kind == V_NUMBER else {}).items()}
        if len({said for at, (_cell, said) in read.items() if at < len(table.lines)}) < 2:
            continue
        beside = next((held for held in apart if all(at not in held[1] or held[1][at][1] == said for at, (_cell, said) in read.items())), None)
        if beside is None:
            apart.append(([column.position], read))
        else:
            beside[0].append(column.position)
            beside[1].update({at: said for at, said in read.items() if at not in beside[1]})
    if not apart or _names_currencies(table) or any(column.currencies for column in table.columns):
        return
    lines = [*table.lines, *table.printed]
    named = {column.name.casefold() for column in table.columns}
    for positions, read in apart:
        of = f"{table.columns[positions[0]].name} {HEADER.casefold()}"
        name = next(name for name in (HEADER, of, *(f"{of} {at}" for at in range(2, len(named) + 3))) if name.casefold() not in named)
        named.add(name.casefold())
        position, filled, seen = len(table.columns), 0, set()
        for at, (amount, said) in read.items():
            lines[at].cells[position] = Cell(row=amount.row, col=amount.col, raw=said, kind=V_TEXT, value=said)
            if lines[at].role == RECORD:
                filled += 1
                seen.add(said)
        for column in (table.columns[at] for at in positions):
            column.unit = "" if _names_a_currency(column.unit) else column.unit
        table.columns.append(Column(position=position, col=-1, letter="", name=name, path=(name,), role=LABEL, kind=V_TEXT, filled=filled, distinct=len(seen),
                                    of=tuple(positions), currencies=True))


def _in_one(table: Table, column: Column, codes: Mapping[str, str]) -> str:
    """The ISO 4217 code of the one currency every amount of a column is written in, or its header states; empty where there is no one such."""
    marks = set(money_marks([cell.wrote for line in table.lines if (cell := line.cells.get(column.position)) is not None and cell.kind == V_NUMBER]))
    said = {codes.get(mark, mark) for mark in ((mark or _stated(table, column)) for mark in marks)}
    return said.pop() if len(said) == 1 and next(iter(said)).casefold() in CURRENCY_CODES else ""


def add_currencies(tables: Sequence[Table], families: Sequence[Family], codes: Mapping[str, str]) -> None:
    """The currency of each line's amounts beside them, of the tables of a workbook and of those that merge tabs alike, where
    the cells of one column write several (``_add``). Of such a merged table, each tab whose own amounts are all in one
    currency has it as their unit, as a column read in another currency has (engine/program/connected.py): what Leeds paid
    in pounds is not to be taken from what Vienna paid in euros."""
    for table in (*tables, *(family.table for family in families)):
        _add(table, codes)
    own = {(table.tab, table.index): table for table in tables}
    for family in families:
        apart = {position for column in family.table.columns if column.currencies for position in column.of}
        for member, held in zip(family.members, family.held) if apart else ():
            for column in own[member].columns:
                if held.get(column.position) in apart and (code := _in_one(own[member], column, codes)):
                    column.unit = code


__all__ = ["UNSAID", "add_currencies", "written_in_several"]
