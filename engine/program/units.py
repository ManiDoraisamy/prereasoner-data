"""A figure worked out of two units of magnitude is worked out in full.

"What is Norway's GDP per person in dollars" over "GDP (billion USD)" 485.5 and "Population (millions)" 5.5 was 88.27, and
the cost of policing for each resident, thousands of dollars over residents, 0.34 for 339.76 (made-up sheets and the
generated sweep, 2026-12-25). What unit a column's figures stand in is read once at the workbook's loading, as its header,
its table's title or a like column's header says (closed.scale_record, closed.unit_record; CatalogTable.scale_of). The
rules read the program alone, after its list is made and before it runs, as naming.with_names does: no reading, score or
place changes by them."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import fields, is_dataclass, replace

from engine.program.catalog import Catalog
from engine.program.language import DateOf, DaysBetween, LineAmount, LineOrder, Words, YearsBetween, change_sides, day_spread, group_average, group_gap, is_a_share, one_over_another, total_share
from engine.program.language import (held_by, AVG, COUNT, MAX, MEDIAN, MIN, MINUS, OVER, PLUS, SUM, TIMES, Across, Agg, AverageAcross, Breakdown, Calc, Check, Col, CompareColumns, CompareEach, CompareFigure, PercentOf,
                                     Program, Rank, RowArithmetic, Show, Size, Stated, answer_type_of, measure_columns, part_of_itself, weighted_average)
from engine.program.index import index_of
from engine.program.names import COLUMN_COUNT, CORRELATION, COUNT_DISTINCT, GROUP_CALC, LONGEST_RUN
from engine.program.names import A_PERCENT, DEVIATION, ENTITY_LINE, ENTITY_PEER, HIGHEST, NUMBER_AGGREGATES, RATIO, PERCENTILE, VERSUS
from engine.program.semantics import fold
from engine.sheet.names import F_PERCENT

_OF_ITS_UNIT = frozenset({SUM, AVG, MIN, MAX, MEDIAN})      # what a column's figures come to in their own unit; a count comes to none
_READ_AS_ITS_COLUMN = frozenset({*NUMBER_AGGREGATES, MEDIAN, DEVIATION, PERCENTILE})      # what a column written in percent comes to in percent


def in_full(program: Program, catalog: Catalog) -> Program:
    """The program with each calculation over two columns whose figures stand in two units of magnitude worked out in full
    (Calc.powers, RowArithmetic.powers): a ratio, a difference, a sum, and a price times units counted in thousands; and a
    figure asked in a size ("in crore") taken from the unit its column is in (Stated.unit, Rank.written), and one rounded to a power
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
        return CompareFigure(RowArithmetic(node.column, MINUS, node.other, both=True), node.op, 0.0)     # a cell is held against another only where both are filled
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
    sides = ((node.column, node.other) if isinstance(node, CompareColumns) and node.of is None
             else (node.left, node.right) if isinstance(node, Check) and node.right is not None and node.quantifier == VERSUS
             else node.columns if isinstance(node, (CompareEach, Across, AverageAcross))     # one limit over columns of several units is none; nor is their total, or their average: 18.3 and 17 billion and 625 million are no 660.3
             else tuple(Col(node.table, position) for position in node.peers) if isinstance(node, Rank) and node.entity == ENTITY_PEER and node.function != COUNT else ())
    units = [power_of(side, catalog) for side in sides]
    return bool(sides) and None not in units and len(set(units)) > 1


def holds_two_units(node, catalog: Catalog) -> bool:
    """Whether a program, once worked out in full (in_full), still holds a figure of one unit against a figure of another as
    they are written: 1.2 of "Revenue ($bn)" is not below 130 of "Net income ($m)"; or a figure told in a size whose own
    unit nothing tells, a price times pieces under one unit for the whole table. No such program is listed."""
    if isinstance(node, tuple):
        return any(holds_two_units(held, catalog) for held in node)
    if not is_dataclass(node) or not _writes_units(catalog):
        return False
    if _two_units(node, catalog):
        return True
    if getattr(node, "power", 0) and (_stands_in(node.figure, catalog) if isinstance(node, Stated) else _listed_in(node, catalog)) is None:     # nothing tells what unit it is of: no size of it can be told
        return True
    if isinstance(node, Breakdown) and node.by_column:     # a figure of each column, under its own name, but no limit they share
        return bool(node.bounds) and len({power_of(column, catalog) for column in measure_columns(node.measure)}) > 1 or holds_two_units(node.where, catalog)
    return any(holds_two_units(getattr(node, held.name), catalog) for held in fields(node))


