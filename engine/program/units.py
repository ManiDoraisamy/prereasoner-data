"""A figure worked out of two units of magnitude is worked out in full.

"What is Norway's GDP per person in dollars" over "GDP (billion USD)" 485.5 and "Population (millions)" 5.5 was 88.27, and
the cost of policing for each resident, thousands of dollars over residents, 0.34 for 339.76 (made-up sheets and the
generated sweep, 2026-12-25). What unit a column's figures stand in is read once at the workbook's loading, as its header,
its table's title or a like column's header says (closed.scale_record, closed.unit_record; CatalogTable.scale_of). The
rules read the program alone, after its list is made and before it runs, as naming.with_names does: no reading, score or
place changes by them."""
from __future__ import annotations

from dataclasses import fields, is_dataclass, replace

from engine.program.catalog import Catalog
from engine.program.language import (AVG, COUNT, MAX, MEDIAN, MIN, MINUS, OVER, PLUS, SUM, TIMES, Across, Agg, Breakdown, Calc, Check, Col, CompareColumns, CompareEach, CompareFigure, CompareTogether, PercentOf,
                                     Program, Rank, RowArithmetic, Show, Size, Stated, answer_type_of, measure_columns, part_of_itself, weighted_average)
from engine.program.index import index_of
from engine.program.names import A_PERCENT, DEVIATION, ENTITY_LINE, ENTITY_PEER, HIGHEST, NUMBER_AGGREGATES, PERCENTILE, RATIO, VERSUS
from engine.program.semantics import fold
from engine.sheet.names import F_PERCENT

_OF_ITS_UNIT = frozenset({SUM, AVG, MIN, MAX, MEDIAN})      # what a column's figures come to in their own unit; a count comes to none
_READ_AS_ITS_COLUMN = frozenset({*NUMBER_AGGREGATES, MEDIAN, DEVIATION, PERCENTILE})      # what a column written in percent comes to in percent


def in_full(program: Program, catalog: Catalog) -> Program:
    """The program with each calculation over two columns whose figures stand in two units of magnitude worked out in full
    (Calc.powers, RowArithmetic.powers): a ratio, a difference, a sum, and a price times units counted in thousands; and a
    figure asked in billions or trillions taken from the unit its column is in (Stated.unit), and one rounded to a power
    of ten no smaller than that unit rounded to it as the column writes its figures. The program itself where
    every table writes its figures in full, and for what stands in one unit: a ratio of two columns in millions, "the
    average revenue of a branch" in the sheet's thousands, a column's average weighted by another. Two figures of two units
    held against each other are held by what the one less the other comes to in full (_by_difference)."""
    return _worked(_by_difference(program, catalog), catalog) if _writes_units(catalog) else program


def _by_difference(node, catalog: Catalog):
    """The program with each comparison of two figures that stand in two units as one of their difference and 0, which is
    worked out in full: "which companies have revenue above their costs" of "Revenue ($m)" and "Costs ($k)" is whether the
    one less the other is above 0, and "which is larger in total, revenue or costs" the name of the one it then is. Held
    as written, costs of 900 stood above a revenue of 1.2 (the outside review, 2026-12-26); left out of the list, no
    answer was there to choose."""
    if isinstance(node, tuple):
        out = tuple(_by_difference(held, catalog) for held in node)
        return node if all(new is old for new, old in zip(out, node)) else out
    if not is_dataclass(node):
        return node
    if isinstance(node, CompareColumns) and node.factor is None and _two_units(node, catalog):
        return CompareFigure(RowArithmetic(node.column, MINUS, node.other), node.op, 0.0)
    if isinstance(node, CompareTogether) and node.other is not None and node.how == SUM and _two_units(node, catalog) and not _two_units(Across(node.columns), catalog):
        together, other = Across(node.columns), node.other
        return CompareFigure(RowArithmetic(other, MINUS, together) if node.turned else RowArithmetic(together, MINUS, other), node.op, 0.0)
    if isinstance(node, Check) and node.quantifier == VERSUS and node.op is not None and _two_units(node, catalog):
        return Check(VERSUS, Calc(node.left, MINUS, node.right), node.op, 0.0)
    if isinstance(node, Rank) and len(node.peers) == 2 and node == Rank(ENTITY_PEER, node.table, node.direction, node.where, function=node.function, peers=node.peers) and _two_units(node, catalog):
        high, low = node.peers if node.direction == HIGHEST else node.peers[::-1]
        names = tuple(catalog.table(node.table).columns[position].name for position in (high, low))
        if fold(names[0]) != fold(names[1]):
            totals = [Agg(SUM, Col(node.table, position), node.table, node.where) for position in node.peers]
            return Check(VERSUS, Calc(totals[0], MINUS, totals[1]), None, 0.0, said=names)
    changed = {held.name: new for held in fields(node) if (new := _by_difference(old := getattr(node, held.name), catalog)) is not old}
    return replace(node, **changed) if changed else node


