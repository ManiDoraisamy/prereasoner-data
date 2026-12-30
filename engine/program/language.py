"""The program language: show, agg, rank and calc over a compiled sheet, with size and row arithmetic in the measure.

Each form is a typed, immutable dataclass over the SheetModel's tables and columns. Same slots, same program: every meaning (signs, blanks, printed lines, partial match, periods, ties) is fixed in semantics.py and lowering.py, none
is a choice a program makes. coordinates() names what a program fills, one coordinate per slot; the additive score in scoring.py reads only those names.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, timedelta
from typing import Callable, Iterable, Mapping, Sequence, TypeAlias

from engine.numeric import hundredth
from engine.program.names import (MIN, MAX, CELL_AGGREGATES, ORDER_ENDS, SUM, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, AFTER, ANY, BEFORE, BETWEEN, BREAKDOWN, CHECK, CHECK_OPS, COMPARE_OPS, EQ, GT, LT, EVERY, EVERY_COLUMN, IS, NO, QUANTIFIERS, SAID_ABOVE, SAID_BELOW, SAME, SLOT_NEIGHBOUR, SLOT_ORDER, SLOT_QUANTIFIER, SLOT_SAID, VERSUS, FIRST, LAST, LOWEST, AGG, AGGREGATES, ANCHORS, ANYWHERE, BY_SIZE, CALC, CALC_OPS, COUNT, COUNT_DISTINCT, LONGEST_RUN, RUN, DIRECTIONS, EACH_BY_SIZE, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, HIGHEST,
                                  MINUS, NE, NUMBER_AGGREGATES, SERIES_AGGREGATES, OVER, PLUS, RANK, RANK_ENTITIES, ROW_OPS, SHOW, SLOT_AGGREGATE, SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_LEFT, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_KEY, SLOT_LINE,
                                  SLOT_LISTING, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SECTION, SLOT_SHOWN, SLOT_SIZE, SLOT_TABLE, SLOT_VALUE, STATED_BY_SIZE, GRAINS, BREAKDOWN_GRAINS, PERCENT_OP, coordinate, SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_TIE, TIES)
from engine.program.names import (AVG, EITHER_OR, GE, GRAIN_WEEKDAY, KEPT, KEPT_AVERAGE, KEPT_OVERALL, KEPT_OWN, KEPT_REPEATED, KEPT_SINGLE, KEPT_STATED, LE, LENGTH_CHARACTERS, LENGTH_WORDS, MEDIAN, PLACE_HELD, SLOT_BANDS, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE)
from engine.program.names import CELL_DAYS, CELL_MOMENTS, CELL_TEXTS, SLOT_AMONG, SLOT_CELLS, SLOT_SAYS, SLOT_SHARED, WORKED_APART, WORKED_IN_HUNDREDTHS, WORKED_OF_BOTH
from engine.program.names import SLOT_DIFFERENT
from engine.program.names import DAY_SAID, SLOT_DAY_PART
from engine.program.names import CHANGE_SHARE, EXTENT_DAYS, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS, SLOT_PER
from engine.program.names import CORRELATION, PERCENTILE, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import SLOT_TAKEN
from engine.program.names import ACROSS_OP
from engine.program.names import BELOW_ZERO, SLOT_BOUNDS
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT, TIMES
from engine.program.names import GRAIN_HOUR, HOURS_BEFORE, HOURS_FROM, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
from engine.program.names import BOTH_AND, BOTH_WITHOUT, SLOT_BOTH
from engine.program.names import SLOT_MULTIPLE
from engine.program.names import SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.names import APART_FIGURE, APART_LINES, APART_ROWS, SLOT_APART
from engine.program.names import GAP_DIFFERENCE, GAP_RATIO, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import COLUMN_COUNT, SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET, SLOT_SORTED
from engine.program.names import DEVIATION, SLOT_ASKED_UNIT, SLOT_HELD_UNIT, SLOT_IN_UNIT
from engine.program.names import KIND_SLOTS, SLOT_ORDERED, SLOT_SEVERAL_KEPT, SLOT_SPLIT, slot_of
from engine.program.names import LIMIT_ANY, LIMIT_EVERY, LIMIT_FEWER, LIMIT_HALF, LIMIT_JUST, LIMIT_LEAST, LIMIT_MORE, LIMIT_MOST, LIMIT_NONE, SLOT_LIMIT, SLOT_LIMITED
from engine.program.names import SEVERAL_EACH, SEVERAL_ENDS, SEVERAL_FIGURES, SLOT_OF_SEVERAL, SLOT_SEVERAL
from engine.program.names import PAIR_OPS, SLOT_PAIR
from engine.program.names import OWN_FIRST, OWN_LAST, SLOT_ABSENT, SLOT_OWN_DAY
from engine.program.names import AMOUNT_GROSS, AMOUNT_LESS, AMOUNT_PLUS, AMOUNT_PROFIT, AMOUNT_SHARE, LINE_AMOUNTS, SLOT_LINE_AMOUNT
from engine.program.names import RATIO, SLOT_WORKED, WORKED_AVERAGE
from engine.program.names import DAY_UNITS, FIGURE_BELOW, SIZE_BELOW, SLOT_RATE_PER, SLOT_TIME_UNIT, TIME_UNITS
from engine.program.names import ITEMS, SLOT_AS_WORDS, AS_WORD, WORDS_AT
from engine.program.names import DAY_GROUPS, GRAIN_RANGES, GRAIN_WEEK, GRAIN_WEEKEND, GRAIN_WIDTH, GRAIN_YEAR, worked_group
from engine.program.names import DAY_PARTS, GROUP_CALC, SLOT_EACH
from engine.program.names import LISTED, SLOT_LISTED
from engine.program.names import KEPT_STANDS, SLOT_STANDS, STANDS_EVERY, STANDS_NAMED
from engine.program.names import ENDS, MARK_WITH, MARK_WITHOUT, OPENS, SLOT_MARKED, STARTS
from engine.program.names import SLOT_STEP, STEP_FALLS, STEP_RISES
from engine.program.names import FIGURES_APART, FIGURES_LINES, FIGURES_ONE, FIGURES_PART, SLOT_FIGURES
from engine.program.semantics import bands_named, fold, is_worded, number_text, stated_ranges
from engine.program.quantities import SPANS, converted, kind_of, moved
from engine.sheet.names import P_DAY, P_MONTH, P_QUARTER, P_RANGE, P_WEEKDAY, P_YEAR, PERIOD_KINDS

SECTION = -1     # the position of a table's section, which behaves as a text column
TOGETHER = "together"


@dataclass(frozen=True, slots=True, order=True)
class Col:
    """A column of a catalog table; position SECTION reads the band above the line."""
    table: str
    position: int

    @property
    def name(self) -> str:
        return f"{self.table}.{self.position}"


# --------------------------------------------------------------------------------------------------------- measures
@dataclass(frozen=True, slots=True)
class RowArithmetic:
    """Two measures of one line under an operator. In + and - a blank side counts 0; in * and / it leaves the line out.
    powers: two figures written in two units of magnitude, worked out in full: each side times ten to its own, (3, 0) of
    billions over millions, (9, 6) of billions less millions (engine/program/units.py).
    both: a side less the other leaves a line out too where either is blank: "which state grew the most from 2010 to
    2020" asks nothing of a state that holds no 2010, whose whole 2020 would be its growth. The formula call reads which
    of the two a question means, where some line holds only one of them (closed.formula_record). How far apart two figures
    are is of the lines that hold both: a player of 9 goals whose assists no cell writes was 9 apart, the widest gap of
    the sheet.
    held: the column of the sheet whose figures one over the other are (TableIndex.quotients): the figure is that column,
    read by its name, and over several lines together the total of the one over the total of the other."""
    left: "Measure"
    op: str
    right: "Measure"
    powers: tuple[int, int] = (0, 0)
    both: bool = False
    held: Col | None = None

    def __post_init__(self):
        if self.op not in ROW_OPS:
            raise ValueError(f"unknown row operator: {self.op}")
        _powers_of_ten(self.powers)
        if self.both and self.op != MINUS:
            raise ValueError("only one side less the other is asked of the lines holding both: a sum counts a blank 0, a product and a ratio leave it out")
        if self.held is not None and self.op != OVER:
            raise ValueError("a column's figures are known only as one figure over another")


@dataclass(frozen=True, slots=True)
class PercentOf:
    """A share of a measure: the measure times a rate read as a percent, over 100 (a 2.9 commission rate on each
    payment's amount). The rate is a number column of the same line; a blank on either side leaves the line out. It
    reads the coordinates of the measure and the rate under its own row operator, PERCENT_OP.

    whole: what a whole is in the rate's own figures, 100, or 1 where its cells are fractions ("10%" holds 0.1): what
    prices of 57 come to after discounts of 10%, 5%, 25% and 50% was 56.87 for 44, each share a hundredth of itself
    (made-up sheets, 2026-12-26)."""
    measure: "Measure"
    rate: Col
    whole: int = 100

    def __post_init__(self):
        if self.whole not in (1, 100):
            raise ValueError("a rate is so many in a hundred, or a fraction of one")


@dataclass(frozen=True, slots=True)
class Size:
    """A measure with its sign dropped, line by line."""
    measure: "Measure"


@dataclass(frozen=True, slots=True)
class DateOf:
    """A date column read as its day: "the latest fix" ranks by it.
    timed: as its moment, the day and the time of day its cell writes (one that writes none, its day's start), to the
    second: read so of a column whose cells write times (CatalogTable.time_columns), where "who made the last call"
    named everyone who called on the last day, and "the last two badges scanned" the last two lines as listed (the
    generated questions over sheets of times, 2026-12-25: 36 of 66 wrong, 19 of them with no warning)."""
    column: Col
    timed: bool = False


@dataclass(frozen=True, slots=True)
class Across:
    """Peer columns of one line added: "total across the months". A blank column counts 0, and a line blank in all of them is not a line. Two or more columns of one table, in sheet order."""
    columns: tuple[Col, ...]

    def __post_init__(self):
        if len(self.columns) < 2 or len({column.table for column in self.columns}) != 1:
            raise ValueError("across adds two or more columns of one table")


@dataclass(frozen=True, slots=True)
class AverageAcross:
    """The average of a line's cells in several of its columns: "who averaged more than 75 over the four tests", "whose
    average is below their goal", "the shop with the best quarterly average". A blank cell is none of them, and a line
    blank in all has no average. Two or more columns of one table, in sheet order. The average of the cells of several
    lines together is an aggregate's own (Agg.cells). Until 2026-12-28 a line had only the sum of its columns: of 50
    questions about a line's average over nine made-up sheets 34 were right, eight of them by a sum that stands as the
    average does where no cell is blank, and "above the class average" left out who missed a test, with no warning."""
    columns: tuple[Col, ...]

    def __post_init__(self):
        if len(self.columns) < 2 or len({column.table for column in self.columns}) != 1:
            raise ValueError("an average across is of two or more columns of one table")


@dataclass(frozen=True, slots=True)
class Words:
    """A text cell's number of words, line by line: its text, spaces cleaned, split at its spaces ("the longest post",
    "the 4 shortest posts" by their words), or a list cell's items ("the article with the most keywords",
    CatalogTable.list_columns). characters: its number of characters instead ("the lengths of the 5 longest
    headlines" are 96, 96, 95 ... characters in DataBench's find set, NYTimes/18; "which name is the longest"), of any
    text column, lists aside (CatalogTable.character_columns). Any text column holds words too, a name's or a title's
    counted once a program measures it (CatalogTable.words), and a list's are its items; a blank cell is no line."""
    column: Col
    characters: bool = False

    @property
    def unit(self) -> str:
        return LENGTH_CHARACTERS if self.characters else LENGTH_WORDS


@dataclass(frozen=True, slots=True)
class LineOrder:
    """Where a line stands in its table, as the sheet lists it: ranked lowest, a rank takes the first lines ("the first
    venue", "the first five books"), highest the last ones. No column holds it, and no answer shows it."""
    table: str


@dataclass(frozen=True, slots=True)
class DaysBetween:
    """A line's days from one of its date columns to another: the day of ``end`` less the day of ``start``, in whole
    days, as a spreadsheet subtracts two dates (=B2-A2). "From A to B" is B less A: below zero on a line whose end
    stands before its start, 0 where both are one day, and a line with no day in either column has none. Two different
    date columns of one table. "What is the average number of days between recorded date and published date" was
    answered 'the average of the cells in talk_id to duration' (the generated sweep, 2026-12-23: none of 6 such
    questions right).
    unit: the time between the two in that unit of time ("how many weeks from order to delivery"), and None their days.
    timed: to the second, each cell read with the time of day it writes (one that writes none, at its day's start), as a
    spreadsheet subtracts two times, (B2-A2)*24 the hours; read so of two columns that write times, where the days alone
    are 0 for every trip of an evening. "How many trips took more than an hour" was answered with every trip (100,000,
    where 148 took longer), and the average trip in minutes with 2.05, for 13.37 (the natural questions over DataBench's
    training tables, 2026-12-24)."""
    start: Col
    end: Col
    unit: str | None = None
    timed: bool = False

    def __post_init__(self):
        if (not isinstance(self.start, Col) or not isinstance(self.end, Col) or self.start.table != self.end.table or self.start == self.end
                or min(self.start.position, self.end.position) < 0):
            raise ValueError("the days between two different date columns of one table")
        if self.unit is not None and self.unit not in SPANS or self.timed and self.unit is None:
            raise ValueError("the time between two dates is counted in a unit of time")


@dataclass(frozen=True, slots=True)
class InUnit:
    """A number column's figures worked out in another unit than the column holds: "the average trip distance in
    kilometres" over a column of miles is its average times 1.609344 (units.steps). ``held`` is the unit the column's
    numbers count in and ``unit`` the one the question asks its answer in, two of one kind of figure."""
    column: Col
    held: str
    unit: str

    def __post_init__(self):
        if not isinstance(self.column, Col) or self.column.position < 0 or self.held == self.unit or kind_of(self.held) != kind_of(self.unit):
            raise ValueError("a column's figures are worked out in another unit of the kind it holds")


@dataclass(frozen=True, slots=True)
class YearsBetween:
    """A line's years from one of its columns to another, the end's year less the start's: a column of days gives the year
    of its day (DateOf), one that writes years alone its number. "How many years old was the Woodrow Wilson Bridge when
    it was listed" was answered 1893, a figure of Built, which writes 1925 where Listed writes 1988-11-16 (the
    generated sweep over WikiTableQuestions' training tables, 2026-12-25). Two different columns of one table, a column
    of days among them: two columns of numbers are subtracted as any others."""
    start: "Col | DateOf"
    end: "Col | DateOf"

    def __post_init__(self):
        start, end = (side.column if isinstance(side, DateOf) else side for side in (self.start, self.end))
        if start.table != end.table or start == end or min(start.position, end.position) < 0 or not (isinstance(self.start, DateOf) or isinstance(self.end, DateOf)):
            raise ValueError("the years between two different columns of one table, a column of days among them")


@dataclass(frozen=True, slots=True)
class LineAmount:
    """What a line comes to, worked out from the columns that say how many units it is for, the price of one, the share
    of the price taken off or added, and what one cost: units x (price x (1 - share) - cost). ``amount`` names which of
    them the question asks (names.LINE_AMOUNTS): the price less its share, the price plus it, the share itself, or the
    price, less its share where there is one, less the cost. ``units`` is None where the price is the line's own.
    ``percent``: the share is written in percent (15), not as a fraction (0.15).

    "How much has Trigen spent with us in total, after discounts?" was answered 365,217, the total of Unit Price, where
    the total of Order Quantity x Unit Price x (1 - Discount Applied) is 1,693,781.94, and the profit made on pendants
    "once you take off the discounts and what they cost us" with a total of one column as well (the generated sweep over
    linked tabs, 2026-12-25): a line's formula held two columns (RowArithmetic). A line with no price, or no units where
    they are read, comes to nothing and is left out; a blank share or cost takes nothing off, as a spreadsheet reads it,
    and the share itself needs its own cell. An amount two columns make is theirs (RowArithmetic, PercentOf)."""
    amount: str
    price: Col
    units: Col | None = None
    share: Col | None = None
    percent: bool = False
    cost: Col | None = None

    def __post_init__(self):
        if self.amount not in LINE_AMOUNTS:
            raise ValueError(f"unknown amount of a line: {self.amount}")
        columns = self.columns
        if len({column.table for column in columns}) != 1 or len(set(columns)) < len(columns) or min(column.position for column in columns) < 0:
            raise ValueError("a line's amount reads different columns of one table")
        if (self.cost is not None) != (self.amount == AMOUNT_PROFIT) or (self.share is None and (self.percent or self.amount != AMOUNT_PROFIT)):
            raise ValueError("a profit reads a cost, and every other amount a share")
        if len(columns) == 2 and (self.percent or self.amount in (AMOUNT_SHARE, AMOUNT_PROFIT)):
            raise ValueError("an amount of two columns is their own arithmetic")

    @property
    def columns(self) -> tuple[Col, ...]:
        return tuple(column for column in (self.units, self.price, self.share, self.cost) if column is not None)


Measure: TypeAlias = Col | RowArithmetic | PercentOf | Size | DateOf | Across | AverageAcross | Words | LineOrder
Measure: TypeAlias = Measure | DaysBetween     # a line's days between two of its date columns
Measure: TypeAlias = Measure | LineAmount
Measure: TypeAlias = Measure | YearsBetween    # a line's years from one of its columns to another


def amount_name(measure: "RowArithmetic | LineAmount") -> str:
    """The coordinate of a line's amount, by what it is and the columns it reads in their roles, a share in percent
    marked so (amount_named reads it back): "line_amount:less=t3=12,14,13,". Two columns multiplied are the plain amount."""
    if isinstance(measure, RowArithmetic):
        return coordinate(SLOT_LINE_AMOUNT, AMOUNT_GROSS, measure.left.table, f"{measure.left.position},{measure.right.position}")
    units, price, share, cost = ("" if column is None else str(column.position) for column in (measure.units, measure.price, measure.share, measure.cost))
    return coordinate(SLOT_LINE_AMOUNT, measure.amount, measure.price.table, f"{units},{price},{share}{PERCENT_OP if measure.percent else ''},{cost}")


def amount_parts(measure: "LineAmount") -> tuple[str, ...]:
    """The coordinates of what a line's amount is worked out of, as a reading names a figure of two columns: each of its
    columns as one measured, that two are multiplied, that a share of one is taken, and the one less the other, a price
    and its cost or its discount. Its own name (amount_name) is the amount call's; these are what the other calls read of
    the same words (scoring.measure_names)."""
    ops = (*((TIMES,) if measure.units is not None else ()), *((PERCENT_OP,) if measure.share is not None else ()),
           *((MINUS,) if measure.amount in (AMOUNT_PROFIT, AMOUNT_LESS) else (PLUS,) if measure.amount == AMOUNT_PLUS else ()))
    return (*(coordinate(SLOT_MEASURE, column.name) for column in measure.columns), *(coordinate(SLOT_ROW_OP, op) for op in ops),
            *((coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, measure.price.name)),) if MINUS in ops else ()))


def needed_sides(measure: "RowArithmetic") -> "tuple[Measure, ...]":
    """The sides of a sum or a difference that a line must hold to have the figure: one that is itself worked out, for hours
    without a rate are no pay, less deductions or not, and no test taken is no average. A column's blank counts 0 beside the other side. So does a product's
    beside another product: the pay of a week without overtime is its hours at their rate. A ratio, and a difference of the
    lines that hold both, count nothing where they are missing, so each is needed."""
    worked = tuple(side for side in (measure.left, measure.right) if isinstance(side, (RowArithmetic, LineAmount, AverageAcross)))
    return () if len(worked) == 2 and all(map(counts_blanks, worked)) else worked


def counts_blanks(measure: "Measure") -> bool:
    """Whether a figure of a line can count its columns' blanks as 0 and come to 0 where it has none: columns added, taken
    from each other or multiplied."""
    if isinstance(measure, RowArithmetic):
        return measure.op != OVER and not measure.both and counts_blanks(measure.left) and counts_blanks(measure.right)
    return isinstance(measure, (Col, Across))


def amount_named(name: str) -> "RowArithmetic | LineAmount":
    """The amount a coordinate names (amount_name)."""
    amount, table, positions = name.split(":", 1)[1].split("=")
    columns = [Col(table, int(position.rstrip(PERCENT_OP))) if position else None for position in positions.split(",")]
    if amount == AMOUNT_GROSS:
        return RowArithmetic(columns[0], TIMES, columns[1])
    units, price, share, cost = columns
    return LineAmount(amount, price, units, share, PERCENT_OP in positions, cost)
Measure: TypeAlias = Measure | InUnit          # a column's figures in another unit than it holds


def worked_name(measure) -> str | None:
    """The coordinate of a figure worked out on a line from two of its own columns or more, its columns by position and
    each operator after what it takes: "worked:t0=1 2 * 3 -" is the first times the second less the third, "-both" a
    difference of the lines that hold both its sides, "-both%" one whose first side is a share told in so many hundredths,
    "apart" after a difference how far apart its sides are, and "average" after columns added up the average of their cells
    (worked_named reads it back); what a line comes to
    (LineAmount) stands in it as its own name tells it, "less=2,1,3%,", beside a fourth column or on one side of two
    figures held against each other. None of any other measure, an amount alone among them (amount_name)."""
    def told(held) -> list[str]:
        if isinstance(held, Col) and held.position >= 0:
            return [str(held.position)]
        if isinstance(held, (Across, AverageAcross)):
            return [str(held.columns[0].position), *(token for column in held.columns[1:] for token in (str(column.position), ACROSS_OP)), *((WORKED_AVERAGE,) if isinstance(held, AverageAcross) else ())]
        if isinstance(held, PercentOf) and held.whole == 100:
            return [*told(held.measure), str(held.rate.position), PERCENT_OP]
        if isinstance(held, LineAmount):
            amount, _table, positions = amount_name(held).split(":", 1)[1].split("=")
            return [f"{amount}={positions}"]
        if isinstance(held, RowArithmetic):
            return [*told(held.left), *told(held.right), held.op + (WORKED_OF_BOTH if held.both else "") + (WORKED_IN_HUNDREDTHS if held.powers == (2, 0) else "")]
        if isinstance(held, Size) and figures_apart(held) is not None:
            return [*told(held.measure), WORKED_APART]
        raise ValueError("no formula over a line's columns")
    if not isinstance(measure, (RowArithmetic, PercentOf, Across, AverageAcross, Size)) or isinstance(measure, Size) and figures_apart(measure) is None or len({column.table for column in measure_columns(measure)}) != 1 or held_by(measure) is not None:
        return None
    try:
        return coordinate(SLOT_WORKED, measure_columns(measure)[0].table, " ".join(told(measure)))
    except ValueError:
        return None


def worked_named(name: str) -> "RowArithmetic | PercentOf | Across | AverageAcross | Size":
    """The figure a coordinate names (worked_name)."""
    table, _, tokens = name.split(":", 1)[1].partition("=")
    held: list = []
    for token in tokens.split(" "):
        if token.isdigit():
            held.append(Col(table, int(token)))
            continue
        if "=" in token:
            amount, _, positions = token.partition("=")
            held.append(amount_named(coordinate(SLOT_LINE_AMOUNT, amount, table, positions)))
            continue
        if token == WORKED_APART:
            held.append(Size(held.pop()))
            continue
        if token == WORKED_AVERAGE:
            held.append(AverageAcross(measure_columns(held.pop())))
            continue
        right, left = held.pop(), held.pop()
        op = token.removesuffix(WORKED_IN_HUNDREDTHS)
        held.append(PercentOf(left, right) if token == PERCENT_OP else Across((*measure_columns(left), right)) if token == ACROSS_OP
                    else RowArithmetic(left, op.removesuffix(WORKED_OF_BOTH), right, (0, 0) if op == token else (2, 0), op.endswith(WORKED_OF_BOTH)))
    return held[0]


def worked_out(measure) -> bool:
    """Whether a measure is a figure worked out on a line from two of its columns or more, or how large such a one is."""
    return worked_name(measure.measure if isinstance(measure, Size) else measure) is not None


def worked_in_steps(measure) -> bool:
    """Whether a line's figure is worked out of another so worked out ("hours times rate, less deductions", what an order
    comes to with its discount less the freight): no reading names such a one by an operator over two columns, only the
    worked calls name it (worked_name). An amount left out of these (LineAmount) was taken for a column, and "What is left of
    each order after the discount and the shipping?" ended in an engine error (2026-12-30)."""
    sides = (measure.left, measure.right) if isinstance(measure, RowArithmetic) else (measure.measure,) if isinstance(measure, PercentOf) else ()
    return figures_share(measure) is None and any(isinstance(side, (RowArithmetic, Across, AverageAcross, LineAmount)) for side in sides)


def holds_an_average(measure) -> bool:
    """Whether a line's figure is an average of several of its columns, or worked out of one (AverageAcross). Such figures
    of several lines are averaged, never added up: the total of two shops' averages is no figure of either."""
    if isinstance(measure, RowArithmetic):
        return holds_an_average(measure.left) or holds_an_average(measure.right)
    return holds_an_average(measure.measure) if isinstance(measure, (Size, PercentOf)) else isinstance(measure, AverageAcross)


def one_over_another(measure) -> bool:
    """Whether a line's figure is one of its figures over another, which over several lines is the total of the one over
    the total of the other (names.RATIO)."""
    return isinstance(measure, RowArithmetic) and measure.op == OVER


def taken_together(measure) -> str:
    """The function that says what a worked-out figure comes to over several lines: the lines' figures added; averaged, where
    there is an average in them; or of one figure over another the total of the one over the total of the other."""
    return RATIO if one_over_another(measure) else AVG if holds_an_average(measure) else SUM


def part_of_itself(measure) -> bool:
    """Whether a line's figure is how far one of its columns stands from another as a share of one of the two: a margin,
    a change, a discount. Such a one is a percentage, where a cost over a number of units is a number."""
    return one_over_another(measure) and isinstance(measure.left, RowArithmetic) and measure.left.op == MINUS and measure.right in (measure.left.left, measure.left.right)


def is_a_share(measure) -> bool:
    """Whether a line's figure is a percentage by what it is: a part of itself, or one of a line's figures, or several of
    them added up, as a share of them all ("what share of the year's sales came in the last quarter"). An average, a lowest
    or a highest of such figures is one too, as a share of totals is."""
    return part_of_itself(measure) or (one_over_another(measure) and isinstance(measure.left, (Col, Across)) and isinstance(measure.right, Across)
                                       and set(measure_columns(measure.left)) < set(measure.right.columns))


def measure_columns(measure: Measure) -> tuple[Col, ...]:
    if isinstance(measure, Col):
        return (measure,)
    if isinstance(measure, (DaysBetween, YearsBetween)):
        return tuple(side.column if isinstance(side, DateOf) else side for side in (measure.start, measure.end))
    if isinstance(measure, LineOrder):
        return ()
    if isinstance(measure, (DateOf, Words, InUnit)):
        return (measure.column,)
    if isinstance(measure, (Across, AverageAcross)):
        return measure.columns
    if isinstance(measure, Size):
        return measure_columns(measure.measure)
    if isinstance(measure, PercentOf):
        return measure_columns(measure.measure) + (measure.rate,)
    if isinstance(measure, LineAmount):
        return measure.columns
    if isinstance(measure, GroupCalc):     # what its two figures read, each column once
        return tuple(dict.fromkeys(column for figure in measure.figures if figure.measure is not None for column in measure_columns(figure.measure)))
    return measure_columns(measure.left) + measure_columns(measure.right)


# ------------------------------------------------------------------------------------------------------- conditions
@dataclass(frozen=True, slots=True)
class Equals:
    """A cell is this value: case and spacing do not count, a number compares as a number. stated: the value is one a
    long table's key column states as a summary of its other values ("United States" beside the states), held by lines
    the sheet's reading sets apart (CatalogTable.stated_mask): the condition keeps them as well as the data lines
    holding it (addresses_printed), as a question naming the value means them; set by the table's index
    (TableIndex.atom_of), never by a reading. whole: the question says nothing of the column, and its figure is that of
    all its values together, which these lines hold (decoder._of_the_whole): no condition the question states, so it
    fills no coordinate and is counted as none."""
    column: Col
    value: str | float
    stated: bool = False
    whole: bool = False


@dataclass(frozen=True, slots=True)
class OneOf:
    """A cell is one of these values ("Germany or France", "1994 or 2009"), each read as Equals reads it: texts case and
    spacing aside, numbers as numbers. Two or more different values of one kind, texts in their folded order and
    numbers in theirs, so one set of values is one condition. stated: one of the values is a stated summary, as
    Equals reads one."""
    column: Col
    values: tuple[str, ...] | tuple[float, ...]
    stated: bool = False

    def __post_init__(self):
        texts = all(isinstance(value, str) for value in self.values)
        numbers = all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in self.values)
        if len(self.values) < 2 or not (texts or numbers):
            raise ValueError("one of takes two or more values, all texts or all numbers")
        keys = [fold(value) for value in self.values] if texts else list(self.values)
        if len(set(keys)) != len(keys) or keys != sorted(keys):
            raise ValueError("one of takes different values in their order")

    @property
    def numbers(self) -> bool:
        return isinstance(self.values[0], (int, float))


@dataclass(frozen=True, slots=True)
class NotEquals:
    """A cell is some other value: "other than EES". A blank is no other value and never passes, as with a number's != (Compare).
    others: more values the cell is none of ("outside Manhattan and Brooklyn": other than either), all texts or all
    numbers ("every store except 5 and 6"), in their order after value."""
    column: Col
    value: str | float
    others: tuple[str, ...] | tuple[float, ...] = ()

    @property
    def values(self) -> tuple[str, ...] | tuple[float, ...]:
        return (self.value, *self.others)

    @property
    def numbers(self) -> bool:
        return not isinstance(self.value, str)


@dataclass(frozen=True, slots=True)
class Contains:
    """A cell holds this text, the partial value match. An exact cell wins: see semantics.exact_wins.
    anchor: where the text sits, anywhere in the cell, at an end of it, as an item of the list it writes (names.ITEMS), or
    as words of its own, never inside a longer word (names.WORDS_AT): "titles with the word love" keeps "Crazy in Love"
    and not "The Glove Maker".
    negated: a text cell that does not hold it ("names that do not mention james", "emails not ending in .org"); a
    blank holds no text and never passes, as with NotEquals."""
    column: Col
    text: str
    anchor: str = ANYWHERE
    negated: bool = False

    def __post_init__(self):
        if self.anchor not in ANCHORS and self.anchor not in WORDS_AT:
            raise ValueError(f"unknown anchor: {self.anchor}")
        if self.anchor in WORDS_AT and not is_worded(self.text):
            raise ValueError(f"stands in no cell as words of its own: {self.text!r}")

    @property
    def marks(self) -> bool:
        """Whether the text is a mark a column tells its cells apart by (CatalogTable.marks), "@" or the "at" a cell
        opens with, and no part of what they name."""
        return self.anchor == OPENS or self.anchor in (STARTS, ENDS) and not any(map(str.isalnum, self.text))


PERIOD_FIRST, PERIOD_LAST = "0001-01-01", "9999-12-31"     # the calendar's own ends: where a period "up to July 10" begins, and one "from July 10 on" ends


def day_from(day: str, days: int) -> str | None:
    """The day so many days after an ISO day, or before it, below zero. None past the calendar's own ends, where there is no
    day: "9999-12-31" stands in many a sheet for no end at all, and a question that named that year ended in an error, no
    answer, as the day after it was looked for (2026-12-29)."""
    try:
        return (date.fromisoformat(day) + timedelta(days=days)).isoformat()
    except OverflowError:
        return None


