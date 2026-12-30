"""Columns worked out for each row of a tab from the rows of another that name it: how many they are, or what a figure of
theirs adds up to; and, where several tabs name the same things, or hold days, and none lists them once, the tab that does.

"Which categories are over budget?" sets what a tab of expenses adds up to for each category against the budget a second
tab holds for it. A key brings the budget to each expense, where it would be added once for every one of them; no form
of the language holds a total of one tab against a cell of another. A question that needs one (closed.rolled_record) is
read on a form of its workbook whose tab of budgets has the total as a column more, so that every condition, difference,
share and order there is of two columns there is of these. The rows that no row of the other tab names hold 0. The
column stands on the tab that is named alone, never through the key on the rows it adds up, where it would be added
again. The sheets show it as worked out of that tab's rows (Column.of, Column.rolled; docs/SHEETS_AS_REASONING.md). Nor
is any of the named tab's own figures read on the rows added up on this form, where the key brings it: asked how much of
her target Mona has reached, the target was still added once for each of her three orders, 35.6% for 106.8%, with no
warning. The combined sheet still shows it as its person wrote it (CatalogTable.unread). A figure that the question
works every single row out with, or picks the rows by, stays there (Rolled.lines): "total commission amount for card
payments" is each payment times the rate of its instrument, and with the rates off the payments it was the payments' own
numbers that were taken for rates, 9.20 for 9.28.

"What was our profit each month?" over a tab of sales and a tab of costs names no tab that has a line for each month. A
person builds that small table first, and so does ``gathered``: a line for each thing several tabs name, or for each month
their days fall in, on which what either tab's rows come to stands as such a column, 0 where a tab has none of it. So the
months with a loss, the parts run out, who owes the most and the average month are questions of two columns of one table."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

import numpy as np

from engine.program.catalog import KIND_TABLE, Catalog, CatalogTable
from engine.program.closed import GATHERED_PERIODS, ROLLED_ROWS, Gathered, Rolled, brought_figures
from engine.program.connected import own_copy, place
from engine.program.index import index_of
from engine.program.language import Col, measure_columns
from engine.program.names import DAY_GROUPS, GRAIN_WEEK, GRAIN_YEAR
from engine.program.output import rolled_words
from engine.program.semantics import day_group
from engine.sheet.arranged import BY_THING, Layout, gathered_name
from engine.sheet.model import Cell, Column, Context, Line, Table
from engine.sheet.names import KEY, RECORD, V_DATE, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import parse_period

PLACES = 10     # a sum of cents is told as cents: 0.1 + 0.2 is 0.3
GATHERED = "g0"     # the id of the table a question needs gathered from several tabs, one at most


def _in_period(day: str | None, grain: str) -> str | None:
    """The period a day falls in as the gathered table names it: 2026-07, 2026, 2026-Q3, the Monday its week begins on, or
    the day itself."""
    if day is None:
        return None
    return day_group(day, grain) if grain in DAY_GROUPS else day[:4] if grain == GRAIN_YEAR else day[:7] if grain else day[:10]


def _period_cell(row: int, name: str, grain: str) -> Cell:
    """The cell that names a period on the gathered table, read as a sheet's own such cell is."""
    if grain == GRAIN_YEAR:
        return Cell(row, 1, int(name), V_NUMBER, float(name), format_kind="general")
    period = parse_period(name)
    return Cell(row, 1, name, V_DATE if grain in ("", GRAIN_WEEK) else V_TEXT if period is None else V_PERIOD, name, period)