def _writes_units(catalog: Catalog) -> bool:
    return any(table.scale or table.units for table in catalog.tables)


def _worked(node, catalog: Catalog):
    if isinstance(node, tuple):
        out = tuple(_worked(held, catalog) for held in node)
        return node if all(new is old for new, old in zip(out, node)) else out
    if not is_dataclass(node) or isinstance(node, Calc) and weighted_average(node) is not None or held_by(node) is not None:     # a column's own figures say how they are worked out, and its unit is theirs
        return node
    changed = {held.name: new for held in fields(node) if (new := _worked(old := getattr(node, held.name), catalog)) is not old}
    node = replace(node, **changed) if changed else node
    if isinstance(node, (Calc, RowArithmetic)) and not any(node.powers):
        left, right = power_of(node.left, catalog), power_of(node.right, catalog)
        powers = (0, 0) if left is None or right is None else _powers(node, left, right, catalog)
        return replace(node, powers=powers) if any(powers) else node
    if isinstance(node, Stated) and node.power and not node.unit and (unit := _stands_in(node.figure, catalog)):
        return replace(node, unit=unit)
    if isinstance(node, (Rank, Breakdown)) and node.power and not node.written and (unit := _listed_in(node, catalog)):
        return replace(node, written=unit)
    if isinstance(node, Stated) and not node.power and node.per is None and node.time is None and node.places is not None and 0 < (unit := power_of(node.figure, catalog) or 0) <= -node.places:
        return replace(node, places=node.places + unit)     # "to the nearest thousand" of 1,120 thousand is 1,120 thousand, not 1,000 (round 4, 2026-12-27)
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


def power_of(figure, catalog: Catalog) -> int | None:
    """The power of ten a figure stands in, 0 in full; None where it has no unit of its own."""
    if isinstance(figure, Col):
        return catalog.unit_of(figure)
    if held_by(figure) is not None:
        return power_of(held_by(figure), catalog)
    if isinstance(figure, (Size, PercentOf)):
        return power_of(figure.measure, catalog)
    if isinstance(figure, Agg):
        return power_of(figure.measure, catalog) if figure.function in _OF_ITS_UNIT or held_by(figure.measure) is not None else None
    if isinstance(figure, Show):
        return power_of(figure.shown[0], catalog) if len(figure.shown) == 1 and not figure.listing else None
    if isinstance(figure, (Calc, RowArithmetic)) and figure.op != OVER and (any(figure.powers) or _own_product(figure, catalog)):
        return 0
    if isinstance(figure, (Across, AverageAcross)) or isinstance(figure, (Calc, RowArithmetic)) and figure.op in (PLUS, MINUS):
        units = {power_of(held, catalog) for held in (figure.columns if isinstance(figure, (Across, AverageAcross)) else (figure.left, figure.right))}
        return units.pop() if len(units) == 1 else None
    return None


def _says(function: str | None, measure, catalog: Catalog) -> int:
    """How much a size a question names ("in thousands") says of a figure: 3 of an amount, 2 of one figure over another,
    1 of how many there are and of a number that may only say which one (a code, a year neither added nor averaged), 0 of
    what no size is said of: a share, a percentage, a time, a day, a run of lines, how far two columns go together."""
    if function in (COUNT, COUNT_DISTINCT):
        return 1
    if function in (CORRELATION, LONGEST_RUN, COLUMN_COUNT):
        return 0
    if function == GROUP_CALC:
        return 0 if measure.divides else min(_says(figure.function, figure.measure, catalog) for figure in measure.figures)
    if held_by(measure) is not None:     # a rate a column holds: that column's own figure
        return _says(MAX, held_by(measure), catalog)
    if isinstance(measure, (DateOf, DaysBetween, LineOrder, Words, YearsBetween)) or is_a_share(measure) or _of_percents(measure, catalog, False) or catalog.measure_times(measure) is not None:
        return 0
    if isinstance(measure, Size):
        return _says(function, measure.measure, catalog)
    if isinstance(measure, Col):
        index = index_of(catalog.table(measure.table))
        which = measure.position in index.table.codes or measure.position in index.year_columns and function not in (SUM, AVG)
        return 0 if catalog.unit_of(measure) is None else 1 if which else 3
    return 2 if one_over_another(measure) else 3