@dataclass(frozen=True, slots=True, order=True)
class PeriodSpan:
    """A stretch of time: start and end are ISO days; a month of any year has only month, and the days of the week of
    any week only weekdays (ISO numbers, Monday 1 to Sunday 7, ascending: (6, 7) is the weekend)."""
    kind: str
    start: str | None = None
    end: str | None = None
    month: int | None = None
    weekdays: tuple[int, ...] | None = None
    # several months of any year, ascending, two or more ("in spring": 3, 4, 5; "in winter": 1, 2, 12), named "m030405"
    several: tuple[int, ...] | None = None
    # a day of any month of any year, 1 to 31 ("how many talks have a recorded date on day 15 of any month" was read as
    # the letters "15" in the date, the year 2015 too: the generated sweep, 2026-12-23), named "d15"
    monthday: int | None = None
    # the last month of a run of months of any year, the first being ``month``: the second half of the year is months 7
    # through 12, "m07-12", and a winter runs over the new year, "m12-02" ("how many races were in the second half of the
    # year" was answered 1, the race whose day is the 2nd: the generated sweep, 2026-12-25)
    through: int | None = None

    def __post_init__(self):
        if self.kind not in PERIOD_KINDS:
            raise ValueError(f"unknown period kind: {self.kind}")
        if self.monthday is not None:
            if (self.kind != P_DAY or self.start is not None or self.end is not None or self.month is not None or self.weekdays is not None
                    or isinstance(self.monthday, bool) or not isinstance(self.monthday, int) or not 1 <= self.monthday <= 31):
                raise ValueError("a day of the month is a whole number from 1 to 31, of any month of any year")
            return
        if self.several is not None:
            if (self.kind != P_MONTH or self.start is not None or self.end is not None or self.month is not None or self.weekdays is not None or self.through is not None
                    or len(self.several) < 2 or tuple(sorted(set(self.several))) != self.several or not all(1 <= month <= 12 for month in self.several)):
                raise ValueError("several months of any year are numbers 1 to 12, ascending, each once, two or more")
            return
        if self.start is None and self.month is None and self.weekdays is None:
            raise ValueError("a period names days, a month or days of the week")
        if self.through is not None and (self.kind != P_RANGE or self.start is not None or self.month is None or self.month == self.through
                                         or not 1 <= self.month <= 12 or not 1 <= self.through <= 12):
            raise ValueError("a run of months of any year goes from one month through another")
        if self.weekdays is not None and (self.kind != P_WEEKDAY or not self.weekdays or tuple(sorted(set(self.weekdays))) != self.weekdays
                                          or not all(1 <= day <= 7 for day in self.weekdays)):
            raise ValueError("days of the week are ISO numbers 1 to 7, ascending, each once")

    @property
    def name(self) -> str:
        if self.monthday is not None:
            return f"d{self.monthday:02d}"
        if self.weekdays is not None:
            return "w" + "".join(str(day) for day in self.weekdays)
        if self.several is not None:
            return "m" + "".join(f"{month:02d}" for month in self.several)
        if self.start is None:
            return f"m{self.month:02d}" if self.through is None else f"m{self.month:02d}-{self.through:02d}"
        if self.kind == P_DAY:
            return self.start
        if self.kind == P_MONTH:
            return self.start[:7]
        if self.kind == P_YEAR:
            return self.start[:4]
        if self.kind == P_QUARTER:
            return f"{self.start[:4]}-q{(int(self.start[5:7]) + 2) // 3}"
        return f"{self.start}..{self.end}"

    def keeps(self, day: str) -> bool:
        """Whether an ISO day falls in the period: the one reading the catalog's masks make (CatalogTable, TableIndex),
        which the SQL makes too (engine/program/lowering.py)."""
        if self.monthday is not None:     # the day of the month of the ISO day, as the SQL reads it (sql_ast.day_of_date_sql)
            return int(day[8:10]) == self.monthday
        if self.weekdays is not None:
            return iso_weekday(day) in self.weekdays
        if self.start is None:
            return int(day[5:7]) in self.months
        return self.start <= day <= (self.end or self.start)

    @property
    def months(self) -> tuple[int, ...]:
        """The months a period of any year holds, in their order, over the new year where it runs so; none of any other."""
        if self.several is not None:
            return self.several
        if self.month is None:
            return ()
        return tuple((self.month - 1 + at) % 12 + 1 for at in range(((self.through or self.month) - self.month) % 12 + 1))

    @property
    def bounds(self) -> tuple[tuple[str, str], ...]:
        """A stretch of days as the comparisons a query and a sheet's formula make of each: from its first day on and up to
        its last, the open side of one that has none left out. No sheet reads 0001-01-01 as a date: ">=0001-01-01"
        beside "before April" counted no line at all."""
        return tuple((op, day) for op, day, open_end in ((">=", self.start, PERIOD_FIRST), ("<=", self.end or self.start, PERIOD_LAST)) if day != open_end)