def gathered(catalog: Catalog, asked: Gathered) -> Catalog:
    """The catalog with the table ``asked`` is of, a line for each thing its tabs name, spelled and in the order they first
    are, or for each period their days fall in, in time, and with the line each of those tabs' rows counts on
    (Catalog.parents), which is what what they come to is worked out by (rolled). Itself where a tab lists the things
    already, whose lines they are then."""
    if asked.lists is not None:
        return catalog
    sides = [(catalog.table(table_id), position) for table_id, position in asked.sides]
    first, at = sides[0]
    tabs = tuple(table.tab for table, _position in sides)
    if asked.grain is None:
        by, held = first.columns[at].name or first.column_name(at), [list(table.folds[position]) for table, position in sides]
        lines: dict[str, Line] = {}
        for (table, position), folds in zip(sides, held):
            for line, fold in zip(table.lines, folds):
                if fold and line.role == RECORD and fold not in lines:
                    cell = line.cells[position]
                    lines[fold] = Line(tab=line.tab, row=line.row, role=RECORD, cells={0: replace(cell, formula=None, stray=None)}, label=str(cell.value))
        column = replace(first.columns[at], position=0, col=1, letter="A", name=by, path=(by,), role=KEY, filled=len(lines), distinct=len(lines), adds=(), of=(), header_cells=())
    else:
        by = next(words for grain, words in GATHERED_PERIODS.values() if grain == asked.grain)
        held = [[_in_period(day, asked.grain) if line.role == RECORD else None for line, day in zip(table.lines, table.days[position])] for table, position in sides]
        named = sorted({name for names in held for name in names if name is not None})
        name = gathered_name(tabs, by)
        lines = {period: Line(tab=name, row=row, role=RECORD, cells={0: _period_cell(row, period, asked.grain)}, label=period) for row, period in enumerate(named, 2)}
        kind = next(iter(lines.values())).cells[0].kind if lines else V_TEXT
        column = Column(0, 1, "A", by.capitalize(), path=(by.capitalize(),), role=KEY, kind=kind, filled=len(lines), distinct=len(lines), format_kind="date" if kind == V_DATE else "general")
    if not lines:
        return catalog
    name = gathered_name(tabs, by)
    rows = [line.row for line in lines.values()]
    table = CatalogTable(GATHERED, Table(tab=name, index=0, name=name, columns=[column], lines=list(lines.values()), printed=[], header_rows=(), first_row=min(rows), last_row=max(rows), context=Context(tab=name)),
                         KIND_TABLE, layout=Layout(first.tab, first.table.index, f"{by} in {' and '.join(tabs)}", BY_THING, tabs=tabs, by=by))
    place = {id(line): place for place, line in enumerate(table.lines)}
    on = {key: place[id(line)] for key, line in lines.items()}
    parents = {(side.id, position): (GATHERED, 0, tuple(on.get(key) if key is not None else None for key in keys)) for (side, position), keys in zip(sides, held)}
    return Catalog([*catalog.tables, table], catalog.name, catalog.identities, catalog.starts, catalog.conversions, {**catalog.parents, **parents}, catalog.restated, catalog.held, catalog.said)


def adds_currencies(catalog: Catalog, figure: tuple[tuple[str, int], str, Col | None]) -> bool:
    """Whether what a tab's rows come to for each thing their column names, a figure of closed.rolled_called, puts two
    currencies' amounts together: the rows that name one thing hold two codes (TableIndex.currency_column). How many they are
    never does, nor a figure that states its currency or is no money (TableIndex.stated_currency). "Which product brings in
    the most money?" was read beside a table of what each product took in dollars, rupees and euros added up."""
    key, option, column = figure
    table = catalog.table(key[0])
    index = index_of(table)
    if option == ROLLED_ROWS or index.currency_column is None or column is not None and index.stated_currency(column) is not None:
        return False
    named, codes = catalog.parents[key][2], table.folds[index.currency_column]
    held: dict[int, str] = {}
    return any(held.setdefault(line, code) != code for at, (line, code) in enumerate(zip(named, codes)) if line is not None and code and table.data_mask >> at & 1)


def _come_to(catalog: Catalog, asked: Rolled) -> dict[int, float]:
    """{a line of the tab that is named: what its own rows come to}: 0 for one no counted row names; none for a line that is no
    record, or names nothing under its key."""
    child, (parent_id, named, lines) = catalog.table(asked.table), catalog.parents[(asked.table, asked.key)]
    parent, index = catalog.table(parent_id), index_of(child)
    kept = child.data_mask
    for condition in asked.where:
        kept &= index.mask(condition)
    figures = None if asked.measure is None else index.worked_array(asked.measure)
    totals = {at: Decimal(0) for at, line in enumerate(parent.lines) if line.role == RECORD and parent.folds[named][at] is not None}
    for j, line in enumerate(lines):
        if line in totals and kept >> j & 1 and (figures is None or not np.isnan(figures[j])):
            totals[line] += 1 if figures is None else Decimal(repr(float(figures[j])))
    return {at: float(round(total, PLACES)) for at, total in totals.items()}