def _figures_said(program: Program, catalog: Catalog) -> tuple[int, ...]:
    """The same of each figure a program gives: a breakdown's Breakdown.figures, one of any other."""
    if isinstance(program, Breakdown) and program.by_column:     # a row a column: said of a figure where it is said of every column's
        return tuple(min(_says(function, column, catalog) for column in program.measure.columns) for function, _measure in program.figures)
    if isinstance(program, Breakdown):
        return tuple(_says(function, measure, catalog) for function, measure in program.figures)
    if isinstance(program, Rank):
        if program.place is not None or program.blanks or isinstance(program.measure, LineOrder):
            return (0,)
        if program.peers:
            return (1 if program.mark is not None else min(_says(MAX, Col(program.table, position), catalog) for position in program.peers),)
        return (_says(program.function, program.measure, catalog),)
    if isinstance(program, Show):
        return (_says(MAX, program.shown[0], catalog) if len(program.shown) == 1 and not program.listing else 0,)
    if isinstance(program, Agg):
        return (_says(program.function, program.measure, catalog),)
    return (_calc_said(program, catalog) if isinstance(program, Calc) else 0,)


def _calc_said(calc: Calc, catalog: Catalog) -> int:
    """The same of a calculation of two numbers: what a size says of both, added or taken from each other; nothing of a
    change, a share, the time between two days, one figure over the same of other lines, or a count over a count."""
    if change_sides(calc) is not None or day_spread(calc) or total_share(calc) is not None:
        return 0
    if (weighted := weighted_average(calc)) is not None:
        return _says(AVG, weighted[0], catalog)
    if (gap := group_gap(calc)) is not None:
        return _says(gap.function, gap.measure, catalog) if calc.op == MINUS else 0
    left, right = (_figures_said(side, catalog)[0] for side in (calc.left, calc.right))
    if group_average(calc) is not None:
        return left
    if calc.op != OVER or not left or not right:
        return min(left, right)
    one, other = ((side.function, side.measure) if isinstance(side, Agg) else side.shown if isinstance(side, Show) else side for side in (calc.left, calc.right))
    return 0 if one == other or left == right == 1 else 2


def sized_figures(program: Program, catalog: Catalog) -> tuple[bool, ...]:
    """Which of a program's figures a size the question names is said of, in their order: those it says most of (_says),
    "total revenue and number of orders of each region, in thousands" the revenue alone; none where it says nothing of any."""
    said = _figures_said(program, catalog)
    return tuple(0 < much == max(said) for much in said)


def _one_unit(units) -> int | None:
    held = set(units)
    return held.pop() if len(held) == 1 else None


def _measured_in(measure, catalog: Catalog) -> int | None:
    """The power of ten a measure a size is said of stands in, as power_of says it; 0 of whatever is worked out of figures
    in full, and of one figure over another of its own unit or brought to it (powers); None where nothing tells."""
    if (unit := power_of(measure, catalog)) is not None:
        return unit
    if all(catalog.unit_of(column) == 0 for column in measure_columns(measure)):
        return 0
    if isinstance(measure, Size):
        return _measured_in(measure.measure, catalog)
    if one_over_another(measure) and (any(measure.powers) or _one_unit(_measured_in(side, catalog) for side in (measure.left, measure.right)) is not None):
        return 0
    return None


def _unit_of(function: str | None, measure, catalog: Catalog) -> int | None:
    """The same of an aggregate of a measure: a count is in full, one of lines in a row too."""
    if function in (COUNT, COUNT_DISTINCT, LONGEST_RUN):
        return 0
    if function == GROUP_CALC:
        return 0 if any(measure.calc.powers) else _one_unit(_unit_of(figure.function, figure.measure, catalog) for figure in measure.figures)
    return _measured_in(measure, catalog)


def _stands_in(figure: Program, catalog: Catalog) -> int | None:
    """The same of a program of one number."""
    if isinstance(figure, Agg):
        return _unit_of(figure.function, figure.measure, catalog)
    if isinstance(figure, Show):
        return power_of(figure, catalog)
    if any(figure.powers):     # worked out in full
        return 0
    if (weighted := weighted_average(figure)) is not None:
        return power_of(weighted[0], catalog)
    if (gap := group_gap(figure)) is not None:
        return _unit_of(gap.function, gap.measure, catalog)
    left, right = _stands_in(figure.left, catalog), _stands_in(figure.right, catalog)
    if figure.op == OVER and isinstance(figure.right, Agg) and figure.right.function in (COUNT, COUNT_DISTINCT):     # so much for each of so many ("average exports per state, in crore")
        return left
    return None if left is None or left != right else 0 if figure.op == OVER else left