def iso_weekday(day: str) -> int:
    """The day of the week of an ISO day, Monday 1 to Sunday 7, by the arithmetic the SQL reads it with
    (engine/sql_ast.py weekday_of_date_sql), so a day no calendar holds ("2023-02-30") reads alike in both."""
    year, month, number = int(day[:4]), int(day[5:7]), int(day[8:10])
    shift = (14 - month) // 12
    year, month = year - shift, month + 12 * shift - 2
    return (number + year + year // 4 - year // 100 + year // 400 + (31 * month) // 12 + 6) % 7 + 1


def period_from_name(name: str) -> PeriodSpan:
    """The period a coordinate names: "2002", "2001-02", "2001-11-29", "m02" (a month of any year), "m07-12" (a run of
    them), "m030405" (several),
    "w67" (days of the week of any week: Saturday and Sunday), "2001-q4", or "first..last"."""
    if name.startswith("w"):
        return PeriodSpan(P_WEEKDAY, weekdays=tuple(int(digit) for digit in name[1:]))
    if name.startswith("d"):     # "d15": the 15th of any month of any year
        return PeriodSpan(P_DAY, monthday=int(name[1:]))
    if name.startswith("m"):
        first, _, last = name[1:].partition("-")
        if last:
            return PeriodSpan(P_RANGE, month=int(first), through=int(last))
        months = tuple(int(first[at:at + 2]) for at in range(0, len(first), 2))
        return PeriodSpan(P_MONTH, month=months[0]) if len(months) == 1 else PeriodSpan(P_MONTH, several=months)
    if ".." in name:
        first, last = name.split("..")
        return PeriodSpan(P_RANGE, first, last)
    if "-q" in name:
        year, quarter = name.split("-q")
        first = (int(quarter) - 1) * 3 + 1
        return PeriodSpan(P_QUARTER, f"{year}-{first:02d}-01", f"{year}-{first + 2:02d}-{(31, 30, 30, 31)[int(quarter) - 1]}")
    parts = name.split("-")
    if len(parts) == 1:
        return PeriodSpan(P_YEAR, f"{name}-01-01", f"{name}-12-31")
    if len(parts) == 2:
        year, month = int(parts[0]), int(parts[1])
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        last = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
        return PeriodSpan(P_MONTH, f"{name}-01", f"{name}-{last:02d}")
    return PeriodSpan(P_DAY, name, name)


def in_year(span: PeriodSpan, year: int) -> PeriodSpan | None:
    """A month of any year, or a run of them, in one year (a run over the new year from its first month on); a dated period
    as it is. None of days of the week or of the month."""
    if span.start is not None:
        return span
    if span.month is None or not 1 <= year < 9999:
        return None
    last = span.through or span.month
    return PeriodSpan(P_RANGE, f"{year:04d}-{span.month:02d}-01", period_from_name(f"{year + (last < span.month):04d}-{last:02d}").end)


def rest_of(span: PeriodSpan, end: str) -> PeriodSpan | None:
    """The days before a dated period, none of which may hold a thing whose first day falls in it (OWN_FIRST), or those
    after it (OWN_LAST). None where the calendar holds none, and of a period of any year."""
    if span.start is None:
        return None
    if end == OWN_FIRST:
        return PeriodSpan(P_RANGE, PERIOD_FIRST, before) if (before := day_from(span.start, -1)) is not None else None
    return PeriodSpan(P_RANGE, after, PERIOD_LAST) if (after := day_from(span.end or span.start, 1)) is not None else None


@dataclass(frozen=True, slots=True)
class InPeriod:
    """A date cell falls in a period."""
    column: Col
    span: PeriodSpan


def periods_apart(spans: tuple[PeriodSpan, ...]) -> bool:
    """Whether no written day falls in two of several periods: "before 2024 or before April 2024" is the longer alone."""
    held = sorted((span.start, span.end or span.start) for span in spans if span.start is not None)
    return all(one[1] < other[0] for one, other in zip(held, held[1:]))


@dataclass(frozen=True, slots=True)
class InPeriods:
    """A date cell falls in any of several periods of one kind, named one by one: "how many sales were made in March, June
    and October" held the lines of two days of March, no condition holding more than one month (made-up sheets,
    2026-12-25). In the order of their names, each once and no two of a day in common (periods_apart); days of the week
    and days of the month stand in a period of their own."""
    column: Col
    spans: tuple[PeriodSpan, ...]

    def __post_init__(self):
        names = [span.name for span in self.spans]
        if len(names) < 2 or names != sorted(set(names)) or len({span.kind for span in self.spans}) != 1 or any(span.weekdays is not None or span.monthday is not None for span in self.spans) or not periods_apart(self.spans):
            raise ValueError("several periods of one kind, each once and none of another's days, in the order of their names")

    @property
    def each(self) -> tuple[InPeriod, ...]:
        """The condition of each period, any of which keeps a line."""
        return tuple(InPeriod(self.column, span) for span in self.spans)


@dataclass(frozen=True, slots=True)
class InYears:
    """A number cell holding a year falls in a period of whole years ("between 2015 and 2020" over a column of plain year
    numbers, which holds no day a period could test): both end years kept; text and blanks never pass."""
    column: Col
    span: PeriodSpan

    def __post_init__(self):
        if self.span.start is None or self.span.start[5:] != "01-01" or (self.span.end or self.span.start)[5:] != "12-31":
            raise ValueError("a period of whole years")

    @property
    def first(self) -> int:
        return int(self.span.start[:4])

    @property
    def last(self) -> int:
        return int((self.span.end or self.span.start)[:4])


@dataclass(frozen=True, slots=True)
class InHours:
    """A day cell's time of day falls in a part of the day, from one whole hour up to (not including) another: before
    6:00 (``end`` 6), from 20:00 on (``start`` 20), from 9:00 up to 17:00, or over midnight, from 20:00 up to 6:00 (a
    night: ``end`` below ``start``). ``start`` is the hour the part starts at, 0
    to 23, ``end`` the hour it ends before, 1 to 24 (24:00, the day's end), one of them or both. The column is a
    column of days whose cells write a time (catalog.CatalogTable.time_columns); a cell that holds no day never passes,
    and a day written with no time stands at midnight. Until 2026-12-23 a cell's time was not read: "how many
    respondents have a submitted at before 6 am" counted every line, as "... between 9 am and 5 pm" did (the generated
    sweep over DataBench's training tables: 2 of 25 questions of the time of day right)."""
    column: Col
    start: int | None = None
    end: int | None = None

    def __post_init__(self):
        if self.start is None and self.end is None:
            raise ValueError("a part of the day starts at an hour, ends before one, or both")
        if (self.start is not None and (not isinstance(self.start, int) or isinstance(self.start, bool) or self.start not in HOURS_FROM)) or \
                (self.end is not None and (not isinstance(self.end, int) or isinstance(self.end, bool) or self.end not in HOURS_BEFORE)):
            raise ValueError("a part of the day starts at a whole hour, 0 to 23, and ends before one, 1 to 24")
        if self.start is not None and self.end is not None and self.start == self.end:
            raise ValueError("a part of the day runs from one hour up to another")

    @property
    def over_midnight(self) -> bool:
        """A part that starts on one day and ends on the next: the hours from its start on, and those before its end."""
        return self.start is not None and self.end is not None and self.end < self.start

    def keeps(self, hour: int) -> bool:
        """Whether an hour of the day (0 to 23) falls in the part."""
        if self.over_midnight:
            return hour >= self.start or hour < self.end
        return (self.start is None or self.start <= hour) and (self.end is None or hour < self.end)


def held_bounds(op: str, number: float, below: str) -> tuple[tuple[str, float], ...]:
    """The numbers a figure is held against, each under its comparison: the condition's own, and zero too where the size
    of an amount below it stays within a number ("lost fewer than 1,000" is above -1,000 and below 0)."""
    held = (op, float(number))
    return (held, (LT, 0.0)) if below and op in (GT, GE) else (held,)


@dataclass(frozen=True, slots=True)
class Quantity:
    """What a question states in a unit: the numbers it writes (a bound's one, a range's two ends; the 1 of "over a
    mile", which it does not write, and the 0 of the freezing point), the unit of each, and the unit the column's own
    numbers count in. "Movies longer than 3 hours" over a column of minutes states 3 hours, and its condition compares
    the column with 180; "between 500 KB and 2 MB" over kilobytes is between 500 and 2,000."""
    numbers: tuple[float, ...]
    units: tuple[str, ...]
    held: str

    def __post_init__(self):
        if not self.numbers or len(self.units) != len(self.numbers) or any(kind_of(unit) != kind_of(self.held) for unit in self.units):
            raise ValueError("a quantity is numbers, each in a unit of the kind its column holds")

    @property
    def converted(self) -> tuple[float, ...]:
        """The numbers in the unit the column holds."""
        return tuple(converted(number, unit, self.held) for number, unit in zip(self.numbers, self.units))


@dataclass(frozen=True, slots=True)
class Compare:
    """A number cell compares with a number the question states; text and blanks never pass.

    below: the question states the number as how far below zero the figure lies, with no sign, and compares that size
    (SIZE_BELOW: "lost more than 10,000 people", below -10,000; "a deficit over 60", below -60) or the figure itself
    (FIGURE_BELOW: "lower by a dollar or more", at most -1); the bound is held as the cells are, and stated_bound says it
    as the question does. Every such question was held against the figures above zero alone: that one kept the changes at
    most 1, 4 lines for 3 (the generated sweep, 2026-12-25).

    stepped: the column holds what a figure changed by from the line before it (engine/sheet/arranged.py by_change), and
    the question says which way it moves, with no number ("gone down every single year"): a change below zero, or above. stated: the quantity the
    question writes in a unit (Quantity); ``number`` is then that quantity in the unit the column holds."""
    column: Col
    op: str
    number: float
    below: str = ""
    stepped: bool = False
    stated: Quantity | None = None

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if self.stepped and (self.number != 0 or self.below or self.op not in (LT, GT)):
            raise ValueError("a figure that moves changes by less than nothing or by more")
        if self.below and (self.number >= 0 or self.op not in {SIZE_BELOW: (GT, GE, LT, LE, EQ), FIGURE_BELOW: (LT, LE)}.get(self.below, ())):
            raise ValueError("an amount below zero is a number below it, and a figure compared itself is held from above alone")
        if self.stated is not None and self.stated.converted != (self.number,):
            raise ValueError("a bound is the quantity the question states, in the unit its column holds")

    @property
    def bounds(self) -> tuple[tuple[str, float], ...]:
        """The numbers a cell is held against, each under its comparison (held_bounds)."""
        return held_bounds(self.op, self.number, self.below)

    @property
    def written(self) -> float:
        """The number as the question writes it."""
        return self.number if self.stated is None else self.stated.numbers[0]


@dataclass(frozen=True, slots=True)
class Between:
    """A number cell lies between two numbers the question states, both ends kept ("a score between 300 and 310");
    text and blanks never pass. An end the question excludes is open ("at least 50 but under 70": open_high; the two
    bounds the compared call reads on one column, closed.compared_scores)."""
    column: Col
    low: float
    high: float
    open_low: bool = False
    open_high: bool = False
    below: str = ""         # both ends are stated as how far below zero the figure lies ("a deficit of 50 to 60 billion": SIZE_BELOW)
    stated: Quantity | None = None     # its two ends as the question writes them, each in its unit (Compare.stated)

    @property
    def ops(self) -> tuple[str, str]:
        """The comparison each end reads: the low end's, then the high end's."""
        return (">" if self.open_low else ">=", "<" if self.open_high else "<=")

    @property
    def written(self) -> tuple[float, float]:
        """Its two ends as the question writes them."""
        return (self.low, self.high) if self.stated is None else self.stated.numbers

    def __post_init__(self):
        if not self.low < self.high:
            raise ValueError("a range runs from a lower number to a higher one")
        if self.stated is not None and self.stated.converted != (self.low, self.high):
            raise ValueError("a range is the quantity the question states, in the unit its column holds")


@dataclass(frozen=True, slots=True)
class CompareLength:
    """A text cell's number of characters, or of words, compares with a number the question states ("names of more
    than 29 characters", "reviews under 50 words"); a blank holds no text and never passes (a figure of prose neither: CatalogTable.words)."""
    measure: Words
    op: str
    number: float

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if not isinstance(self.measure, Words):
            raise ValueError("a length is a text column's number of characters or words")

    @property
    def column(self) -> Col:
        return self.measure.column


@dataclass(frozen=True, slots=True)
class CompareDays:
    """A line's days between two of its date columns (DaysBetween) compare with a number the question states: "how
    many talks took more than 104 days from recorded date to published date" and "for how many tweets is the date more
    than 1600 days after the user created at" were each answered with the count of every line (the generated sweep,
    2026-12-23). A line with no day in either column never passes.
    unit: the number is one of weeks, months or years (names.DAY_UNITS), as the question writes it: "which projects ran
    for more than 6 months" kept those of more than 6 days. Of the years between two columns (YearsBetween) it is years. In the unit of time the question writes its number in
    where the measure counts one (DaysBetween.unit): "trips that took over an hour" is more than 1 hour. A Size of
    either is how far apart the two are, whichever is first: "within 2 days of the promised date" kept every order that
    came early (made-up sheets, 2026-12-27)."""
    measure: "DaysBetween | YearsBetween | Size"
    op: str
    number: float
    unit: str = "days"

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if not isinstance(self.apart, (DaysBetween, YearsBetween)):
            raise ValueError("the days between two date columns of one line, or its years between two of its columns")
        if self.unit != "days" and self.unit not in DAY_UNITS or isinstance(self.apart, YearsBetween) and self.unit != "years":
            raise ValueError("days between two dates are held against a number of days, weeks, months or years")

    @property
    def apart(self) -> "DaysBetween | YearsBetween":
        """The time between the two, their order aside."""
        return self.measure.measure if isinstance(self.measure, Size) else self.measure

    @property
    def column(self) -> Col:
        """The date the days run to: "published_date is more than 104 days after recorded_date"."""
        return measure_columns(self.measure)[1]

    @property
    def other(self) -> Col:
        """The date the days run from."""
        return measure_columns(self.measure)[0]


def _of_one_line(measure) -> bool:
    """Whether a measure is a figure worked out on a line from the columns of its one table, or how large such a one is."""
    worked = measure.measure if isinstance(measure, Size) else measure
    return isinstance(worked, (RowArithmetic, PercentOf, Across, AverageAcross, LineAmount)) and len({column.table for column in measure_columns(worked)}) == 1


@dataclass(frozen=True, slots=True)
class CompareFigure:
    """A figure worked out on each line from two of its number columns, or more, compares with a number the question
    states: how far apart two are, whichever is the higher (a Size of the one less the other: "decided by three points
    or less"), the one less the other ("sold at least 100 above its target"), all of them added, averaged, multiplied, or the one
    over the other. It is the figure a program measures (CatalogTable.line_value), as decimals are written: 30.1 less 20.1
    is 10, and no more than it. A line that has none never passes: neither cell, or either one where the figure is of the
    lines holding both (RowArithmetic.both). "How many of their wins were by three points or less" over
    "W 27–24" was answered with the lines whose second figure is at most 3, "decided by a single run" with those
    where it is 1 (the generated sweep over WikiTableQuestions' training tables, 2026-12-25), and "how many days had a
    difference of more than 10 degrees between high and low" with the lines of one day (made-up sheets, 2026-12-25). What the line comes to
    (LineAmount) is held so too: "which items cost less than 15 after the discount", the discount a fraction, kept the
    items whose price is below 15 (made-up sheets, 2026-12-26). And two figures of a line stand against each other so
    where one of them is worked out itself (stands): "a profit above their target" is the revenue less the costs, less
    the target, above nothing, of the lines that hold both."""
    measure: "RowArithmetic | PercentOf | Size | Across | AverageAcross | LineAmount"
    op: str
    number: float

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if not _of_one_line(self.measure):
            raise ValueError("a figure worked out from the columns of one line")

    @property
    def worked(self) -> "RowArithmetic | PercentOf | Across | AverageAcross | LineAmount":
        """The figure, its size aside."""
        return self.measure.measure if isinstance(self.measure, Size) else self.measure

    @property
    def column(self) -> Col:
        return measure_columns(self.measure)[0]

    @property
    def other(self) -> Col:
        return measure_columns(self.measure)[-1]

    @property
    def stands(self) -> "str | None":
        """How two figures of a line stand, at least one of them worked out from several of its columns, as the formula call
        reads them whole (names.SLOT_CELLS, closed.stands_record); None of a figure held against a number, and of two
        columns, whose cells CompareColumns holds against each other."""
        held = self.measure
        if self.number != 0 or not isinstance(held, RowArithmetic) or held.op != MINUS or not held.both or isinstance(held.left, Col) and isinstance(held.right, Col):
            return None
        name = worked_name(held)
        return None if name is None else f"{name.split(':', 1)[1]}{self.op}0"


@dataclass(frozen=True, slots=True)
class FigureBetween:
    """A figure worked out on each line (CompareFigure), or the time between two of its dates (CompareDays), lies between
    two numbers the question states, as a column's cell does (Between): "a profit between 50 and 100 million", "trips of 10
    to 20 minutes", an end the question leaves out open ("over 50 but under 100"). One condition: as two, a bound each, the
    one was held at another size than the other ("at least 50 and at most 100000000"), and neither had what a reading says
    of a range (made-up sheets, 2026-12-27)."""
    first: "CompareFigure | CompareDays"       # the lower end: at least, or above
    second: "CompareFigure | CompareDays"      # the higher: at most, or below

    def __post_init__(self):
        if not isinstance(self.first, (CompareFigure, CompareDays)) or type(self.first) is not type(self.second) or replace(self.second, op=self.first.op, number=self.first.number) != self.first:
            raise ValueError("two ends of a range of one figure")
        if self.first.op not in (GT, GE) or self.second.op not in (LT, LE) or not self.first.number < self.second.number:
            raise ValueError("a range runs from a lower number to a higher one")

    @property
    def sides(self) -> "tuple[CompareFigure | CompareDays, ...]":
        return (self.first, self.second)

    @property
    def measure(self) -> "Measure":
        return self.first.measure

    @property
    def column(self) -> Col:
        return self.first.column

    @property
    def other(self) -> Col:
        return self.first.other


@dataclass(frozen=True, slots=True)
class CompareEach:
    """Several numbers of one line, each in a column of its own, held to one limit, and how many of them meet it: from
    ``low`` to ``high`` of them. Every one ("above 80 in every subject"), at least one, whichever it is ("below 50 in any
    subject"), at least so many ("90 or more in two subjects"), exactly so many ("failed only one") or none; and, as
    ``said``, more than so many, at most or fewer than so many, or more than half ("over 150 in more than two months",
    "below 60 in at most one subject"), where the number the question states is no end itself. A blank cell
    is no number and meets no limit. "How many students scored above 80 in every subject" was answered with those above
    80 in English, and "did anyone score 90 or more in two subjects" with yes for no (made-up sheets, 2026-12-25)."""
    columns: tuple[Col, ...]
    op: str
    number: float
    low: int
    high: int
    said: str | None = None

    def __post_init__(self):
        positions = [column.position for column in self.columns]
        if len(positions) < 2 or len({column.table for column in self.columns}) != 1 or positions[0] < 0 or positions != sorted(set(positions)):
            raise ValueError("several columns of one table, in the sheet's order")
        if self.op not in COMPARE_OPS or self.op == NE:
            raise ValueError(f"no limit: {self.op}")
        if self.said is not None:
            ends = {LIMIT_MORE: self.high == len(self.columns) and 2 <= self.low <= self.high, LIMIT_MOST: self.low == 0 and 1 <= self.high < len(self.columns),
                    LIMIT_FEWER: self.low == 0 and 1 <= self.high < len(self.columns), LIMIT_HALF: (self.low, self.high) == (len(self.columns) // 2 + 1, len(self.columns))}
            if not ends.get(self.said, False):
                raise ValueError(f"no such number of them: {self.said}")
        elif not 0 <= self.low <= self.high <= len(self.columns) or self.low != self.high and (self.low == 0 or self.high != len(self.columns)):
            raise ValueError("every one of them, at least so many, exactly so many or none")

    @property
    def how(self) -> str:
        """How many of them must meet it, by name (names.LIMITS)."""
        if self.said is not None:
            return self.said
        return (LIMIT_EVERY if self.low == len(self.columns) else LIMIT_NONE if self.high == 0 else LIMIT_JUST if self.low == self.high
                else LIMIT_ANY if self.low == 1 else LIMIT_LEAST)

    @property
    def counted(self) -> int | None:
        """The number of them the question states, None where it states none ("every", "any", "more than half")."""
        return {LIMIT_LEAST: self.low, LIMIT_JUST: self.low, LIMIT_MORE: self.low - 1, LIMIT_MOST: self.high, LIMIT_FEWER: self.high + 1}.get(self.how)

    @property
    def column(self) -> Col:
        return self.columns[0]


OWN_BOUNDS = (AVG, MEDIAN)     # a figure of a column its cells stand above or below
OWN_ENDS = (MAX, MIN)          # a figure of a column the cells at that end hold


def _multiple_bound(factor: object, op: str) -> None:
    """A bound that is a multiple of another figure (CompareOwn.factor, CompareColumns.factor): a positive number of
    times it other than once, since once is the figure itself, which a cell stands above, below, at least or at most."""
    if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not 0 < factor < float("inf") or factor == 1:
        raise ValueError("a multiple of a figure is a positive number of times it, other than once")
    if op not in (GT, GE, LT, LE):
        raise ValueError("a multiple of a figure is a bound a cell stands above, below, at least or at most")


@dataclass(frozen=True, slots=True)
class CompareOwn:
    """A number cell compares with a figure of its own column over the table's data lines: above or below the
    column's average or its median ("an age above the average", "priced below the median"), or holding its highest or
    its lowest number ("how many passengers have the highest fare": every line that holds it, where a rank names one).
    The figure is of the column's number cells on the data lines, whatever other conditions the question states; text
    and blanks never pass.
    grain: a date column's lines in the latest or the earliest year (GRAIN_YEAR) or year-month (GRAIN_MONTH) its days
    hold on the data lines ("how many reviews were published in the last year of the data" was answered with a figure
    for each year, the generated sweep, 2026-12-23: 2 of 8 right); a blank date is in none.
    factor: the bound is that many times the figure ("how many passengers have an age more than twice the average"
    counted every line where 30 is right, and "how many patients have an age of at least half the highest age" was
    answered 'Age is at least 0.5', 918 for 853; the generated sweep, 2026-12-23). A multiple of the highest or the
    lowest is a bound as a multiple of the average is: above, below, at least or at most it.
    deviations: the bound is the column's average and that many standard deviations of the column above it (above or
    at least it) or below it (below or at most it): "how many patients have an age more than two standard deviations
    above the average" (15) was answered with every line, and "how many passengers have an age over 2 standard
    deviations above the mean age" 'Age is above 2' (the generated sweep, 2026-12-23). The deviation is the sample's,
    as Agg DEVIATION and a spreadsheet's STDEV; of fewer than two numbers there is none, and no line passes.
    within: a number within that percent of the column's average on either side, both ends kept (op BETWEEN): "how
    many patients have an age within 10% of the average" (360) was answered 'Age is at least 0.1', and "how many
    tornadoes have a dy within 10 percent of the mean dy" (6,938) 'dy is equal to 10' (the generated sweep,
    2026-12-23). The reach is the percent of the average's size, so a negative average has a band as a positive
    one does.
    measure: the column, or a figure worked out on each line from several of them, held against the same figure of every
    line that has one: "which shops made an above-average profit" over revenue and costs, "a total above the average
    total" over a column a subject. The average of a margin is that of the lines' margins. None of 6 such questions over
    five made-up sheets was answered (2026-12-27): the question was read, its average at 0.99 or more, and only a column
    could be held against its own."""
    measure: "Col | RowArithmetic | PercentOf | Size | Across | AverageAcross | LineAmount"
    op: str
    function: str
    grain: str | None = None
    factor: float | None = None
    deviations: int | None = None
    within: float | None = None

    def __post_init__(self):
        if not isinstance(self.measure, Col) and not _of_one_line(self.measure):
            raise ValueError("a column, or a figure worked out from the columns of one line")
        if self.grain is not None and (not isinstance(self.measure, Col) or self.grain not in BREAKDOWN_GRAINS or self.function not in OWN_ENDS):
            raise ValueError("a date column's lines are in the latest or the earliest of its years or months")
        if self.within is not None:
            if isinstance(self.within, bool) or not isinstance(self.within, (int, float)) or not 0 < self.within < 100:
                raise ValueError("a band about the average is a percent of it above 0 and below 100")
            if self.function != AVG or self.op != BETWEEN or self.grain is not None or self.factor is not None or self.deviations is not None:
                raise ValueError("a band about a number column's average keeps the numbers between its two ends")
        elif self.op == BETWEEN:
            raise ValueError("a column's own figure is a band only within a percent of its average")
        elif self.deviations is not None:
            if isinstance(self.deviations, bool) or not isinstance(self.deviations, int) or self.deviations < 1:
                raise ValueError("a bound is a whole number of standard deviations from the average")
            if self.function != AVG or self.grain is not None or self.factor is not None or self.op not in (GT, GE, LT, LE):
                raise ValueError("standard deviations above or below a number column's average are a bound its cells stand above or below")
        elif self.factor is not None:
            _multiple_bound(self.factor, self.op)
            if self.grain is not None or self.function not in (*OWN_BOUNDS, *OWN_ENDS):
                raise ValueError("a multiple of a number column's average, median, highest or lowest")
        elif self.function in OWN_ENDS:
            if self.op != EQ:
                raise ValueError("the lines at a column's highest or lowest number hold that number")
        elif self.function in OWN_BOUNDS:
            if self.op not in (GT, GE, LT, LE):
                raise ValueError("a column's average or median is a bound its cells stand above or below")
        else:
            raise ValueError(f"unknown figure of a column: {self.function}")

    @property
    def column(self) -> Col:
        """The column, or the first of those the figure is worked out from."""
        return measure_columns(self.measure)[0]


@dataclass(frozen=True, slots=True)
class CompareColumns:
    """One number cell compares with another on the same line; a line blank on either side never passes.
    of: what of the two cells is compared where not their numbers. CELL_TEXTS: their texts, the same or not ("how many
    trips start and end in the same zone" was answered with every trip, 89,781 for 4,543, "loans from a bank in another
    state" with every loan, 83,656 for 50,868). CELL_DAYS: their days, the same or not, before or after ("closed the
    day they were opened"). CELL_MOMENTS: before or after to the second, of two columns that write times (the natural
    questions over DataBench's training tables, 2026-12-24: none of 5 such questions right).
    factor: the bound is that many times the other column's number on the line ("for how many passengers is the age at
    least double the fare" was answered 'Age is at least Fare', 593 for 412, and "for how many tornadoes is the dy at
    least double the inj" 'dy is at least inj'; the generated sweep, 2026-12-23): a bound a cell stands above, below,
    at least or at most."""
    column: Col
    op: str
    other: Col
    factor: float | None = None
    of: str | None = None

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if self.column == self.other:
            raise ValueError("a cell is held against another one of its line")
        if self.factor is not None:
            _multiple_bound(self.factor, self.op)
        if self.of is not None:
            if self.of not in (CELL_TEXTS, CELL_DAYS, CELL_MOMENTS) or self.factor is not None:
                raise ValueError("two cells of a line are compared by their numbers, their texts, their days or their moments")
            if self.of == CELL_TEXTS and self.op not in (EQ, NE) or self.of == CELL_MOMENTS and self.op in (EQ, NE):
                raise ValueError("two texts are the same or not, and two moments before or after each other")

    @property
    def stands(self) -> str | None:
        """How the two cells stand, as the cells call reads it (names.SLOT_CELLS): the same or not, the first in the
        sheet's order named first; one number above the other, or no lower than it; one date before the other, or no
        later. A bound that is a multiple says it only where every such line has the one above the other: at least
        double it, at most half of it."""
        if self.op in (EQ, NE):
            first, second = sorted((self.column, self.other), key=lambda column: column.position)
            return f"{first.name}{self.op}{second.name}"
        rises, strict = self.op in (GT, GE), self.op in (GT, LT) or self.factor is not None
        if self.factor is not None and (self.factor > 1) != rises:
            return None
        above, below = (self.column, self.other) if rises else (self.other, self.column)
        return f"{above.name}{GT if strict else GE}{below.name}" if self.of is None else f"{below.name}{LT if strict else LE}{above.name}"


@dataclass(frozen=True, slots=True)
class CompareLine:
    """A number cell compares with the same column's number on the line a value names ("more medals than Canada"):
    the first data line whose key cell is value. That line, and every line its key names the same, is the measure and
    is not kept ("the same number as Japan" asks for the others). A blank cell never passes; with no such line, or a
    blank number on it, no line does. With the line's place (LineOrder) for the column, a line listed before (<) or
    after (>) that line passes ("how many movies was she in before Vampire Family"). stated: the value stands on one
    line of the table and no other, a summary the table states ("the counties above Statewide") or a printed total
    ("which provinces have a higher robbery rate than Canada as a whole"): that line is the one named, printed or not
    (CatalogTable.line_number).

    labelled: the reading names the line by its label ("a larger share than the overall figure"), not by a value of the
    column that holds it. within: the conditions that leave one of several lines the value names, each a
    condition of the program too (is_sound): "how many did better than the average of all of them in 2023" compares
    with the average's line of that year, where the table holds one for every year (the generated sweep, 2026-12-25: 6
    served for 32). factor: the bound is that many times that line's number, as a CompareOwn's is of its figure: "how
    many people earn less than half of what Gita earns" counted those below her salary (made-up sheets, 2026-12-25).
    of: the column is one of days, held against that line's day, or its moment (CELL_DAYS, CELL_MOMENTS, as of a
    CompareColumns): "who started before Ben" (made-up sheets, 2026-12-26: "how many projects finished before Harbor"
    counted the lines listed before it, 7 for 9)."""
    column: Col | LineOrder
    op: str
    key: Col
    value: str
    stated: bool = False
    labelled: bool = False
    within: "tuple[Equals | InPeriod | InSection, ...]" = ()
    factor: float | None = None
    of: str | None = None

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if self.of is not None and (self.of not in (CELL_DAYS, CELL_MOMENTS) or isinstance(self.column, LineOrder) or self.factor is not None or self.of == CELL_MOMENTS and self.op in (EQ, NE)):
            raise ValueError("a column of days against a line's own, by the day, or before or after its moment")
        if isinstance(self.column, LineOrder) and self.op not in (LT, GT):
            raise ValueError("a line's place is listed before or after the line a value names")
        if self.key.table != self.column.table or self.key == self.column or self.key.position < 0:
            raise ValueError("a line is named by another column of the same table")
        if self.within and (isinstance(self.column, LineOrder) or not all(isinstance(held, (Equals, InPeriod, InSection)) for held in self.within)):
            raise ValueError("one of several lines is named by the values, the period or the section it stands under")
        if self.factor is not None:
            _multiple_bound(self.factor, self.op)
            if isinstance(self.column, LineOrder):
                raise ValueError("a line's place has no multiple")


@dataclass(frozen=True, slots=True)
class IsBlank:
    """A cell is blank, or with filled=True is not. A marker such as "-" is filled."""
    column: Col
    filled: bool = False


@dataclass(frozen=True, slots=True)
class IsNumber:
    """A cell of a mixed column reads as a number."""
    column: Col


@dataclass(frozen=True, slots=True)
class InSection:
    """A band above the line says this, whole, or holding it when partial; bands nest, and any of them counts. direct:
    it is the line's innermost section, the line one level under it, printed lines included: under a band of regions
    each printed over its divisions, the regions ("the top two census regions"; the compiler's subtotals name the
    lines they add, engine/sheet/compiler.py _lines_of_subtotals). years: a band above the line is one of the years a
    period of whole years spans, as a sheet writes a year ("the fourth quarters from 2020 to 2024" under a band a year
    over its quarters); its text is empty."""
    table: str
    text: str
    partial: bool = False
    direct: bool = False
    years: PeriodSpan | None = None

    def __post_init__(self):
        if self.years is not None and (self.text or self.years.start is None or self.years.start[5:] != "01-01" or (self.years.end or self.years.start)[5:] != "12-31"):
            raise ValueError("a band of years is a period of whole years, with no text")

    @property
    def year_bands(self) -> tuple[str, ...]:
        """The bands a period of whole years keeps: each year it spans."""
        first, last = int(self.years.start[:4]), int((self.years.end or self.years.start)[:4])
        return tuple(str(year) for year in range(first, last + 1))


@dataclass(frozen=True, slots=True)
class OnLine:
    """A line's own label holds this, printed lines included: the condition that addresses printed lines. Empty text is a line the sheet leaves unlabelled; role narrows to the printed lines of one role, a subtotal or the total."""
    table: str
    text: str
    role: str | None = None


_EITHER_SIDES = (Equals, NotEquals, Contains, InPeriod, InYears, Compare, Between, IsBlank)


@dataclass(frozen=True, slots=True)
class Either:
    """A line that meets either of two conditions, or both ("patients with hypertension or heart disease"), where the
    conditions of a program otherwise all hold together. Each side keeps data lines by the cells of its own column, the
    two columns of one table, the earlier column first, so one reading has one order. A stated summary value addresses
    printed lines and is no side.

    Two sides of one column are two stretches of its numbers, the lower first: the lines outside a range, below its lower
    number or above its higher ("an age below 21 or above 38"), or in either of two ranges ("aged 25-34 or 45-54"); or the
    lines whose text holds either of two parts ("names that mention james or thomas": the parts in their folded order), or
    those where it is blank or says there is none ("N/A": blank first). Two values of one column are a OneOf, and any other two conditions of one column are no either."""
    first: "Equals | NotEquals | Contains | InPeriod | InYears | Compare | Between | IsBlank"
    second: "Equals | NotEquals | Contains | InPeriod | InYears | Compare | Between | IsBlank"

    def __post_init__(self):
        if not isinstance(self.first, _EITHER_SIDES) or not (isinstance(self.second, _EITHER_SIDES) or self.unnamed):
            raise ValueError("either of two conditions, each on the cells of one column")
        if any(isinstance(side, Equals) and side.stated for side in self.sides):
            raise ValueError("a stated summary value is no side of an either")
        a, b = self.first.column, self.second.column
        if a.table != b.table or not 0 <= a.position <= b.position:
            raise ValueError("either reads two columns of one table, the earlier first")
        if a == b and not (self.outside or self.parts or self.year_alone or self.unnamed):
            raise ValueError("either of two conditions of one column is two stretches of its numbers or the texts holding either of two parts")

    @property
    def outside(self) -> bool:
        """Two stretches of one column's numbers, the first below the second: below a number or above a higher one (the
        lines outside the range between them), or a range and what lies past it, a range or a bound."""
        first, second = self.sides
        if not (isinstance(first, (Compare, Between)) and isinstance(second, (Compare, Between))) or first.column != second.column or first.below or second.below:
            return False
        ends = first.high if isinstance(first, Between) else first.number if first.op in (LT, LE) else None
        begins = second.low if isinstance(second, Between) else second.number if second.op in (GT, GE) else None
        return ends is not None and begins is not None and (ends < begins or ends == begins and isinstance(first, Between) and isinstance(second, Between))

    @property
    def year_alone(self) -> bool:
        """A year's days, or a run of whole years', and the cells of the same column that write such a year alone ("2017"
        beside 2017-03-02)."""
        first, second = self.sides
        if not isinstance(first, InPeriod) or first.column != second.column:
            return False
        return (isinstance(second, Equals) and first.span.kind == P_YEAR and str(second.value) == first.span.start[:4]
                or isinstance(second, InYears) and second.span == first.span)

    @property
    def unnamed(self) -> bool:
        """The blank cells of a column and those of the texts that say there is none (CatalogTable.none_texts)."""
        first, second = self.sides
        return (isinstance(first, IsBlank) and not first.filled and first.column == second.column
                and (isinstance(second, Equals) and isinstance(second.value, str) or isinstance(second, OneOf) and not second.numbers))

    @property
    def parts(self) -> bool:
        """Two parts of one column's text, in their folded order, anchored alike or not."""
        first, second = self.sides
        return (isinstance(first, Contains) and isinstance(second, Contains) and first.column == second.column and not first.negated and not second.negated
                and (fold(first.text), first.anchor) < (fold(second.text), second.anchor) and fold(first.text) != fold(second.text))

    @property
    def sides(self) -> tuple:
        return (self.first, self.second)


@dataclass(frozen=True, slots=True)
class Both:
    """A line whose cell of one column holds two parts together ("job titles containing both analyst and associate",
    "talks that list both en and es": a list's items are parts of its cell's text), or holds the first and not the
    second ("talks with en but not es"). One condition of the one column, as an either of two parts is, where a
    program's conditions are otherwise of different columns. Each side is a part of that column's text (Contains),
    anchored or not, and the first is held. Where the second is held too, the two stand in the order an either's parts
    do (Either.parts), so one reading has one order; where it is not (negated), the order says which part is held.
    A blank cell holds no text and never passes, as with a part alone."""
    first: Contains
    second: Contains

    def __post_init__(self):
        if not isinstance(self.first, Contains) or not isinstance(self.second, Contains) or self.first.negated:
            raise ValueError("both of two parts of a text: the first held, the second held too or not")
        if self.first.column != self.second.column or self.first.column.position < 0 or fold(self.first.text) == fold(self.second.text):
            raise ValueError("two different parts of one column's cells")
        if not self.second.negated:
            try:
                Either(self.first, self.second)     # the one order an either takes its two parts in
            except ValueError:
                raise ValueError("two parts held together stand in the order an either's parts do") from None

    @property
    def column(self) -> Col:
        return self.first.column

    @property
    def sides(self) -> tuple:
        return (self.first, self.second)


Condition: TypeAlias = Equals | OneOf | NotEquals | Contains | InPeriod | InYears | Compare | Between | CompareLength | CompareOwn | CompareColumns | CompareLine | IsBlank | IsNumber | InSection | OnLine | Either
Condition = Condition | InHours     # a day cell's time of day in a part of the day
Condition: TypeAlias = Condition | Both
Condition: TypeAlias = Condition | CompareDays     # a line's days between two of its date columns, held against a stated number
Condition: TypeAlias = Condition | InPeriods
Condition: TypeAlias = Condition | CompareFigure     # a figure worked out from a line's number columns, held against a number
Condition: TypeAlias = Condition | FigureBetween     # either of the last two between two numbers
Condition: TypeAlias = Condition | CompareEach       # several numbers of a line, each in its own column, held to one limit


def condition_count(where: tuple) -> int:
    """How many conditions a question states for these: each one, the two sides of an either apart."""
    return sum(2 if isinstance(condition, Either) else 1 for condition in set(where) if not (isinstance(condition, Equals) and condition.whole))


def same_but_column(condition: Condition) -> tuple:
    """What a condition says of its column, the column aside: the value, the part, the bound or the period. Two of one
    kind that say the same of the copies of a column on two tables are one condition to the question."""
    said = {field.name: getattr(condition, field.name) for field in fields(condition)}
    return (type(condition).__name__, *(held for name, held in said.items() if name != "column" and not (name == "measure" and isinstance(held, Col))))


def addresses_labels(where: tuple[Condition, ...]) -> bool:
    """A condition names a printed line by its label, or the lines directly under a band: a read takes the shortest
    label among the lines kept."""
    return any(isinstance(condition, OnLine) or (isinstance(condition, InSection) and condition.direct) for condition in where)


def addresses_printed(where: tuple[Condition, ...]) -> bool:
    """The conditions keep printed lines as well as data lines: by a label, a band's direct lines, or a stated summary
    value of a long table's key column (Equals.stated)."""
    return addresses_labels(where) or any(isinstance(condition, (Equals, OneOf)) and condition.stated for condition in where)


TURNED = {GT: LT, GE: LE, LT: GT, LE: GE}     # a comparison of a figure read of its amount below zero: a deficit over 60 is a balance under -60


def stated_bound(op: str, number: float, below: str = "") -> tuple[str, ...]:
    """A bound as the question states it: its comparison and its number. Where it states the amount as how far below zero
    the figure lies ("a deficit over $60 billion" of a column of balances: below -60,000), the amount without its sign
    under the turned comparison, or under its own where the words compare the figure ("lower by a dollar or more"), and
    that it is stated so (bounds:below)."""
    if not below:
        return coordinate(SLOT_COMPARISON, op), coordinate(SLOT_NUMBER, number_text(number))
    return coordinate(SLOT_COMPARISON, TURNED.get(op, op) if below == SIZE_BELOW else op), coordinate(SLOT_NUMBER, number_text(-number)), coordinate(SLOT_BOUNDS, BELOW_ZERO)


def _quantity_coordinates(column: Col, stated: Quantity | None) -> tuple[str, ...]:
    """What a quantity stated in a unit fills beside its numbers: the unit of each and the unit the column holds, both
    the units call's to read."""
    if stated is None:
        return ()
    return (*(coordinate(SLOT_IN_UNIT, number_text(number), unit) for number, unit in zip(stated.numbers, stated.units)), coordinate(SLOT_HELD_UNIT, column.name, stated.held))


def _span_number_coordinates(measure, number: float | None) -> tuple[str, ...]:
    """The unit a number is stated in where the time between two dates is held against it, the unit the measure counts."""
    return (coordinate(SLOT_IN_UNIT, number_text(number), measure.unit),) if isinstance(measure, DaysBetween) and measure.unit is not None and number is not None else ()


def on_side(condition: Condition, side: str) -> Condition | None:
    """A column held against a number the question states, of the lines on one ``side`` of zero alone (LT below it, GT
    above it) and by how far from zero they stand: over the signed amounts of a bank statement "withdrawals over 1,000"
    are the lines below -1,000, "under 50" those between -50 and 0, and "deposits under 50" those between 0 and 50, not
    every withdrawal with them. None of a condition that states no number above zero, or one in a unit."""
    if isinstance(condition, Compare) and condition.stated is None and condition.number > 0 and condition.op != NE:
        number, kept = condition.number, condition.op == LE
        if condition.op in (LT, LE):
            return Between(condition.column, 0.0, number, open_low=True, open_high=not kept) if side == GT else Between(condition.column, -number, 0.0, open_low=not kept, open_high=True)
        return condition if side == GT else Compare(condition.column, {GT: LT, GE: LE}.get(condition.op, condition.op), -number)
    if isinstance(condition, Between) and condition.stated is None and condition.low > 0:
        return condition if side == GT else Between(condition.column, -condition.high, -condition.low, open_low=condition.open_high, open_high=condition.open_low)
    return None


def side_stated(condition: Condition) -> tuple[str, Condition] | None:
    """The side of zero a condition keeps alone, and what the question states of the lines there: on_side the other way."""
    if isinstance(condition, Compare) and condition.stated is None and condition.number:
        side = LT if condition.number < 0 else GT
        op = condition.op if side == GT else {LT: GT, LE: GE, EQ: EQ}.get(condition.op)
        return (side, Compare(condition.column, op, abs(condition.number))) if op in (GT, GE, EQ) else None
    if isinstance(condition, Between) and condition.stated is None and (condition.low >= 0 or condition.high <= 0):
        side, low, high = (GT, condition.low, condition.high) if condition.low >= 0 else (LT, -condition.high, -condition.low)
        opened = (condition.open_low, condition.open_high) if side == GT else (condition.open_high, condition.open_low)
        if low:
            return side, Between(condition.column, low, high, *opened)
        return (side, Compare(condition.column, LT if opened[1] else LE, high)) if opened[0] else None
    return None


def which_is_above(condition: Condition) -> "CompareColumns | None":
    """That the one of two columns is above the other at all, or after it: what the one less the other held above nothing
    says, or the time from the one to the other, or how far apart the two are beside which of them it is. None of any
    other condition."""
    less = condition.measure if isinstance(condition, (CompareFigure, CompareDays, FigureBetween)) else None
    less = less.measure if isinstance(less, Size) else less
    if isinstance(less, DaysBetween):
        return CompareColumns(less.end, GT, less.start, of=CELL_MOMENTS if less.timed else CELL_DAYS)
    return CompareColumns(less.left, GT, less.right) if isinstance(less, RowArithmetic) and less.op == MINUS and isinstance(less.left, Col) and isinstance(less.right, Col) and less.left != less.right else None


def whole_coordinates(condition: Condition) -> tuple[str, ...]:
    """The coordinates of a condition the cells call reads whole, the whole's name first: two cells of a line against
    each other (names.SLOT_CELLS), two figures of a line of which one is worked out (the formula call's, under the same
    slot), or what one column says of its line (names.SLOT_SAYS: the value it holds, a number
    below zero, above zero or zero, a cell filled or blank), then what the question states beside it: a multiple of the
    other cell, at least or at most it, and the number the lines on one side of zero are kept by (side_stated). Empty of
    any other condition."""
    if isinstance(condition, CompareColumns) and condition.stands is not None:
        beside = () if condition.factor is None else (coordinate(SLOT_MULTIPLE, number_text(condition.factor)), *((coordinate(SLOT_COMPARISON, condition.op),) if condition.op in (GE, LE) else ()))
        return (coordinate(SLOT_CELLS, condition.stands), *beside)
    if isinstance(condition, CompareFigure) and condition.stands is not None:
        return (coordinate(SLOT_CELLS, condition.stands),)
    said = None
    if isinstance(condition, Equals):
        said = f"={number_text(condition.value) if isinstance(condition.value, (int, float)) else fold(condition.value)}"
    elif isinstance(condition, Compare) and condition.stated is None and condition.number == 0 and condition.op in (LT, GT, EQ):
        said = f"{condition.op}0"
    elif isinstance(condition, IsBlank):
        said = ":filled" if condition.filled else ":blank"
    elif (kept := side_stated(condition)) is not None:
        side, stated = kept
        return (coordinate(SLOT_SAYS, f"{condition.column.name}{side}0"), *(name for name in condition_coordinates(stated) if slot_of(name) != SLOT_FILTER))
    return () if said is None else (coordinate(SLOT_SAYS, f"{condition.column.name}{said}"),)


def among_name(condition: Condition, slot: str = SLOT_AMONG) -> str | None:
    """The one coordinate of a condition as the among call reads it whole (names.SLOT_AMONG): one column's values kept,
    as texts or numbers each written out, as a run of numbers, one end of it open where it reaches the column's lowest or
    highest, as a period or as a part of the day. None of a condition that call can not read. As the shared call does
    (``slot`` names.SLOT_SHARED): the same, of the entries looked up on the line the question names, and besides the name
    of that line, left out."""
    kept = None
    listed = lambda values: f"[{','.join(json.dumps(fold(value), ensure_ascii=False) if isinstance(value, str) else number_text(value) for value in values)}]"     # noqa: E731
    if isinstance(condition, (Equals, OneOf)) and not condition.stated:
        kept = listed(condition.values if isinstance(condition, OneOf) else (condition.value,))
    elif isinstance(condition, NotEquals) and slot == SLOT_SHARED:
        kept = f"!{listed(condition.values)}"
    elif isinstance(condition, Compare) and condition.stated is None and condition.op in (GE, LE):
        kept = f"{number_text(condition.number)}.." if condition.op == GE else f"..{number_text(condition.number)}"
    elif isinstance(condition, Between) and condition.stated is None and not condition.open_low and not condition.open_high:
        kept = f"{number_text(condition.low)}..{number_text(condition.high)}"
    elif isinstance(condition, InPeriod):
        kept = f"p{condition.span.name}"
    elif isinstance(condition, InHours):
        kept = f"h{'' if condition.start is None else condition.start}-{'' if condition.end is None else condition.end}"
    return None if kept is None else coordinate(slot, condition.column.name, kept)


def among_condition(name: str) -> Condition:
    """The condition an among or a shared coordinate names (among_name, read back)."""
    owner, _, kept = name.split(":", 1)[1].partition("=")
    table, _, position = owner.rpartition(".")
    column = Col(table, int(position))
    if kept.startswith(("[", "!")):
        values = tuple(value if isinstance(value, str) else float(value) for value in json.loads(kept.removeprefix("!")))
        if kept.startswith("!"):
            return NotEquals(column, values[0], values[1:])
        return Equals(column, values[0]) if len(values) == 1 else OneOf(column, values)
    if kept.startswith("p"):
        return InPeriod(column, period_from_name(kept[1:]))
    if kept.startswith("h"):
        start, _, end = kept[1:].partition("-")
        return InHours(column, int(start) if start else None, int(end) if end else None)
    low, _, high = kept.partition("..")
    if low and high:
        return Between(column, float(low), float(high))
    return Compare(column, GE, float(low)) if low else Compare(column, LE, float(high))


def _held_names(measure) -> tuple[str, ...]:
    """What a condition holds a line by: its column, or each column a figure is worked out from and the figure's own name."""
    if isinstance(measure, LineAmount):
        return (amount_name(measure), coordinate(SLOT_FILTER, measure.price.name))
    own = worked_name(measure)
    return (*(coordinate(SLOT_FILTER, column.name) for column in dict.fromkeys(measure_columns(measure))), *((own,) if own is not None else ()))


def condition_coordinates(condition: Condition, read: "Callable[[Condition], tuple[str, ...]] | None" = None) -> tuple[str, ...]:
    """What a condition fills, part by part. read: how a side of an either, or of two parts held together, is named
    (scoring.condition_names); by its own parts where none is given."""
    read = read or condition_coordinates
    if isinstance(condition, Equals):
        if condition.whole:
            return ()
        value = number_text(condition.value) if isinstance(condition.value, (int, float)) else fold(condition.value)
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_VALUE, condition.column.name, value))
    if isinstance(condition, OneOf):
        return (coordinate(SLOT_FILTER, condition.column.name), *(coordinate(SLOT_VALUE, condition.column.name, number_text(value) if condition.numbers else fold(value)) for value in condition.values))
    if isinstance(condition, NotEquals):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, NE), *(coordinate(SLOT_VALUE, condition.column.name, number_text(value) if condition.numbers else fold(value)) for value in condition.values))
    if isinstance(condition, Contains) and condition.marks:     # which of the two kinds of cell, the marks call's to read: no not is stated of the cells without it
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_MARKED, condition.column.name, MARK_WITHOUT if condition.negated else MARK_WITH, fold(condition.text)))
    if isinstance(condition, Contains):
        negated = (coordinate(SLOT_COMPARISON, NE),) if condition.negated else ()
        if condition.anchor in WORDS_AT:     # the text and where it sits, as a part of a text is read, and that it stands as words of its own
            place = () if WORDS_AT[condition.anchor] == ANYWHERE else (WORDS_AT[condition.anchor],)
            return (coordinate(SLOT_FILTER, condition.column.name), *negated, coordinate(SLOT_CONTAINS, condition.column.name, fold(condition.text), *place),
                    coordinate(SLOT_AS_WORDS, AS_WORD))
        if condition.anchor != ANYWHERE and condition.anchor not in ITEMS:
            return (coordinate(SLOT_FILTER, condition.column.name), *negated, coordinate(SLOT_CONTAINS, condition.column.name, fold(condition.text), condition.anchor))
        return (coordinate(SLOT_FILTER, condition.column.name), *negated, coordinate(SLOT_CONTAINS, condition.column.name, fold(condition.text)))
    if isinstance(condition, (InPeriod, InYears)):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_PERIOD, condition.span.name))
    if isinstance(condition, InPeriods):
        return (coordinate(SLOT_FILTER, condition.column.name), *(coordinate(SLOT_PERIOD, span.name) for span in condition.spans))
    if isinstance(condition, InHours):     # the hour the part of the day starts at, the hour it ends before: each the kinds call's to read
        return (coordinate(SLOT_FILTER, condition.column.name), *((coordinate(SLOT_HOUR_FROM, condition.start),) if condition.start is not None else ()),
                *((coordinate(SLOT_HOUR_BEFORE, condition.end),) if condition.end is not None else ()))
    if isinstance(condition, Compare) and condition.stepped:     # the figure the question asks of, and the way it says it moves
        return (coordinate(SLOT_MEASURE, condition.column.name), coordinate(SLOT_STEP, STEP_FALLS if condition.op == LT else STEP_RISES))
    if isinstance(condition, Compare):
        return (coordinate(SLOT_FILTER, condition.column.name), *stated_bound(condition.op, condition.written, condition.below),
                *_quantity_coordinates(condition.column, condition.stated))
    if isinstance(condition, CompareLength):
        # one item alone, or several, is what the lists call reads of the question, whether or not it states the number
        listed = tuple(coordinate(SLOT_LISTED, how) for how, held in LISTED.items() if held == (condition.op, condition.number) and not condition.measure.characters)
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number)),
                coordinate(SLOT_LENGTH, condition.measure.unit), *listed)
    if isinstance(condition, Between):
        # Its ends as the numbers the question states and as the column's own values: where the question names both
        # ends as cells the column holds ("grades 9 through 12" over the grades 1 to 12 beside PK and KG), the range
        # scores as the pair of them does and the range question's reading decides between the two; ends the column
        # does not hold as values score nothing more (a reading scores no such value).
        ends = tuple(map(number_text, condition.written))
        if condition.below:
            bounds = [stated_bound(op, end, condition.below) if end else (coordinate(SLOT_COMPARISON, op), coordinate(SLOT_NUMBER, number_text(0)))     # zero is the sign the question tests
                      for op, end in zip(condition.ops, (condition.low, condition.high))]
            if not (condition.open_low or condition.open_high):
                bounds = [(coordinate(SLOT_COMPARISON, BETWEEN), *bound[1:]) for bound in bounds]
            return (coordinate(SLOT_FILTER, condition.column.name), *dict.fromkeys(name for bound in bounds for name in bound))
        if condition.open_low or condition.open_high:     # two bounds of one column: each number under its own comparison
            return (coordinate(SLOT_FILTER, condition.column.name), *(coordinate(SLOT_NUMBER, end) for end in ends),
                    *(coordinate(SLOT_COMPARISON, op) for op in dict.fromkeys(condition.ops)), *_quantity_coordinates(condition.column, condition.stated))
        values = () if condition.stated is not None else tuple(coordinate(SLOT_VALUE, condition.column.name, end) for end in ends)     # a quantity's ends are no cells
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, BETWEEN),
                *(coordinate(SLOT_NUMBER, end) for end in ends), *values, *_quantity_coordinates(condition.column, condition.stated))
    if isinstance(condition, CompareOwn) and condition.factor is not None:     # a multiple of the figure is a bound, of an end too
        return (*_held_names(condition.measure), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_OWN, condition.function),
                coordinate(SLOT_MULTIPLE, number_text(condition.factor)))
    if isinstance(condition, CompareOwn) and condition.deviations is not None:     # standard deviations from the average
        return (*_held_names(condition.measure), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_OWN, condition.function),
                coordinate(SLOT_DEVIATIONS, condition.deviations))
    if isinstance(condition, CompareOwn) and condition.within is not None:     # the percent as stated: 10 ("10 percent") or the share 10% is (0.1)
        return (*_held_names(condition.measure), coordinate(SLOT_OWN, condition.function), coordinate(SLOT_WITHIN, WITHIN_SHARE),
                *(coordinate(SLOT_NUMBER, stated) for stated in dict.fromkeys((number_text(condition.within), number_text(hundredth(condition.within))))))
    if isinstance(condition, CompareOwn):     # the lines at an end hold it: the question states no comparison
        compared = () if condition.function in OWN_ENDS else (coordinate(SLOT_COMPARISON, condition.op),)
        return (*_held_names(condition.measure), *compared, coordinate(SLOT_OWN, condition.function))
    if isinstance(condition, CompareColumns) and condition.of is not None:     # two texts or two dates: the columns, and how they stand, which no word of a comparison says
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_FILTER, condition.other.name), *whole_coordinates(condition))
    if isinstance(condition, CompareColumns):
        held = (coordinate(SLOT_PAIR, PAIR_OPS[condition.op]),) if condition.op in PAIR_OPS else ()     # the two figures of one cell, level or not
        multiple = () if condition.factor is None else (coordinate(SLOT_MULTIPLE, number_text(condition.factor)),)     # "at least double the fare"
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_FILTER, condition.other.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_COMPARISON, f"{condition.op}@{condition.column.name}"), *multiple, *held)
    if isinstance(condition, CompareLine):
        head = () if isinstance(condition.column, LineOrder) else (coordinate(SLOT_FILTER, condition.column.name),)
        named = coordinate(SLOT_LINE, condition.key.table, fold(condition.value)) if condition.labelled else coordinate(SLOT_VALUE, condition.key.name, fold(condition.value))
        multiple = () if condition.factor is None else (coordinate(SLOT_MULTIPLE, number_text(condition.factor)),)
        return (*head, coordinate(SLOT_COMPARISON, condition.op), named, *multiple)
    if isinstance(condition, IsBlank):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_BLANK, "filled" if condition.filled else "blank"))
    if isinstance(condition, IsNumber):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_BLANK, "number"))
    if isinstance(condition, Either):
        return (*read(condition.first), *read(condition.second), coordinate(SLOT_EITHER, EITHER_OR))
    if isinstance(condition, Both):     # its two parts, each as it reads alone (a part not held with the not it states), and which of the two the kinds call reads
        return tuple(dict.fromkeys((*read(condition.first), *read(condition.second),
                                    coordinate(SLOT_BOTH, BOTH_WITHOUT if condition.second.negated else BOTH_AND))))
    if isinstance(condition, FigureBetween):     # its figure and its two numbers, as the range between them; an end left out, each under its own comparison
        names = (*read(condition.first), *read(condition.second))
        if (condition.first.op, condition.second.op) == (GE, LE):
            higher = _higher(condition)
            names = (*(coordinate(SLOT_COMPARISON, BETWEEN) if slot_of(name) == SLOT_COMPARISON else name for name in names if not (slot_of(name) == SLOT_COMPARISON and "@" in name)),
                     *(() if higher is None else (coordinate(SLOT_COMPARISON, f"{GT}@{higher.name}"),)))
        elif (condition.first.op, condition.first.number) == (GT, 0):     # that the one is above the other at all, or after it, for which the question need write no number
            higher = _higher(condition)
            names = (*(() if higher is None else (coordinate(SLOT_COMPARISON, f"{GT}@{higher.name}"),)), *read(condition.second))
        return tuple(dict.fromkeys(names))
    if isinstance(condition, CompareDays):     # both dates, the comparison and its number, and the kind the kinds call reads
        return (coordinate(SLOT_FILTER, condition.other.name), coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op),
                coordinate(SLOT_NUMBER, number_text(condition.number)), coordinate(SLOT_APART, APART_LINES), *_span_number_coordinates(condition.apart, condition.number))
    if isinstance(condition, CompareFigure) and isinstance(condition.worked, LineAmount):     # what a line comes to, held as its price would be
        return (amount_name(condition.worked), coordinate(SLOT_FILTER, condition.worked.price.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number)))
    if isinstance(condition, CompareFigure):     # each column as a condition's, the comparison and its number, how the figure is worked out, and which of two is the first
        own = worked_name(condition.measure)
        if worked_in_steps(condition.measure):      # the figure's own name, or that of the one a column is held against; against 0 no comparison is stated
            other = worked_name(condition.measure.right)
            stated = (coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number))) if condition.number != 0 else ()
            return (own, *((other,) if other is not None else ()), *(coordinate(SLOT_FILTER, column.name) for column in dict.fromkeys(measure_columns(condition.measure))), *stated)
        apart, op = isinstance(condition.measure, Size), {Across: PLUS, PercentOf: PERCENT_OP, AverageAcross: WORKED_AVERAGE}.get(type(condition.worked)) or condition.worked.op
        first = (coordinate(SLOT_COMPARISON, f"{condition.op}@{condition.column.name}"),) if op in (MINUS, OVER) and not apart else ()     # neither of two so far apart is
        one = (coordinate(SLOT_FIGURES, FIGURES_ONE),) if apart and (condition.op, condition.number) == (EQ, 1) else ()     # what the figures call reads, stated or not
        return (*(coordinate(SLOT_FILTER, column.name) for column in dict.fromkeys(measure_columns(condition.worked))), coordinate(SLOT_COMPARISON, condition.op),
                coordinate(SLOT_NUMBER, number_text(condition.number)), *(() if op in (PERCENT_OP, WORKED_AVERAGE) else (coordinate(SLOT_FIGURES, FIGURES_LINES, op),)), *first, *one, *((own,) if own is not None else ()))
    if isinstance(condition, CompareEach):     # how many of them, which columns, the comparison and its number, and the number of them the question states
        counted = (coordinate(SLOT_NUMBER, number_text(condition.counted)),) if condition.counted is not None and condition.counted > 1 else ()
        return (coordinate(SLOT_LIMIT, condition.how), coordinate(SLOT_LIMITED, condition.column.table, peers_name(tuple(column.position for column in condition.columns))),
                coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number)), *counted)
    if isinstance(condition, InSection):
        if condition.years is not None:
            return (coordinate(SLOT_PERIOD, condition.years.name),)
        return (coordinate(SLOT_SECTION, condition.table, fold(condition.text)),)
    if condition.role is not None:
        return (coordinate(SLOT_LINE, condition.table, fold(condition.text), condition.role),)
    return (coordinate(SLOT_LINE, condition.table, fold(condition.text)),)