def _column(catalog: Catalog, asked: Rolled) -> Column:
    """The column ``asked`` makes, named by what it holds."""
    of = catalog.table(asked.table).columns[asked.measure.position] if isinstance(asked.measure, Col) else None
    name, told = rolled_words(catalog, asked.table, asked.key, asked.measure, asked.where, asked.other == GATHERED and catalog.table(GATHERED).columns[0].col > 0 and catalog.table(asked.table).is_date_column(asked.key))
    return Column(-1, -1, "", name, path=(name,), role="measure", kind=V_NUMBER, of=(catalog.parents[(asked.table, asked.key)][1],), rolled=told, rows_of=asked.table,
                  adds_up=tuple((held.table, held.position) for held in measure_columns(asked.measure)) if asked.measure is not None else (),
                  unit=of.unit if of is not None else "", format_kind=of.format_kind if of is not None else "general")


def _held_already(table: CatalogTable, figures: dict[int, float]) -> bool:
    """Whether a column of the sheet's own holds just these figures: the total its person keeps beside the budget."""
    return any(all(number is not None and abs(number - figure) < 10 ** -PLACES for at, figure in figures.items() for number in (table.numbers[position][at],))
               for position in index_of(table).number_columns)


def rolled(catalog: Catalog, asked: Sequence[Rolled], needed: Gathered | None = None) -> Catalog:
    """The catalog with each column ``asked`` on the tab whose rows are named, or on the table ``needed`` of its question,
    gathered from several tabs, which stands alone: no row of a tab reads it by a key. Itself where every one of them
    stands there already; a table that gains nothing is the same table, and the workbook's own catalog is never changed."""
    own, catalog = catalog, gathered(catalog, needed) if needed is not None else catalog
    grown: dict[str, CatalogTable] = {}
    gained: dict[str, list[tuple[Column, dict[int, Cell]]]] = {}
    for one in asked:
        figures = _come_to(catalog, one)
        if figures and not _held_already(catalog.table(one.other), figures):
            gained.setdefault(one.other, []).append((_column(catalog, one), {at: Cell(-1, -1, figure, V_NUMBER, figure) for at, figure in figures.items()}))
    for table_id, columns in gained.items():
        table = catalog.table(table_id)
        copy = CatalogTable(table.id, own_copy(table.table), table.kind, table.adds_twice, table.knowledgebase, read=table, layout=table.layout)
        for column, cells in columns:
            column.position = len(copy.table.columns)
            column.filled, held = place(copy, column.position, cells)
            column.distinct = len(held)
            copy.table.columns.append(column)
        grown[table_id] = CatalogTable(table.id, copy.table, table.kind, table.adds_twice, table.knowledgebase, read=copy, layout=table.layout)
    if not grown:
        return own
    for child_id, key in dict.fromkeys((one.table, one.key) for one in asked if one.other in grown and one.other != GATHERED):
        table = grown.get(child_id) or catalog.table(child_id)
        stay = {column for one in asked for column in one.lines}
        brought = [column.position for column in brought_figures(catalog, (child_id, key)) if column not in stay]
        if brought:
            copy = own_copy(table.table)
            for line in (*copy.lines, *copy.printed):
                for position in brought:
                    line.cells.pop(position, None)
            copy.columns = [replace(column, filled=0, distinct=0) if column.position in brought else column for column in copy.columns]
            grown[child_id] = left = CatalogTable(table.id, copy, table.kind, table.adds_twice, table.knowledgebase, read=table, layout=table.layout)
            for position in brought:
                left.unread[position] = table.written[position]
                for held in (left.texts, left.written, left.folds, left.numbers, left.days):
                    held[position] = [None] * len(left.lines)
    return Catalog([grown.get(table.id, table) for table in catalog.tables if table.id != GATHERED or GATHERED in grown], catalog.name, catalog.identities, catalog.starts, catalog.conversions,
                   own.parents, catalog.restated, catalog.held, catalog.said)


__all__ = ["GATHERED", "gathered", "rolled"]