def _two_units(node, catalog: Catalog) -> bool:
    """Whether what a comparison or a ranking of columns holds against each other stands in more units than one."""
    sides = ((node.column, node.other) if isinstance(node, CompareColumns) and not node.texts and node.dated is None
             else (node.left, node.right) if isinstance(node, Check) and node.right is not None and node.quantifier == VERSUS
             else (*node.columns, *((node.other,) if node.other is not None else ())) if isinstance(node, CompareTogether)
             else node.columns if isinstance(node, (CompareEach, Across))     # one limit over columns of several units is none; nor is their total: 18.3 and 17 billion and 625 million are no 660.3
             else tuple(Col(node.table, position) for position in node.peers) if isinstance(node, Rank) and node.entity == ENTITY_PEER and node.function != COUNT else ())
    units = [_unit(side, catalog) for side in sides]
    return bool(sides) and None not in units and len(set(units)) > 1


def holds_two_units(node, catalog: Catalog) -> bool:
    """Whether a program, once worked out in full (in_full), still holds a figure of one unit against a figure of another as
    they are written: 1.2 of "Revenue ($bn)" is not below 130 of "Net income ($m)". No such comparison is listed."""
    if isinstance(node, tuple):
        return any(holds_two_units(held, catalog) for held in node)
    if not is_dataclass(node) or not _writes_units(catalog):
        return False
    if _two_units(node, catalog):
        return True
    if isinstance(node, Breakdown) and node.by_column:     # a figure of each column, under its own name, but no limit they share
        return bool(node.bounds) and len({_unit(column, catalog) for column in measure_columns(node.measure)}) > 1 or holds_two_units(node.where, catalog)
    return any(holds_two_units(getattr(node, held.name), catalog) for held in fields(node))


def _writes_units(catalog: Catalog) -> bool:
    return any(table.scale or table.units for table in catalog.tables)


def _worked(node, catalog: Catalog):
    if isinstance(node, tuple):
        out = tuple(_worked(held, catalog) for held in node)
        return node if all(new is old for new, old in zip(out, node)) else out
    if not is_dataclass(node) or isinstance(node, Calc) and weighted_average(node) is not None:
        return node
    changed = {held.name: new for held in fields(node) if (new := _worked(old := getattr(node, held.name), catalog)) is not old}
    node = replace(node, **changed) if changed else node
    if isinstance(node, (Calc, RowArithmetic)) and not any(node.powers):
        left, right = _unit(node.left, catalog), _unit(node.right, catalog)
        powers = (0, 0) if left is None or right is None else _powers(node, left, right, catalog)
        return replace(node, powers=powers) if any(powers) else node
    if isinstance(node, Stated) and node.power and not node.unit and (unit := _unit(node.figure, catalog)):
        return replace(node, unit=unit)
    if isinstance(node, Stated) and not node.power and node.per is None and node.time is None and node.places is not None and 0 < (_unit(node.figure, catalog) or 0) <= -node.places:
        return replace(node, places=node.places + _unit(node.figure, catalog))     # "to the nearest thousand" of 1,120 thousand is 1,120 thousand, not 1,000 (round 4, 2026-12-27)
    return node


def _powers(node, left: int, right: int, catalog: Catalog) -> tuple[int, int]:
    """What brings each side to full. Of a ratio one side alone, by how much the units differ. A product stands in neither
    side's unit; it is worked out only where each column's own unit is known (CatalogTable.units): under one unit for the
    whole table a price or a count is seldom written in it."""
    if node.op == OVER:
        return max(left - right, 0), max(right - left, 0)
    if node.op == TIMES:
        return (left + right, 0) if _own_product(node, catalog) else (0, 0)
    return (left, right) if left != right else (0, 0)