@dataclass(frozen=True, slots=True)
class Absent:
    """A kept line's key stands on no line of a table that holds these conditions ("the product names no customer from
    Paris has bought": the products whose name no purchase from Paris holds). by is that table's column holding the
    key's values: a column the request's links connect to the key (Catalog.identities), or the key itself on its own
    table; where reads that table's data lines and its own columns. With no condition the key stands on no line of the
    other column at all ("how many customers has never ordered anything": those whose id no order holds), which a key
    held against itself never does. A line blank in its key is in none."""
    key: Col
    by: Col
    where: tuple[Condition, ...] = ()

    def __post_init__(self):
        if not self.where and self.by == self.key:
            raise ValueError("an absence from the key's own column names the conditions no line holds")
        if any(isinstance(condition, (InSection, OnLine, Either)) or condition.column.table != self.by.table for condition in self.where):
            raise ValueError("an absence's conditions read the data lines of the table that holds its key")


def says_enough(filled: Sequence[bool], naming: Sequence[bool] = ()) -> bool:
    """Whether a line of a listing says what is asked, by which of its shown cells are filled: both of two, two or more
    of several, or one of a column that names the table's lines (``naming``). "List everyone's arrival and leaving times"
    left out the two people who had not left yet (a made-up sign-in sheet, 2026-12-26), and "what's still open, and who is
    it assigned to" the open tickets assigned to nobody, the ones it is asked for (a made-up list of tickets, round 4,
    2026-12-27), both unwarned. A line that fills one other cell alone, a heading say, says nothing of them."""
    return sum(filled) >= min(len(filled), 2) or any(full and names for full, names in zip(filled, naming))


# ------------------------------------------------------------------------------------------------------------ forms
def _times_shown(timed: tuple[Col, ...], shown: tuple[Col, ...]) -> bool:
    """Whether the columns read with their time of day are among those shown, each once."""
    return len(set(timed)) == len(timed) and all(isinstance(column, Col) and column.position >= 0 and column in shown for column in timed)


def _parts_shown(program: "Show | Rank") -> bool:
    """Whether the parts of its days a program shows are one for each shown column, each of a column of the table's own
    that is shown as its day alone."""
    return not program.parts or (len(program.parts) == len(program.shown) and any(program.parts)
                                 and all(part is None or part in DAY_SAID and isinstance(column, Col) and column.position >= 0 and column not in program.timed
                                         for column, part in zip(program.shown, program.parts)))


def end_of_days(program: "Program") -> "Agg | Breakdown | None":
    """The first or the last day a ranking shows as a part of it (Rank.own_day), alone or of each group ("what year did
    each label start"), as the figure that part is of: the earliest day of the same lines. None for any other program, and
    for a place below the top."""
    if not isinstance(program, Rank) or not program.own_day or program.several or program.nth > 1:
        return None
    function = MIN if program.direction == LOWEST else MAX
    if program.each is None:
        return Agg(function, program.measure, program.table, program.where)
    return Breakdown(function, program.measure, program.table, (program.each,), program.where, grain=program.each_grain)


def shown_as(program: "Show | Rank") -> tuple[tuple[Col, str | None], ...]:
    """Each column a program shows with the part of its day it is said as, None for one shown as its cell."""
    return tuple(zip(program.shown, program.parts or (None,) * len(program.shown)))


@dataclass(frozen=True, slots=True)
class Show:
    """The cell at a labelled line and named column (the first such line, printed lines included), or with listing=True the distinct values on the kept data lines: of one column, or of several shown columns their distinct combinations ("customer name and product name for each purchase"), each in the order its first line stands; a line blank in one of two is in none, and of three or more one that fills fewer than two of them (says_enough).

    step   AFTER reads the first data line below the first line the conditions keep, BEFORE the last data line above
           it ("who finished after Bo?"); None reads the kept line itself.
    absent a listing keeps only the lines whose key no line holding its conditions holds (Absent).
    every  a listing of every data line the conditions keep itself, in sheet order, each shown cell as the sheet wrote
           it and a blank cell blank, no line merged with another: "show all rows", shown being every one of the
           table's own columns, which its coordinates name as listing:every.
    across the shown columns are one set of peer columns the question lists, side by side on the line the conditions
           keep ("the percentages of those aged 55 to 64, 65 to 74 and 75 and over, respectively"): its coordinates
           name the set as one (peers), not a shown column each.
    magnitude states the one shown cell, a number, by its size, as a total or a calc is ("by what percentage did the
           number of data entry clerks decline" of a cell the sheet writes as -59 answers 59).
    order  a listing in its own order and not the sheet's ("the customers in alphabetical order", "the dates, latest
           first"): its first shown column's numbers or days, or its texts A to Z, the lowest first (LOWEST) or the
           highest (HIGHEST). Of every line (``every``), in the order of the column ``by`` ("sort the table by price").
    timed  the shown date columns read with the time of day each cell writes, as DateOf.timed is: "when did order 1010
           come in" is a day and a time, and the different values of such a column are its different moments ("list
           all the times Di called"), where without it they are its different days ("on which days did Di call").
    parts  the part of its day each shown column is said as (names.DAY_SAID), None for one shown as its cell, and none at
           all where every column is: "what year was Paper Boats released" is 2008 and "what day of the week" Tuesday,
           where the day itself, 2008-04-08, was served with no warning (made-up albums and staff, 2026-12-28: 1 of 13
           such questions right). The different values of such a column are its different years ("in which years did Blue
           release an album")."""
    table: str
    shown: tuple[Col, ...]
    where: tuple[Condition, ...] = ()
    listing: bool = False
    step: str | None = None
    absent: Absent | None = None
    every: bool = False
    across: bool = False
    magnitude: bool = False
    order: str | None = None
    by: Col | None = None
    timed: tuple[Col, ...] = ()
    parts: tuple[str | None, ...] = ()

    def __post_init__(self):
        if not self.shown:
            raise ValueError("a show names a column")
        if not _parts_shown(self) or self.parts and (self.every or self.across or self.magnitude):
            raise ValueError("a part of a day is one of a day the show shows")
        if self.order is not None and (self.order not in DIRECTIONS or not self.listing or self.shown[0].position < 0 or addresses_printed(self.where)):
            raise ValueError("a listing of a table's data lines stands in the order of one of its columns, the lowest first or the highest")
        if (self.by is not None) != (self.every and self.order is not None) or (self.by is not None and (self.by.table != self.table or self.by.position < 0)):
            raise ValueError("every line in order is in the order of a column of the table, and no other listing names one")
        if not _times_shown(self.timed, self.shown) or (self.timed and self.magnitude):
            raise ValueError("a cell read with its time of day is one the show shows")
        if self.listing and len(set(self.shown)) != len(self.shown):
            raise ValueError("a list shows each column once")
        if self.step is not None and (self.step not in (AFTER, BEFORE) or self.listing or not self.where):
            raise ValueError("a neighbouring line is after or before the line a read's conditions keep")
        if self.absent is not None and (not self.listing or self.absent.key.table != self.table or addresses_printed(self.where)):
            raise ValueError("an absence keeps the data lines of a listing by their own key")
        if self.every and (not self.listing or self.absent is not None or addresses_printed(self.where) or any(column.table != self.table or column.position == SECTION for column in self.shown)):
            raise ValueError("every column is a listing of its own table's data lines")
        if self.across and (len(set(self.shown)) < 2 or len(set(self.shown)) != len(self.shown) or self.listing or self.step is not None
                            or any(not isinstance(column, Col) or column.table != self.table or column.position < 0 for column in self.shown)):
            raise ValueError("columns shown across are two or more of the table's own, each once, on one line")
        if self.magnitude and (len(self.shown) != 1 or self.listing or self.across or not isinstance(self.shown[0], Col) or self.shown[0].position < 0):
            raise ValueError("a cell stated by its size is one cell of one of the table's columns")


@dataclass(frozen=True, slots=True)
class Taken:
    """Lines taken by where they stand, before a figure reads them: the ``count`` data lines that stand first (FIRST)
    or last (LAST) as the sheet lists them. A total, an average, a lowest or a highest reads the first of the lines
    its conditions keep ("the average attendance of the first three home games"); a count takes the table's first
    lines and counts those its conditions keep ("how many of the first ten games were wins"). Where there are no more
    lines than ``count``, all are taken.
    Or lines taken by the figure's own number (HIGHEST, LOWEST; ``by_number``): of the lines the conditions keep, the
    ``count`` that hold the highest (or the lowest) numbers of the figure's measure, as a spreadsheet's
    SUM(LARGE(range, {1, 2, 3})) reads them. "What is the total of the three highest age values" was answered with a
    list of three lines, and "what is the average of the five highest age values" with the average of the ages above
    5 (the generated sweep, 2026-12-23: none of 10 right). Each line is one number, so two lines holding the same
    number are two of the count; of the lines that tie for the last place those the sheet lists first are taken, the
    figure the same whichever are. A blank or a text cell is never taken, and where no more lines hold a number than
    ``count``, all that hold one are taken.
    Or lines taken by another column's values (HIGHEST, LOWEST with ``by``): of the lines the conditions keep, the
    ``count`` that hold the highest (or the lowest) values of column ``by``, a number column by its numbers and a date
    column by its days, the latest (or the earliest) first, and in a column whose cells write a time of day by the time
    on that day too. "What is the average tmin of the 10 days with the latest fecha" was answered with the average of
    tmin where fecha holds "10", and "what is the average views of the 10 talks with the latest recorded date" with the
    average of views (the generated sweep over DataBench's training tables, 2026-12-23: none of 10 right, each marked
    very likely wrong). A line with no value in ``by`` is never taken; of the lines that tie for the last place those
    the sheet lists first are taken; where no more lines hold a value than ``count``, all that hold one are taken. The
    figure reads its own measure on the lines taken, a blank or a text cell among them skipped."""
    end: str
    count: int
    by: Col | None = None

    def __post_init__(self):
        if self.end not in (*ORDER_ENDS, *DIRECTIONS) or not isinstance(self.count, int) or self.count < 2:
            raise ValueError("lines are taken from the first or the last of a table, or by the highest or the lowest numbers of a figure's own measure, two or more of them")
        if self.by is not None and (self.end not in DIRECTIONS or not isinstance(self.by, Col) or self.by.position < 0):
            raise ValueError("lines taken by another column's values are those of its highest or its lowest values, of one of the table's own columns")

    @property
    def by_number(self) -> bool:
        """Whether the lines are taken by the figure's own number (the highest or the lowest), not by where they stand."""
        return self.end in DIRECTIONS and self.by is None

    @property
    def by_column(self) -> bool:
        """Whether the lines are taken by another column's values (``by``), not by the figure's own number or by where they stand."""
        return self.by is not None


SUMMED_IN = (COUNT, *NUMBER_AGGREGATES)     # the figures read with a long table's summary lines as well as without (Agg.summaries)


# The figures that a second line naming the same thing changes. The highest, the lowest and the number of different values of
# a fact another tab holds are the same whether a thing is read once or for every line that names it, and a count of lines is of lines.
READ_ONCE = (SUM, AVG, RATIO, *SERIES_AGGREGATES, PERCENTILE)


def _read_once(program: "Agg | Rank | Breakdown | Groups", functions: tuple[str | None, ...], otherwise: bool = False) -> None:
    """What a figure of the things a column of its lines names is (``once``): each thing the kept lines name, or a
    group's lines, read once, however many of them name it. "What is the total salary of everyone who took a holiday"
    is of the people the leaves' lines name, and the salary stands on the staff's tab: read for every leave, those who took
    two counted twice, 230,000 for 141,000 (made-up sheets, 2026-12-29). The lines behind it are the ones the conditions
    keep, so a condition reads each of them as it does without. ``otherwise``: the figure takes its lines in a
    way of its own (cell by cell, by their place, by an absence)."""
    if program.once is not None and (otherwise or program.once.table != program.table or program.once.position < 0 or not set(functions) <= set(READ_ONCE) or addresses_printed(program.where)):
        raise ValueError("a figure of things each read once is a total, an average or another figure that a second line naming one would change, of its table's data lines")


@dataclass(frozen=True, slots=True)
class Agg:
    """f of a measure over the data lines the conditions keep. Blanks and text cells are skipped; count takes no measure, a distinct count a column. magnitude states the result by its size.
    A median (MEDIAN) is the middle of the kept numbers, the mean of the two middle ones of an even count; a standard deviation (DEVIATION) is the sample's, as a spreadsheet's STDEV, and of fewer than two numbers there is none.
    A percentile (PERCENTILE) is the number ``level`` percent of the way up a column's kept numbers in their order, as a spreadsheet's PERCENTILE: the one at position level / 100 x (count - 1), and between two positions the lower number and that share of the step up; of no numbers there is none.
    A correlation (CORRELATION) is Pearson's between the column and another (``also``) over the kept lines holding a number in both, as a spreadsheet's CORREL; of fewer than two such lines, or where either column holds one number throughout, there is none.
    The longest run (LONGEST_RUN) counts too, but only the most data lines in a row, as the sheet lists them, that all the conditions keep: a line they do not keep ends a run ("how many consecutive wins"), and 0 when none does.
    cells: an average, a lowest or a highest of peer columns (an Across measure) read cell by cell, each filled cell of those columns on the kept lines one number ("the average across the ten years" of one line is a tenth of their sum), where without it each kept line is one number, its columns added.
    summaries: a count, a total, an average, a lowest or a highest over every line the conditions keep, the printed lines
    among them: on a long table whose key column states some of its values as summaries of the others ("Statewide"
    beside the counties, S_KEY_STATED), "how many records in the dataset" counts the summary lines and "how many age
    groups" does not. Which values are summaries rests on the loading's group question alone, no sum showing it, so
    both readings are built for every such figure where the conditions keep a summary line, each read-as says which
    (output._summary_clause), and the reading without them carries the group question's probability
    (index.stated_probability; the Accuracy review, 2026-12-16)."""
    function: str
    measure: Measure | None
    table: str
    where: tuple[Condition, ...] = ()
    magnitude: bool = False
    taken: Taken | None = None     # the figure reads lines taken by place (Taken), not every line the conditions keep
    cells: bool = False
    summaries: bool = False
    items: bool = False     # a distinct count of a list column's items, each item a value ("how many unique speakers"; CatalogTable.items)
    # a distinct count of a date column's years (GRAIN_YEAR) or year-months (GRAIN_MONTH), not of its days: "how many
    # different years does the published date cover" was answered with a figure for each year (the generated sweep,
    # 2026-12-23: none of 8 right)
    grain: str | None = None
    # a distinct count of the pairs the column's values make with another column's on the kept lines: "how many
    # different combinations of sex and chest pain type are there" was answered with one column's different values
    # (the generated sweep, 2026-12-23: none of 17 right). A line blank in either column is in no pair.
    # Of a CORRELATION, the other number column: "what is the correlation between pregnancies and glucose" was
    # answered with one column's average or a figure for each of its values (the generated sweep, 2026-12-23: none of
    # 31 right). A line with no number in either column is in no pair.
    also: Col | None = None
    # the percent of a PERCENTILE, a whole number from 1 to 99: "what is the 90th percentile of ladder score" was
    # answered with the column's average (the generated sweep, 2026-12-23: 34 of 35 so, each warned)
    level: int | None = None
    # the figure reads only the lines whose key no line holding an absence's conditions holds (Absent), as a listing
    # does: "how many customers has never ordered anything from us" was answered 0, the customers whose own id is
    # blank, where 17 are on no order (2026-12-25)
    absent: Absent | None = None
    once: Col | None = None     # each thing this key column names read once, however many of the kept lines name it (_read_once)

    def __post_init__(self):
        _read_once(self, (self.function,), self.cells or self.taken is not None or self.absent is not None or self.summaries)
        if self.absent is not None and (self.function not in SUMMED_IN and self.function != COUNT_DISTINCT or self.function != COUNT and not isinstance(self.measure, Col)
                                        or self.absent.key.table != self.table or self.magnitude or self.taken is not None or self.cells or self.summaries or self.items
                                        or self.grain is not None or self.also is not None or addresses_printed(self.where)):
            raise ValueError("an absence keeps the data lines a count or a figure of a column reads by their own key")
        # the number of the table's own columns (COLUMN_COUNT): "how many columns does the sheet have" was answered
        # with its number of lines (the generated sweep, 2026-12-23: none of 47 right). A fact of the sheet itself, of
        # no line, no measure and no condition
        if self.function == COLUMN_COUNT:
            if (self.measure is not None or self.where or self.magnitude or self.taken is not None or self.cells or self.summaries or self.items
                    or self.grain is not None or self.also is not None or self.level is not None):
                raise ValueError("the number of a table's own columns reads no line, no measure and no condition")
            return
        if self.function in (PERCENTILE, CORRELATION):
            if (not isinstance(self.measure, Col) or self.measure.position < 0 or self.measure.table != self.table or self.magnitude or self.taken is not None or self.cells
                    or self.summaries or self.items or self.grain is not None):
                raise ValueError("a percentile or a correlation reads the table's own columns over the lines its conditions keep, and nothing else")
            if self.function == PERCENTILE and (self.also is not None or isinstance(self.level, bool) or not isinstance(self.level, int) or not 1 <= self.level <= 99):
                raise ValueError("a percentile is of one column, at a whole percent from 1 to 99")
            if self.function == CORRELATION and (self.level is not None or not isinstance(self.also, Col) or self.also == self.measure or self.also.table != self.table
                                                 or self.also.position < 0):
                raise ValueError("a correlation is of two different columns of the table")
            return
        if self.level is not None:
            raise ValueError("a percent of the way up a column's numbers is a percentile's alone")
        if self.also is not None and (self.function != COUNT_DISTINCT or not isinstance(self.measure, Col) or self.also == self.measure or self.also.table != self.table
                                      or min(self.also.position, self.measure.position) < 0 or self.items or self.grain is not None or self.magnitude or self.summaries
                                      or self.cells or self.taken is not None or addresses_labels(self.where)):
            raise ValueError("the pairs two columns of the table make on its lines are counted apart, and nothing else")
        if self.grain is not None and (not (self.grain in BREAKDOWN_GRAINS or groups_held(self.grain)) or self.function != COUNT_DISTINCT or self.items or self.magnitude or self.summaries):
            raise ValueError("a date column's years or months, or a column's groups no column lists, are counted apart, and nothing else")
        if self.summaries and (self.function not in SUMMED_IN or self.cells or self.taken is not None or addresses_printed(self.where)):
            raise ValueError("a figure of every line the conditions keep reads the summary lines beside the lines they stand for")
        if isinstance(self.measure, DateOf) and (self.function not in (MIN, MAX) or self.cells or self.magnitude or self.summaries or self.taken is not None):
            raise ValueError("of a date column's days a figure is the earliest or the latest")
        if isinstance(self.measure, (DaysBetween, YearsBetween)) and (self.function not in (*NUMBER_AGGREGATES, *SERIES_AGGREGATES) or measure_columns(self.measure)[0].table != self.table or self.cells or self.magnitude
                                                      or self.summaries or self.taken is not None or addresses_labels(self.where)):
            raise ValueError("of the days between a line's two dates a figure is their average, highest, lowest, median, total or standard deviation over the data lines kept")
        if isinstance(self.measure, InUnit) and (self.function not in (*NUMBER_AGGREGATES, *SERIES_AGGREGATES) or self.measure.column.table != self.table or self.cells
                                                 or self.magnitude or self.taken is not None):
            raise ValueError("of a column's figures in another unit a figure is their average, highest, lowest, median, total or standard deviation")
        if self.items and (self.function != COUNT_DISTINCT or self.cells or self.magnitude or self.taken is not None):
            raise ValueError("a list's items are counted apart, and nothing else")
        if self.cells and (self.function not in CELL_AGGREGATES or not isinstance(self.measure, Across) or self.magnitude or self.taken is not None):
            raise ValueError("cell by cell reads an average, a lowest or a highest of peer columns")
        if self.taken is not None and (self.function not in (*NUMBER_AGGREGATES, COUNT) or self.magnitude or addresses_labels(self.where)
                                       or (self.function == COUNT and not self.where)):
            raise ValueError("lines taken by place give a total, an average, a lowest or a highest, or a count of those a condition keeps")
        if self.taken is not None and self.taken.by_number and (self.function not in NUMBER_AGGREGATES or not isinstance(self.measure, Col) or self.measure.position < 0
                                                                 or self.measure.table != self.table):
            raise ValueError("the lines holding the highest or the lowest numbers of a figure's own measure give a total, an average, a lowest or a highest of one of the table's columns")
        if self.taken is not None and self.taken.by_column and (self.function not in NUMBER_AGGREGATES or not isinstance(self.measure, Col) or self.measure.position < 0
                                                                 or self.measure.table != self.table or self.taken.by.table != self.table or self.taken.by == self.measure):
            raise ValueError("the lines holding another column's highest or lowest values give a total, an average, a lowest or a highest of one other column of the table")
        if self.function == LONGEST_RUN:
            if self.measure is not None or not self.where or self.magnitude or addresses_printed(self.where):
                raise ValueError("a longest run counts data lines a condition keeps, and nothing else")
            return
        if self.function == RATIO:
            if not one_over_another(self.measure) or self.magnitude:
                raise ValueError("the totals of the two parts of one figure over another, and nothing else")
            return
        if self.function not in (*AGGREGATES, *SERIES_AGGREGATES):
            raise ValueError(f"unknown aggregate: {self.function}")
        if self.function in SERIES_AGGREGATES and self.magnitude:
            raise ValueError("a median or a standard deviation is not stated by its size")
        if (self.function == COUNT) != (self.measure is None):
            raise ValueError("count alone takes no measure")
        if self.function == COUNT_DISTINCT and not isinstance(self.measure, Col):
            raise ValueError("a distinct count reads a column")


def ranges_of_a_number(grain: str | None) -> bool:
    """Whether a key's groups are ranges of its own numbers. A figure of those same numbers says something of them ("total
    payroll for each salary band"), as it does of no group a column's own values make."""
    return grain is not None and grain.partition(":")[0] in (GRAIN_WIDTH, GRAIN_RANGES)


def groups_held(grain: str | None) -> bool:
    """Whether a grain names groups no column lists (names.GROUP_GRAINS) as they must be spelled: a day's group by its
    name alone, equally long runs of years and equally wide ranges by a width above 0, stated ranges by two or more in
    ascending order, a number alone one of them ("0, 1-5, 6+")."""
    if not worked_group(grain):
        return False
    kind, _, spelled = grain.partition(":")
    if kind in DAY_GROUPS:
        return not spelled
    if kind != GRAIN_RANGES:
        return float(spelled) > 0
    bands = bands_named(spelled)
    return len(bands) > 1 and all(band.low < band.high or band.held and band.low == band.high for band in bands) and all(before.high <= after.low for before, after in zip(bands, bands[1:]))


@dataclass(frozen=True, slots=True)
class Named:
    """The line or the group a value names: the group whose key is the value, or the first data line whose cell of the
    column is, among the lines a program's conditions keep."""
    column: Col
    value: str


def _counted_beside(measure, table: str, keys: tuple[Col, ...]) -> bool:
    """Whether a measure is a column of the table whose different values can be counted for each group of the keys: a
    column of cells, and none of the keys."""
    return isinstance(measure, Col) and measure.table == table and measure.position >= 0 and measure not in keys


@dataclass(frozen=True, slots=True)
class Rank:
    """The top line, group or peer column; every tied one is kept.

    line   shown columns of the line(s) with the top measure; with no shown column (several lines ranked by a prose
           column's Words, which no column holds) the figures themselves.
    group  the key whose lines give the top f(measure), or the top count when function is count.
    peer   which of the peer columns (positions) holds the top sum across the kept lines, or with mark the most cells equal to it.
    by_size ranks groups and peers by size, the sign dropped; a line's size is a Size measure.
    count  how many lines, groups or peer columns the question asks for ("the 5 oldest", "which three states", the states
           a column each): one keeps every tied top; more keeps exactly that many, fewer peer columns than it compares,
           ties broken by sheet order (a line or a peer column) or by the key (a group).
    grain  a group rank's key is a date column grouped by its year-month, its year or its month of any year (GRAINS:
           "which year had the most hires", "which month were the most games played"), the group's cell '2026-08', 2026,
           or the month as the column writes it ("October"; its number where the cells name it in digits alone, 10);
           None groups by the key's values. Or the groups no column lists (names.GROUP_GRAINS): a date key's quarters,
           half-years, weeks or runs of years ("which quarter had the highest total"), weekdays against weekends, a
           number key's ranges, equally wide ("which ten-year age group gives the most") or as the question writes them
           ("the most common age range (0-18, 18-30, 30-50, 50+)"), a line in none of them in no group.
    nth    the place of the ranking the answer stands at: 1, its top with every tied one; above 1, the one line or
           group that stands there alone ("the second highest rent", "the third most common category"), the places
           before it skipped, a tie broken by sheet order (a line) or by the key (a group). Up to NTH_MOST. Where the
           question asks the column's own number at that place and no line beside it (``values``: the line shows the
           column it ranks, alone), the places are the column's different numbers: "the second highest age" of two
           patients of 77 and one of 76 is 76, where the second line is the other patient of 77.
    tie    the order the question states for lines or groups that tie on the measure (TIES: up, A to Z or the lowest
           first; down, Z to A or the highest first): a line's first shown column, or a group's key, in that order breaks
           them ("If you find a tie then keep the highest IDs", "If there is a tie use reverse alphabetical order"), and a
           rank of one keeps exactly one line or group, the first in that order, where without it every tied one is kept.
           None: ties as above.
    items  a group rank's key is a list column (CatalogTable.list_columns) whose cells' items are its groups, each line
           counted once for each item it holds ("the most mentioned user", "the top 4 mentioned names": the items of
           "['Alice', 'Bob']" are Alice and Bob, where its whole cell is one group without it); a count alone.
    figure a group rank answers with the top group's figure, the group beside it ("how many songs were released in the
           year with the most releases" is 489, of 2020): the same ranking, the figure the answer where the question
           asks a number. One group, the top one.
    place  the ranking answers with the place the named line or group holds in it (Named), 1 the top in the rank's
           direction, in place of the top itself ("where does Alabama rank among states by number of tornadoes"): one
           more than the lines or groups that stand before it, so tied ones share a place and the next place after two
           tied at 3 is 5, as a spreadsheet's RANK counts. A group is named by a value of the key; a line by a value of
           another column and shows no column, the place being the answer; the lines the value names are counted
           with those that stand before the first of them, so a line has a place where the value names it alone, which
           is where the decoder builds one (decoder._line_place). A line or group that is not among those ranked, or
           has no figure, has no place: no answer.
    also   a group rank's second key: the groups are the pairs the key's values make with this column's on the kept
           lines ("which pair of sex and chest pain type has the most patients", "the most common combination of
           education and marital status"), a line blank in either in no pair; the answer shows both cells, the key's
           first. A tie among several pairs asked, or at a place below the top, is broken by the key, then by this one.
    every  the whole ranking and not its top: every line, group or peer column that holds a figure, in the direction's
           order, tied ones by sheet order (a line or a peer column) or by the key (a group), or as the question states
           (``tie``). "Rank the players by touchdowns", "list the shippers from most orders to fewest" and "products from
           cheapest to most expensive" had no form until 2026-12-25: the list in sheet order was answered, or the top one.
    second the groups of the second key, as ``grain`` is of the first ("which month and region had the highest total",
           "the busiest day of the week and hour"), as a breakdown's second grain (Breakdown).
    each   the ranking is asked inside every group this column makes of the kept lines ("who is the highest paid
           employee in each department", "each customer's latest order", "the best-selling product of every region"), not
           over all of them: the number asked, the place and the ties hold inside each group, the answer gives the group's
           cell before each of its rows, and the groups stand in the order of their cells. A line blank in it is in none.
    each_grain  the groups of that column, as ``grain`` is of a key's ("the top seller of each month"); never ranges of a
           number, whose texts do not stand in the order of their numbers.
    apart  ``each`` is the column that names the currency the ranked amounts are in, as a breakdown's unit is: amounts in
           different currencies have no order among them, so the ranking, a whole one (``every``) too, is inside each.
           The currency is the sheet's, not the question's: it fills no coordinate and makes no list of an answer.
    timed  a line's shown date columns read with the time of day each cell writes, as Show.timed ("what time was the
           longest call made").
    parts  the part of its day each of a line's shown columns is said as, as Show.parts ("what year did the best-selling
           album come out", "in what year was the first one released").
    ends   both ends of the ranking: every line, group or peer column whose figure is the highest, then every one whose
           figure is the lowest, each with its figure. "Which region had the most revenue and which had the least?" was
           answered with one of the two (2026-12-26).
    power  its figures in the size the question names for them ("the five biggest deals, in thousands"), by the size's
           power of ten (STATED_SIZES), and written, the power of ten the sheet writes them in (engine/program/units.py):
           the same lines, groups or columns in the same order, each figure over that size. 0: as the sheet writes them.
    blanks a peer rank of the table's own columns (no peers named: each of them, no split part and no column a link
           reaches) by their blank cells over the data lines, the most first, every tied column kept ("which column
           has the most missing values"); a blank is what IsBlank reads. A column with no blank cell has none to
           count, so none is the answer where no column holds one, and the fewest is no ranking of this.
    """
    entity: str
    table: str
    direction: str = HIGHEST
    where: tuple[Condition, ...] = ()
    measure: "Measure | GroupCalc | None" = None
    shown: tuple[Col, ...] = ()
    key: Col | None = None
    function: str | None = None
    peers: tuple[int, ...] = ()
    by_size: bool = False
    mark: str | None = None
    count: int = 1
    grain: str | None = None
    nth: int = 1
    tie: str | None = None
    items: bool = False
    figure: bool = False
    place: Named | None = None
    also: Col | None = None
    # the table's own columns ranked by their blank cells: "which column has the most missing values" was answered by
    # the column with the highest total or the most of some text (the generated sweep, 2026-12-23: 3 of 29 right)
    blanks: bool = False
    # a group rank ranks only the groups of its key a figure of their own keeps (Groups, over the same key and lines):
    # "I only care about cuisines with at least 100 restaurants. Which of those gets the best average review" was
    # answered with the best cuisine of any size, over the restaurants whose id is at least 100 (2026-12-25)
    kept: "Groups | None" = None
    every: bool = False
    second: str | None = None
    each: Col | None = None
    each_grain: str | None = None
    apart: bool = False
    timed: tuple[Col, ...] = ()
    ends: bool = False
    power: int = 0
    written: int = 0
    parts: tuple[str | None, ...] = ()
    once: Col | None = None     # each thing this key column names read once in a group's figure (_read_once)

    @property
    def several(self) -> bool:
        """Whether the ranking answers with more than its top or one place: so many of them, every one, or both ends."""
        return self.count > 1 or self.every or self.ends

    @property
    def most(self) -> int | None:
        """How many of the ranking the answer keeps; None where it is every one."""
        return None if self.every else self.count

    @property
    def own_day(self) -> bool:
        """Whether the day it ranks lines by is the day it shows, said as a part of it ("what year was the first album
        released"): tied lines hold one day, so one of them stands for them."""
        return bool(self.parts) and isinstance(self.measure, DateOf) and self.shown == (self.measure.column,)

    @property
    def values(self) -> bool:
        """A place below the top asked of the column's own number (``nth``): its places are the column's different
        numbers, each once. A tie the question states an order for is among lines, and so is any line shown beside."""
        return self.entity == ENTITY_LINE and self.nth > 1 and self.tie is None and isinstance(self.measure, Col) and self.shown == (self.measure,)

    def __post_init__(self):
        _read_once(self, (self.function,), self.entity != ENTITY_GROUP or self.kept is not None)
        if not _times_shown(self.timed, self.shown) or (self.timed and self.entity != ENTITY_LINE):
            raise ValueError("a cell read with its time of day is one a ranking of lines shows")
        if not _parts_shown(self) or self.parts and (self.entity != ENTITY_LINE or self.tie is not None and self.parts[0] is not None):
            raise ValueError("a part of a day is one of a day a ranking of lines shows")
        _in_a_size(self, self.place is None and not self.blanks and not isinstance(self.measure, (LineOrder, DateOf)))
        if (self.function == GROUP_CALC) != isinstance(self.measure, GroupCalc):
            raise ValueError("a figure worked out for each group is a calculation of two of the group's figures")
        if self.function == GROUP_CALC and (self.entity != ENTITY_GROUP or self.also is not None or self.place is not None or self.items or self.measure.table != self.table
                                            or addresses_printed(self.where)):
            raise ValueError("a figure worked out for each group ranks one key's groups of data lines, and nothing else")
        if self.second is not None and (self.also is None or not (self.second in GRAINS or groups_held(self.second))):
            raise ValueError("a second grain is of a pair's second key, as the first is of its first")
        if self.also is not None and (self.entity != ENTITY_GROUP or self.key is None or not makes_pairs(self.key, self.grain, self.also, self.second) or self.also.table != self.table
                                      or min(self.also.position, self.key.position) < 0 or self.items or self.place is not None
                                      or self.tie is not None or self.figure or self.by_size or addresses_labels(self.where)):
            raise ValueError("a second key ranks the pairs two columns of the table make on its lines, by a count or a figure, and nothing else")
        if self.every and (self.count != 1 or self.nth != 1 or self.place is not None or self.figure or self.blanks or self.mark is not None or isinstance(self.measure, LineOrder)
                           or (self.entity == ENTITY_LINE and not self.shown) or self.each is not None and not self.apart):
            raise ValueError("a whole ranking is every line, group or peer column in the order of a figure, and no place or number of it")
        if self.ends and (self.direction != HIGHEST or self.count != 1 or self.nth != 1 or self.every or self.place is not None or self.figure or self.blanks or self.mark is not None or self.tie is not None
                          or self.items or self.also is not None or self.kept is not None or self.by_size or self.each is not None or isinstance(self.measure, LineOrder) or (self.entity == ENTITY_LINE and not self.shown)):
            raise ValueError("both ends of a ranking are the lines, groups or peer columns of its highest and its lowest figure, the highest first, and no place or number of it")
        if self.kept is not None and (self.entity != ENTITY_GROUP or self.kept.listing or (self.kept.table, self.kept.key, self.kept.where) != (self.table, self.key, self.where)
                                      or self.function not in (COUNT, *NUMBER_AGGREGATES) or not (self.measure is None or isinstance(self.measure, Col)) or self.measure == self.key
                                      or self.grain is not None or self.items or self.place is not None or self.also is not None or self.by_size or self.each is not None):
            raise ValueError("the groups ranked are those of the ranking's own key and lines a figure of theirs keeps, by a count or a figure of one other column")
        if self.each is None and self.each_grain is not None:
            raise ValueError("a grain of the groups a ranking is asked inside is of a column that makes them")
        if self.apart and (self.each is None or self.each_grain is not None):
            raise ValueError("amounts in different currencies are ranked inside each value of the column that names theirs")
        if self.each is not None and (self.entity not in (ENTITY_LINE, ENTITY_GROUP) or self.each.table != self.table or (self.each.position == SECTION and self.each_grain is not None)
                                      or self.also is not None or self.place is not None or self.figure or self.items or addresses_printed(self.where)
                                      or not (self.each_grain is None or self.each_grain in (*BREAKDOWN_GRAINS, GRAIN_WEEKDAY, GRAIN_HOUR) or groups_held(self.each_grain))
                                      or ranges_of_a_number(self.each_grain) or (self.each_grain is None and self.each in self.shown and self.each not in self.timed)
                                      or (self.key is not None and not held_inside(self.each, self.each_grain, self.key, self.grain))):
            raise ValueError("a ranking inside each group ranks the group's data lines, or another key's groups among them, and nothing else")
        if self.place is not None:
            if (self.entity not in (ENTITY_LINE, ENTITY_GROUP) or self.count != 1 or self.nth != 1 or self.tie is not None or self.figure or self.items
                    or self.by_size or self.mark is not None or not (self.grain is None or self.grain == GRAIN_YEAR or groups_held(self.grain))
                    or isinstance(self.measure, LineOrder) or self.shown
                    or not isinstance(self.place.value, str) or self.place.column.table != self.table or self.place.column.position < 0
                    or addresses_labels(self.where)):
                raise ValueError("a place is the one a named line or group holds among the lines ranked by a figure, and nothing is shown beside it")
            if self.entity == ENTITY_GROUP and self.place.column != self.key:
                raise ValueError("a group's place names a value of the ranking's key")
        if self.figure and (self.entity != ENTITY_GROUP or self.count != 1 or self.nth != 1):
            raise ValueError("the figure of a ranking is its top group's, and nothing else")
        if self.items and (self.entity != ENTITY_GROUP or self.function != COUNT or self.grain is not None or self.by_size):
            raise ValueError("a list's items are counted as the groups of a group rank, and nothing else")
        if self.tie is not None and (self.tie not in TIES or self.entity == ENTITY_PEER or self.mark is not None or isinstance(self.measure, LineOrder)
                                     or (self.entity == ENTITY_LINE and (not self.shown or self.shown[0].position < 0))):
            raise ValueError("a stated order for ties breaks a ranking of lines by a shown column of the table, or of groups by their key")
        if self.grain is not None and (not (self.grain in GRAINS or groups_held(self.grain)) or self.entity != ENTITY_GROUP):
            raise ValueError("only a group rank groups a date key by its year-month, year, month of any year or day of the week, or a key by groups no column lists")
        if type(self.nth) is not int or not 1 <= self.nth <= NTH_MOST:
            raise ValueError("a rank's place is the first to the fifth")
        if self.nth > 1 and (self.count != 1 or self.entity == ENTITY_PEER or self.mark is not None):
            raise ValueError("the nth of a ranking is one line or one group, ranked by a figure or by where the line stands")
        if not isinstance(self.count, int) or self.count < 1 or (self.count > 1 and self.entity == ENTITY_PEER and self.count >= len(self.peers)):
            raise ValueError("a rank keeps one or more lines or groups, or fewer peer columns than it compares")
        if self.entity not in RANK_ENTITIES:
            raise ValueError(f"unknown rank entity: {self.entity}")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"unknown direction: {self.direction}")
        if self.entity == ENTITY_LINE and (self.measure is None or (not self.shown and self.place is None and not (self.count > 1 and isinstance(self.measure, Words)))):
            raise ValueError("a line rank shows a column and ranks a measure; only several lines ranked by words may show the words alone, and a place shows none")
        if self.entity == ENTITY_GROUP:
            if self.key is None or self.function not in (*NUMBER_AGGREGATES, COUNT, COUNT_DISTINCT, RATIO, *SERIES_AGGREGATES, GROUP_CALC) or (self.function == COUNT) != (self.measure is None):
                raise ValueError("a group rank needs a key, and a function over a measure or a count")
            if self.function == COUNT_DISTINCT and (not _counted_beside(self.measure, self.table, (self.key,)) or self.by_size or self.also is not None or self.place is not None or addresses_printed(self.where)):
                raise ValueError("a key's groups are ranked by how many different values of another column their data lines hold, and nothing else")
            if self.function == RATIO and (not one_over_another(self.measure) or self.by_size or self.also is not None):
                raise ValueError("the totals of the two parts of one figure over another rank a key's groups, and nothing else")
            if self.function in SERIES_AGGREGATES and (not isinstance(self.measure, Col) or self.by_size or self.figure or self.items or self.also is not None or self.place is not None):
                raise ValueError("a median or a standard deviation ranks a key's groups by a number column, and nothing else")
        if self.blanks:
            if (self.entity != ENTITY_PEER or self.peers or self.direction != HIGHEST or self.where or self.measure is not None or self.function is not None
                    or self.mark is not None or self.by_size or self.count != 1 or self.shown or self.key is not None):
                raise ValueError("the table's own columns are ranked by their blank cells over every data line, the most first, and nothing else")
            return
        if self.entity == ENTITY_PEER and not self.peers:
            raise ValueError("a peer rank needs its peers")