def _listed_in(program: "Rank | Breakdown", catalog: Catalog) -> int | None:
    """The one unit those of a list's figures stand in that a size is said of (sized_figures); None where nothing tells it, or they
    stand in several."""
    said = sized_figures(program, catalog)
    if isinstance(program, Rank) and program.peers:
        return 0 if program.mark is not None else _one_unit(power_of(Col(program.table, position), catalog) for position in program.peers)
    if isinstance(program, Rank):
        return _unit_of(program.function, program.measure, catalog)
    columns = program.measure.columns if program.by_column else None
    return _one_unit(_unit_of(function, held, catalog) for one, (function, measure) in zip(said, program.figures) if one for held in (columns or (measure,)))


__all__ = ["holds_two_units", "in_full", "is_an_amount", "power_of", "sized_figures"]


def is_an_amount(program: Program, catalog: Catalog, amounts: Collection[Col]) -> bool:
    """Whether a program answers with one amount of money in full, its currency then written beside it: ``amounts`` are the
    columns that hold some. A total, an average, what is left of a budget, the second highest rent; no count, no share, no
    name, no amount for each of a thousand people, and none told in millions or of a column that is."""
    figure = program.figure if isinstance(program, Stated) else program
    if isinstance(program, Stated) and (program.power or program.per is not None or program.time is not None) or _amounts_in(figure, amounts) != 1:
        return False
    return (power_of(figure.measure, catalog) if isinstance(figure, Rank) else _stands_in(figure, catalog)) == 0


def _amounts_in(figure, amounts: Collection[Col]) -> int | None:
    """How many times over the one number of a program, or a measure of its lines, is an amount of money: once of an amount,
    of its total or its average, of a price times a number; not at all of a count, a share, a time, an amount over an amount,
    a name or a list; None where two that differ are added."""
    if isinstance(figure, Col):
        return int(figure in amounts)
    if held_by(figure) is not None:
        return _amounts_in(held_by(figure), amounts)
    if isinstance(figure, (Size, PercentOf)):
        return _amounts_in(figure.measure, amounts)
    if isinstance(figure, LineAmount):
        return _amounts_in(figure.price, amounts)
    if isinstance(figure, (Across, AverageAcross)):
        return _one_unit(_amounts_in(column, amounts) for column in figure.columns)
    if isinstance(figure, (Calc, RowArithmetic)):
        left, right = _amounts_in(figure.left, amounts), _amounts_in(figure.right, amounts)
        if left is None or right is None:
            return None
        return left + right if figure.op == TIMES else left - right if figure.op == OVER else left if left == right else None
    if isinstance(figure, Show):
        return _amounts_in(figure.shown[0], amounts) if len(figure.shown) == 1 and not figure.listing else 0
    if isinstance(figure, Agg):
        return 0 if figure.function in (COUNT, COUNT_DISTINCT, CORRELATION, LONGEST_RUN, COLUMN_COUNT) else _amounts_in(figure.measure, amounts)
    return _amounts_in(figure.measure, amounts) if isinstance(figure, Rank) and figure.values and not figure.power else 0     # the column's own number at a place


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
    if (held := held_by(measure)) is not None and program.function == RATIO:     # a column's figure over several lines together, as the column writes it
        return asked or index_of(catalog.table(held.table)).shows_percent(measure)
    if answer_type_of(program, catalog.column_kind) == A_PERCENT or isinstance(program, (Agg, Breakdown)) and program.function == RATIO or isinstance(program, Rank) and program.function == RATIO and program.figure:
        return asked        # one total over another is asked as a percentage or as a number (scoring.read_names)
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
    if isinstance(figure, (Across, AverageAcross)) or isinstance(figure, RowArithmetic) and figure.op in (PLUS, MINUS):
        return all(_of_percents(held, catalog, False) for held in (figure.columns if isinstance(figure, (Across, AverageAcross)) else (figure.left, figure.right)))
    if not isinstance(figure, Col) or figure.position < 0:
        return False
    table = catalog.table(figure.table)
    return table.columns[figure.position].format_kind == F_PERCENT or asked and index_of(table).share_scale(figure.position) == 1