def _own_product(node, catalog: Catalog) -> bool:
    """Whether a line's product is of two columns that were each asked their own unit."""
    def asked(column: Col) -> bool:
        table_id, position = catalog.identities.get((column.table, column.position), (column.table, column.position))
        return position in catalog.table(table_id).units
    return isinstance(node, RowArithmetic) and node.op == TIMES and all(isinstance(side, Col) and asked(side) for side in (node.left, node.right))


def _unit(figure, catalog: Catalog) -> int | None:
    """The power of ten a figure stands in, 0 in full; None where it has no unit of its own."""
    if isinstance(figure, Col):
        return catalog.unit_of(figure)
    if isinstance(figure, (Size, PercentOf)):
        return _unit(figure.measure, catalog)
    if isinstance(figure, Agg):
        return _unit(figure.measure, catalog) if figure.function in _OF_ITS_UNIT else None
    if isinstance(figure, Show):
        return _unit(figure.shown[0], catalog) if len(figure.shown) == 1 and not figure.listing else None
    if isinstance(figure, (Calc, RowArithmetic)) and figure.op != OVER and (any(figure.powers) or _own_product(figure, catalog)):
        return 0
    if isinstance(figure, Across) or isinstance(figure, (Calc, RowArithmetic)) and figure.op in (PLUS, MINUS):
        units = {_unit(held, catalog) for held in (figure.columns if isinstance(figure, Across) else (figure.left, figure.right))}
        return units.pop() if len(units) == 1 else None
    return None


__all__ = ["holds_two_units", "in_full"]


def read_in_percent(program: Program, catalog: Catalog, asked: bool) -> bool:
    """Whether a one-number program's figure is a share a person reads in percent: one figure over another where the
    question asks for a percentage (``asked``), a figure of a column of shares then ("0.1234"), or one of a column whose
    cells are written in percent; so is that figure of each group, and what one such figure comes to with another added or
    taken away: "by how much does South's growth exceed North's" was 0.075 for 7.5% (the outside review, 2026-12-26)."""
    if isinstance(program, Rank) and program.place is not None:     # a place is none
        return False
    measure = getattr(program, "measure", None)
    if part_of_itself(measure):           # a margin, a change, a discount: a percentage by what it is
        return True
    if getattr(measure, "held", None) is not None and program.function == RATIO:     # a column's figure over several lines together, as the column writes it
        return asked or index_of(catalog.table(measure.held.table)).shows_percent(measure)
    if answer_type_of(program, catalog.column_kind) == A_PERCENT:
        return asked
    if isinstance(program, Calc) and program.op in (PLUS, MINUS):
        return all(isinstance(side, (Show, Agg)) and read_in_percent(side, catalog, False) for side in (program.left, program.right))
    if isinstance(program, Show):
        return len(program.shown) == 1 and not program.listing and _of_percents(program.shown[0], catalog, asked)
    if not isinstance(program, (Agg, Breakdown, Rank)) or getattr(program, "also", None):
        return False
    if isinstance(program, Rank) and program.peers:
        return program.function in _READ_AS_ITS_COLUMN and all(_of_percents(Col(program.table, position), catalog, asked) for position in program.peers)
    return (program.function in _READ_AS_ITS_COLUMN or isinstance(program, Rank) and program.entity == ENTITY_LINE) and _of_percents(program.measure, catalog, asked)


def _of_percents(figure, catalog: Catalog, asked: bool) -> bool:
    """Whether a figure is one of a column written in percent, or what several such figures come to together ("one store's
    growth less its margin" was 0.445 for 44.5%, 2026-12-26); of a column of shares too, where a percentage is asked for."""
    if isinstance(figure, Size):
        return _of_percents(figure.measure, catalog, asked)
    if isinstance(figure, Across) or isinstance(figure, RowArithmetic) and figure.op in (PLUS, MINUS):
        return all(_of_percents(held, catalog, False) for held in (figure.columns if isinstance(figure, Across) else (figure.left, figure.right)))
    if not isinstance(figure, Col) or figure.position < 0:
        return False
    table = catalog.table(figure.table)
    return table.columns[figure.position].format_kind == F_PERCENT or asked and index_of(table).share_scale(figure.position) == 1