@dataclass(frozen=True, slots=True)
class Calc:
    """The difference, sum or ratio of two programs that each give one number. magnitude states the result by its size.
    powers: two figures written in two units of magnitude, worked out in full (RowArithmetic.powers).
    unit: the time between a date column's two ends (day_spread) told in that unit of time, None in days; to the second
    where its days are read with the time of day their cells write (DateOf.timed). "How many hours passed between the
    first call and the last call" and "how many weeks are there between" the two were answered with the longest call
    less the shortest one (the made-up sheets of times, 2026-12-25)."""
    left: "Program"
    op: str
    right: "Program"
    magnitude: bool = False
    powers: tuple[int, int] = (0, 0)
    unit: str | None = None

    def __post_init__(self):
        if self.op not in CALC_OPS:
            raise ValueError(f"unknown calc operator: {self.op}")
        _powers_of_ten(self.powers)
        spread = day_spread(self)
        if self.unit is not None and (self.unit not in SPANS or not spread) or spread and self.unit is None and self.left.measure.timed:
            raise ValueError("the time between a date column's two ends is told in a unit of time, and nothing else is")
        if group_gap(self) is not None:     # the two ends of one ranking of groups, each one number (group_gap)
            return
        for side in (self.left, self.right):
            if not isinstance(side, (Show, Agg, Calc)) or (isinstance(side, Show) and (side.listing or len(side.shown) != 1)):
                raise ValueError("a calc reads two programs of one number each")


@dataclass(frozen=True, slots=True)
class GroupCalc:
    """A figure worked out for each group of a key, out of two figures of the group's own lines: what a breakdown gives
    each group, or a group rank ranks them by, in place of one aggregate. "What percentage of orders were returned in
    each region" was answered with each region's count, "which region has the highest return rate" by the count too, and
    "for each region, how much more was sold in march than in january" with one of the two months (the made-up sheets of
    the review, 2026-12-25: 17 of 54 such questions right, 12 of them the controls that ask no calculation).

    calc    one figure less or over another, each an aggregate of the group's lines (a count, a total, an average, a
            lowest or a highest), or the change from one to the other as a share of the first (change_sides). Each
            figure's ``where`` holds the conditions it alone reads: the lines both read are the program's own ``where``.
              returned over all               COUNT where Status is Returned, over COUNT
              March less January              SUM(Amount) where Date is in March, less SUM(Amount) where Date is in January
              the gap within a group          MAX(Amount) less MIN(Amount)
            Two totals of the same lines, the one over the other, are one figure over another of the group's lines
            together, which has a form of its own (names.RATIO: "cost per signup by channel").
    whole   the right figure is of every group's lines together, not of the group's own ("what percentage of total sales
            came from each region", "each region's average less the overall average"): the kept lines, those with no key
            among them.

    A figure of no line is 0 where it counts or adds, so a region that returned nothing has a rate of 0, and none where
    it is an average, a lowest or a highest: that group has no figure and is not shown, nor is one whose divisor is 0."""
    calc: Calc
    whole: bool = False

    def __post_init__(self):
        change = change_sides(self.calc)
        if change is None and self.calc.op not in (MINUS, OVER) or self.calc.magnitude or self.whole and change is not None:
            raise ValueError("a group's figure is one of its figures less or over another, or the change between them as a share of the first")
        for figure in self.figures:
            if (not isinstance(figure, Agg) or figure.function not in (COUNT, *NUMBER_AGGREGATES) or figure.taken is not None or figure.items or figure.cells or figure.summaries
                    or figure.magnitude or figure.table != self.figures[0].table or isinstance(figure.measure, (DateOf, LineOrder)) or addresses_printed(figure.where)):
                raise ValueError("a group's figure is worked out of two aggregates of its data lines")
            if any(isinstance(part, (CompareOwn, CompareLine)) for condition in figure.where for part in getattr(condition, "sides", (condition,))):
                raise ValueError("the lines one figure of a group reads alone are told by their own cells, not by another figure of the table")
        left, right = self.figures
        if self.whole and right.where or not self.whole and left == right or set(left.where) & set(right.where):
            raise ValueError("a condition both figures read is the program's own, and the two figures differ")
        if change is None and self.calc.op == OVER and left.function == right.function == SUM and not self.whole and not self.conditions:
            raise ValueError("one total over another of the same lines is one figure over another (names.RATIO)")

    @property
    def figures(self) -> "tuple[Agg, Agg]":
        """Its two figures, the one on the left first; of a change, what it came to, then where it started."""
        return change_sides(self.calc) or (self.calc.left, self.calc.right)

    @property
    def table(self) -> str:
        return self.figures[0].table

    @property
    def conditions(self) -> tuple[Condition, ...]:
        """The conditions one of its figures alone reads, each once."""
        return tuple(dict.fromkeys(condition for figure in self.figures for condition in figure.where))

    @property
    def divides(self) -> bool:
        """Whether it is a share or a ratio, which a divisor of 0 leaves without a figure."""
        return self.calc.op == OVER


@dataclass(frozen=True, slots=True)
class Check:
    """A yes or no over counts and numbers the other forms compute:
    any     some line the count keeps exists (left, a count, is above 0); or there is some of a figure (left, a total
            of a measure over the kept lines, is above 0: "did Oregon report any cases"); or some group of a key is
            kept by a figure of its own (left, the kept groups counted, is above 0: "does any name appear more than
            once", "is any customer on more than 5 orders");
    no      no such line exists (left, a count, is 0); or there is none of a figure (left, a total, is 0); or no group
            is so kept (left, the kept groups counted, is 0);
    every   every line right keeps also meets left's one more condition (two counts of one table, equal); or, with no
            right, every line left's conditions keep stands on a line of the table its absence names (left, a count of
            the lines absent from it, is 0: "has every customer with a sales rep ordered something at least once");
    versus  one number (left) against a stated number (number) or another program's number (right), by op;
    is      the top line's one shown value, or the top group's key (left, a rank of one), or the one cell of the line
            the conditions keep (left, a show of one column: "did the hospital have a significantly higher rate", its
            comparison cell), against a stated text (equal or not, case and spacing aside) or a stated number (by op);
    same    the top line of one rank of one is also the top line of another (right) on the same table, or the top
            group's key of one is the other's (the same groups); a tie goes to the first line, or the first key.

    said    a versus answered in the question's own two words ("more or less than 2126", "before or after the 3S"): the
            first when left is above the number (or right's number), the second when below; equal, or a blank side, says
            nothing. It states no comparison (op is None): which word holds is the answer.

    stated  the quantity the question writes in a unit (Quantity) where a figure of a column is held against it: "is the
            average call longer than 5 minutes" over a column of seconds holds the average against 300."""
    quantifier: str
    left: "Program"
    op: str | None = None
    number: float | None = None
    right: "Program | None" = None
    text: str | None = None
    said: tuple[str, str] | None = None
    below: str = ""         # the number is stated as how far below zero the figure lies (SIZE_BELOW, stated_bound)
    stated: Quantity | None = None

    @property
    def written(self) -> float | None:
        """The number as the question writes it."""
        return self.number if self.stated is None else self.stated.numbers[0]

    def __post_init__(self):
        if self.quantifier not in QUANTIFIERS:
            raise ValueError(f"unknown quantifier: {self.quantifier}")
        if self.stated is not None and (self.quantifier != VERSUS or self.stated.converted != (self.number,) or not isinstance(self.left, Agg) or not isinstance(self.left.measure, Col)
                                        or self.left.function not in (*NUMBER_AGGREGATES, *SERIES_AGGREGATES)):
            raise ValueError("a figure of a column is held against the quantity the question states, in the unit the column holds")
        if self.said is not None:
            if self.quantifier != VERSUS or self.op is not None or self.text is not None:
                raise ValueError("said words answer a versus that states no comparison")
            if len(self.said) != 2 or not all(isinstance(word, str) and fold(word) for word in self.said) or fold(self.said[0]) == fold(self.said[1]):
                raise ValueError("a versus is said in two different words")
            if (self.number is None) == (self.right is None):
                raise ValueError("versus compares one number with a stated number or another program's number")
            for side in (self.left, self.right):
                if side is not None and (not isinstance(side, (Show, Agg, Calc)) or (isinstance(side, Show) and (side.listing or len(side.shown) != 1))):
                    raise ValueError("versus reads programs of one number each")
            if _one_figure_twice(self.left, self.right):
                raise ValueError("versus compares two figures: one function of measures sharing a column, over the same lines, is one figure twice")
            return
        if self.quantifier == SAME:
            a, b = self.left, self.right
            if not (isinstance(a, Rank) and isinstance(b, Rank) and not a.several and not b.several and a.entity == b.entity
                    and a.entity in (ENTITY_LINE, ENTITY_GROUP) and a.table == b.table and a != b):
                raise ValueError("same compares the top line or group of two different ranks of one table")
            if a.entity == ENTITY_GROUP and a.key != b.key:
                raise ValueError("same compares two ranks of the same groups")
            if a.function == b.function and a.measure is not None and b.measure is not None and set(measure_columns(a.measure)) & set(measure_columns(b.measure)):
                raise ValueError("same compares ranks by measures sharing no column: a column against its own size, its other end, or itself under arithmetic with the other, names one of the two twice")
            if self.op is not None or self.number is not None or self.text is not None:
                raise ValueError("same states nothing to compare with")
            return
        if self.quantifier == IS:
            rank = self.left
            cell = isinstance(rank, Show) and len(rank.shown) == 1 and not rank.listing and not rank.every and rank.step is None and rank.absent is None
            if not cell and (not (isinstance(rank, Rank) and not rank.several and rank.entity in (ENTITY_LINE, ENTITY_GROUP)) or (rank.entity == ENTITY_LINE and len(rank.shown) != 1)):
                raise ValueError("is reads the top line's one shown value, the top group's key, or the kept line's one cell")
            if self.op not in CHECK_OPS or (self.number is None) == (self.text is None) or self.right is not None:
                raise ValueError("is compares with one stated number or text")
            if self.text is not None and self.op not in (EQ, NE):
                raise ValueError("a text is equal or not")
            return
        if self.text is not None:
            raise ValueError("only is compares with a text")
        if self.quantifier in (ANY, NO, EVERY):
            total = self.quantifier != EVERY and isinstance(self.left, Agg) and self.left.function == SUM and not self.left.magnitude and self.left.taken is None
            groups = self.quantifier != EVERY and isinstance(self.left, Groups) and not self.left.listing
            if not ((isinstance(self.left, Agg) and self.left.function == COUNT) or total or groups) or self.op is not None or self.number is not None:
                raise ValueError("any and no read a count, a total or the kept groups counted, every a count, and nothing else")
            if self.quantifier == EVERY and self.right is None and isinstance(self.left, Agg) and self.left.absent is not None:
                return
            if self.quantifier == EVERY:
                if not (isinstance(self.right, Agg) and self.right.function == COUNT and self.right.table == self.left.table):
                    raise ValueError("every compares two counts of one table")
                if not set(self.right.where) < set(self.left.where) or len(set(self.left.where) - set(self.right.where)) != 1:
                    raise ValueError("every's count keeps the base lines and exactly one more condition")
            elif self.right is not None:
                raise ValueError("any and no read one count")
            return
        if self.op not in CHECK_OPS or (self.number is None) == (self.right is None):
            raise ValueError("versus compares one number with a stated number or another program's number")
        for side in (self.left, self.right):
            if side is not None and (not isinstance(side, (Show, Agg, Calc)) or (isinstance(side, Show) and (side.listing or len(side.shown) != 1))):
                raise ValueError("versus reads programs of one number each")
        if _one_figure_twice(self.left, self.right):
            raise ValueError("versus compares two figures: one function of measures sharing a column, over the same lines, is one figure twice")


def _one_figure_twice(left: "Program", right: "Program | None") -> bool:
    """Two aggregates of one function over the same lines whose measures share a column: a column against its own size, or
    against itself added across its peers. Whether one is above the other is a fact of the arithmetic, not of the sheet
    ("did commercial pilots outnumber private ones" was answered No by 28 of 47 listed readings, each the 2025 column's
    size against the column itself over one set of lines, 2026-11-29). The same column over two sets of lines, or under
    two functions, is two figures."""
    return (isinstance(left, Agg) and isinstance(right, Agg) and left.function == right.function and left.table == right.table
            and set(left.where) == set(right.where) and left.taken == right.taken and left.measure is not None and right.measure is not None
            and bool(set(measure_columns(left.measure)) & set(measure_columns(right.measure))))


def _reads_a_column_twice(program: "Calc") -> bool:
    """Whether a calculation sets two totals over the same lines against each other that are no two figures: their
    measures share a column (_one_figure_twice), which the question names once. The reading names two columns and one
    operator, and each filled the line's own arithmetic and the calculation around it: "how many more workers were
    covered by unions than actually belonged to one" was covered less members, less covered again (-545.4 for 131.3),
    "what percentage of the unemployed had at least a bachelor's degree" the share over its own first column (0.00018
    for 0.197), and a column's size less the column stood for two lines of it (0 for 13), each above the plain
    calculation it doubles (the generated sweep, 2026-12-25: of 126 such answers over its runs 12 were right, all of the
    kinds below).

    Two figures sharing a column are two where the calculation itself reads it twice: a difference as a share of one of
    its two sides (a percent change from one column to another, a margin), a product or a rate's share over one of its
    factors (an average weighted by it), a column over itself and another together (the games won of those won and lost),
    a set of peers less, or over, one of them ("everything but basic research"), the set being named by its heading
    and the one by its own name, and the pairs two columns make over the different values of one of them (how many
    different categories a customer buys from on average: group_average)."""
    if not _one_figure_twice(program.left, program.right) or group_average(program) is not None:
        return False
    held, other = program.left.measure, program.right.measure
    if isinstance(held, (Across, AverageAcross)) or isinstance(other, (Across, AverageAcross)):
        return program.op == PLUS
    return not (program.op == OVER and (isinstance(held, PercentOf) or isinstance(held, RowArithmetic) and held.op in (MINUS, TIMES)
                                        or isinstance(held, Col) and isinstance(other, RowArithmetic) and other.op == PLUS))


def _divides_twice(program: "Calc") -> bool:
    """Whether a calculation divides one column over another again, by a third figure or into it. The reading holds one
    division and two columns, and both filled the line's own ratio, any third column under it: "what share of enterprises
    had any employees in 2013" was the enterprises with employment over all enterprises, over the average number of
    employees of each, 0.036 for 48.7% (the generated sweep, 2026-12-25: none of 18 such answers over its runs right). A
    ratio over a ratio is one comparison of two."""
    ratio = [isinstance(side, Agg) and isinstance(side.measure, RowArithmetic) and side.measure.op == OVER for side in (program.left, program.right)]
    return program.op == OVER and ratio[0] != ratio[1] and all(isinstance(side, Agg) and side.measure is not None for side in (program.left, program.right))


@dataclass(frozen=True, slots=True)
class Breakdown:
    """f of a measure, or a count, over the kept data lines for each group: one row per group, its key cells first, the
    figure last, in the order the groups first appear on the sheet. A line with no key cell, or no figure, is in no group.

    keys   the columns whose values make the groups ("visits per department"); none when only the unit splits a figure.
    unit   the column naming the unit each line's figure is in (a currency code column): figures in different units do
           not add, so each group's figure is given per unit, the unit's cell after the keys'.
    grain  GRAIN_MONTH or GRAIN_YEAR: the first key is a date column whose lines group by their year-month ("orders per
           month") or year ("hires per year"), the group's cell '2026-08' or 2026; GRAIN_WEEKDAY by their day of the week
           ("sales by day of the week"), the group's cell the day's name; the first key's groups no column lists
           ("sales by quarter", "donors by ten-year age group": names.GROUP_GRAINS, as a group rank's), lowest first;
           None groups by the key's own values.
    second the groups of the second key, as ``grain`` is of the first ("sales by month and region", "calls by day of the
           week and hour"): None, its own values. One date column may be both keys, by two parts neither of which says
           the other (_makes_pairs).
    also   the other figures asked beside the first, each a function and a column or none, in the order they are shown:
           "the total quantity and revenue of each region", "how many orders did Ann have and what did they come to",
           "the lowest and the highest price". One row a group, and one row in all where nothing groups the lines. The
           generated sweeps asked for two figures at once in 21 of 3,631 questions, and people do in the plainest of
           them: 20 of 25 made-up ones got one figure for the several they ask (2026-12-26).
    by_column   one row a column of the measure (Across), its name first, with the figure of its own cells: "the average
           score in each subject", the subjects a column each. The other figures are of the same cells.
    bounds the comparison and the number a cell is counted by, one row a column: "how many students scored below 50 in
           each subject". A column none of whose cells meets it counts 0.
    power  and written: its figures in the size the question names for them ("total likes in thousands for each channel"),
           as a ranking's (Rank.power); of several side by side those a size is said of (engine/program/units.py sized_figures)."""
    function: str
    measure: "Measure | GroupCalc | None"
    table: str
    keys: tuple[Col, ...] = ()
    where: tuple[Condition, ...] = ()
    unit: Col | None = None
    grain: str | None = None
    second: str | None = None
    also: tuple[tuple[str, "Col | DateOf | None"], ...] = ()
    by_column: bool = False
    bounds: tuple[str, float] | None = None
    power: int = 0
    written: int = 0
    once: Col | None = None     # each thing this key column names read once in a group's figures (_read_once)

    def __post_init__(self):
        _read_once(self, tuple(function for function, _measure in self.figures), self.by_column)
        _in_a_size(self, any(not isinstance(measure, DateOf) for _function, measure in self.figures))
        if self.also or self.by_column or self.bounds is not None:
            self._several()
        if self.function not in (*NUMBER_AGGREGATES, COUNT, COUNT_DISTINCT, RATIO, *SERIES_AGGREGATES, GROUP_CALC):
            raise ValueError(f"a breakdown sums, averages, takes the lowest, the highest, the median or the standard deviation, or counts: {self.function}")
        # COUNT_DISTINCT: the different values of another column each group's lines hold ("how many different customers
        # ordered in each region"), 0 where they hold none
        if self.function == RATIO and not one_over_another(self.measure):
            raise ValueError("the totals of the two parts of one figure over another for each group")
        if any(function == COUNT_DISTINCT and not _counted_beside(measure, self.table, self.groups) for function, measure in self.figures):
            raise ValueError("a breakdown counts the different values of a column its lines are not grouped by")
        if addresses_printed(self.where) and any(function == COUNT_DISTINCT for function, _measure in self.figures):
            raise ValueError("a group's different values are those of its data lines")
        if (self.function == GROUP_CALC) != isinstance(self.measure, GroupCalc):
            raise ValueError("a figure worked out for each group is a calculation of two of the group's figures")
        if self.function == GROUP_CALC and (self.unit is not None or self.measure.table != self.table or addresses_printed(self.where)):
            raise ValueError("a figure worked out for each group is of its data lines, in one unit")
        if (self.function == COUNT) != (self.measure is None) and not self.by_column:
            raise ValueError("count alone takes no measure")
        if not self.keys and self.unit is None and not self.also and not self.by_column:
            raise ValueError("a breakdown groups by a key or by a unit")
        if self.unit is not None and any(function in (COUNT, COUNT_DISTINCT) for function, _measure in self.figures) and (not self.also or len(self.keys) > 1):     # beside an amount, the count of the lines in its unit
            raise ValueError("a count is in no unit")
        if (len(self.keys) > 2 or self.unit in self.keys or any(column.table != self.table for column in self.groups)
                or (len(self.keys) == 2 and not makes_pairs(self.keys[0], self.grain, self.keys[1], self.second))):
            raise ValueError("a breakdown groups by one or two distinct key columns of its table, its unit none of them")
        # GRAIN_HOUR: the first key's lines group by the hour of the day their cells write ("orders by hour of the
        # day"), the group's cell the hour, 0 to 23
        if self.grain is not None and (not (self.grain in (*BREAKDOWN_GRAINS, GRAIN_WEEKDAY, GRAIN_HOUR) or groups_held(self.grain)) or not self.keys):
            raise ValueError("a breakdown's grain is the year-month, the year, the day of the week or the hour of the day of its first key, or groups of it no column lists")
        if self.second is not None and (not (self.second in (*BREAKDOWN_GRAINS, GRAIN_WEEKDAY, GRAIN_HOUR) or groups_held(self.second)) or len(self.keys) != 2):
            raise ValueError("a breakdown's second grain is of its second key, as its first is of its first")

    def _several(self) -> None:
        """What several figures side by side are: each once, of one column or a count of lines; or of the measure's columns, a row each."""
        if len(set(self.figures)) != len(self.figures):
            raise ValueError("a figure asked beside another is another figure")
        if self.by_column:
            if self.keys or self.unit is not None or self.grain is not None or not isinstance(self.measure, Across) or any(measure != self.measure for _function, measure in self.figures):
                raise ValueError("a figure of each of several columns groups by nothing else and is of those columns")
            if (self.bounds is None) != (self.function != COUNT) or self.also and any(function == COUNT for function, _measure in self.figures):
                raise ValueError("the cells of each of several columns are counted by a limit, and alone")
        elif self.bounds is not None:
            raise ValueError("a limit counts the cells of each of several columns")
        elif any(measure is not None and (isinstance(measure, DateOf) and function not in (MIN, MAX) or (held_by(measure) is None if function == RATIO else not isinstance(measure, (Col, DateOf))))
                 for function, measure in self.figures):
            raise ValueError("figures side by side are each of one column, a rate of the column that holds it")
        if any(function not in (*NUMBER_AGGREGATES, COUNT, COUNT_DISTINCT, *SERIES_AGGREGATES, *(() if self.by_column else (RATIO,))) or (function == COUNT) != (measure is None) and not self.by_column
               for function, measure in self.also):
            raise ValueError("a figure asked beside another is a total, an average, a lowest, a highest, a median, a standard deviation, a rate or a count")
        if self.bounds is not None and (len(self.bounds) != 2 or self.bounds[0] not in (LT, LE, GT, GE)):
            raise ValueError("a cell is counted by one comparison with a number")

    @property
    def figures(self) -> "tuple[tuple[str, Measure | None], ...]":
        """Each figure it gives of a group, or of a column, in the order shown: its function and its measure."""
        return ((self.function, self.measure), *self.also)

    @property
    def groups(self) -> tuple[Col, ...]:
        """The columns a row is grouped by, in the order its cells stand: the keys, then the unit."""
        return (*self.keys, *((self.unit,) if self.unit is not None else ()))

    @property
    def grains(self) -> tuple[str | None, ...]:
        """How each of those columns groups its lines: by its own values (None), or by the grain of its key."""
        return (*(self.grain, self.second)[:len(self.keys)], *((None,) if self.unit is not None else ()))


def makes_pairs(first: Col, grain: str | None, other: Col, second: str | None) -> bool:
    """Whether two keys make pairs of groups, neither saying the other: two columns; or one date column by the hour of
    its day beside any other part of it ("calls by day of the week and hour"), or by its day of the week, or weekdays
    against weekends, beside a part of the year: a month, or a quarter, says its own year."""
    if first != other:
        return True
    parts = {None if held is None else held.partition(":")[0] for held in (grain, second)}
    return None not in parts and len(parts) == 2 and (GRAIN_HOUR in parts or len(parts & {GRAIN_WEEKDAY, GRAIN_WEEKEND}) == 1)


def held_inside(each: Col, grain: str | None, key: Col, own: str | None) -> bool:
    """Whether a key's groups can be ranked inside each group of another: where the two make pairs (makes_pairs); or of
    one date column, a part of it inside a longer one ("which month sold the most in each year", "the best day of every
    month"), its days inside any part but an hour."""
    if makes_pairs(each, grain, key, own):
        return True
    part = lambda held: DAY_PARTS.index(kind) if (kind := held.partition(":")[0]) in DAY_PARTS else len(DAY_PARTS)     # noqa: E731
    return grain is not None and (part(grain) < part(own) if own is not None else grain != GRAIN_HOUR)


@dataclass(frozen=True, slots=True)
class Groups:
    """The groups a key column's values make of the data lines the conditions keep, kept by a figure of their own and
    counted, or with listing=True listed: "how many titles appear more than once", "which countries have more than 10
    billionaires". A condition keeps lines; this keeps groups, which no count of lines says ("how many countries have
    more than 10 billionaires" is not the lines of a number above 10). A line with no key cell is in no group.

    kept    KEPT_REPEATED keeps the groups of more than one line and KEPT_SINGLE those of exactly one, the question
            stating no number; COUNT, SUM or AVG keeps the groups whose count of lines, or whose total or average of
            ``measure``, compares (``op``) with the ``number`` the question states. A blank cell of the measure is no
            number of its group, and a group with none has no total or average and is not kept. The measure is a number
            column, or the time between two dates in the unit the number is stated in ("which agents take more than 2
            days on average to close a ticket"). KEPT_OVERALL keeps the
            groups whose average of ``measure`` is above or below (``op``) its average over every data line of the
            table, as a line's own figure is (CompareOwn): "how many seasons have an average temperature above the
            overall average", "which regions sell above the average"; no number. KEPT_AVERAGE keeps the groups whose
            total of ``measure``, or count of lines with none, is above or below the average of all the groups' own:
            "which vendors charged more in total than the average vendor" (made-up sheets, 2026-12-25: every vendor
            listed); no number. KEPT_STANDS keeps the groups that stand, each on some line of its own, with every
            different value ``measure`` holds on the data lines the conditions on it keep: all there are ("who was
            present every day", of the lines marked present), or each of those the question names ("who works both the
            early and the late shift", where a line holds one of the two); no number. No condition keeps the lines of
            one value and of another, and the names on any line of either were listed (2026-12-25).
    share   the number is a share, between 0 and 1, of that count or total over every line the conditions keep: "which
            vendors account for more than 15% of the spending" listed every vendor with an amount above 0.15 (made-up
            sheets, 2026-12-25). KEPT_REPEATED, KEPT_SINGLE or COUNT with
            a ``measure``, another column, counts the different values of it each group's lines hold in place of the
            lines: "how many customers ordered in more than one region", "which students came to only one class",
            "customers who bought from at least 3 different categories".
    listing the kept groups' keys, the group of the largest figure first and tied ones by their key, in place of how
            many they are; the parts of a date and the ranges of a number (``grain``) as they follow one another.
    named   a second column shown beside a listed key, one value to each of its groups: the name another tab holds for
            the key (engine/program/naming.py). A line blank in it is in no group.
    stated  the quantity the question writes in a unit (Quantity), where a total or an average is held against it:
            "genres whose films average over 2 hours" holds the average of a column of minutes against 120.
    grain   the key's groups are a part of a date column's days ("how many years had a total above 80", "in how many
            months were there more than 10 orders", "on which weekdays did more than 20 people sign up"), the hours of its
            times, or the groups no column lists (names.GROUP_GRAINS: "which weeks had fewer than 5 visits"), in place of
            its values. Such a group is named by itself: no second column stands beside it."""
    table: str
    key: Col
    kept: str
    where: tuple[Condition, ...] = ()
    measure: Col | None = None
    op: str | None = None
    number: float | None = None
    listing: bool = False
    below: str = ""         # the number is stated as how far below zero the group's figure lies (SIZE_BELOW, stated_bound)
    share: bool = False
    named: Col | None = None
    stated: Quantity | None = None
    grain: str | None = None
    once: Col | None = None     # each thing this key column names read once in the figure a group is kept by (_read_once)

    @property
    def written(self) -> float | None:
        """The number as the question writes it."""
        return self.number if self.stated is None else self.stated.numbers[0]

    def __post_init__(self):
        _read_once(self, (self.function,))
        if self.named is not None and (not self.listing or self.grain is not None or self.named == self.key or self.named.table != self.table or self.named.position < 0):
            raise ValueError("a name is shown beside the keys of listed groups, from another column of their table")
        if self.kept not in KEPT or self.key.table != self.table or self.key.position < 0 or addresses_labels(self.where):
            raise ValueError("groups are a key column's, of its table's lines, kept by a figure of their own")
        if self.grain is not None and not (self.grain in GRAINS or groups_held(self.grain)):
            raise ValueError("kept groups are a key's values, a part of a date key's days or times, or groups of it no column lists")
        if self.kept in (KEPT_REPEATED, KEPT_SINGLE, COUNT) and self.measure is not None and not _counted_beside(self.measure, self.table, (self.key,)):
            raise ValueError("groups kept by their different values count another column's")
        if self.stated is not None and (self.kept not in (SUM, AVG) or self.measure is None or self.stated.converted != (self.number,)):
            raise ValueError("a group's total or average is held against the quantity the question states, in the unit its measure holds")
        if self.kept in KEPT_STATED:
            if self.op not in COMPARE_OPS or self.number is None or isinstance(self.number, bool):
                raise ValueError("groups kept by a stated number compare their figure with it")
            if self.kept != COUNT and self.measure is None:
                raise ValueError("a total or an average takes a measure")
            if self.measure is not None and (not (isinstance(self.measure, (Col, DaysBetween)) or worked_out(self.measure))
                                             or any(column.table != self.table or column.position < 0 or column == self.key for column in measure_columns(self.measure))):
                raise ValueError("a group's total or average is of another column of its table, of the time between two others, or of a figure worked out from two")
        elif self.kept in KEPT_OWN:
            counted = self.kept == KEPT_AVERAGE and self.measure is None
            if self.op not in (GT, GE, LT, LE) or self.number is not None or not counted and (not isinstance(self.measure, Col) or self.measure.table != self.table or self.measure.position < 0 or self.measure == self.key):
                raise ValueError("groups kept against an average compare a figure of another column, or their lines counted with the average group's, above or below it, and state no number")
        elif self.kept == KEPT_STANDS:
            if not isinstance(self.measure, Col) or self.measure.table != self.table or self.measure.position < 0 or self.measure == self.key or self.op is not None or self.number is not None:
                raise ValueError("groups standing with every value stand with those of another column of their table, and state no number")
        elif self.op is not None or self.number is not None:
            raise ValueError("groups of more than one line or value, or of exactly one, state no number")
        if self.share and (self.kept not in (COUNT, SUM) or not 0 < self.number < 1 or self.below):
            raise ValueError("a group's share is of the lines or of a total, and lies between 0 and 1")

    @property
    def stood_with(self) -> OneOf | None:
        """The values the question names that each kept group stands with (KEPT_STANDS), None where they are all there are."""
        return next((condition for condition in self.where if isinstance(condition, OneOf) and condition.column == self.measure), None) if self.kept == KEPT_STANDS else None

    @property
    def function(self) -> str:
        """Each group's figure: its count of lines, the total or the average of its measure, or how many different values of it the group holds or stands with."""
        if self.kept == KEPT_STANDS:
            return COUNT_DISTINCT
        if self.kept == KEPT_AVERAGE:
            return COUNT if self.measure is None else SUM
        return self.kept if self.kept in (SUM, AVG) else AVG if self.kept == KEPT_OVERALL else COUNT if self.measure is None else COUNT_DISTINCT

    @property
    def bounds(self) -> tuple[tuple[str, float | None], ...]:
        """How a group's figure is kept: each number it is held against under its comparison (held_bounds), None the
        measure's overall average (KEPT_OVERALL), the average group's figure (KEPT_AVERAGE) or how many different values
        there are to stand with (KEPT_STANDS)."""
        if self.kept == KEPT_STANDS:
            return ((EQ, None),)
        if self.kept == KEPT_REPEATED:
            return ((GT, 1.0),)
        if self.kept == KEPT_SINGLE:
            return ((EQ, 1.0),)
        return ((self.op, None),) if self.kept in KEPT_OWN else held_bounds(self.op, self.number, self.below)


STATED_PLACES_MOST = 6              # a figure is stated rounded to this many decimal places at most, or to the ten, the hundred ... the million (-1 to -6)
NTH_MOST = 5                        # a rank answers the place asked, down to the fifth (Rank.nth)
STATED_SIZES = {2: "hundreds", 3: "thousands", 4: "ten thousands (万)", 5: "hundreds of thousands (lakh)", 6: "millions", 7: "ten millions (crore)", 8: "hundreds of millions (億)", 9: "billions",
                12: "trillions"}     # the sizes a question asks its figures in, by their powers of ten (Stated.power, Rank.power, Breakdown.power)


def _in_a_size(listed: "Rank | Breakdown", figured: bool) -> None:
    """A list's figures given in a size (Rank.power): one a question names, over the power of ten the sheet writes them
    in, of a list that gives a figure."""
    power, written = listed.power, listed.written
    if (power or written) and (not figured or power not in STATED_SIZES or isinstance(written, bool) or not isinstance(written, int) or written < 0):
        raise ValueError("a list's figures are given in a size a question names, and only figures are")


IN_PERCENT = 100     # a share for every hundred


@dataclass(frozen=True, slots=True)
class Stated:
    """One number as the question asks it stated: in a unit of magnitude ("in trillions of dollars": divided by ten to
    ``power``), then rounded to ``places`` decimal places ("rounded to two decimal places"; -2 is to the nearest hundred), halves away from zero. The
    figure is a program of one number: an aggregate, a calc, or a show of one cell. The sizes are those a question
    names (STATED_SIZES), until 2026-12-28 a billion and a trillion only: nothing in a figure says whether "in millions" is
    already how it stands. The loading reads what unit a sheet writes its figures in (``unit``), and the figure as it stands
    is listed beside it.

    per: one figure over another given for so many of what it is divided by ("registered nurses per 1,000 people"): the
    ratio times that number, 12.2 where 0.0122 was served (the generated sweep, 2026-12-25). For every hundred it is in
    percent, a change as a share of its first figure and a share a cell holds too: a share the question asks rounded as a
    percentage is 42.9, where 0.4 was served ("what percentage of the firms are in Leeds? Round to one decimal place").

    time: a figure of times (Catalog.figure_times) as a number of the unit the question asks it in (names.TIME_UNITS), or
    one of days between two dates (counts_days) as weeks, months or years (names.DAY_UNITS):
    "how many minutes were worked on 20 February" of a timesheet's 3:55 is 235, where the day its cells stood on,
    1899-12-31, was served (the generated sweep, 2026-12-25).

    unit: the power of ten the sheet writes the figure in where its header or title says so (engine/program/units.py):
    a figure of billions "in trillions" is over a thousand, not over a trillion."""
    figure: "Show | Agg | Calc"
    power: int = 0
    places: int | None = None
    per: int | None = None
    time: str | None = None
    unit: int = 0

    def __post_init__(self):
        figure = self.figure
        if not isinstance(figure, (Show, Agg, Calc)) or (isinstance(figure, Show) and (figure.listing or len(figure.shown) != 1)):
            raise ValueError("a stated figure is a program of one number")
        if isinstance(figure, Agg) and isinstance(figure.measure, DateOf):
            raise ValueError("a date is not rounded or restated in a unit")
        if day_spread(figure) and self.time not in DAY_UNITS and figure.unit is None:     # its rounded twin answered 2 for 1,091 days, listed first (outside review, 2026-12-24)
            raise ValueError("the days between two days are a whole number: they are not rounded, or restated in a unit other than weeks, months or years")
        if isinstance(figure, Agg) and figure.function == COLUMN_COUNT:
            raise ValueError("the number of a sheet's columns is not rounded or restated in a unit")
        if self.power and self.power not in STATED_SIZES:
            raise ValueError("a figure is restated in a size a question names")
        if self.unit and not self.power:
            raise ValueError("the sheet's unit is read where the question asks for another")
        if self.places is not None and (isinstance(self.places, bool) or not isinstance(self.places, int) or not -STATED_PLACES_MOST <= self.places <= STATED_PLACES_MOST):
            raise ValueError(f"a figure is rounded to at most {STATED_PLACES_MOST} decimal places, or to a power of ten up to that one")
        if self.per is not None and (isinstance(self.per, bool) or not isinstance(self.per, int) or self.per < 2 or self.power
                                     or (not isinstance(figure, Calc) or figure.op != OVER or isinstance(figure.left, Calc) or isinstance(figure.right, Calc)) and self.per != IN_PERCENT):
            raise ValueError("one figure over another is given per a number of the second")
        if self.time is not None and (self.time not in TIME_UNITS and self.time not in DAY_UNITS or self.power or self.per is not None):
            raise ValueError("a time is stated in years, months, weeks, days, hours, minutes or seconds")
        if not self.power and self.places is None and self.per is None and self.time is None:
            raise ValueError("a stated figure states a unit, a rounding, what a rate is per, or some of them")


Program: TypeAlias = Show | Agg | Rank | Calc | Check | Breakdown | Stated | Groups


def _powers_of_ten(powers) -> None:
    if len(powers) != 2 or any(isinstance(power, bool) or not isinstance(power, int) or power < 0 for power in powers):
        raise ValueError(f"a figure is brought to full by a whole power of ten for each side: {powers!r}")


def _sides(program: "Check") -> tuple["Program", ...]:
    return (program.left,) + ((program.right,) if program.right is not None else ())


def compares_with(condition: Condition, number: float) -> bool:
    """Does the condition hold a column against this number: above or below it, equal to it, between it and another?"""
    if isinstance(condition, (Compare, CompareLength)):
        return getattr(condition, "written", condition.number) == number
    if isinstance(condition, Equals):
        return isinstance(condition.value, (int, float)) and not isinstance(condition.value, bool) and condition.value == number
    if isinstance(condition, Between):
        return number in condition.written
    if isinstance(condition, OneOf):
        return any(not isinstance(value, str) and value == number for value in condition.values)
    if isinstance(condition, (CompareDays, CompareFigure)):
        return condition.number == number
    if isinstance(condition, FigureBetween):
        return any(side.number == number for side in condition.sides)
    if isinstance(condition, CompareEach):
        return number == condition.number or number == condition.counted or condition.how == LIMIT_HALF and number in (0.5, 50)     # "more than half of the subjects" states the half
    return False


def _higher(held: FigureBetween) -> Col | None:
    """The column a range says is the higher of the two it holds the one less the other of: "a profit between 50 and 100"
    says that the revenue is above the costs, and neither "a gap of 50 to 100" nor "within 5 either way" says of any."""
    less = held.measure
    if not (isinstance(less, RowArithmetic) and less.op == MINUS and isinstance(less.left, Col) and isinstance(less.right, Col)):
        return None
    return less.left if held.first.number >= 0 else less.right if held.second.number <= 0 else None


def _is_size(figure) -> bool:
    """Is a figure told by its size: a total or a difference without its sign, or a figure of columns so told?"""
    return bool(getattr(figure, "magnitude", False)) or isinstance(getattr(figure, "measure", None), Size)


def _is_code(condition: Condition, number: float) -> bool:
    """Does the condition hold a text column against this number, written as a code (a ward "3")?"""
    return number_text(number) in (condition.values if isinstance(condition, (OneOf, NotEquals)) else (condition.value,) if isinstance(condition, Equals) else ())


def counted_again(condition: Condition, count: int) -> bool:
    """Does the condition hold a column against the number of lines or groups a ranking keeps, as a number or a code:
    "which three states had the most stations" states its three once (is_sound)."""
    return compares_with(condition, count) or _is_code(condition, count)


_SEVERAL = (Compare, Between, CompareLength, CompareOwn, CompareColumns, CompareLine, OneOf)
_SEVERAL += (InHours,)
_SEVERAL += (CompareDays, CompareFigure, FigureBetween, CompareEach)


def _ranges_one_line(where: tuple[Condition, ...]) -> bool:
    """Do the conditions pin a line by its label and also keep several lines, by a comparison of their figures or by
    values they name? A total, an average or a count ranges over the lines its conditions keep; on the line a label
    names there is one line to range over, and the condition beside it no longer chooses which lines count. "The
    combined emissions of the categories that produced less than 100 thousand tons" read as "the total of 2023 where
    2023 is below 100000 and on the line 'total without wildfires'" (fresh dev FD-0403), "the contracts of plan types
    with over 100k enrollees" as "the total of Count where Drug Plan is above 100000 and on the line 'local ccp'"
    (FD-0523), "the combined consumption of Africa, the Middle East and Non-OECD Americas" as "the total of 2040 where
    Region is Africa or Middle East or Non-OECD Americas and on the line 'middle east'" (FD-0228): 26 of the 35 such
    readings served on fresh dev were wrong (2026-12-01)."""
    return any(isinstance(condition, OnLine) for condition in where) and any(isinstance(condition, _SEVERAL) for condition in where)


def _read_twice_by_an_either(where: tuple[Condition, ...]) -> bool:
    """Does another condition read a column an either reads? "Either a smoker or diabetic, and diabetic" keeps the
    diabetic lines alone: the either says nothing there, and the question stated its two conditions once.
    The same of the column both of two parts are read of (Both): "titles holding both analyst and associate, and
    holding analyst" states a part twice."""
    for condition in where:
        if isinstance(condition, (Either, Both)):
            read = {side.column for side in condition.sides}
            for other in where:
                if other is not condition and read & {held for held in (*(side.column for side in getattr(other, "sides", ())), getattr(other, "column", None), getattr(other, "other", None)) if isinstance(held, Col)}:
                    return True
    return False


def _claims_the_line_it_keeps(program: "Check") -> bool:
    """Whether what every line of a check is asked to meet is the name that keeps it: a line's label, of the lines whose
    cell is that text, or the cell, of the line so labelled. The question names it once, and it holds of any sheet:
    "did shotgun murders go down every single year after 2005" was answered yes by whether every line on the line
    "shotguns" also has Characteristic "Shotguns" (the generated sweep, 2026-12-25)."""
    kept = program.right.where
    for claim in set(program.left.where) - set(kept):
        for held in kept:
            line, cell = (claim, held) if isinstance(claim, OnLine) else (held, claim)
            if isinstance(line, OnLine) and isinstance(cell, Equals) and isinstance(cell.value, str) and fold(line.text) == fold(cell.value):
                return True
    return False


def _keeps_what_it_compares(check: "Check") -> bool:
    """Whether the lines a comparison of two columns reads are kept by holding those same two against each other, which
    decides it on any sheet: "did a smaller share of women disagree in 2018 than in 2016" had whether the total of 2018
    of the lines where 2016 is above 2018 is above the total of 2016 as its likeliest reading (ht_459, 2026-12-25). The
    question compares the two once."""
    left, right = (set(measure_columns(side.measure)) if isinstance(side, Agg) and side.measure is not None else set(side.shown) if isinstance(side, Show) else set() for side in (check.left, check.right))
    return any(isinstance(condition, CompareColumns) and (condition.column in left and condition.other in right or condition.column in right and condition.other in left)
               for side in (check.left, check.right) for condition in getattr(side, "where", ()))


def _figures_apart(program: "Breakdown | Rank", fixed: set[Col]) -> bool:
    """Whether the two figures worked out for each group (GroupCalc) read what the question can state: neither keeps
    lines by the groups' key, whose groups are of one value each (a month's groups hold days of every weekday and hour,
    which a figure may keep: "the share of each month's sales made at the weekend"), nor by a column the program's own
    conditions fix to one value; and each is sound as the figure of all the lines would be."""
    keys = set(program.groups) if isinstance(program, Breakdown) else {program.key, program.each} - {None}

    def decided(condition: Condition) -> set[Col]:
        within = program.grain is not None and (isinstance(condition, InHours) or isinstance(condition, InPeriod) and condition.span.weekdays is not None)
        return fixed if within else fixed | keys

    return all(is_sound(figure) and not _read_twice_by_an_either((*program.where, *figure.where)) and not set(figure.where) & set(program.where)
               and not any(columns_of(condition) & decided(condition) for condition in figure.where) for figure in program.measure.figures)


def is_sound(program: Program, *, in_check: bool = False, own_length: bool = False, twice: Callable[[float], bool] = lambda number: False) -> bool:
    """A program that says something: a column does not rank or show under a condition fixing that same column to one value, nor group or rank by itself. Conditions are free otherwise: a measure may compare with a number (61.2), a list may hold a word (18.2).
    A total, an average or a count does not range over one line its label pins while a comparison keeps lines
    (_ranges_one_line); inside a check (in_check) it may: "did the line's figure pass" is the check's own question."""
    if isinstance(program, Stated):
        return is_sound(program.figure, in_check=in_check, own_length=own_length, twice=twice)
    if isinstance(program, Calc):
        if any(isinstance(side, Agg) and isinstance(side.measure, DateOf) for side in (program.left, program.right)) and not day_spread(program):
            return False     # a day adds to, divides or subtracts from nothing but the other end of its own column's days
        if _reads_a_column_twice(program) or _divides_twice(program):
            return False
        return is_sound(program.left, in_check=in_check, own_length=own_length, twice=twice) and is_sound(program.right, in_check=in_check, own_length=own_length, twice=twice)
    if isinstance(program, Check):
        # a figure of a column held against a number its own conditions hold a column against reads the number
        # twice, and the conditions decide it: "do all coasters have a speed1 value above 40" was answered Yes by
        # whether the lowest speed of the lines above 40 is above 40 (the generated sweep's second round,
        # 2026-12-24: 4 of the 15 questions about every line wrong so), and, with that refused, by whether the lowest
        # speed1_value of the lines whose speed1 is above 40 is (the two columns hold one speed). Whichever column the
        # condition holds, and whatever the figure is, as a group's stated number is read once (Groups below): "did state 2
        # have an overall net job loss in 1978" was answered No by whether the total size of the changes below 0 is
        # below 0, and by thirty-seven more that read its one zero twice (fresh dev FD-0190, 2026-12-25)
        left = program.left
        if program.number is not None and any(compares_with(condition, program.written) for condition in getattr(left, "where", ())) and not twice(program.written):
            return False
        # a size is never below zero, and always at least zero
        if program.number is not None and program.number <= 0 and program.op in (GT, GE, LT, LE) and _is_size(left):
            return False
        if program.quantifier == EVERY and program.right is not None and _claims_the_line_it_keeps(program):
            return False
        if program.quantifier == VERSUS and program.right is not None and _keeps_what_it_compares(program):
            return False
        return all(is_sound(side, in_check=True, own_length=own_length, twice=twice) for side in _sides(program))
    if parts := one_by_one(program):      # each of the figures side by side says something, and so do they all
        return all(is_sound(part, in_check=in_check, own_length=own_length, twice=twice) for part in parts)
    if isinstance(program, (Agg, Breakdown)) and not in_check and _ranges_one_line(program.where):
        return False
    if isinstance(program, (Agg, Breakdown)) and isinstance(program.measure, InUnit) and moved(program.measure.held) and program.function in (SUM, DEVIATION):
        return False      # a temperature's total is a total of nothing, and its deviation in another unit no figure moved by 32
    if _read_twice_by_an_either(program.where):
        return False
    if any(isinstance(condition, CompareLine) and not set(condition.within) <= set(program.where) for condition in program.where):
        return False      # the line named stands under what the question keeps lines by, and so do the lines held against it
    # held to one value, or to none: "the lowest PostalCode where PostalCode is blank" is no figure
    fixed = {condition.column for condition in program.where if isinstance(condition, Equals) or isinstance(condition, IsBlank) and not condition.filled}
    absent = getattr(program, "absent", None)     # no key is absent from itself
    if absent is not None and any(isinstance(condition, Equals) and condition.column == absent.by for condition in absent.where):
        return False
    if isinstance(program, (Breakdown, Rank)) and program.function == GROUP_CALC and not _figures_apart(program, fixed):
        return False
    if isinstance(program, Show):           # the line after Bo's may show the column that names Bo
        return program.step is not None or not fixed.intersection(program.shown).difference(program.timed)
    if isinstance(program, Groups):         # a key fixed to one value is one group, asked only whether it stands with every value of another ("does Finn work every day"); the stated number is the groups', not a line's too
        # "more than once" and "exactly once" state the one of a group's own lines: a column held against 1 reads it
        # twice ("how many different names are used by more than one listing" kept the lines of a listing id above 1,
        # and "name values that appear exactly once" those of a dribbling of 1: the generated sweep, 2026-12-23)
        number = program.written if program.kept in KEPT_STATED else None if program.kept in (*KEPT_OWN, KEPT_STANDS) else 1.0
        stated = number is not None and any(compares_with(condition, number) for condition in program.where)
        added = program.kept == SUM and program.measure is not None and holds_an_average(program.measure)     # the lines' averages added are none
        return (program.key not in fixed or in_check and program.kept == KEPT_STANDS) and program.measure not in fixed and not stated and not added and not _ranges_one_line(program.where)
    measured = set(measure_columns(program.measure)) if program.measure is not None else set()
    # what a value or a group of the same column holds to one value: a column's moments are held by no day of it ("the
    # last call on May 5", "the first call of each day")
    held = set() if isinstance(program.measure, DateOf) and program.measure.timed else measured
    if isinstance(program.measure, RowArithmetic) and program.measure.op == TIMES and program.measure.left == program.measure.right:
        return False      # a column times itself is no product of two columns
    if getattr(program, "function", None) == SUM and (figures_share(program.measure) is not None or one_over_another(program.measure) and worked_in_steps(program.measure)):
        return False      # the lines' shares added are no share: the total of the one over the total of them all is (total_share), and of a margin the totals' (names.RATIO)
    if holds_an_average(program.measure) and (getattr(program, "function", None) == SUM or isinstance(program, Agg) and program.function == AVG and isinstance(program.measure, AverageAcross)):
        return False      # nor are the lines' averages added an average; and the one over all of them is of their cells (Agg.cells), a line with a blank counting by those it has
    if isinstance(program, Agg):
        # lines taken by place: the number says how many lines ("the top 15"), and no condition holds a column
        # against that same number ("... where Rank is at most 15" reads it twice)
        if program.taken is not None and any(compares_with(condition, program.taken.count) for condition in program.where) and not twice(program.taken.count):
            return False
        # a column fixed to one value makes no pairs (the other's own values), and it rises or falls with nothing
        if program.also is not None and program.also in fixed:
            return False
        return not fixed & held
    if isinstance(program, Breakdown):      # a group fixed to one value is one figure, an agg; the unit too
        return not fixed & (held | set(program.groups)) and not held & {column for column, grain in zip(program.groups, program.grains) if not ranges_of_a_number(grain)}
    # how many lines or groups a ranking keeps is no bound of a column too: "which three states had the most stations" kept
    # "the 3 lines with the highest Electric where Total is other than 3", a condition nobody asked, in 22 answers of the
    # benchmark's 1,342, 6 of them wrong by it ("which two states ...": the state numbered 2; 2026-12-25)
    if program.count > 1 and not twice(program.count) and (any(counted_again(condition, program.count) for condition in program.where)
                                                           or (program.kept is not None and program.kept.kept in KEPT_STATED and program.kept.written == program.count)):
        return False
    if program.each is not None and (program.each in fixed or (program.each_grain is None and program.each in held)):
        return False      # a group fixed to one value is one, and the plain ranking; its own cell ranks nothing inside it
    if program.entity == ENTITY_LINE:      # "the 5 highest ages" shows the column it ranks; one line's own measure is an agg
        # the place asked below the top has no agg to be: "the second highest rent" shows the rent it ranks
        if program.place is not None:
            return not fixed & held and program.place.column not in fixed | measured
        # a text's length is no cell of its column: "which name is the longest" shows the name its length ranks
        # (own_length: a late form, sound for the late list alone; engine/program/decoder.py _best)
        # nor is the time between two dates a cell of either ("when did the longest trip start" shows its first date)
        # nor is a part of a day the day that ranks it ("what year was the first album released")
        own = set() if own_length and isinstance(program.measure, Words) or isinstance(program.measure, DaysBetween) or program.own_day else measured
        return not fixed & (held | set(program.shown).difference(program.timed)) and (program.count > 1 or program.every or program.nth > 1 or not own & set(program.shown))     # both ends of a column's own numbers are its highest and its lowest, two figures
    if program.place is not None and program.place.column in fixed | measured:     # the named one is named once, and not by its own figure
        return False
    if program.entity == ENTITY_GROUP and program.also is not None and (program.also in measured or program.also in fixed):
        return False      # a second key fixed to one value makes no pairs, and it is no figure of its own groups
    if program.entity == ENTITY_GROUP:
        # the top range of a number by its highest or its average is the highest range, whatever the lines are: a total alone
        of_itself = program.key in measured and not (program.function == SUM and ranges_of_a_number(program.grain))
        return not of_itself and program.key not in fixed and not fixed & held and (program.kept is None or is_sound(program.kept))
    return True


def figures_share(measure) -> "tuple[Col, tuple[Col, ...]] | None":
    """One of a line's figures and all of them, where the measure is the one over all of them added: the games won of
    the games played, 97 of "97-43" (0.693). None of any other measure."""
    if (isinstance(measure, RowArithmetic) and measure.op == OVER and isinstance(measure.left, Col) and isinstance(measure.right, Across)
            and measure.left in measure.right.columns):
        return measure.left, measure.right.columns
    return None


def figures_apart(measure) -> "tuple[Measure, Measure] | None":
    """The two figures a measure says how far apart they are, whichever is the higher: the one less the other by its
    size. "Which game had the greatest score difference", of a team that won 11–2 and lost 3–14, is the one it lost
    (WikiTableQuestions training, 2026-12-25). None of any other measure."""
    if isinstance(measure, Size) and isinstance(measure.measure, RowArithmetic) and measure.measure.op == MINUS:
        return measure.measure.left, measure.measure.right
    return None


def total_share(program) -> "tuple[Col, tuple[Col, ...]] | None":
    """The same share over the kept lines, the total of the one figure over the total of them all: "what percentage of
    its games did the 1961 team win" over a record "97-43" was answered 1.44, both added over the one, where the team won
    97 of 140 (the generated sweep over WikiTableQuestions' training tables, 2026-12-25). None for any other program."""
    if not (isinstance(program, Calc) and program.op == OVER and not program.magnitude and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return None
    left, right = program.left, program.right
    share = figures_share(RowArithmetic(left.measure, OVER, right.measure))
    if share is None or left != Agg(SUM, left.measure, left.table, left.where) or right != Agg(SUM, right.measure, left.table, left.where):
        return None
    return share


def one_by_one(program: Program) -> "tuple[Agg | Breakdown, ...]":
    """The programs of one figure each that a breakdown of several holds side by side (Breakdown.also, by_column), in the
    order it shows them; () for any other program. What makes one figure sound, and how it is said, is asked of each."""
    if not isinstance(program, Breakdown) or not (program.also or program.by_column):
        return ()
    if program.by_column:
        return tuple(Agg(COUNT, None, program.table, (*program.where, Compare(column, *program.bounds))) if program.bounds is not None else Agg(function, column, program.table, program.where)
                     for column in program.measure.columns for function, _measure in program.figures)
    if program.groups:     # a count is in no unit: the lines of each unit counted, it groups them as a key does
        return tuple(replace(program, function=function, measure=measure, also=(), power=0, written=0, **({"keys": program.groups, "unit": None} if function in (COUNT, COUNT_DISTINCT) else {}))
                     for function, measure in program.figures)
    return tuple(Agg(function, measure, program.table, program.where, once=program.once) for function, measure in program.figures)


def both_ends(program: Program) -> tuple[Rank, ...]:
    """The two rankings whose tops a ranking's both ends are (Rank.ends): of the highest figure, and of the lowest; none of another program."""
    return (replace(program, ends=False), replace(program, ends=False, direction=LOWEST)) if isinstance(program, Rank) and program.ends else ()


def held_by(measure: "Measure | None") -> "Col | None":
    """The column of the sheet that holds a figure worked out from others (RowArithmetic.held), None of any other measure."""
    return measure.held if isinstance(measure, RowArithmetic) else None


def figures_name(figures: "Iterable[tuple[str, int | None]]") -> str:
    """The figures of the sheet's columns a question asks for side by side, as the several call reads them and a program
    names them (of_several:<table>=<...>): each its function and its column's position, a count of lines alone, in one order."""
    return "+".join(sorted(function if position is None else f"{function}.{position}" for function, position in set(figures)))


def form_of(program: Program) -> str:
    """The form a program answers in. A figure only its unit splits answers as one figure does: an agg."""
    if isinstance(program, Stated):
        return form_of(program.figure)
    if isinstance(program, Breakdown):
        return BREAKDOWN if program.keys or program.by_column else AGG
    if isinstance(program, Groups):     # a list of the kept groups answers as a list does, how many as a count does
        return SHOW if program.listing else AGG
    if weighted_average(program) is not None:     # one number aggregated over the kept lines, as any average is, no calc the question asks of two figures
        return AGG
    return SHOW if isinstance(program, Show) else AGG if isinstance(program, Agg) else RANK if isinstance(program, Rank) else CHECK if isinstance(program, Check) else CALC


def grains_of(program: Program) -> frozenset[str]:
    """Every grain a program, or a side or a part of it, groups a column's lines by: a month, a quarter, the ranges the
    question states."""
    found: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)
        elif is_dataclass(node) and not isinstance(node, type):
            for field in fields(node):
                held = getattr(node, field.name)
                if field.name in ("grain", "second", "each_grain") and isinstance(held, str):
                    found.add(held)
                else:
                    walk(held)

    walk(program)
    return frozenset(found)


def states_ranges(program: Program) -> bool:
    """Whether a program, or a side of it, groups by ranges the question states."""
    return any(grain.partition(":")[0] == GRAIN_RANGES for grain in grains_of(program))


def columns_of(program: Program, *, by_value: bool = False) -> frozenset[Col]:
    """Every column a program names, wherever it names it: its figure, its keys, its conditions, its order, either
    side of a calc or a check. by_value: only the columns it reads a value of, not one it asks only whether a cell is
    blank (IsBlank reads no value of its column)."""
    found: set[Col] = set()

    def walk(node) -> None:
        if by_value and isinstance(node, IsBlank):
            return
        if isinstance(node, Col):
            found.add(node)
        elif is_dataclass(node) and not isinstance(node, type):
            for field in fields(node):
                walk(getattr(node, field.name))
        elif isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)

    walk(program)
    return frozenset(found)


def is_an_amount(figure: object, of: Callable[[Col], bool]) -> bool:
    """Whether the figure a program gives, or the one a measure reads on a line, is an amount of the columns ``of`` names:
    their figures added up, averaged, less one another, over a number of something else or multiplied by one. Not a count,
    a place, a verdict or a list, nor one such amount over another, which is a share or a rate."""
    if isinstance(figure, Stated):
        return is_an_amount(figure.figure, of)
    if isinstance(figure, GroupCalc):
        return is_an_amount(figure.calc, of)
    if isinstance(figure, (Calc, RowArithmetic)):
        left, right = is_an_amount(figure.left, of), is_an_amount(figure.right, of)
        return left and not right if figure.op == OVER else left or right
    if isinstance(figure, (Agg, Breakdown, Rank)):
        counted = figure.function in (COUNT, COUNT_DISTINCT, CORRELATION) or isinstance(figure, Rank) and (figure.place is not None or figure.blanks or figure.mark is not None)
        return not counted and any(is_an_amount(read, of) for read in (figure.measure, *(Col(figure.table, position) for position in (figure.peers if isinstance(figure, Rank) else ()))))
    if figure is None or isinstance(figure, (Check, Groups, Show)):
        return False
    return any(map(of, measure_columns(figure)))


def with_columns(node: object, put_in: Mapping[Col, Col]) -> object:
    """A figure of a line, or any part of a program, with each column ``put_in`` names read as the one it gives."""
    if isinstance(node, Col):
        return put_in.get(node, node)
    if isinstance(node, tuple):
        return tuple(with_columns(held, put_in) for held in node)
    return replace(node, **{field.name: with_columns(getattr(node, field.name), put_in) for field in fields(node)}) if is_dataclass(node) else node


def of_any_table(node: object, table_id: str, header: Callable[[Col], object], left_out: Callable[[object], bool] = lambda held: False) -> object:
    """A program over the one table ``table_id`` with no table named in it: each column by what ``header`` says of it, its
    conditions in one order, without those ``left_out`` says. Two programs alike so read one thing on the lines of two tables."""
    if isinstance(node, Col):
        return ("column", header(node))
    if is_dataclass(node) and not isinstance(node, type):
        return (type(node).__name__, *((field.name, of_any_table(getattr(node, field.name), table_id, header, left_out)) for field in fields(node)))
    if isinstance(node, tuple):
        return tuple(sorted((of_any_table(held, table_id, header, left_out) for held in node if not left_out(held)), key=repr))
    return None if node == table_id else node


def _grain_column(node) -> Col | None:
    """The column whose years, months, days of the week or hours are a part's groups (its grain), or None. Kept groups are
    their key's, as a ranking's are, and no more their figure's: a count has none, and "in how many hours of the day did
    more than 2 calls come in" ended in an error, no answer (2026-12-29)."""
    if getattr(node, "grain", None) is None:
        return None
    return node.column if isinstance(node, CompareOwn) else node.key if isinstance(node, (Rank, Groups)) else node.groups[0] if isinstance(node, Breakdown) else node.measure


def keeps_currencies_apart(program: Program) -> bool:
    """Whether a program gives its figures, or its order, for each currency its lines are in (Breakdown.unit, Rank.apart)."""
    return isinstance(program, Breakdown) and program.unit is not None or isinstance(program, Rank) and program.apart


def times_of(program: Program) -> frozenset[Col]:
    """The columns a program may read the time of day of: a part of the day keeps their lines, their hours are its groups
    (a grain, a pair's second one, the one a ranking is asked inside), a figure, a rank or a shown cell of theirs is a
    moment (DateOf.timed, DaysBetween.timed, Rank.timed, Show.timed), two of a line's or a line's and a named line's are
    compared by it (CELL_MOMENTS), or lines are taken by it (Taken.by, by the day where their cells write no time: Catalog.writes_times)."""
    found: set[Col] = set()

    def walk(node) -> None:
        if isinstance(node, InHours) or isinstance(node, DateOf) and node.timed:
            found.add(node.column)
        elif isinstance(node, DaysBetween) and node.timed:
            found.update((node.start, node.end))
        elif is_dataclass(node) and not isinstance(node, type):
            if isinstance(node, CompareColumns) and node.of == CELL_MOMENTS:
                found.update((node.column, node.other))
            elif isinstance(node, CompareLine) and node.of == CELL_MOMENTS:
                found.add(node.column)
            elif isinstance(node, Taken) and node.by is not None:
                found.add(node.by)
            elif isinstance(node, (Rank, Show)):
                found.update(node.timed)
            if getattr(node, "grain", None) == GRAIN_HOUR:
                found.add(_grain_column(node))
            if getattr(node, "second", None) == GRAIN_HOUR:
                found.add(node.also if isinstance(node, Rank) else node.keys[1])
            if getattr(node, "each_grain", None) == GRAIN_HOUR:
                found.add(node.each)
            for field in fields(node):
                walk(getattr(node, field.name))
        elif isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)

    walk(program)
    return frozenset(found)


def days_of(program: Program) -> frozenset[Col]:
    """The columns a program reads the days of: a period keeps their lines, a figure is one of their days or the days
    between two of them, or their years or months are its groups (a grain)."""
    found: set[Col] = set()

    def walk(node) -> None:
        if isinstance(node, (InPeriod, InPeriods, DateOf)):
            found.add(node.column)
        elif isinstance(node, DaysBetween):
            found.update((node.start, node.end))
        elif is_dataclass(node) and not isinstance(node, type):
            if (grouped := _grain_column(node)) is not None:
                found.add(grouped)
            if isinstance(node, (Rank, Show)):
                found.update(column for column, part in shown_as(node) if part is not None)
            for field in fields(node):
                walk(getattr(node, field.name))
        elif isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)

    walk(program)
    return frozenset(found)


def worked_figures(program: Program) -> tuple[RowArithmetic, ...]:
    """Every figure a program works out of two measures of a line, wherever it holds it: what it measures, what a
    condition holds against a number, either side of a calc or a check. How two figures stand against each other
    (CompareFigure.stands) is no figure of its own: each of the two is."""
    found: list[RowArithmetic] = []

    def walk(node) -> None:
        if isinstance(node, CompareFigure) and node.stands is not None:
            node = (node.measure.left, node.measure.right)
        if isinstance(node, RowArithmetic):
            found.append(node)
        if is_dataclass(node) and not isinstance(node, type):
            for field in fields(node):
                walk(getattr(node, field.name))
        elif isinstance(node, (tuple, list, frozenset)):
            for item in node:
                walk(item)

    walk(program)
    return tuple(found)


def with_times(program: Program, writes: Callable[[Col], bool]) -> Program:
    """The program with each day it ranks by, measures or shows of a line read as the moment the cell writes (DateOf.timed,
    Show.timed, Rank.timed), of the date columns whose cells write a time of day (``writes``). A list of a column's
    different values keeps its days, its moments being another list (moments_listed); so do the days between a column's
    two ends (day_spread), a cell or a figure a check holds against a day, and a day said as a part of it."""
    timed = lambda measure: replace(measure, timed=True) if isinstance(measure, DateOf) and writes(measure.column) else measure     # noqa: E731
    shows = lambda shown: tuple(column for column, part in shown if part is None and writes(column))     # noqa: E731
    if isinstance(program, Stated):
        return replace(program, figure=with_times(program.figure, writes))
    if isinstance(program, Calc):
        return program if day_spread(program) else replace(program, left=with_times(program.left, writes), right=with_times(program.right, writes))
    if isinstance(program, Check):
        ranked = lambda side: replace(side, measure=timed(side.measure)) if isinstance(side, Rank) else side     # noqa: E731
        return replace(program, left=ranked(program.left), right=ranked(program.right))
    if isinstance(program, Agg):
        return replace(program, measure=timed(program.measure))
    if isinstance(program, Breakdown):     # the first and the last day of each group, side by side
        return replace(program, measure=timed(program.measure), also=tuple((function, timed(measure)) for function, measure in program.also))
    if isinstance(program, Rank):
        return replace(program, measure=timed(program.measure), timed=shows(shown_as(program)) if program.entity == ENTITY_LINE else ())
    if isinstance(program, Show) and not program.magnitude and (program.every or not program.listing):
        return replace(program, timed=shows(shown_as(program)))
    return program


def moments_listed(program: Program, writes: Callable[[Col], bool]) -> Show | None:
    """The list of a column's different moments beside that of its different days ("list all the times Di called"
    beside "on which days did Di call"): the listing with its date columns whose cells write a time of day read with
    it. None for any other program, and for a listing that shows no such column."""
    if not isinstance(program, Show) or not program.listing or program.every or program.timed or program.parts:
        return None
    timed = tuple(column for column in program.shown if writes(column))
    return replace(program, timed=timed) if timed else None


def by_day(program: Program) -> Program:
    """The program with every date column it ranks by, measures or shows read as its day alone (with_times, undone)."""
    if isinstance(program, Stated):
        return replace(program, figure=by_day(program.figure))
    if isinstance(program, (Calc, Check)):
        return replace(program, left=by_day(program.left), right=None if program.right is None else by_day(program.right))
    dated = lambda measure: replace(measure, timed=False) if isinstance(measure, DateOf) else measure     # noqa: E731
    if isinstance(program, (Agg, Breakdown, Rank)):
        program = replace(program, measure=dated(program.measure))
    if isinstance(program, Breakdown):
        return replace(program, also=tuple((function, dated(measure)) for function, measure in program.also))
    return replace(program, timed=()) if isinstance(program, (Rank, Show)) else program


def tables_of(program: Program) -> tuple[str, ...]:
    if isinstance(program, Stated):
        return tables_of(program.figure)
    if isinstance(program, Calc):
        return tuple(dict.fromkeys(tables_of(program.left) + tables_of(program.right)))
    if isinstance(program, Check):
        return tuple(dict.fromkeys(table for side in _sides(program) for table in tables_of(side)))
    if isinstance(program, (Show, Agg)) and program.absent is not None:
        return tuple(dict.fromkeys((program.table, program.absent.by.table)))
    return (program.table,)


def day_spread(program) -> bool:
    """The time a date column's days span: its latest day less its earliest over the same kept lines, or the other way
    round, as a spreadsheet subtracts two dates ("how many days are there between the earliest and the latest order"
    was answered with the number of different days, the generated sweep of 2026-12-23: 1 of 6 right), in days or in
    the calc's own unit of time (Calc.unit). Or the days from
    one line's day to another's (rows_apart). Any other calc of a day is no number."""
    if rows_apart(program):
        return True
    if not (isinstance(program, Calc) and program.op == MINUS and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return False
    left, right = program.left, program.right
    return (isinstance(left.measure, DateOf) and left.measure == right.measure and left.table == right.table and left.where == right.where
            and {left.function, right.function} == {MIN, MAX} and left.taken is None and right.taken is None)


def rows_apart(program) -> bool:
    """The days from the date some conditions keep to the date others do, in one column ("how many days after the Michigan
    race is the one at Bristol" was answered with the two races' miles, 1.0 for 4: the generated sweep over
    WikiTableQuestions' training tables, 2026-12-25), each the earliest its lines hold."""
    if not (isinstance(program, Calc) and program.op == MINUS and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return False
    left, right = program.left, program.right
    return (isinstance(left.measure, DateOf) and left.measure == right.measure and left.table == right.table and left.function == right.function == MIN
            and bool(left.where) and bool(right.where) and left.where != right.where and left.taken is None and right.taken is None)


def counts_days(program) -> bool:
    """Whether a program's figure is a number of days between dates: a date column's span (day_spread), or a figure of the
    lines' days between two of their dates."""
    return day_spread(program) or isinstance(program, Agg) and isinstance(program.measure, DaysBetween)


def change_sides(program) -> "tuple[Program, Program] | None":
    """A change stated as a share of where it started, (new - old) / old: its two figures as (new, old); None for any
    other program. "The percent change in reviews from 2020 to 2021" is the 2021 count less the 2020 count, over the
    2020 count: a calc of calcs the language held and no reading built until 2026-12-23, when the question was answered
    with the ratio of the two (2.825 for 182.5%; the generated sweep, none of 4 right)."""
    if (isinstance(program, Calc) and program.op == OVER and not program.magnitude and isinstance(program.left, Calc) and program.left.op == MINUS
            and not program.left.magnitude and not isinstance(program.right, Calc) and program.left.right == program.right):
        return program.left.left, program.right
    return None


def group_average(program) -> "Col | None":
    """The key of one average over a key's groups, where each group's own figure is its lines counted or a measure added:
    the lines that hold a key (or their total) over the number of different keys. "The average number of patients per
    sex" of 918 patients of two sexes is 459; until 2026-12-23 it was answered with each sex's count (the generated
    sweep, none of 10 right). None for any other program.
    A date key's groups may be its years or its months (the distinct count's grain): the lines that hold a day, which
    are those from the key's first day to its last, over the number of different years or months. "What is the average
    number of reviews per month, going by published date" was answered with the reviews of each month, or with the
    average per different day (the generated sweep's second round, 2026-12-23: 1 of 9 right). A number key's groups may
    be its equally wide ranges, and a key's of years its decades: the lines that hold one. The decoder builds no
    other calc of a count or a total over a grained distinct count (decoder._group_average is the one site), and the
    read-as line says "per month" only where the range is the key's own first and last day (output.read_as)."""
    if not (isinstance(program, Calc) and program.op == OVER and not program.magnitude and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return None
    left, right = program.left, program.right
    key = right.measure
    if left.function == COUNT_DISTINCT and left.also is not None:     # the different values of another column each group holds: the pairs the two columns make, over the number of groups ("how many different categories does a customer buy from on average")
        return key if left.also != key and right == Agg(COUNT_DISTINCT, key, right.table, right.where) and left == Agg(COUNT_DISTINCT, key, right.table, right.where, also=left.also) else None
    if not (right.function == COUNT_DISTINCT and isinstance(key, Col) and left.function in (COUNT, SUM) and left.where):
        return None
    filled = left.where[-1]
    if not (filled == IsBlank(key, True) and right.grain not in BREAKDOWN_GRAINS
            or right.grain is not None and isinstance(filled, InPeriod) and filled.column == key and filled.span.kind == P_RANGE):
        return None
    if right == Agg(COUNT_DISTINCT, key, right.table, right.where, grain=right.grain) and left == Agg(left.function, left.measure, right.table, (*right.where, filled)):
        return key
    return None


def weighted_average(program) -> "tuple[Col, Col] | None":
    """The figure and the weight of one column's average weighted by another over the kept lines: the total of the
    figure times the weight, line by line, over the total of the weight on the lines holding a number in the figure. A
    line with no number in either column adds to neither total (the product leaves it out, RowArithmetic; the weights
    are added where the figure is a number, IsNumber, and a blank weight adds nothing), a weight of 0 counts its line
    for nothing, and where the weights add to 0 there is no average. "What is the average age weighted by resting bp"
    (Heart: 53.846092) was answered 'the average of Age' (53.51), and "what is the fare-weighted average of age"
    (Titanic: 32.173465) with the plain average too (the generated sweep, 2026-12-23: none of 7 right). None for any
    other program: the same division over every weight, the figure's blanks among them, is a ratio as before."""
    if not (isinstance(program, Calc) and program.op == OVER and not program.magnitude and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return None
    left, right = program.left, program.right
    product, weight = left.measure, right.measure
    if not (isinstance(weight, Col) and isinstance(product, RowArithmetic) and product.op == TIMES and isinstance(product.left, Col) and product.right == weight and product.left != weight):
        return None
    figure = product.left
    if right == Agg(SUM, weight, left.table, (*left.where, IsNumber(figure))) and left == Agg(SUM, product, left.table, left.where):
        return figure, weight
    return None


_OTHER_WAY = {GT: (LT, LE), LT: (GT, GE), GE: (LE, LT), LE: (GE, GT), EQ: (NE,), NE: (EQ,)}
_OF_TWO = {GT: (LT, LE, EQ), LT: (GT, GE, EQ), EQ: (GT, LT, NE), NE: (EQ, GT, LT)}     # of two figures, which may be the same


def turned(check: "Check") -> "Check":
    """A comparison of two programs' figures said from its other side, which is the same one: the 2016 share above the
    2018 one is the 2018 one below it. Any other check as it is."""
    if check.quantifier != VERSUS or check.right is None or check.op is None:
        return check
    return replace(check, left=check.right, right=check.left, op=TURNED.get(check.op, check.op))


def _other_sides(claim: Compare) -> tuple[Compare, ...]:
    """A number condition on the other side of its number: of a figure that moves (stepped) the other way alone, and of one
    held below a number of its own below zero (FIGURE_BELOW), whose other side no condition says, none. "Does net migration
    go up every single year through 2050?" ended in an error once its other ways were asked for (2026-12-25)."""
    if claim.below == FIGURE_BELOW:
        return ()
    return tuple(replace(claim, op=op) for op in _OTHER_WAY[claim.op] if not claim.stepped or op in (LT, GT))


def other_ways(check: "Check") -> tuple["Check", ...]:
    """What a Yes to a check's question may say of the same figures instead: that there is some, where the check is
    whether there is none, and the other way round; that a figure stands below another, or not above it, where the check
    is whether it stands above, and of two figures any way they may stand; that every line has something else than the value, or stands on the other side of the number, where the check is whether every one has it. None of whether every line stands on a line of another table, of
    two ranks' one top and of a check answered in the question's own two words."""
    if check.said is not None or check.quantifier == SAME or check.quantifier == EVERY and check.right is None:
        return ()
    if check.quantifier == EVERY:
        claim, = set(check.left.where) - set(check.right.where)
        if isinstance(claim, Equals) and claim.value != "":
            others = (NotEquals(claim.column, claim.value),)
        elif isinstance(claim, NotEquals) and not claim.others:
            others = (Equals(claim.column, claim.value),)
        else:
            others = _other_sides(claim) if isinstance(claim, Compare) else ()
        return tuple(replace(check, left=replace(check.left, where=(*check.right.where, other))) for other in others)
    if check.quantifier in (ANY, NO):
        return (replace(check, quantifier=NO if check.quantifier == ANY else ANY),)
    return tuple(replace(check, op=op) for op in (_OF_TWO if check.quantifier == VERSUS and check.right is not None else {}).get(check.op, _OTHER_WAY[check.op]))


def group_gap(program) -> "Rank | None":
    """The ranking whose highest group's figure less its lowest group's, or over it, a calc reads: the groups of a key
    on the kept lines, each its lines counted or a number column added or averaged over its lines that hold a number
    (Rank.figure, the top group's figure at each end), a blank key in no group and a group with no number in no part of
    it. "What is the difference between the highest and the lowest average unit price across branch values"
    (Supermarket: 1.828171) was answered with the column's own highest less its lowest, 89.88, and "how far apart are
    the highest and lowest average tmin among the season values" (Climate: 14.38727) with each season's average (the
    generated sweep over DataBench's training tables, 2026-12-23: none of 13 right, each marked very likely wrong). The
    highest stands on the left, so a difference is never below 0 whichever end the question names first; one group is
    both ends, 0 apart and once itself; with no group there is no figure. The rank on the left; None for any other
    program."""
    if not (isinstance(program, Calc) and program.op in (MINUS, OVER) and not program.magnitude and isinstance(program.left, Rank) and isinstance(program.right, Rank)):
        return None
    high, low = program.left, program.right
    if not (high.entity == ENTITY_GROUP and high.direction == HIGHEST and low.direction == LOWEST and high.figure and high.function in (COUNT, SUM, AVG)
            and (high.measure is None or isinstance(high.measure, Col)) and high.key is not None and high.key.position >= 0):
        return None
    if (high.by_size or not (high.grain in (None, GRAIN_YEAR) or worked_group(high.grain)) or high.items or high.also is not None or high.place is not None or high.tie is not None
            or high.shown or high.peers or high.mark is not None or high.count != 1 or high.nth != 1):
        return None
    if any(getattr(low, field.name) != getattr(high, field.name) for field in fields(Rank) if field.name != "direction"):
        return None
    return high


def conditions_of(program: Program) -> tuple[Condition, ...]:
    if isinstance(program, Stated):
        return conditions_of(program.figure)
    if isinstance(program, Calc):
        change = change_sides(program)
        if change is not None:      # where it started stands twice in the calc and once in the question
            return conditions_of(change[0]) + conditions_of(change[1])
        if group_average(program) is not None:      # a key filled is no condition the question states
            return conditions_of(program.right)
        if weighted_average(program) is not None:   # nor is the figure holding a number: the lines are the product's
            return conditions_of(program.left)
        if group_gap(program) is not None:          # the two ends of one ranking keep the same lines, stated once
            return conditions_of(program.left)
        return conditions_of(program.left) + conditions_of(program.right)
    if isinstance(program, Check):
        return tuple(condition for side in _sides(program) for condition in conditions_of(side))
    if isinstance(program, (Breakdown, Rank)) and program.function == GROUP_CALC:     # those every line is kept by, then those one figure alone reads
        return (*program.where, *program.measure.conditions)
    return program.where


def order_name(measure: Measure) -> str | None:
    """The one coordinate the cells call reads a column by that orders the lines a program takes from an end of time
    (names.SLOT_ORDERED): a column of years or of dates, by its days or its moments. None of any other measure."""
    column = measure.column if isinstance(measure, DateOf) else measure
    return coordinate(SLOT_ORDERED, column.name) if isinstance(column, Col) else None


def measure_coordinates(measure: Measure, orders: bool = False, totals: bool = False) -> list[str]:
    """A measure's coordinates: its columns' and how it is made of them, and, where it is a figure worked out of a line's
    columns, that figure's own (worked_name). One worked out in steps has its columns' and its own alone: no reading names
    its operators; one of an average has the average the reading holds too, which a question says once ("whose average is
    above their goal"), whatever the program does with it. A reading may name it another way (scoring.measure_names): ``orders``, it orders the lines a program
    takes from an end (order_name); ``totals``, it is one total over another (total_coordinates)."""
    own = worked_name(measure)
    if own is None:
        return _by_its_columns(measure)
    return [*([coordinate(SLOT_MEASURE, column.name) for column in dict.fromkeys(measure_columns(measure))] if worked_in_steps(measure) else _by_its_columns(measure)),
            *((coordinate(SLOT_AGGREGATE, AVG),) if holds_an_average(measure) else ()), own]


def total_coordinates(measure: RowArithmetic) -> list[str]:
    """One figure over another of several lines together (names.RATIO) as a reading names a calculation of two totals:
    "what percentage of clicks turned into signups for each channel" is read as one figure over another, both added up,
    and as no figure of a line. The one on the left is named as the left too."""
    left, right = (measure_coordinates(side) for side in (measure.left, measure.right))
    return list(dict.fromkeys((coordinate(SLOT_CALC_OP, OVER), coordinate(SLOT_AGGREGATE, SUM), *left, *right,
                               *(coordinate(SLOT_CALC_LEFT, name) for name in left if name not in right and slot_of(name) not in KIND_SLOTS))))


def calculation_coordinates(measure: Measure) -> tuple[tuple[str, ...], ...]:
    """The ways a reading names a figure worked out on a line as a calculation the question asks: by one of the operators it
    is worked out by, and a part of itself (part_of_itself) as the share it passed where it started by too. None of a
    column. Two columns, one less the other, had none, as a calculation of two figures works their totals out (Calc): but
    that one is not what the worked calls name, and the growth of Dhaka from 2010 to 2020, told in millions, stood 28th on
    its list, under the differences of two cities' growths (made-up cities, 2026-12-28)."""
    ways = [(coordinate(SLOT_FORM, CALC), coordinate(SLOT_CALC_OP, op)) for op in _operators(measure)]
    return (*ways, (coordinate(SLOT_FORM, CALC), coordinate(SLOT_CHANGE, CHANGE_SHARE))) if part_of_itself(measure) else tuple(ways)


def _operators(measure: Measure) -> tuple[str, ...]:
    """The operators a line's figure is worked out by, the last step's first, each once."""
    if isinstance(measure, Size):
        return _operators(measure.measure)
    if isinstance(measure, Across):
        return (PLUS,)
    if isinstance(measure, LineAmount):
        return tuple(name.split(":", 1)[1] for name in amount_parts(measure) if slot_of(name) == SLOT_ROW_OP and name != coordinate(SLOT_ROW_OP, PERCENT_OP))
    if isinstance(measure, PercentOf):
        return tuple(dict.fromkeys((TIMES, *_operators(measure.measure))))
    return tuple(dict.fromkeys((measure.op, *_operators(measure.left), *_operators(measure.right)))) if isinstance(measure, RowArithmetic) else ()


def _by_its_columns(measure: Measure) -> list[str]:
    if isinstance(measure, Col):
        return [coordinate(SLOT_MEASURE, measure.name)]
    if held_by(measure) is not None:     # the column the question names
        return _by_its_columns(held_by(measure))
    if isinstance(measure, LineOrder):     # where lines stand is read by the order slot, with the end it takes (_body_coordinates)
        return []
    if isinstance(measure, Words):     # a text by its length, in the unit it counts: what the kinds call reads of the question
        return [coordinate(SLOT_MEASURE, measure.column.name), coordinate(SLOT_LENGTH, measure.unit)]
    if isinstance(measure, DateOf):
        return [coordinate(SLOT_MEASURE, measure.column.name)]
    if isinstance(measure, DaysBetween):
        # both dates as measures and the kind the kinds call reads; the date the days run from as the side the question
        # names first (words.py LEFT_BY_WORD_ORDER): "from A to B" is B less A, where "a minus b" names its left first
        return [coordinate(SLOT_MEASURE, measure.start.name), coordinate(SLOT_MEASURE, measure.end.name), coordinate(SLOT_APART, APART_FIGURE),
                coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, measure.start.name)), *(() if measure.unit is None else (coordinate(SLOT_ASKED_UNIT, measure.unit),))]
    if isinstance(measure, InUnit):     # the column, the unit the question asks its answer in and the unit the column holds
        return [coordinate(SLOT_MEASURE, measure.column.name), coordinate(SLOT_ASKED_UNIT, measure.unit), coordinate(SLOT_HELD_UNIT, measure.column.name, measure.held)]
    if isinstance(measure, YearsBetween):     # either column may be the one the question says little of ("how old was the bridge when it was listed")
        return [*(coordinate(SLOT_MEASURE, column.name) for column in measure_columns(measure)), coordinate(SLOT_APART, APART_FIGURE)]
    if isinstance(measure, (Across, AverageAcross)):
        return [*((coordinate(SLOT_ROW_OP, ACROSS_OP),) if isinstance(measure, Across) else ()), coordinate(SLOT_PEERS, measure.columns[0].table, peers_name(tuple(column.position for column in measure.columns)))]
    if isinstance(measure, Size):
        if figures_apart(measure) is not None:     # neither of the two is the first
            return [coordinate(SLOT_FIGURES, FIGURES_APART), *(name for name in _by_its_columns(measure.measure) if slot_of(name) != SLOT_CALC_LEFT)]
        return [coordinate(SLOT_SIZE, EACH_BY_SIZE)] + _by_its_columns(measure.measure)
    if isinstance(measure, PercentOf):
        return _by_its_columns(measure.measure) + [coordinate(SLOT_ROW_OP, PERCENT_OP)] + _by_its_columns(measure.rate)
    if isinstance(measure, LineAmount):
        return [amount_name(measure)]
    share = figures_share(measure)
    if share is not None:     # one of a line's figures over them all: the kind the figures call reads, each figure, and which is the share
        return [coordinate(SLOT_FIGURES, FIGURES_PART), *(coordinate(SLOT_MEASURE, column.name) for column in share[1]),
                coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, share[0].name))]
    left = _by_its_columns(measure.left)
    sided = [coordinate(SLOT_CALC_LEFT, name) for name in left if name.startswith(f"{SLOT_MEASURE}:")] if measure.op in (MINUS, OVER) else []
    if measure.op == TIMES and isinstance(measure.left, Col) and isinstance(measure.right, Col):
        # two columns multiplied line by line: the kind the kinds call reads of the question, and the amount the amount call reads of the two
        sided = [coordinate(SLOT_PRODUCT, PRODUCT_LINES), amount_name(measure)]
    return left + [coordinate(SLOT_ROW_OP, measure.op)] + _by_its_columns(measure.right) + sided


def shows_its_choice(program: "Rank") -> bool:
    """A rank of lines among one choice of named values that shows the one column the choice is in: "between Florida and
    Ohio, which state spent more" is answered Florida or Ohio, whatever column the question's words seem to show."""
    choices = [condition for condition in program.where if isinstance(condition, OneOf)]
    return program.entity == ENTITY_LINE and len(choices) == 1 and program.shown == (choices[0].column,)


def shown_together(shown: tuple[Col, ...]) -> list[str]:
    """Several columns shown read as a coordinate of their own: each column's link adds, and most questions ask for one thing."""
    return [coordinate(SLOT_SHOWN, TOGETHER, len(shown))] if len(shown) > 1 else []


def peers_name(peers: tuple[int, ...]) -> str:
    return ",".join(str(position) for position in peers)


def _kept_coordinates(groups: "Groups", measured=measure_coordinates) -> list[str]:
    """What groups kept by a figure of their own fill beside the key they are of: the kind the kinds call reads (of the
    different values of another column, one of its own), and a stated number as a
    comparison with it, on the measure where the figure reads one, in the unit it is stated in. Each group's total or
    count against the average of them all is no kind of kept groups the kinds call asks: the question names the key as the
    groups of that average too ("which vendors ... than the average vendor")."""
    if groups.kept == KEPT_STANDS:
        return [coordinate(SLOT_STANDS, STANDS_NAMED if groups.stood_with else STANDS_EVERY)]
    if groups.kept == KEPT_AVERAGE:
        filtered = () if groups.measure is None else (coordinate(SLOT_FILTER, groups.measure.name),)
        return [coordinate(SLOT_KEY, groups.key.name), coordinate(SLOT_AGGREGATE, groups.function), *filtered, coordinate(SLOT_COMPARISON, groups.op), coordinate(SLOT_OWN, AVG)]
    names = [coordinate(SLOT_DIFFERENT if groups.measure is not None and groups.kept in (KEPT_REPEATED, KEPT_SINGLE, COUNT) else SLOT_GROUPS, groups.kept)]
    if groups.kept in KEPT_STATED:
        if groups.measure is not None and not isinstance(groups.measure, Col):     # the kind the kinds call reads, with its two dates, or the figure of two columns
            names.extend(measured(groups.measure))
        elif groups.measure is not None:
            names.append(coordinate(SLOT_FILTER, groups.measure.name))
        names.extend(stated_bound(groups.op, groups.written, groups.below))
        names.extend(_quantity_coordinates(groups.measure, groups.stated) if groups.stated is not None else _span_number_coordinates(groups.measure, groups.number))
    elif groups.kept in (KEPT_REPEATED, KEPT_SINGLE) and groups.measure is not None:     # more than one, or only one, of another column's values
        names.append(coordinate(SLOT_FILTER, groups.measure.name))
    elif groups.kept == KEPT_OVERALL:      # the measure's own average, no number: a figure of its own, as a line's is (CompareOwn)
        names.extend((coordinate(SLOT_FILTER, groups.measure.name), coordinate(SLOT_COMPARISON, groups.op), coordinate(SLOT_OWN, AVG)))
    return names


def over_lines(program: Program, where: tuple) -> Program:
    """The program over the lines these conditions keep; a ranking of the groups a figure of their own keeps (Rank.kept)
    keeps them by that figure of those lines too."""
    kept = getattr(program, "kept", None)
    return replace(program, where=where, kept=replace(kept, where=where)) if isinstance(kept, Groups) else replace(program, where=where)


def _with_figures(program: Program, changed: Callable[[Program], Program]) -> Program:
    """A program with each of its figures as ``changed`` gives it: both sides of a calc or a check, the one a stated figure is."""
    if isinstance(program, Stated):
        return replace(program, figure=_with_figures(program.figure, changed))
    if isinstance(program, (Calc, Check)):
        return replace(program, left=_with_figures(program.left, changed), right=None if program.right is None else _with_figures(program.right, changed))
    return changed(program)


def read_again(program: Program) -> Program:
    """A program that reads each thing once in a figure (READ_ONCE) with it read again for every line that names it."""
    return _with_figures(program, lambda figure: replace(figure, once=None) if getattr(figure, "once", None) is not None else figure)


def figures_once(program: Program) -> "tuple[Agg | Rank | Breakdown | Groups, ...]":
    """The figures of a program that read each thing a key names once (READ_ONCE), in the order it holds them."""
    if isinstance(program, Stated):
        return figures_once(program.figure)
    if isinstance(program, (Calc, Check)):
        return tuple(figure for side in (program.left, program.right) if side is not None for figure in figures_once(side))
    return () if getattr(program, "once", None) is None else (program,)


def worked_from(figure: "Agg | Rank | Breakdown | Groups") -> tuple[Col, ...]:
    """The columns a figure, or each of a breakdown's, is worked out from; () where one of them only counts."""
    measures = [measure for _function, measure in figure.figures] if isinstance(figure, Breakdown) else [figure.measure]
    return () if any(measure is None or isinstance(measure, (GroupCalc, LineOrder)) for measure in measures) else tuple(dict.fromkeys(column for measure in measures for column in measure_columns(measure)))


def read_once(program: Program, catalog) -> Program:
    """A program with each thing read once in every figure of its that a second line naming one changes (READ_ONCE): a figure
    of what another tab holds of the things a key of the lines names (Catalog.thing_key). Itself where it has none."""
    def of_things(figure: Program) -> Program:
        if not isinstance(figure, (Agg, Rank, Breakdown, Groups)) or (key := catalog.thing_key(figure.table, tuple(column.position for column in worked_from(figure)))) is None:
            return figure
        try:
            return replace(figure, once=Col(figure.table, key))
        except ValueError:     # a figure a second line does not change, or one of its lines in a way of its own
            return figure
    return _with_figures(program, of_things)


def own_day(program: Show | Agg) -> tuple[str, InPeriod] | None:
    """Which of the days its own lines hold a program keeps a thing by, its first or its last, and the period that day falls
    in: the lines of the period whose key stands on no line of an earlier day ("the customers who first ordered in 2025")
    or of a later one ("who last ordered in 2024", "who has not ordered since March"). None of any other program."""
    absent = program.absent
    if absent is None or absent.by != absent.key or len(absent.where) != 1 or not isinstance(absent.where[0], InPeriod):
        return None
    days = absent.where[0]
    if days.span.start is None or (days.span.start == PERIOD_FIRST) == (days.span.end == PERIOD_LAST):     # the days of one side of a period
        return None
    end = OWN_FIRST if days.span.start == PERIOD_FIRST else OWN_LAST
    beside = int((day_from(days.span.end, 1) if end == OWN_FIRST else day_from(days.span.start, -1))[:4])     # the year of the period's first day, or of its last
    for held in program.where:
        if isinstance(held, InPeriod) and held.column == days.column:
            dated = [span for year in (beside, beside - 1) if (span := in_year(held.span, year)) is not None]     # a run over the new year ends in the year after its first month's
            if any(rest_of(span, end) == days.span for span in dated):
                return end, held
    return None


def _absent_coordinates(program: Show | Agg, read=condition_coordinates) -> list[str]:
    """What an absence fills beside the program it keeps the lines of: no line holds them, the quantifier "no"; the table
    the lines are missing from, the kind the absence call reads; on another table, that table and how many conditions it
    holds; and each condition. Of a thing kept by its own first or last day (own_day), that kind alone, which the clock
    call reads: the days it has no line of are the program's, not the question's."""
    absent, table, held = program.absent, program.table, own_day(program)
    if held is not None:
        return [coordinate(SLOT_OWN_DAY, held[0])]
    names = [coordinate(SLOT_QUANTIFIER, NO), coordinate(SLOT_ABSENT, absent.by.table)]
    if absent.by.table != table:
        names.extend((coordinate(SLOT_TABLE, absent.by.table), coordinate(SLOT_CONDITIONS, absent.by.table, len(set(absent.where)))))
    for condition in absent.where:
        names.extend(read(condition))
    return names


def _body_coordinates(program: Program, read=condition_coordinates, measured=measure_coordinates) -> list[str]:
    """What a program fills, its form aside."""
    names: list[str] = []
    if isinstance(program, Check):
        stated = [coordinate(SLOT_COMPARISON, program.op)] if program.op is not None else []
        stated += [coordinate(SLOT_NUMBER, number_text(program.written))] if program.number is not None else []
        if program.below:
            stated = list(stated_bound(program.op, program.number, program.below))
        stated += _quantity_coordinates(program.left.measure, program.stated) if program.stated is not None else _span_number_coordinates(getattr(program.left, "measure", None), program.number)
        if program.said is not None:
            stated += [coordinate(SLOT_SAID, SAID_ABOVE, fold(program.said[0])), coordinate(SLOT_SAID, SAID_BELOW, fold(program.said[1]))]
        if program.text is not None:
            compared = program.left.shown[0] if isinstance(program.left, Show) or program.left.entity == ENTITY_LINE else program.left.key
            stated.append(coordinate(SLOT_VALUE, compared.name, fold(program.text)))
        return [coordinate(SLOT_QUANTIFIER, program.quantifier), *stated, *(name for side in _sides(program) for name in _body_coordinates(side, read, measured))]
    if isinstance(program, Calc):
        change, key = change_sides(program), group_average(program)
        if change is not None:      # the kind of calc the kinds call reads, then its two figures
            return [coordinate(SLOT_CHANGE, CHANGE_SHARE), *_body_coordinates(change[0], read, measured), *_body_coordinates(change[1], read, measured)]
        if key is not None:         # each group's own figure, the key of the groups, and what the question keeps the lines by
            figure, grain = program.left, program.right.grain
            counted = figure.function if figure.also is None else COUNT      # a group's different values are counted, as its lines are
            own = figure.measure if figure.also is None else figure.also
            return [coordinate(SLOT_PER, counted), coordinate(SLOT_TABLE, figure.table), coordinate(SLOT_AGGREGATE, figure.function),
                    *(measured(own) if own is not None else ()), coordinate(SLOT_KEY, key.name), *([_group_coordinate(grain)] if worked_group(grain) else []),
                    *(name for condition in program.right.where for name in read(condition))]
        weighted = weighted_average(program)
        if weighted is not None:    # the kind the kinds call reads, an average, its figure and its weight each a column the measure names, and the lines' conditions
            return [coordinate(SLOT_PRODUCT, PRODUCT_WEIGHTED), coordinate(SLOT_TABLE, program.left.table), coordinate(SLOT_AGGREGATE, AVG),
                    *(coordinate(SLOT_MEASURE, column.name) for column in weighted),
                    *(name for condition in program.left.where for name in read(condition))]
        gap = group_gap(program)
        if gap is not None:         # the kind the kinds call reads and its calculation, each group's own figure, the key of the groups, and what the question keeps the lines by
            return [coordinate(SLOT_GAP, GAP_DIFFERENCE if program.op == MINUS else GAP_RATIO), coordinate(SLOT_CALC_OP, program.op), coordinate(SLOT_TABLE, gap.table),
                    coordinate(SLOT_AGGREGATE, gap.function), *(measured(gap.measure) if gap.measure is not None else ()), coordinate(SLOT_KEY, gap.key.name),
                    *([_group_coordinate(gap.grain)] if worked_group(gap.grain) else []),
                    *(name for condition in gap.where for name in read(condition))]
        if total_share(program) is not None:     # the same share of the kept lines' totals, its conditions stated once
            return [coordinate(SLOT_CALC_OP, OVER), coordinate(SLOT_TABLE, program.left.table), *measured(RowArithmetic(program.left.measure, OVER, program.right.measure)),
                    *(name for condition in program.left.where for name in read(condition))]
        if rows_apart(program):     # the kind the clock call reads, the column of dates, and what each side keeps its line by: no earliest is asked
            return [coordinate(SLOT_CALC_OP, MINUS), coordinate(SLOT_APART, APART_ROWS), coordinate(SLOT_TABLE, program.left.table), *measured(program.left.measure),
                    *(name for side in (program.left, program.right) for condition in side.where for name in read(condition))]
        spread = [coordinate(SLOT_EXTENT, EXTENT_DAYS)] if day_spread(program) else []     # the time a date column's two ends span, the kind the kinds call reads, and the unit it is asked in
        if program.unit is not None:
            spread.append(coordinate(SLOT_ASKED_UNIT, program.unit))
        ends = (lambda measure, orders=False, totals=False: measured(measure, True)) if spread else measured     # the first and the last line by its dates
        return [coordinate(SLOT_CALC_OP, program.op), *spread, *([coordinate(SLOT_SIZE, STATED_BY_SIZE)] if program.magnitude else []), *_body_coordinates(program.left, read, ends), *_body_coordinates(program.right, read, ends)]
    names.append(coordinate(SLOT_TABLE, program.table))
    if isinstance(program, Show):
        if program.every:     # every column, named as one: no column of it is one the question names
            names.append(coordinate(SLOT_LISTING, EVERY_COLUMN))
        elif program.across:  # a peer set, named as one, as a rank across it names it
            names.append(coordinate(SLOT_PEERS, program.table, peers_name(tuple(column.position for column in program.shown))))
        else:
            names.extend(coordinate(SLOT_SHOWN, column.name) for column in program.shown)
            names.extend(shown_together(program.shown))
        names.extend(coordinate(SLOT_DAY_PART, part) for part in program.parts if part is not None)
        if program.magnitude:
            names.append(coordinate(SLOT_SIZE, STATED_BY_SIZE))
        if program.listing:
            names.append(coordinate(SLOT_LISTING, "yes"))
        if program.order is not None:
            names.append(coordinate(SLOT_SORTED, program.order))
        if program.by is not None:
            names.append(coordinate(SLOT_MEASURE, program.by.name))
        if program.step is not None:
            names.append(coordinate(SLOT_NEIGHBOUR, program.step))
        if program.absent is not None:
            names.extend(_absent_coordinates(program, read))
    elif isinstance(program, Agg):
        if program.function == LONGEST_RUN:     # a count of lines in a row: the count's aggregate, the run the order slot's
            names.extend((coordinate(SLOT_AGGREGATE, COUNT), coordinate(SLOT_ORDER, RUN)))
        elif program.function == PERCENTILE:    # no aggregate a reading names: the kind the kinds call reads, by its percent
            names.append(coordinate(SLOT_PERCENTILE, program.level))
        elif program.function == CORRELATION:   # nor this: the kind the kinds call reads of two columns
            names.append(coordinate(SLOT_RELATION, RELATION_CORRELATION))
        elif program.function == COLUMN_COUNT:  # nor the sheet's own columns counted: the kind the kinds call reads of the sheet itself
            names.append(coordinate(SLOT_SHEET, SHEET_COLUMNS))
        elif program.function != RATIO:         # nor one figure over another: its measure says what it is, or its two totals do
            names.append(coordinate(SLOT_AGGREGATE, program.function))
        if program.cells and program.function == AVG:     # of one line it is the line's own average, and named as that is
            names.extend(measured(AverageAcross(program.measure.columns)))
        elif program.cells:     # the peers themselves, not their sum on a line: no row operator is read
            names.append(coordinate(SLOT_PEERS, program.table, peers_name(tuple(column.position for column in program.measure.columns))))
        elif program.measure is not None:
            names.extend(measured(program.measure, totals=program.function == RATIO))
        if program.function == CORRELATION:     # the other column of the two, read as the first is
            names.append(coordinate(SLOT_MEASURE, program.also.name))
        elif program.also is not None:    # the other column of the pairs counted, read as the first is, and the kind the kinds call reads
            names.extend((coordinate(SLOT_MEASURE, program.also.name), coordinate(SLOT_PAIRS, PAIRS_COUNTED)))
        if worked_group(program.grain):
            names.append(_group_coordinate(program.grain))
        elif program.grain is not None:     # a date column's different years or months, the kind the kinds call reads
            names.append(coordinate(SLOT_EXTENT, program.grain))
        if program.magnitude:
            names.append(coordinate(SLOT_SIZE, STATED_BY_SIZE))
        if program.taken is not None and program.taken.by_column:     # the lines of another column's highest or lowest values: the end the kinds call reads, that column read as a rank's measure is, how many a stated number
            names.extend((coordinate(SLOT_TAKEN_BY, program.taken.end), *measured(program.taken.by, True), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
        elif program.taken is not None and program.taken.by_number:     # the lines of the measure's highest or lowest numbers: the end the kinds call reads, how many a stated number
            names.extend((coordinate(SLOT_TAKEN, program.taken.end), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
        elif program.taken is not None:     # the lines taken by place: the end is the order slot's, how many a stated number
            names.extend((coordinate(SLOT_ORDER, program.taken.end), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
        if program.absent is not None:
            names.extend(_absent_coordinates(program, read))
    elif isinstance(program, Breakdown):     # the unit is the sheet's, not the question's: it fills no coordinate
        if program.function == GROUP_CALC:
            names.extend(_group_calc_coordinates(program.measure, read, measured))
        elif program.also or program.by_column:     # the figures together, as the several call reads them of the sheet's columns
            names.extend((coordinate(SLOT_SEVERAL, SEVERAL_EACH if program.by_column else SEVERAL_FIGURES), coordinate(SLOT_OF_SEVERAL, program.table, figures_name(
                (function, held.position if held is not None else None) for function, measure in program.figures
                for held in ((None,) if measure is None else (held_by(measure),) if held_by(measure) is not None else measure_columns(measure))))))
        elif program.function == RATIO:
            names.extend(measured(program.measure, totals=True))
        else:
            names.append(coordinate(SLOT_AGGREGATE, program.function))
            if program.measure is not None:
                names.extend(measured(program.measure))
        if program.bounds is not None:
            names.extend((coordinate(SLOT_COMPARISON, program.bounds[0]), coordinate(SLOT_NUMBER, number_text(program.bounds[1]))))
        names.extend(coordinate(SLOT_KEY, key.name) for key in program.keys)
        names.extend(coordinate(SLOT_SPLIT, key.name) for key in program.keys)
        if len(program.keys) == 2:        # a figure for each pair two columns make, the kind the kinds call reads
            names.append(coordinate(SLOT_PAIRS, PAIRS_EACH))
        names.extend(grain_coordinates(program.grain, program.second))
    elif isinstance(program, Groups):
        # the kept groups are what a distinct count of the key counts, or what a list of it lists: those coordinates,
        # and how they are kept (_kept_coordinates).
        # Groups kept by a figure of a measure are counted by their key as a breakdown names its key: "how many season
        # values have an average tmin above the overall average tmin" is read with season the key and tmin the measure,
        # and the key named as what is counted counted the different tmin, each with an average of another column above
        # its own (the generated sweep, 2026-12-24: 9 of 30 such counts right)
        if program.listing:
            names.extend((coordinate(SLOT_SHOWN, program.key.name), coordinate(SLOT_LISTING, "yes")))
        else:
            names.extend((coordinate(SLOT_AGGREGATE, COUNT_DISTINCT), coordinate(SLOT_MEASURE if program.measure is None and program.kept != KEPT_AVERAGE or program.kept == KEPT_STANDS else SLOT_KEY, program.key.name)))
        names.extend((*grain_coordinates(program.grain), *_kept_coordinates(program, measured)))
    else:
        names.append(coordinate(SLOT_ENTITY, program.entity))
        if isinstance(program.measure, LineOrder):     # the first or the last lines: which end is the order slot's, not a direction's
            names.append(coordinate(SLOT_ORDER, FIRST if program.direction == LOWEST else LAST))
        elif program.every:     # the whole of it, and which end stands first: one question reads both
            names.append(coordinate(SLOT_SORTED, program.direction))
        elif program.ends:      # both of its ends: neither the highest nor the lowest is the one asked
            names.append(coordinate(SLOT_SEVERAL, SEVERAL_ENDS))
        else:
            names.append(coordinate(SLOT_DIRECTION, program.direction))
        if program.function == GROUP_CALC:
            names.extend(_group_calc_coordinates(program.measure, read, measured))
        elif program.function not in (None, RATIO):
            names.append(coordinate(SLOT_AGGREGATE, program.function))
        if program.measure is not None and program.function != GROUP_CALC:
            names.extend(measured(program.measure, program.entity == ENTITY_LINE, program.function == RATIO))
        if not shows_its_choice(program):     # "which of A or B": the choice says what is shown, no shown column is read
            names.extend(coordinate(SLOT_SHOWN, column.name) for column in program.shown)
            names.extend(shown_together(program.shown))
        names.extend(coordinate(SLOT_DAY_PART, part) for part in program.parts if part is not None)
        if program.key is not None:
            names.append(coordinate(SLOT_KEY, program.key.name))
        if isinstance(program.measure, DateOf) and program.function in (MIN, MAX):     # by the first or the last day each group has, the kind the clock call reads
            names.append(coordinate(SLOT_OWN_DAY, OWN_FIRST if program.function == MIN else OWN_LAST))
        if program.also is not None:      # the second key of the pairs ranked, and the kind the kinds call reads
            names.extend((coordinate(SLOT_KEY, program.also.name), coordinate(SLOT_PAIRS, PAIRS_RANKED)))
        names.extend(grain_coordinates(program.grain, program.second))
        if program.place is not None:     # the one named, as a condition on its column names a value, and that its place is asked
            names.extend((coordinate(SLOT_PLACE, PLACE_HELD), coordinate(SLOT_FILTER, program.place.column.name),
                          coordinate(SLOT_VALUE, program.place.column.name, fold(program.place.value))))
        if program.peers:
            names.append(coordinate(SLOT_PEERS, program.table, peers_name(program.peers)))
        if program.by_size:
            names.append(coordinate(SLOT_SIZE, BY_SIZE))
        if program.mark is not None:
            names.append(coordinate(SLOT_VALUE, program.table, fold(program.mark)))
        if program.count > 1:
            names.append(coordinate(SLOT_NUMBER, number_text(program.count)))
            if program.each is None or program.apart:      # inside each group a list already (answer_type_of)
                names.append(coordinate(SLOT_SEVERAL_KEPT, A_LIST))
        if program.nth > 1:
            names.append(coordinate(SLOT_NTH, str(program.nth)))
        if program.tie is not None:
            names.append(coordinate(SLOT_TIE, program.tie))
        if program.kept is not None:     # the groups ranked are those a figure of their own keeps
            names.extend(_kept_coordinates(program.kept, measured))
        if program.blanks:     # the sheet's own columns by their blank cells: no peer set the question names, the kind the kinds call reads
            names.append(coordinate(SLOT_SHEET, SHEET_BLANKS))
        if program.each is not None and not program.apart:     # the currency's column is the sheet's to part by, no question's
            names.append(each_coordinate(program.each, program.each_grain))
            if program.each_grain is None:
                names.append(coordinate(SLOT_SPLIT, program.each.name))
    for condition in program.where:
        names.extend(read(condition))
    if getattr(program, "power", 0):     # a list whose figures the question asks in a size (Rank.power, Breakdown.power)
        names.append(coordinate(SLOT_UNIT, program.power))
    return names


def filled_again(program: Program, read=condition_coordinates, measured=measure_coordinates) -> dict[str, int]:
    """The coordinates more than one part of a program fills, each with how many parts beside the first: what a sum over
    its parts counts again and its own score (coordinates) counts once. ``read``, ``measured``: how each condition and
    each measure is named (coordinates)."""
    figure = program.figure if isinstance(program, Stated) else program
    return {name: parts - 1 for name, parts in Counter(_body_coordinates(figure, read, measured)).items() if parts > 1}


def _group_calc_coordinates(held: GroupCalc, read, measured) -> list[str]:
    """What a figure worked out for each group fills (GroupCalc): its calculation, as a calc of two numbers fills it, then
    what each of its two figures does."""
    calculated = coordinate(SLOT_CALC_OP, held.calc.op) if change_sides(held.calc) is None else coordinate(SLOT_CHANGE, CHANGE_SHARE)
    return [calculated, *(name for figure in held.figures for name in _body_coordinates(figure, read, measured))]


def each_coordinate(column: Col, grain: str | None) -> str:
    """The groups a ranking is asked inside (Rank.each), as the cells call reads them: a column, or a stretch of its days."""
    return coordinate(SLOT_EACH, column.name, *(() if grain is None else (grain,)))


def grain_coordinates(*grains: str | None) -> list[str]:
    """What the grains of a program's keys are read as: a day of the week, an hour of the day, or groups no column lists;
    nothing for a date's own month or year, which the reading does not tell from its days."""
    return [coordinate(SLOT_GRAIN, grain) if grain in (GRAIN_WEEKDAY, GRAIN_HOUR) else _group_coordinate(grain) for grain in grains if grain in (GRAIN_WEEKDAY, GRAIN_HOUR) or worked_group(grain)]


def _group_coordinate(grain: str) -> str:
    """What a program's groups no column lists are read as: the ranges the question writes out, or their kind and width."""
    kind, _, spelled = grain.partition(":")
    return coordinate(SLOT_BANDS, stated_ranges(spelled)) if kind == GRAIN_RANGES else coordinate(SLOT_GRAIN, grain)


def coordinates(program: Program, column_kind=None, read=condition_coordinates, measured=measure_coordinates) -> tuple[str, ...]:
    """Every coordinate a program fills, each once, in a stable order: the form first, then its answer type when column_kind says what its columns hold. In a calc, the coordinates only the left side fills are also named as that side's, since a - b is not b - a.
    read: how each condition is named: by its parts, or as a reading reads it (scoring.condition_names); measured: the same of each measure (scoring.measure_names)."""
    if isinstance(program, Stated):     # the figure's own coordinates, then how the question asks it stated
        stated = [coordinate(slot, held) for slot, held in ((SLOT_UNIT, program.power or None), (SLOT_PLACES, program.places), (SLOT_RATE_PER, program.per), (SLOT_TIME_UNIT, program.time)) if held is not None]
        return tuple(dict.fromkeys((*coordinates(program.figure, column_kind, read, measured), *stated)))
    if (day := end_of_days(program)) is not None:     # the first or the last day's own coordinates, then the part of it asked
        kind = () if column_kind is None else (coordinate(SLOT_ANSWER_TYPE, answer_type_of(program if isinstance(day, Agg) else day, column_kind)),)
        return tuple(dict.fromkeys((*coordinates(day, None, read, measured), *kind, coordinate(SLOT_DAY_PART, program.parts[0]))))
    # the groups a ranking is asked inside name its form whole (names.SLOT_EACH)
    names = [coordinate(SLOT_FORM, form_of(program))] if getattr(program, "each", None) is None else []
    if column_kind is not None:
        names.append(coordinate(SLOT_ANSWER_TYPE, answer_type_of(program, column_kind)))
    names.extend(_body_coordinates(program, read, measured))
    names.append(coordinate(SLOT_CONDITIONS, tables_of(program)[0], stated_conditions(program)))
    if weighted_average(program) is not None:     # a figure and its weight, each named as what it is: no side of it is a left the question names
        return tuple(dict.fromkeys(names))
    if group_gap(program) is not None:     # the highest stands first whichever end the question names first: no side is a left it names
        return tuple(dict.fromkeys(names))
    if total_share(program) is not None:     # the figure it is a share of is named already
        return tuple(dict.fromkeys(names))
    sides = None
    if isinstance(program, Calc) and program.op != PLUS and group_average(program) is None:
        sides = change_sides(program) or (program.left, program.right)     # a change: what it came to, against where it started
    elif isinstance(program, (Breakdown, Rank)) and program.function == GROUP_CALC and not program.measure.whole:     # the same figure of the group and of every line: no side is a left the question names
        sides = program.measure.figures
    if sides is not None:
        first, second = sides

        def parts(condition):
            # the values a side keeps by what they are ("more adults than children") are read whole, and name that side whole
            kept = read(condition)
            return kept if kept and slot_of(kept[0]) == SLOT_AMONG else condition_coordinates(condition)

        left, right = list(dict.fromkeys(_body_coordinates(first, parts))), set(_body_coordinates(second, parts))
        # a kind (names.KIND_SLOTS: a product, a text's length, ...) is read of the question, of no side of it: a calc
        # holding one names its left as it did. "calc_left:length:words" stood on the stock list's words-less-a-number
        # calcs, a name no stock reading asks, and moved them down the choice's options (outside review, 2026-12-24)
        left = [name for name in left if slot_of(name) not in KIND_SLOTS or slot_of(name) == SLOT_AMONG]
        only = [name for name in left if name not in right] or left      # a over a plus b: the left is all inside the right, and it is still a, not b
        names.extend(coordinate(SLOT_CALC_LEFT, name) for name in only)
    return tuple(dict.fromkeys(names))


def stated_conditions(program: Program) -> int:
    """How many conditions the question states for a program: those it keeps lines by (the two sides of an either
    apart), the one a rank's place names its line or group by, and the number groups are kept against. Of two figures of
    two tables, a condition both are kept by, each on its own table's column, is stated once."""
    groups = program if isinstance(program, Groups) else program.kept if isinstance(program, Rank) else None
    extra = int(isinstance(program, Rank) and program.place is not None) + int(groups is not None and groups.kept in (*KEPT_STATED, *KEPT_OWN)) + int(isinstance(program, Breakdown) and program.bounds is not None)
    conditions = conditions_of(program)
    one, other = change_sides(program) or ((program.left, program.right) if isinstance(program, (Calc, Check)) else (None, None))
    if isinstance(one, Agg) and isinstance(other, Agg) and one.table != other.table:
        said = {same_but_column(condition) for condition in one.where}
        conditions = (*one.where, *(condition for condition in other.where if same_but_column(condition) not in said))
    return condition_count(conditions) + extra


def answer_type_of(program: Program, column_kind) -> str:
    if isinstance(program, Stated):     # so many per 1,000 are a number, where the ratio itself is a share
        return answer_type_of(program.figure, column_kind) if program.per is None else A_PERCENT if program.per == IN_PERCENT else A_NUMBER
    """The coarse type a program answers with. column_kind(Col) says a column's value kind; where it is a catalog's own
    (Catalog.column_kind), a rank across columns compared by period answers with a date (Catalog.peers_kind: "which
    surveyed year was highest" is answered 1978, the column's name), any other with the name of a column."""
    if isinstance(program, Check):
        return A_YES_NO
    if isinstance(program, Calc):
        if group_average(program) is not None:      # an average over groups is a figure, no share of a whole
            return A_NUMBER
        if weighted_average(program) is not None:   # and so is a weighted average
            return A_NUMBER
        if group_gap(program) is not None:          # and how far apart two groups' figures are, or how many times one is the other
            return A_NUMBER
        return A_PERCENT if program.op == OVER else A_NUMBER
    if isinstance(program, Agg):
        if isinstance(program.measure, DateOf):     # the earliest or the latest day of a date column
            return A_DATE
        if program.function == COLUMN_COUNT:       # the sheet's own columns, counted
            return A_COUNT
        if is_a_share(program.measure):
            return A_PERCENT
        return A_COUNT if program.function in (COUNT, COUNT_DISTINCT, LONGEST_RUN) else A_NUMBER
    if isinstance(program, Breakdown):      # a figure for each group: the figure's type
        return _type_of_figure(program)
    if isinstance(program, Groups):
        return A_LIST if program.listing else A_COUNT
    if isinstance(program, Show):
        if program.listing:
            return A_LIST
        return type_of_groups(shown_as(program), column_kind)
    if program.place is not None:           # a place is a number
        return A_NUMBER
    if program.every or program.ends:       # each of them, in order, or what stands at each end
        return A_LIST
    if program.each is not None and not program.apart:     # a row for each group, whatever its cells
        return A_LIST
    if program.blanks:                      # a column of the sheet, by its name
        return A_NAME
    if program.entity == ENTITY_PEER:
        catalog = getattr(column_kind, "__self__", None)
        return A_DATE if program.mark is None and hasattr(catalog, "peers_kind") and catalog.peers_kind(program.table, program.peers) == A_DATE else A_NAME
    if program.entity == ENTITY_LINE and not program.shown:      # the figures themselves
        return A_NUMBER
    if program.entity == ENTITY_GROUP and program.figure:        # the top group's figure
        return _type_of_figure(program)
    if program.entity == ENTITY_GROUP:
        return type_of_groups(((program.key, program.grain), *(((program.also, program.second),) if program.also is not None else ())), column_kind)
    return type_of_groups(shown_as(program), column_kind)


def type_of_groups(keys: tuple[tuple[Col, str | None], ...], column_kind) -> str:
    """The type a group answers with, by its key and the key's grain, or a shown cell, by its column and the part of its
    day it is said as (shown_as). Several together answer as their kinds do, whichever stands first on the sheet: a figure
    if any is one, else a date, else a name."""
    return _type_together({_type_of_group(key, grain, column_kind) for key, grain in keys})


def _type_of_group(key: Col, grain: str | None, column_kind) -> str:
    """A week answers by the Monday it begins on, any other group no column lists by its label, a day of the week by its
    name, an hour of the day by its number, 0 to 23, and a key's own values, months and years as its cells do."""
    if worked_group(grain) or grain == GRAIN_WEEKDAY:
        return A_DATE if grain == GRAIN_WEEK else A_NAME
    return A_NUMBER if grain == GRAIN_HOUR else _type_of_column(key, column_kind)


def _type_of_figure(program: "Breakdown | Rank") -> str:
    """The type of the figure each group has: lines counted, a share where one is worked out by a division, the first or
    the last day of a date column, a number; of several side by side (Breakdown.also), counts or days where each is one.
    One figure over another is a number, or a percentage as the question asks it (scoring.read_names)."""
    if program.function == GROUP_CALC and program.measure.divides or is_a_share(program.measure):
        return A_PERCENT
    if getattr(program, "also", None) and isinstance(program, Breakdown):
        return (A_COUNT if all(function in (COUNT, COUNT_DISTINCT) for function, _measure in program.figures)
                else A_DATE if all(isinstance(measure, DateOf) for _function, measure in program.figures) else A_NUMBER)
    return A_COUNT if program.function in (COUNT, COUNT_DISTINCT) else A_DATE if isinstance(program.measure, DateOf) else A_NUMBER


def _type_together(kinds: set[str]) -> str:
    return A_NUMBER if A_NUMBER in kinds else A_DATE if A_DATE in kinds else A_NAME


def _type_of_column(column: Col, column_kind) -> str:
    if column.position == SECTION:
        return A_NAME
    kind = column_kind(column)
    return A_NUMBER if kind == "number" else A_DATE if kind in ("date", "period") else A_NAME


__all__ = ["InPeriods", "Absent", "Across", "AverageAcross", "Agg", "CompareLength", "CompareOwn", "OWN_BOUNDS", "OWN_ENDS", "change_sides", "day_spread", "group_average", "Either", "Groups", "Named", "SUMMED_IN", "condition_count", "stated_conditions", "Stated", "STATED_SIZES", "STATED_PLACES_MOST", "IN_PERCENT", "Taken", "Between", "Breakdown", "Calc", "Check", "OneOf", "Col", "Compare", "CompareColumns", "CompareLine", "Condition", "Contains", "DateOf", "Equals", "InPeriod", "InYears", "InSection", "IsBlank", "IsNumber", "LineOrder", "Measure", "NotEquals", "OnLine", "PercentOf", "PeriodSpan", "Program", "Rank", "RowArithmetic", "SECTION", "Show", "Size", "Words",
           "TOGETHER", "addresses_labels", "addresses_printed", "answer_type_of", "coordinates", "shown_together", "shows_its_choice", "conditions_of", "form_of", "measure_columns", "tables_of", "peers_name"]
__all__.append("weighted_average")
__all__ += ["InHours", "figures_name", "one_by_one"]
__all__ += ["Both"]
__all__ += ["CompareDays", "DaysBetween", "YearsBetween", "counts_days", "rows_apart", "InUnit", "Quantity", "worked_figures", "worked_name", "worked_out", "is_a_share"]
__all__ += ["group_gap", "which_is_above"]
__all__ += ["LineAmount", "amount_name", "amount_named", "same_but_column"]
__all__ += ["CompareFigure", "FigureBetween", "CompareEach", "figures_apart", "figures_share", "grains_of", "states_ranges", "total_share"]
__all__ += ["end_of_days", "shown_as", "amount_parts", "counts_blanks", "needed_sides", "one_over_another", "part_of_itself", "taken_together", "worked_in_steps", "worked_name", "worked_named"]


def shape_of(program: Program) -> tuple[str, ...]:
    """A program's structure as names, each once and sorted: the type of every node it is built of (a column aside)
    and each field of a node that is set to other than its default ("Rank", "Rank.figure", "CompareOwn"). The records
    name an answer's form by it (regress/run_dev_decisions.py), so each mark level's reliability is read per form and a
    form the language gained shows as the names an earlier language lacked; no served answer reads it."""
    from dataclasses import MISSING

    names: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, tuple):
            for member in node:
                walk(member)
            return
        if not is_dataclass(node) or isinstance(node, Col):
            return
        kind = type(node).__name__
        names.add(kind)
        for held in fields(node):
            value = getattr(node, held.name)
            unset = held.default if held.default is not MISSING else held.default_factory() if held.default_factory is not MISSING else MISSING
            if unset is not MISSING and value != unset:
                names.add(f"{kind}.{held.name}")
            walk(value)

    walk(program)
    return tuple(sorted(names))


__all__ += ["held_by", "shape_of"]
