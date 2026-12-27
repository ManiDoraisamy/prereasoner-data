"""The program language: show, agg, rank and calc over a compiled sheet, with size and row arithmetic in the measure.

Each form is a typed, immutable dataclass over the SheetModel's tables and columns. Same slots, same program: every meaning (signs, blanks, printed lines, partial match, periods, ties) is fixed in semantics.py and lowering.py, none
is a choice a program makes. coordinates() names what a program fills, one coordinate per slot; the additive score in scoring.py reads only those names.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from typing import TypeAlias

from engine.program.names import (MIN, MAX, CELL_AGGREGATES, ORDER_ENDS, SUM, A_COUNT, A_DATE, A_LIST, A_NAME, A_NUMBER, A_PERCENT, A_YES_NO, AFTER, ANY, BEFORE, BETWEEN, BREAKDOWN, CHECK, CHECK_OPS, COMPARE_OPS, EQ, GT, LT, EVERY, EVERY_COLUMN, IS, NO, QUANTIFIERS, SAID_ABOVE, SAID_BELOW, SAME, SLOT_NEIGHBOUR, SLOT_ORDER, SLOT_QUANTIFIER, SLOT_SAID, VERSUS, FIRST, LAST, LOWEST, AGG, AGGREGATES, ANCHORS, ANYWHERE, BY_SIZE, CALC, CALC_OPS, COUNT, COUNT_DISTINCT, LONGEST_RUN, RUN, DIRECTIONS, EACH_BY_SIZE, ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, HIGHEST,
                                  MINUS, NE, NUMBER_AGGREGATES, SERIES_AGGREGATES, OVER, PLUS, RANK, RANK_ENTITIES, ROW_OPS, SHOW, SLOT_AGGREGATE, SLOT_ANSWER_TYPE, SLOT_BLANK, SLOT_CALC_LEFT, SLOT_CALC_OP, SLOT_COMPARISON, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_DIRECTION, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_KEY, SLOT_LINE,
                                  SLOT_LISTING, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SECTION, SLOT_SHOWN, SLOT_SIZE, SLOT_TABLE, SLOT_VALUE, STATED_BY_SIZE, GRAINS, BREAKDOWN_GRAINS, PERCENT_OP, coordinate, SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_TIE, TIES)
from engine.program.names import (AVG, EITHER_OR, GE, GRAIN_WEEKDAY, KEPT, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, KEPT_STATED, LE, LENGTH_CHARACTERS, LENGTH_WORDS, MEDIAN, PLACE_HELD, SLOT_BANDS, SLOT_EITHER, SLOT_GRAIN,
                                  SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PLACE)
from engine.program.names import CHANGE_SHARE, EXTENT_DAYS, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, SLOT_CHANGE, SLOT_EXTENT, SLOT_PAIRS, SLOT_PER
from engine.program.names import CORRELATION, PERCENTILE, RELATION_CORRELATION, SLOT_PERCENTILE, SLOT_RELATION
from engine.program.names import SLOT_TAKEN
from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT, TIMES
from engine.program.names import GRAIN_HOUR, HOURS_BEFORE, HOURS_FROM, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
from engine.program.names import BOTH_AND, BOTH_WITHOUT, SLOT_BOTH
from engine.program.names import SLOT_MULTIPLE
from engine.program.names import SLOT_DEVIATIONS
from engine.program.names import SLOT_WITHIN, WITHIN_SHARE
from engine.program.names import APART_FIGURE, APART_LINES, SLOT_APART
from engine.program.names import GAP_DIFFERENCE, GAP_RATIO, SLOT_GAP
from engine.program.names import SLOT_TAKEN_BY
from engine.program.names import COLUMN_COUNT, SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET
from engine.program.names import KIND_SLOTS, slot_of
from engine.program.semantics import bands_name, fold, number_text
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
    """Two measures of one line under an operator. In + and - a blank side counts 0; in * and / it leaves the line out."""
    left: "Measure"
    op: str
    right: "Measure"

    def __post_init__(self):
        if self.op not in ROW_OPS:
            raise ValueError(f"unknown row operator: {self.op}")


@dataclass(frozen=True, slots=True)
class PercentOf:
    """A share of a measure: the measure times a rate read as a percent, over 100 (a 2.9 commission rate on each
    payment's amount). The rate is a number column of the same line; a blank on either side leaves the line out. It
    reads the coordinates of the measure and the rate under its own row operator, PERCENT_OP."""
    measure: "Measure"
    rate: Col


@dataclass(frozen=True, slots=True)
class Size:
    """A measure with its sign dropped, line by line."""
    measure: "Measure"


@dataclass(frozen=True, slots=True)
class DateOf:
    """A date column read as its day: "the latest fix" ranks by it."""
    column: Col


@dataclass(frozen=True, slots=True)
class Across:
    """Peer columns of one line added: "total across the months". A blank column counts 0, and a line blank in all of them is not a line. Two or more columns of one table, in sheet order."""
    columns: tuple[Col, ...]

    def __post_init__(self):
        if len(self.columns) < 2 or len({column.table for column in self.columns}) != 1:
            raise ValueError("across adds two or more columns of one table")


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
    questions right)."""
    start: Col
    end: Col

    def __post_init__(self):
        if (not isinstance(self.start, Col) or not isinstance(self.end, Col) or self.start.table != self.end.table or self.start == self.end
                or min(self.start.position, self.end.position) < 0):
            raise ValueError("the days between two different date columns of one table")


Measure: TypeAlias = Col | RowArithmetic | PercentOf | Size | DateOf | Across | Words | LineOrder
Measure: TypeAlias = Measure | DaysBetween     # a line's days between two of its date columns


def measure_columns(measure: Measure) -> tuple[Col, ...]:
    if isinstance(measure, Col):
        return (measure,)
    if isinstance(measure, DaysBetween):
        return (measure.start, measure.end)
    if isinstance(measure, LineOrder):
        return ()
    if isinstance(measure, (DateOf, Words)):
        return (measure.column,)
    if isinstance(measure, Across):
        return measure.columns
    if isinstance(measure, Size):
        return measure_columns(measure.measure)
    if isinstance(measure, PercentOf):
        return measure_columns(measure.measure) + (measure.rate,)
    return measure_columns(measure.left) + measure_columns(measure.right)


# ------------------------------------------------------------------------------------------------------- conditions
@dataclass(frozen=True, slots=True)
class Equals:
    """A cell is this value: case and spacing do not count, a number compares as a number. stated: the value is one a
    long table's key column states as a summary of its other values ("United States" beside the states), held by lines
    the sheet's reading sets apart (CatalogTable.stated_mask): the condition keeps them as well as the data lines
    holding it (addresses_printed), as a question naming the value means them; set by the table's index
    (TableIndex.atom_of), never by a reading."""
    column: Col
    value: str | float
    stated: bool = False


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
    """A text cell is some other value: "other than EES". A blank is no other value and never passes, as with a number's != (Compare).
    others: more values the cell is none of ("outside Manhattan and Brooklyn": other than either), in their folded order after value."""
    column: Col
    value: str
    others: tuple[str, ...] = ()

    @property
    def values(self) -> tuple[str, ...]:
        return (self.value, *self.others)


@dataclass(frozen=True, slots=True)
class Contains:
    """A cell holds this text, the partial value match. An exact cell wins: see semantics.exact_wins.
    negated: a text cell that does not hold it ("names that do not mention james", "emails not ending in .org"); a
    blank holds no text and never passes, as with NotEquals."""
    column: Col
    text: str
    anchor: str = ANYWHERE
    negated: bool = False

    def __post_init__(self):
        if self.anchor not in ANCHORS:
            raise ValueError(f"unknown anchor: {self.anchor}")


PERIOD_FIRST, PERIOD_LAST = "0001-01-01", "9999-12-31"     # the calendar's own ends: where a period "up to July 10" begins, and one "from July 10 on" ends


@dataclass(frozen=True, slots=True, order=True)
class PeriodSpan:
    """A stretch of time: start and end are ISO days; a month of any year has only month, and the days of the week of
    any week only weekdays (ISO numbers, Monday 1 to Sunday 7, ascending: (6, 7) is the weekend)."""
    kind: str
    start: str | None = None
    end: str | None = None
    month: int | None = None
    weekdays: tuple[int, ...] | None = None
    # a day of any month of any year, 1 to 31 ("how many talks have a recorded date on day 15 of any month" was read as
    # the letters "15" in the date, the year 2015 too: the generated sweep, 2026-12-23), named "d15"
    monthday: int | None = None

    def __post_init__(self):
        if self.kind not in PERIOD_KINDS:
            raise ValueError(f"unknown period kind: {self.kind}")
        if self.monthday is not None:
            if (self.kind != P_DAY or self.start is not None or self.end is not None or self.month is not None or self.weekdays is not None
                    or isinstance(self.monthday, bool) or not isinstance(self.monthday, int) or not 1 <= self.monthday <= 31):
                raise ValueError("a day of the month is a whole number from 1 to 31, of any month of any year")
            return
        if self.start is None and self.month is None and self.weekdays is None:
            raise ValueError("a period names days, a month or days of the week")
        if self.weekdays is not None and (self.kind != P_WEEKDAY or not self.weekdays or tuple(sorted(set(self.weekdays))) != self.weekdays
                                          or not all(1 <= day <= 7 for day in self.weekdays)):
            raise ValueError("days of the week are ISO numbers 1 to 7, ascending, each once")

    @property
    def name(self) -> str:
        if self.monthday is not None:
            return f"d{self.monthday:02d}"
        if self.weekdays is not None:
            return "w" + "".join(str(day) for day in self.weekdays)
        if self.start is None:
            return f"m{self.month:02d}"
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
            return int(day[5:7]) == self.month
        return self.start <= day <= (self.end or self.start)


def iso_weekday(day: str) -> int:
    """The day of the week of an ISO day, Monday 1 to Sunday 7, by the arithmetic the SQL reads it with
    (engine/sql_ast.py weekday_of_date_sql), so a day no calendar holds ("2023-02-30") reads alike in both."""
    year, month, number = int(day[:4]), int(day[5:7]), int(day[8:10])
    shift = (14 - month) // 12
    year, month = year - shift, month + 12 * shift - 2
    return (number + year + year // 4 - year // 100 + year // 400 + (31 * month) // 12 + 6) % 7 + 1


def period_from_name(name: str) -> PeriodSpan:
    """The period a coordinate names: "2002", "2001-02", "2001-11-29", "m02" (a month of any year), "w67" (days of the
    week of any week: Saturday and Sunday), "2001-q4", or "first..last"."""
    if name.startswith("w"):
        return PeriodSpan(P_WEEKDAY, weekdays=tuple(int(digit) for digit in name[1:]))
    if name.startswith("d"):     # "d15": the 15th of any month of any year
        return PeriodSpan(P_DAY, monthday=int(name[1:]))
    if name.startswith("m"):
        return PeriodSpan(P_MONTH, month=int(name[1:]))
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


@dataclass(frozen=True, slots=True)
class InPeriod:
    """A date cell falls in a period."""
    column: Col
    span: PeriodSpan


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
    6:00 (``end`` 6), from 20:00 on (``start`` 20), from 9:00 up to 17:00. ``start`` is the hour the part starts at, 0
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
        if self.start is not None and self.end is not None and not self.start < self.end:
            raise ValueError("a part of the day runs from an earlier hour up to a later one")

    def keeps(self, hour: int) -> bool:
        """Whether an hour of the day (0 to 23) falls in the part."""
        return (self.start is None or self.start <= hour) and (self.end is None or hour < self.end)


@dataclass(frozen=True, slots=True)
class Compare:
    """A number cell compares with a number the question states; text and blanks never pass."""
    column: Col
    op: str
    number: float

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")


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

    @property
    def ops(self) -> tuple[str, str]:
        """The comparison each end reads: the low end's, then the high end's."""
        return (">" if self.open_low else ">=", "<" if self.open_high else "<=")

    def __post_init__(self):
        if not self.low < self.high:
            raise ValueError("a range runs from a lower number to a higher one")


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
    2026-12-23). A line with no day in either column never passes."""
    measure: DaysBetween
    op: str
    number: float

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if not isinstance(self.measure, DaysBetween):
            raise ValueError("the days between two date columns of one line")

    @property
    def column(self) -> Col:
        """The date the days run to: "published_date is more than 104 days after recorded_date"."""
        return self.measure.end

    @property
    def other(self) -> Col:
        """The date the days run from."""
        return self.measure.start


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
    one does."""
    column: Col
    op: str
    function: str
    grain: str | None = None
    factor: float | None = None
    deviations: int | None = None
    within: float | None = None

    def __post_init__(self):
        if self.grain is not None and (self.grain not in BREAKDOWN_GRAINS or self.function not in OWN_ENDS):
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


@dataclass(frozen=True, slots=True)
class CompareColumns:
    """One number cell compares with another on the same line; a line blank on either side never passes.
    factor: the bound is that many times the other column's number on the line ("for how many passengers is the age at
    least double the fare" was answered 'Age is at least Fare', 593 for 412, and "for how many tornadoes is the dy at
    least double the inj" 'dy is at least inj'; the generated sweep, 2026-12-23): a bound a cell stands above, below,
    at least or at most."""
    column: Col
    op: str
    other: Col
    factor: float | None = None

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if self.factor is not None:
            _multiple_bound(self.factor, self.op)


@dataclass(frozen=True, slots=True)
class CompareLine:
    """A number cell compares with the same column's number on the line a value names ("more medals than Canada"):
    the first data line whose key cell is value. That line, and every line its key names the same, is the measure and
    is not kept ("the same number as Japan" asks for the others). A blank cell never passes; with no such line, or a
    blank number on it, no line does. With the line's place (LineOrder) for the column, a line listed before (<) or
    after (>) that line passes ("how many movies was she in before Vampire Family"). stated: the value is a stated
    summary on one line of the table and no other ("the counties above Statewide"): that line is the one named,
    printed or not (CatalogTable.line_number)."""
    column: Col | LineOrder
    op: str
    key: Col
    value: str
    stated: bool = False

    def __post_init__(self):
        if self.op not in COMPARE_OPS:
            raise ValueError(f"unknown comparison: {self.op}")
        if isinstance(self.column, LineOrder) and self.op not in (LT, GT):
            raise ValueError("a line's place is listed before or after the line a value names")
        if self.key.table != self.column.table or self.key == self.column or self.key.position < 0:
            raise ValueError("a line is named by another column of the same table")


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

    Two sides of one column are the lines outside a range, below its lower number or above its higher ("an age below
    21 or above 38": the lower bound first), or the lines whose text holds either of two parts ("names that mention
    james or thomas": the parts in their folded order). Two values of one column are a OneOf, and any other two
    conditions of one column are no either."""
    first: "Equals | NotEquals | Contains | InPeriod | InYears | Compare | Between | IsBlank"
    second: "Equals | NotEquals | Contains | InPeriod | InYears | Compare | Between | IsBlank"

    def __post_init__(self):
        if not isinstance(self.first, _EITHER_SIDES) or not isinstance(self.second, _EITHER_SIDES):
            raise ValueError("either of two conditions, each on the cells of one column")
        if any(isinstance(side, Equals) and side.stated for side in self.sides):
            raise ValueError("a stated summary value is no side of an either")
        a, b = self.first.column, self.second.column
        if a.table != b.table or not 0 <= a.position <= b.position:
            raise ValueError("either reads two columns of one table, the earlier first")
        if a == b and not (self.outside or self.parts):
            raise ValueError("either of two conditions of one column is the lines outside a range or the texts holding either of two parts")

    @property
    def outside(self) -> bool:
        """Two comparisons of one column, below a number or above a higher one: the lines outside the range between them."""
        first, second = self.sides
        return (isinstance(first, Compare) and isinstance(second, Compare) and first.column == second.column
                and first.op in (LT, LE) and second.op in (GT, GE) and first.number < second.number)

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


def condition_count(where: tuple) -> int:
    """How many conditions a question states for these: each one, the two sides of an either apart."""
    return sum(2 if isinstance(condition, Either) else 1 for condition in set(where))


def addresses_labels(where: tuple[Condition, ...]) -> bool:
    """A condition names a printed line by its label, or the lines directly under a band: a read takes the shortest
    label among the lines kept."""
    return any(isinstance(condition, OnLine) or (isinstance(condition, InSection) and condition.direct) for condition in where)


def addresses_printed(where: tuple[Condition, ...]) -> bool:
    """The conditions keep printed lines as well as data lines: by a label, a band's direct lines, or a stated summary
    value of a long table's key column (Equals.stated)."""
    return addresses_labels(where) or any(isinstance(condition, (Equals, OneOf)) and condition.stated for condition in where)


def condition_coordinates(condition: Condition) -> tuple[str, ...]:
    if isinstance(condition, Equals):
        value = number_text(condition.value) if isinstance(condition.value, (int, float)) else fold(condition.value)
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_VALUE, condition.column.name, value))
    if isinstance(condition, OneOf):
        return (coordinate(SLOT_FILTER, condition.column.name), *(coordinate(SLOT_VALUE, condition.column.name, number_text(value) if condition.numbers else fold(value)) for value in condition.values))
    if isinstance(condition, NotEquals):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, NE), *(coordinate(SLOT_VALUE, condition.column.name, fold(value)) for value in condition.values))
    if isinstance(condition, Contains):
        negated = (coordinate(SLOT_COMPARISON, NE),) if condition.negated else ()
        if condition.anchor != ANYWHERE:
            return (coordinate(SLOT_FILTER, condition.column.name), *negated, coordinate(SLOT_CONTAINS, condition.column.name, fold(condition.text), condition.anchor))
        return (coordinate(SLOT_FILTER, condition.column.name), *negated, coordinate(SLOT_CONTAINS, condition.column.name, fold(condition.text)))
    if isinstance(condition, (InPeriod, InYears)):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_PERIOD, condition.span.name))
    if isinstance(condition, InHours):     # the hour the part of the day starts at, the hour it ends before: each the kinds call's to read
        return (coordinate(SLOT_FILTER, condition.column.name), *((coordinate(SLOT_HOUR_FROM, condition.start),) if condition.start is not None else ()),
                *((coordinate(SLOT_HOUR_BEFORE, condition.end),) if condition.end is not None else ()))
    if isinstance(condition, Compare):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number)))
    if isinstance(condition, CompareLength):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_NUMBER, number_text(condition.number)),
                coordinate(SLOT_LENGTH, condition.measure.unit))
    if isinstance(condition, Between):
        # Its ends as the numbers the question states and as the column's own values: where the question names both
        # ends as cells the column holds ("grades 9 through 12" over the grades 1 to 12 beside PK and KG), the range
        # scores as the pair of them does and the range question's reading decides between the two; ends the column
        # does not hold as values score nothing more (a reading scores no such value).
        ends = (number_text(condition.low), number_text(condition.high))
        if condition.open_low or condition.open_high:     # two bounds of one column: each number under its own comparison
            return (coordinate(SLOT_FILTER, condition.column.name), *(coordinate(SLOT_NUMBER, end) for end in ends),
                    *(coordinate(SLOT_COMPARISON, op) for op in dict.fromkeys(condition.ops)))
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, BETWEEN),
                *(coordinate(SLOT_NUMBER, end) for end in ends), *(coordinate(SLOT_VALUE, condition.column.name, end) for end in ends))
    if isinstance(condition, CompareOwn) and condition.factor is not None:     # a multiple of the figure is a bound, of an end too
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_OWN, condition.function),
                coordinate(SLOT_MULTIPLE, number_text(condition.factor)))
    if isinstance(condition, CompareOwn) and condition.deviations is not None:     # standard deviations from the average
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_OWN, condition.function),
                coordinate(SLOT_DEVIATIONS, condition.deviations))
    if isinstance(condition, CompareOwn) and condition.within is not None:     # the percent as stated: 10 ("10 percent") or the share 10% is (0.1)
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_OWN, condition.function), coordinate(SLOT_WITHIN, WITHIN_SHARE),
                *(coordinate(SLOT_NUMBER, stated) for stated in dict.fromkeys((number_text(condition.within), number_text(condition.within / 100)))))
    if isinstance(condition, CompareOwn):     # the lines at an end hold it: the question states no comparison
        compared = () if condition.function in OWN_ENDS else (coordinate(SLOT_COMPARISON, condition.op),)
        return (coordinate(SLOT_FILTER, condition.column.name), *compared, coordinate(SLOT_OWN, condition.function))
    if isinstance(condition, CompareColumns):
        multiple = () if condition.factor is None else (coordinate(SLOT_MULTIPLE, number_text(condition.factor)),)     # "at least double the fare"
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_FILTER, condition.other.name), coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_COMPARISON, f"{condition.op}@{condition.column.name}"), *multiple)
    if isinstance(condition, CompareLine):
        head = () if isinstance(condition.column, LineOrder) else (coordinate(SLOT_FILTER, condition.column.name),)
        return (*head, coordinate(SLOT_COMPARISON, condition.op), coordinate(SLOT_VALUE, condition.key.name, fold(condition.value)))
    if isinstance(condition, IsBlank):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_BLANK, "filled" if condition.filled else "blank"))
    if isinstance(condition, IsNumber):
        return (coordinate(SLOT_FILTER, condition.column.name), coordinate(SLOT_BLANK, "number"))
    if isinstance(condition, Either):
        return (*condition_coordinates(condition.first), *condition_coordinates(condition.second), coordinate(SLOT_EITHER, EITHER_OR))
    if isinstance(condition, Both):     # its two parts, each as it reads alone (a part not held with the not it states), and which of the two the kinds call reads
        return tuple(dict.fromkeys((*condition_coordinates(condition.first), *condition_coordinates(condition.second),
                                    coordinate(SLOT_BOTH, BOTH_WITHOUT if condition.second.negated else BOTH_AND))))
    if isinstance(condition, CompareDays):     # both dates, the comparison and its number, and the kind the kinds call reads
        return (coordinate(SLOT_FILTER, condition.measure.start.name), coordinate(SLOT_FILTER, condition.measure.end.name), coordinate(SLOT_COMPARISON, condition.op),
                coordinate(SLOT_NUMBER, number_text(condition.number)), coordinate(SLOT_APART, APART_LINES))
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
    table; where reads that table's data lines and its own columns. A line blank in its key is in none."""
    key: Col
    by: Col
    where: tuple[Condition, ...]

    def __post_init__(self):
        if not self.where:
            raise ValueError("an absence names the conditions no line holds")
        if any(isinstance(condition, (InSection, OnLine, Either)) or condition.column.table != self.by.table for condition in self.where):
            raise ValueError("an absence's conditions read the data lines of the table that holds its key")


# ------------------------------------------------------------------------------------------------------------ forms
@dataclass(frozen=True, slots=True)
class Show:
    """The cell at a labelled line and named column (the first such line, printed lines included), or with listing=True the distinct values on the kept data lines: of one column, or of several shown columns their distinct combinations ("customer name and product name for each purchase"), each in the order its first line stands; a line blank in any of them is in none.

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
           number of data entry clerks decline" of a cell the sheet writes as -59 answers 59)."""
    table: str
    shown: tuple[Col, ...]
    where: tuple[Condition, ...] = ()
    listing: bool = False
    step: str | None = None
    absent: Absent | None = None
    every: bool = False
    across: bool = False
    magnitude: bool = False

    def __post_init__(self):
        if not self.shown:
            raise ValueError("a show names a column")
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

    def __post_init__(self):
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
                                      or self.cells or self.taken is not None or addresses_printed(self.where)):
            raise ValueError("the pairs two columns of the table make on its data lines are counted apart, and nothing else")
        if self.grain is not None and (self.grain not in BREAKDOWN_GRAINS or self.function != COUNT_DISTINCT or self.items or self.magnitude or self.summaries):
            raise ValueError("a date column's years or months are counted apart, and nothing else")
        if self.summaries and (self.function not in SUMMED_IN or self.cells or self.taken is not None or addresses_printed(self.where)):
            raise ValueError("a figure of every line the conditions keep reads the summary lines beside the lines they stand for")
        if isinstance(self.measure, DateOf) and (self.function not in (MIN, MAX) or self.cells or self.magnitude or self.summaries or self.taken is not None):
            raise ValueError("of a date column's days a figure is the earliest or the latest")
        if isinstance(self.measure, DaysBetween) and (self.function not in NUMBER_AGGREGATES or self.measure.start.table != self.table or self.cells or self.magnitude
                                                      or self.summaries or self.taken is not None or addresses_printed(self.where)):
            raise ValueError("of the days between a line's two dates a figure is their average, highest, lowest or total over the data lines kept")
        if self.items and (self.function != COUNT_DISTINCT or self.cells or self.magnitude or self.taken is not None):
            raise ValueError("a list's items are counted apart, and nothing else")
        if self.cells and (self.function not in CELL_AGGREGATES or not isinstance(self.measure, Across) or self.magnitude or self.taken is not None):
            raise ValueError("cell by cell reads an average, a lowest or a highest of peer columns")
        if self.taken is not None and (self.function not in (*NUMBER_AGGREGATES, COUNT) or self.magnitude or addresses_printed(self.where)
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
        if self.function not in (*AGGREGATES, *SERIES_AGGREGATES):
            raise ValueError(f"unknown aggregate: {self.function}")
        if self.function in SERIES_AGGREGATES and self.magnitude:
            raise ValueError("a median or a standard deviation is not stated by its size")
        if (self.function == COUNT) != (self.measure is None):
            raise ValueError("count alone takes no measure")
        if self.function == COUNT_DISTINCT and not isinstance(self.measure, Col):
            raise ValueError("a distinct count reads a column")


@dataclass(frozen=True, slots=True)
class Named:
    """The line or the group a value names: the group whose key is the value, or the first data line whose cell of the
    column is, among the lines a program's conditions keep."""
    column: Col
    value: str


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
           None groups by the key's values.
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
    bands  the ranges the question states as a number key's groups ("the most common age range (0-18, 18-30, 30-50,
           50+)"), by their edges, an open last range's end infinite: each line is in the range that holds its number
           (semantics.band_of), a line outside them all in none; a count alone.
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
    blanks a peer rank of the table's own columns (no peers named: each of them, no split part and no column a link
           reaches) by their blank cells over the data lines, the most first, every tied column kept ("which column
           has the most missing values"); a blank is what IsBlank reads. A column with no blank cell has none to
           count, so none is the answer where no column holds one, and the fewest is no ranking of this.
    """
    entity: str
    table: str
    direction: str = HIGHEST
    where: tuple[Condition, ...] = ()
    measure: Measure | None = None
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
    bands: tuple[float, ...] = ()
    place: Named | None = None
    also: Col | None = None
    # the table's own columns ranked by their blank cells: "which column has the most missing values" was answered by
    # the column with the highest total or the most of some text (the generated sweep, 2026-12-23: 3 of 29 right)
    blanks: bool = False

    @property
    def values(self) -> bool:
        """A place below the top asked of the column's own number (``nth``): its places are the column's different
        numbers, each once. A tie the question states an order for is among lines, and so is any line shown beside."""
        return self.entity == ENTITY_LINE and self.nth > 1 and self.tie is None and isinstance(self.measure, Col) and self.shown == (self.measure,)

    def __post_init__(self):
        if self.also is not None and (self.entity != ENTITY_GROUP or self.key is None or self.also == self.key or self.also.table != self.table
                                      or min(self.also.position, self.key.position) < 0 or self.grain is not None or self.items or self.bands or self.place is not None
                                      or self.tie is not None or self.figure or self.by_size or addresses_printed(self.where)):
            raise ValueError("a second key ranks the pairs two columns of the table make on its data lines, by a count or a figure, and nothing else")
        if self.place is not None:
            if (self.entity not in (ENTITY_LINE, ENTITY_GROUP) or self.count != 1 or self.nth != 1 or self.tie is not None or self.figure or self.items or self.bands
                    or self.by_size or self.mark is not None or self.grain is not None or isinstance(self.measure, LineOrder) or self.shown
                    or not isinstance(self.place.value, str) or self.place.column.table != self.table or self.place.column.position < 0
                    or addresses_printed(self.where)):
                raise ValueError("a place is the one a named line or group holds among data lines ranked by a figure, and nothing is shown beside it")
            if self.entity == ENTITY_GROUP and self.place.column != self.key:
                raise ValueError("a group's place names a value of the ranking's key")
        if self.bands and (self.entity != ENTITY_GROUP or self.function != COUNT or self.grain is not None or self.items or self.by_size
                           or len(self.bands) < 3 or any(low >= high for low, high in zip(self.bands, self.bands[1:]))):
            raise ValueError("stated ranges group a number key's lines, counted, by two ranges or more in ascending order")
        if self.figure and (self.entity != ENTITY_GROUP or self.count != 1 or self.nth != 1):
            raise ValueError("the figure of a ranking is its top group's, and nothing else")
        if self.items and (self.entity != ENTITY_GROUP or self.function != COUNT or self.grain is not None or self.by_size):
            raise ValueError("a list's items are counted as the groups of a group rank, and nothing else")
        if self.tie is not None and (self.tie not in TIES or self.entity == ENTITY_PEER or self.mark is not None or isinstance(self.measure, LineOrder)
                                     or (self.entity == ENTITY_LINE and (not self.shown or self.shown[0].position < 0))):
            raise ValueError("a stated order for ties breaks a ranking of lines by a shown column of the table, or of groups by their key")
        if self.grain is not None and (self.grain not in GRAINS or self.entity != ENTITY_GROUP):
            raise ValueError("only a group rank groups a date key by its year-month, year, month of any year or day of the week")
        if type(self.nth) is not int or not 1 <= self.nth <= NTH_MOST:
            raise ValueError("a rank's place is the first to the fifth")
        if self.nth > 1 and (self.count != 1 or self.entity == ENTITY_PEER or isinstance(self.measure, LineOrder) or self.mark is not None):
            raise ValueError("the nth of a ranking is one line or one group, ranked by a figure")
        if not isinstance(self.count, int) or self.count < 1 or (self.count > 1 and self.entity == ENTITY_PEER and self.count >= len(self.peers)):
            raise ValueError("a rank keeps one or more lines or groups, or fewer peer columns than it compares")
        if self.entity not in RANK_ENTITIES:
            raise ValueError(f"unknown rank entity: {self.entity}")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"unknown direction: {self.direction}")
        if self.entity == ENTITY_LINE and (self.measure is None or (not self.shown and self.place is None and not (self.count > 1 and isinstance(self.measure, Words)))):
            raise ValueError("a line rank shows a column and ranks a measure; only several lines ranked by words may show the words alone, and a place shows none")
        if self.entity == ENTITY_GROUP:
            if self.key is None or self.function not in (*NUMBER_AGGREGATES, COUNT, *SERIES_AGGREGATES) or (self.function == COUNT) != (self.measure is None):
                raise ValueError("a group rank needs a key, and a function over a measure or a count")
            if self.function in SERIES_AGGREGATES and (not isinstance(self.measure, Col) or self.by_size or self.figure or self.items or self.bands or self.also is not None or self.place is not None):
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
    """The difference, sum or ratio of two programs that each give one number. magnitude states the result by its size."""
    left: "Program"
    op: str
    right: "Program"
    magnitude: bool = False

    def __post_init__(self):
        if self.op not in CALC_OPS:
            raise ValueError(f"unknown calc operator: {self.op}")
        if group_gap(self) is not None:     # the two ends of one ranking of groups, each one number (group_gap)
            return
        for side in (self.left, self.right):
            if not isinstance(side, (Show, Agg, Calc)) or (isinstance(side, Show) and (side.listing or len(side.shown) != 1)):
                raise ValueError("a calc reads two programs of one number each")


@dataclass(frozen=True, slots=True)
class Check:
    """A yes or no over counts and numbers the other forms compute:
    any     some line the count keeps exists (left, a count, is above 0); or there is some of a figure (left, a total
            of a measure over the kept lines, is above 0: "did Oregon report any cases"); or some group of a key is
            kept by a figure of its own (left, the kept groups counted, is above 0: "does any name appear more than
            once", "is any customer on more than 5 orders");
    no      no such line exists (left, a count, is 0); or there is none of a figure (left, a total, is 0); or no group
            is so kept (left, the kept groups counted, is 0);
    every   every line right keeps also meets left's one more condition (two counts of one table, equal);
    versus  one number (left) against a stated number (number) or another program's number (right), by op;
    is      the top line's one shown value, or the top group's key (left, a rank of one), or the one cell of the line
            the conditions keep (left, a show of one column: "did the hospital have a significantly higher rate", its
            comparison cell), against a stated text (equal or not, case and spacing aside) or a stated number (by op);
    same    the top line of one rank of one is also the top line of another (right) on the same table, or the top
            group's key of one is the other's (the same groups); a tie goes to the first line, or the first key.

    said    a versus answered in the question's own two words ("more or less than 2126", "before or after the 3S"): the
            first when left is above the number (or right's number), the second when below; equal, or a blank side, says
            nothing. It states no comparison (op is None): which word holds is the answer."""
    quantifier: str
    left: "Program"
    op: str | None = None
    number: float | None = None
    right: "Program | None" = None
    text: str | None = None
    said: tuple[str, str] | None = None

    def __post_init__(self):
        if self.quantifier not in QUANTIFIERS:
            raise ValueError(f"unknown quantifier: {self.quantifier}")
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
            if not (isinstance(a, Rank) and isinstance(b, Rank) and a.count == 1 and b.count == 1 and a.entity == b.entity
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
            if not cell and (not (isinstance(rank, Rank) and rank.count == 1 and rank.entity in (ENTITY_LINE, ENTITY_GROUP)) or (rank.entity == ENTITY_LINE and len(rank.shown) != 1)):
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


@dataclass(frozen=True, slots=True)
class Breakdown:
    """f of a measure, or a count, over the kept data lines for each group: one row per group, its key cells first, the
    figure last, in the order the groups first appear on the sheet. A line with no key cell, or no figure, is in no group.

    keys   the columns whose values make the groups ("visits per department"); none when only the unit splits a figure.
    unit   the column naming the unit each line's figure is in (a currency code column): figures in different units do
           not add, so each group's figure is given per unit, the unit's cell after the keys'.
    grain  GRAIN_MONTH or GRAIN_YEAR: the first key is a date column whose lines group by their year-month ("orders per
           month") or year ("hires per year"), the group's cell '2026-08' or 2026; GRAIN_WEEKDAY by their day of the week
           ("sales by day of the week"), the group's cell the day's name; None groups by the key's own values."""
    function: str
    measure: Measure | None
    table: str
    keys: tuple[Col, ...] = ()
    where: tuple[Condition, ...] = ()
    unit: Col | None = None
    grain: str | None = None

    def __post_init__(self):
        if self.function not in (*NUMBER_AGGREGATES, COUNT, *SERIES_AGGREGATES):
            raise ValueError(f"a breakdown sums, averages, takes the lowest, the highest, the median or the standard deviation, or counts: {self.function}")
        if (self.function == COUNT) != (self.measure is None):
            raise ValueError("count alone takes no measure")
        if not self.keys and self.unit is None:
            raise ValueError("a breakdown groups by a key or by a unit")
        if self.unit is not None and self.function == COUNT:
            raise ValueError("a count is in no unit")
        groups = (*self.keys, *((self.unit,) if self.unit is not None else ()))
        if len(self.keys) > 2 or len(set(groups)) != len(groups) or any(column.table != self.table for column in groups):
            raise ValueError("a breakdown groups by one or two distinct key columns of its table, its unit none of them")
        # GRAIN_HOUR: the first key's lines group by the hour of the day their cells write ("orders by hour of the
        # day"), the group's cell the hour, 0 to 23
        if self.grain is not None and (self.grain not in (*BREAKDOWN_GRAINS, GRAIN_WEEKDAY, GRAIN_HOUR) or not self.keys):
            raise ValueError("a breakdown's grain is the year-month, the year, the day of the week or the hour of the day of its first key")

    @property
    def groups(self) -> tuple[Col, ...]:
        """The columns a row is grouped by, in the order its cells stand: the keys, then the unit."""
        return (*self.keys, *((self.unit,) if self.unit is not None else ()))


@dataclass(frozen=True, slots=True)
class Groups:
    """The groups a key column's values make of the data lines the conditions keep, kept by a figure of their own and
    counted, or with listing=True listed: "how many titles appear more than once", "which countries have more than 10
    billionaires". A condition keeps lines; this keeps groups, which no count of lines says ("how many countries have
    more than 10 billionaires" is not the lines of a number above 10). A line with no key cell is in no group.

    kept    KEPT_REPEATED keeps the groups of more than one line and KEPT_SINGLE those of exactly one, the question
            stating no number; COUNT, SUM or AVG keeps the groups whose count of lines, or whose total or average of
            ``measure``, compares (``op``) with the ``number`` the question states. A blank cell of the measure is no
            number of its group, and a group with none has no total or average and is not kept. KEPT_OVERALL keeps the
            groups whose average of ``measure`` is above or below (``op``) its average over every data line of the
            table, as a line's own figure is (CompareOwn): "how many seasons have an average temperature above the
            overall average", "which regions sell above the average"; no number.
    listing the kept groups' keys, the group of the largest figure first and tied ones by their key, in place of how
            many they are."""
    table: str
    key: Col
    kept: str
    where: tuple[Condition, ...] = ()
    measure: Col | None = None
    op: str | None = None
    number: float | None = None
    listing: bool = False

    def __post_init__(self):
        if self.kept not in KEPT or self.key.table != self.table or self.key.position < 0 or addresses_printed(self.where):
            raise ValueError("groups are a key column's, of its table's data lines, kept by a figure of their own")
        if self.kept in KEPT_STATED:
            if self.op not in COMPARE_OPS or self.number is None or isinstance(self.number, bool):
                raise ValueError("groups kept by a stated number compare their figure with it")
            if (self.kept == COUNT) != (self.measure is None):
                raise ValueError("a count of lines takes no measure; a total or an average takes one")
            if self.measure is not None and (not isinstance(self.measure, Col) or self.measure.table != self.table or self.measure.position < 0 or self.measure == self.key):
                raise ValueError("a group's total or average is of another column of its table")
        elif self.kept == KEPT_OVERALL:
            if self.op not in (GT, GE, LT, LE) or self.number is not None or not isinstance(self.measure, Col) or self.measure.table != self.table or self.measure.position < 0 or self.measure == self.key:
                raise ValueError("groups kept against the overall average compare their average of another column, above or below it, and state no number")
        elif self.measure is not None or self.op is not None or self.number is not None:
            raise ValueError("groups of more than one line, or of exactly one, state no number")

    @property
    def function(self) -> str:
        """Each group's figure: its count of lines, or the total or the average of its measure."""
        return self.kept if self.kept in (SUM, AVG) else AVG if self.kept == KEPT_OVERALL else COUNT

    @property
    def comparison(self) -> tuple[str, float]:
        """How a group's figure is kept: the comparison and the number it is held against, None where it is held
        against the measure's overall average (KEPT_OVERALL)."""
        if self.kept == KEPT_REPEATED:
            return GT, 1.0
        if self.kept == KEPT_SINGLE:
            return EQ, 1.0
        return self.op, None if self.kept == KEPT_OVERALL else float(self.number)


STATED_PLACES_MOST = 6              # a figure is stated rounded to this many decimal places at most
NTH_MOST = 5                        # a rank answers the place asked, down to the fifth (Rank.nth)
STATED_POWERS = (9, 12)             # the units a figure is restated in: billions and trillions (Stated)


@dataclass(frozen=True, slots=True)
class Stated:
    """One number as the question asks it stated: in a unit of magnitude ("in trillions of dollars": divided by ten to
    ``power``), then rounded to ``places`` decimal places ("rounded to two decimal places"), halves away from zero. The
    figure is a program of one number: an aggregate, a calc, or a show of one cell. A unit is a billion or a trillion
    only: a sheet that writes its figures in thousands or millions holds figures of a thousand or a million and more,
    so nothing in a figure says whether "in millions" is already how it stands; no sheet's own unit leaves a figure
    of a billion."""
    figure: "Show | Agg | Calc"
    power: int = 0
    places: int | None = None

    def __post_init__(self):
        figure = self.figure
        if not isinstance(figure, (Show, Agg, Calc)) or (isinstance(figure, Show) and (figure.listing or len(figure.shown) != 1)):
            raise ValueError("a stated figure is a program of one number")
        if isinstance(figure, Calc) and figure.magnitude:
            raise ValueError("a stated figure reads a calc as it is, not its size")
        if isinstance(figure, Agg) and isinstance(figure.measure, DateOf):
            raise ValueError("a date is not rounded or restated in a unit")
        if day_spread(figure):     # its rounded twin answered 2 for 1,091 days, listed first (outside review, 2026-12-24)
            raise ValueError("the days between two days are a whole number: they are not rounded or restated in a unit")
        if isinstance(figure, Agg) and figure.function == COLUMN_COUNT:
            raise ValueError("the number of a sheet's columns is not rounded or restated in a unit")
        if self.power not in (0, *STATED_POWERS):
            raise ValueError("a figure is restated in billions or trillions")
        if self.places is not None and (isinstance(self.places, bool) or not isinstance(self.places, int) or not 0 <= self.places <= STATED_PLACES_MOST):
            raise ValueError(f"a figure is rounded to 0 to {STATED_PLACES_MOST} decimal places")
        if not self.power and self.places is None:
            raise ValueError("a stated figure states a unit, a rounding or both")


Program: TypeAlias = Show | Agg | Rank | Calc | Check | Breakdown | Stated | Groups


def _sides(program: "Check") -> tuple["Program", ...]:
    return (program.left,) + ((program.right,) if program.right is not None else ())


def _compares_with(condition: Condition, number: float) -> bool:
    """Does the condition hold a column against this number: above or below it, equal to it, between it and another?"""
    if isinstance(condition, (Compare, CompareLength)):
        return condition.number == number
    if isinstance(condition, Equals):
        return isinstance(condition.value, (int, float)) and not isinstance(condition.value, bool) and condition.value == number
    if isinstance(condition, Between):
        return number in (condition.low, condition.high)
    if isinstance(condition, OneOf):
        return any(not isinstance(value, str) and value == number for value in condition.values)
    if isinstance(condition, CompareDays):
        return condition.number == number
    return False


_SEVERAL = (Compare, Between, CompareLength, CompareOwn, CompareColumns, CompareLine, OneOf)
_SEVERAL += (InHours,)
_SEVERAL += (CompareDays,)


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


def is_sound(program: Program, *, in_check: bool = False, own_length: bool = False) -> bool:
    """A program that says something: a column does not rank or show under a condition fixing that same column to one value, nor group or rank by itself. Conditions are free otherwise: a measure may compare with a number (61.2), a list may hold a word (18.2).
    A total, an average or a count does not range over one line its label pins while a comparison keeps lines
    (_ranges_one_line); inside a check (in_check) it may: "did the line's figure pass" is the check's own question."""
    if isinstance(program, Stated):
        return is_sound(program.figure, in_check=in_check, own_length=own_length)
    if isinstance(program, Calc):
        if any(isinstance(side, Agg) and isinstance(side.measure, DateOf) for side in (program.left, program.right)) and not day_spread(program):
            return False     # a day adds to, divides or subtracts from nothing but the other end of its own column's days
        return is_sound(program.left, in_check=in_check, own_length=own_length) and is_sound(program.right, in_check=in_check, own_length=own_length)
    if isinstance(program, Check):
        # a figure of a column held against a number its own conditions hold that column against reads the number
        # twice, and the conditions decide it: "do all coasters have a speed1 value above 40" was answered Yes by
        # whether the lowest speed of the lines above 40 is above 40 (the generated sweep's second round,
        # 2026-12-24: 4 of the 15 questions about every line wrong so)
        left = program.left
        if program.number is not None and isinstance(left, Agg) and isinstance(left.measure, Col) and any(
                getattr(condition, "column", None) == left.measure and _compares_with(condition, program.number) for condition in left.where):
            return False
        return all(is_sound(side, in_check=True, own_length=own_length) for side in _sides(program))
    if isinstance(program, (Agg, Breakdown)) and not in_check and _ranges_one_line(program.where):
        return False
    if _read_twice_by_an_either(program.where):
        return False
    fixed = {condition.column for condition in program.where if isinstance(condition, Equals)}
    if isinstance(program, Show):           # the line after Bo's may show the column that names Bo; no key is absent from itself
        if program.absent is not None and any(isinstance(condition, Equals) and condition.column == program.absent.by for condition in program.absent.where):
            return False
        return program.step is not None or not fixed.intersection(program.shown)
    if isinstance(program, Groups):         # a key fixed to one value is one group; the stated number is the groups', not a line's too
        # "more than once" and "exactly once" state the one of a group's own lines: a column held against 1 reads it
        # twice ("how many different names are used by more than one listing" kept the lines of a listing id above 1,
        # and "name values that appear exactly once" those of a dribbling of 1: the generated sweep, 2026-12-23)
        number = program.number if program.kept in KEPT_STATED else None if program.kept == KEPT_OVERALL else 1.0
        stated = number is not None and any(_compares_with(condition, number) for condition in program.where)
        return program.key not in fixed and program.measure not in fixed and not stated and not _ranges_one_line(program.where)
    measured = set(measure_columns(program.measure)) if program.measure is not None else set()
    if isinstance(program.measure, RowArithmetic) and program.measure.op == TIMES and program.measure.left == program.measure.right:
        return False      # a column times itself is no product of two columns
    if isinstance(program, Agg):
        # lines taken by place: the number says how many lines ("the top 15"), and no condition holds a column
        # against that same number ("... where Rank is at most 15" reads it twice)
        if program.taken is not None and any(_compares_with(condition, program.taken.count) for condition in program.where):
            return False
        # a column fixed to one value makes no pairs (the other's own values), and it rises or falls with nothing
        if program.also is not None and program.also in fixed:
            return False
        return not fixed & measured
    if isinstance(program, Breakdown):      # a group fixed to one value is one figure, an agg; the unit too
        return not fixed & (measured | set(program.groups)) and not measured & set(program.groups)
    if program.entity == ENTITY_LINE:      # "the 5 highest ages" shows the column it ranks; one line's own measure is an agg
        # the place asked below the top has no agg to be: "the second highest rent" shows the rent it ranks
        if program.place is not None:
            return not fixed & measured and program.place.column not in fixed | measured
        # a text's length is no cell of its column: "which name is the longest" shows the name its length ranks
        # (own_length: a late form, sound for the late list alone; engine/program/decoder.py _best)
        own = set() if own_length and isinstance(program.measure, Words) else measured
        return not fixed & (measured | set(program.shown)) and (program.count > 1 or program.nth > 1 or not own & set(program.shown))
    if program.place is not None and program.place.column in fixed | measured:     # the named one is named once, and not by its own figure
        return False
    if program.entity == ENTITY_GROUP and program.also is not None and (program.also in measured or program.also in fixed):
        return False      # a second key fixed to one value makes no pairs, and it is no figure of its own groups
    if program.entity == ENTITY_GROUP:
        return program.key not in measured and program.key not in fixed and not fixed & measured
    return True


def form_of(program: Program) -> str:
    """The form a program answers in. A figure only its unit splits answers as one figure does: an agg."""
    if isinstance(program, Stated):
        return form_of(program.figure)
    if isinstance(program, Breakdown):
        return BREAKDOWN if program.keys else AGG
    if isinstance(program, Groups):     # a list of the kept groups answers as a list does, how many as a count does
        return SHOW if program.listing else AGG
    if weighted_average(program) is not None:     # one number aggregated over the kept lines, as any average is, no calc the question asks of two figures
        return AGG
    return SHOW if isinstance(program, Show) else AGG if isinstance(program, Agg) else RANK if isinstance(program, Rank) else CHECK if isinstance(program, Check) else CALC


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


def tables_of(program: Program) -> tuple[str, ...]:
    if isinstance(program, Stated):
        return tables_of(program.figure)
    if isinstance(program, Calc):
        return tuple(dict.fromkeys(tables_of(program.left) + tables_of(program.right)))
    if isinstance(program, Check):
        return tuple(dict.fromkeys(table for side in _sides(program) for table in tables_of(side)))
    if isinstance(program, Show) and program.absent is not None:
        return tuple(dict.fromkeys((program.table, program.absent.by.table)))
    return (program.table,)


def day_spread(program) -> bool:
    """The days a date column's days span: its latest day less its earliest over the same kept lines, or the other way
    round, as a spreadsheet subtracts two dates ("how many days are there between the earliest and the latest order"
    was answered with the number of different days, the generated sweep of 2026-12-23: 1 of 6 right). Any other calc
    of a day is no number."""
    if not (isinstance(program, Calc) and program.op == MINUS and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return False
    left, right = program.left, program.right
    return (isinstance(left.measure, DateOf) and left.measure == right.measure and left.table == right.table and left.where == right.where
            and {left.function, right.function} == {MIN, MAX} and left.taken is None and right.taken is None)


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
    average per different day (the generated sweep's second round, 2026-12-23: 1 of 9 right). The decoder builds no
    other calc of a count or a total over a grained distinct count (decoder._group_average is the one site), and the
    read-as line says "per month" only where the range is the key's own first and last day (output.read_as)."""
    if not (isinstance(program, Calc) and program.op == OVER and not program.magnitude and isinstance(program.left, Agg) and isinstance(program.right, Agg)):
        return None
    left, right = program.left, program.right
    key = right.measure
    if not (right.function == COUNT_DISTINCT and isinstance(key, Col) and left.function in (COUNT, SUM) and left.where):
        return None
    filled = left.where[-1]
    if not (filled == IsBlank(key, True) if right.grain is None else isinstance(filled, InPeriod) and filled.column == key and filled.span.kind == P_RANGE):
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
    if (high.by_size or high.grain is not None or high.items or high.bands or high.also is not None or high.place is not None or high.tie is not None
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
    return program.where


def measure_coordinates(measure: Measure) -> list[str]:
    if isinstance(measure, Col):
        return [coordinate(SLOT_MEASURE, measure.name)]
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
                coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, measure.start.name))]
    if isinstance(measure, Across):
        return [coordinate(SLOT_ROW_OP, PLUS), coordinate(SLOT_PEERS, measure.columns[0].table, peers_name(tuple(column.position for column in measure.columns)))]
    if isinstance(measure, Size):
        return [coordinate(SLOT_SIZE, EACH_BY_SIZE)] + measure_coordinates(measure.measure)
    if isinstance(measure, PercentOf):
        return measure_coordinates(measure.measure) + [coordinate(SLOT_ROW_OP, PERCENT_OP)] + measure_coordinates(measure.rate)
    left = measure_coordinates(measure.left)
    sided = [coordinate(SLOT_CALC_LEFT, name) for name in left if name.startswith(f"{SLOT_MEASURE}:")] if measure.op in (MINUS, OVER) else []
    if measure.op == TIMES and isinstance(measure.left, Col) and isinstance(measure.right, Col):
        sided = [coordinate(SLOT_PRODUCT, PRODUCT_LINES)]     # two columns multiplied line by line: the kind the kinds call reads of the question
    return left + [coordinate(SLOT_ROW_OP, measure.op)] + measure_coordinates(measure.right) + sided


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


def _body_coordinates(program: Program) -> list[str]:
    """What a program fills, its form aside."""
    names: list[str] = []
    if isinstance(program, Check):
        stated = [coordinate(SLOT_COMPARISON, program.op)] if program.op is not None else []
        stated += [coordinate(SLOT_NUMBER, number_text(program.number))] if program.number is not None else []
        if program.said is not None:
            stated += [coordinate(SLOT_SAID, SAID_ABOVE, fold(program.said[0])), coordinate(SLOT_SAID, SAID_BELOW, fold(program.said[1]))]
        if program.text is not None:
            compared = program.left.shown[0] if isinstance(program.left, Show) or program.left.entity == ENTITY_LINE else program.left.key
            stated.append(coordinate(SLOT_VALUE, compared.name, fold(program.text)))
        return [coordinate(SLOT_QUANTIFIER, program.quantifier), *stated, *(name for side in _sides(program) for name in _body_coordinates(side))]
    if isinstance(program, Calc):
        change, key = change_sides(program), group_average(program)
        if change is not None:      # the kind of calc the kinds call reads, then its two figures
            return [coordinate(SLOT_CHANGE, CHANGE_SHARE), *_body_coordinates(change[0]), *_body_coordinates(change[1])]
        if key is not None:         # each group's own figure, the key of the groups, and what the question keeps the lines by
            figure = program.left
            return [coordinate(SLOT_PER, figure.function), coordinate(SLOT_TABLE, figure.table), coordinate(SLOT_AGGREGATE, figure.function),
                    *(measure_coordinates(figure.measure) if figure.measure is not None else ()), coordinate(SLOT_KEY, key.name),
                    *(name for condition in program.right.where for name in condition_coordinates(condition))]
        weighted = weighted_average(program)
        if weighted is not None:    # the kind the kinds call reads, an average, its figure and its weight each a column the measure names, and the lines' conditions
            return [coordinate(SLOT_PRODUCT, PRODUCT_WEIGHTED), coordinate(SLOT_TABLE, program.left.table), coordinate(SLOT_AGGREGATE, AVG),
                    *(coordinate(SLOT_MEASURE, column.name) for column in weighted),
                    *(name for condition in program.left.where for name in condition_coordinates(condition))]
        gap = group_gap(program)
        if gap is not None:         # the kind the kinds call reads and its calculation, each group's own figure, the key of the groups, and what the question keeps the lines by
            return [coordinate(SLOT_GAP, GAP_DIFFERENCE if program.op == MINUS else GAP_RATIO), coordinate(SLOT_CALC_OP, program.op), coordinate(SLOT_TABLE, gap.table),
                    coordinate(SLOT_AGGREGATE, gap.function), *(measure_coordinates(gap.measure) if gap.measure is not None else ()), coordinate(SLOT_KEY, gap.key.name),
                    *(name for condition in gap.where for name in condition_coordinates(condition))]
        spread = [coordinate(SLOT_EXTENT, EXTENT_DAYS)] if day_spread(program) else []     # the days a date column's two ends span, the kind the kinds call reads
        return [coordinate(SLOT_CALC_OP, program.op), *spread, *([coordinate(SLOT_SIZE, STATED_BY_SIZE)] if program.magnitude else []), *_body_coordinates(program.left), *_body_coordinates(program.right)]
    names.append(coordinate(SLOT_TABLE, program.table))
    if isinstance(program, Show):
        if program.every:     # every column, named as one: no column of it is one the question names
            names.append(coordinate(SLOT_LISTING, EVERY_COLUMN))
        elif program.across:  # a peer set, named as one, as a rank across it names it
            names.append(coordinate(SLOT_PEERS, program.table, peers_name(tuple(column.position for column in program.shown))))
        else:
            names.extend(coordinate(SLOT_SHOWN, column.name) for column in program.shown)
            names.extend(shown_together(program.shown))
        if program.magnitude:
            names.append(coordinate(SLOT_SIZE, STATED_BY_SIZE))
        if program.listing:
            names.append(coordinate(SLOT_LISTING, "yes"))
        if program.step is not None:
            names.append(coordinate(SLOT_NEIGHBOUR, program.step))
        if program.absent is not None:     # no line holds them: the quantifier "no", on the table holding the key
            names.append(coordinate(SLOT_QUANTIFIER, NO))
            if program.absent.by.table != program.table:
                names.extend((coordinate(SLOT_TABLE, program.absent.by.table), coordinate(SLOT_CONDITIONS, program.absent.by.table, len(set(program.absent.where)))))
            for condition in program.absent.where:
                names.extend(condition_coordinates(condition))
    elif isinstance(program, Agg):
        if program.function == LONGEST_RUN:     # a count of lines in a row: the count's aggregate, the run the order slot's
            names.extend((coordinate(SLOT_AGGREGATE, COUNT), coordinate(SLOT_ORDER, RUN)))
        elif program.function == PERCENTILE:    # no aggregate a reading names: the kind the kinds call reads, by its percent
            names.append(coordinate(SLOT_PERCENTILE, program.level))
        elif program.function == CORRELATION:   # nor this: the kind the kinds call reads of two columns
            names.append(coordinate(SLOT_RELATION, RELATION_CORRELATION))
        elif program.function == COLUMN_COUNT:  # nor the sheet's own columns counted: the kind the kinds call reads of the sheet itself
            names.append(coordinate(SLOT_SHEET, SHEET_COLUMNS))
        else:
            names.append(coordinate(SLOT_AGGREGATE, program.function))
        if program.cells:     # the peers themselves, not their sum on a line: no row operator is read
            names.append(coordinate(SLOT_PEERS, program.table, peers_name(tuple(column.position for column in program.measure.columns))))
        elif program.measure is not None:
            names.extend(measure_coordinates(program.measure))
        if program.function == CORRELATION:     # the other column of the two, read as the first is
            names.append(coordinate(SLOT_MEASURE, program.also.name))
        elif program.also is not None:    # the other column of the pairs counted, read as the first is, and the kind the kinds call reads
            names.extend((coordinate(SLOT_MEASURE, program.also.name), coordinate(SLOT_PAIRS, PAIRS_COUNTED)))
        if program.grain is not None:     # a date column's different years or months, the kind the kinds call reads
            names.append(coordinate(SLOT_EXTENT, program.grain))
        if program.magnitude:
            names.append(coordinate(SLOT_SIZE, STATED_BY_SIZE))
        if program.taken is not None and program.taken.by_column:     # the lines of another column's highest or lowest values: the end the kinds call reads, that column read as a rank's measure is, how many a stated number
            names.extend((coordinate(SLOT_TAKEN_BY, program.taken.end), coordinate(SLOT_MEASURE, program.taken.by.name), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
        elif program.taken is not None and program.taken.by_number:     # the lines of the measure's highest or lowest numbers: the end the kinds call reads, how many a stated number
            names.extend((coordinate(SLOT_TAKEN, program.taken.end), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
        elif program.taken is not None:     # the lines taken by place: the end is the order slot's, how many a stated number
            names.extend((coordinate(SLOT_ORDER, program.taken.end), coordinate(SLOT_NUMBER, number_text(program.taken.count))))
    elif isinstance(program, Breakdown):     # the unit is the sheet's, not the question's: it fills no coordinate
        names.append(coordinate(SLOT_AGGREGATE, program.function))
        if program.measure is not None:
            names.extend(measure_coordinates(program.measure))
        names.extend(coordinate(SLOT_KEY, key.name) for key in program.keys)
        if len(program.keys) == 2:        # a figure for each pair two columns make, the kind the kinds call reads
            names.append(coordinate(SLOT_PAIRS, PAIRS_EACH))
        if program.grain == GRAIN_WEEKDAY:
            names.append(coordinate(SLOT_GRAIN, GRAIN_WEEKDAY))
        if program.grain == GRAIN_HOUR:
            names.append(coordinate(SLOT_GRAIN, GRAIN_HOUR))
    elif isinstance(program, Groups):
        # the kept groups are what a distinct count of the key counts, or what a list of it lists: those coordinates,
        # and how they are kept; a stated number as a comparison with it, on the measure where the figure reads one
        if program.listing:
            names.extend((coordinate(SLOT_SHOWN, program.key.name), coordinate(SLOT_LISTING, "yes")))
        else:
            names.extend((coordinate(SLOT_AGGREGATE, COUNT_DISTINCT), coordinate(SLOT_MEASURE, program.key.name)))
        names.append(coordinate(SLOT_GROUPS, program.kept))
        if program.kept in KEPT_STATED:
            if program.measure is not None:
                names.append(coordinate(SLOT_FILTER, program.measure.name))
            names.extend((coordinate(SLOT_COMPARISON, program.op), coordinate(SLOT_NUMBER, number_text(program.number))))
        elif program.kept == KEPT_OVERALL:      # the measure's own average, no number
            names.extend((coordinate(SLOT_FILTER, program.measure.name), coordinate(SLOT_COMPARISON, program.op)))
    else:
        names.append(coordinate(SLOT_ENTITY, program.entity))
        if isinstance(program.measure, LineOrder):     # the first or the last lines: which end is the order slot's, not a direction's
            names.append(coordinate(SLOT_ORDER, FIRST if program.direction == LOWEST else LAST))
        else:
            names.append(coordinate(SLOT_DIRECTION, program.direction))
        if program.function is not None:
            names.append(coordinate(SLOT_AGGREGATE, program.function))
        if program.measure is not None:
            names.extend(measure_coordinates(program.measure))
        if not shows_its_choice(program):     # "which of A or B": the choice says what is shown, no shown column is read
            names.extend(coordinate(SLOT_SHOWN, column.name) for column in program.shown)
            names.extend(shown_together(program.shown))
        if program.key is not None:
            names.append(coordinate(SLOT_KEY, program.key.name))
        if program.also is not None:      # the second key of the pairs ranked, and the kind the kinds call reads
            names.extend((coordinate(SLOT_KEY, program.also.name), coordinate(SLOT_PAIRS, PAIRS_RANKED)))
        if program.grain == GRAIN_WEEKDAY:
            names.append(coordinate(SLOT_GRAIN, GRAIN_WEEKDAY))
        if program.grain == GRAIN_HOUR:
            names.append(coordinate(SLOT_GRAIN, GRAIN_HOUR))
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
        if program.nth > 1:
            names.append(coordinate(SLOT_NTH, str(program.nth)))
        if program.tie is not None:
            names.append(coordinate(SLOT_TIE, program.tie))
        if program.bands:
            names.append(coordinate(SLOT_BANDS, bands_name(program.bands)))
        if program.blanks:     # the sheet's own columns by their blank cells: no peer set the question names, the kind the kinds call reads
            names.append(coordinate(SLOT_SHEET, SHEET_BLANKS))
    for condition in program.where:
        names.extend(condition_coordinates(condition))
    return names


def coordinates(program: Program, column_kind=None) -> tuple[str, ...]:
    """Every coordinate a program fills, each once, in a stable order: the form first, then its answer type when column_kind says what its columns hold. In a calc, the coordinates only the left side fills are also named as that side's, since a - b is not b - a."""
    if isinstance(program, Stated):     # the figure's own coordinates, then how the question asks it stated
        stated = ([coordinate(SLOT_UNIT, program.power)] if program.power else []) + ([coordinate(SLOT_PLACES, program.places)] if program.places is not None else [])
        return tuple(dict.fromkeys((*coordinates(program.figure, column_kind), *stated)))
    names = [coordinate(SLOT_FORM, form_of(program))]
    if column_kind is not None:
        names.append(coordinate(SLOT_ANSWER_TYPE, answer_type_of(program, column_kind)))
    names.extend(_body_coordinates(program))
    names.append(coordinate(SLOT_CONDITIONS, tables_of(program)[0], stated_conditions(program)))
    if weighted_average(program) is not None:     # a figure and its weight, each named as what it is: no side of it is a left the question names
        return tuple(dict.fromkeys(names))
    if group_gap(program) is not None:     # the highest stands first whichever end the question names first: no side is a left it names
        return tuple(dict.fromkeys(names))
    if isinstance(program, Calc) and program.op != PLUS and group_average(program) is None:
        first, second = change_sides(program) or (program.left, program.right)     # a change: what it came to, against where it started
        left, right = list(dict.fromkeys(_body_coordinates(first))), set(_body_coordinates(second))
        # a kind (names.KIND_SLOTS: a product, a text's length, ...) is read of the question, of no side of it: a calc
        # holding one names its left as it did. "calc_left:length:words" stood on the stock list's words-less-a-number
        # calcs, a name no stock reading asks, and moved them down the choice's options (outside review, 2026-12-24)
        left = [name for name in left if slot_of(name) not in KIND_SLOTS]
        only = [name for name in left if name not in right] or left      # a over a plus b: the left is all inside the right, and it is still a, not b
        names.extend(coordinate(SLOT_CALC_LEFT, name) for name in only)
    return tuple(dict.fromkeys(names))


def stated_conditions(program: Program) -> int:
    """How many conditions the question states for a program: those it keeps lines by (the two sides of an either
    apart), the one a rank's place names its line or group by, and the number groups are kept against."""
    extra = int(isinstance(program, Rank) and program.place is not None) + int(isinstance(program, Groups) and program.kept in (*KEPT_STATED, KEPT_OVERALL))
    return condition_count(conditions_of(program)) + extra


def answer_type_of(program: Program, column_kind) -> str:
    if isinstance(program, Stated):
        return answer_type_of(program.figure, column_kind)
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
        return A_COUNT if program.function in (COUNT, COUNT_DISTINCT, LONGEST_RUN) else A_NUMBER
    if isinstance(program, Breakdown):      # a figure for each group: the figure's type
        return A_COUNT if program.function == COUNT else A_NUMBER
    if isinstance(program, Groups):
        return A_LIST if program.listing else A_COUNT
    if isinstance(program, Show):
        if program.listing:
            return A_LIST
        return _type_of_shown(program.shown, column_kind)
    if program.place is not None:           # a place is a number
        return A_NUMBER
    if program.blanks:                      # a column of the sheet, by its name
        return A_NAME
    if program.entity == ENTITY_PEER:
        catalog = getattr(column_kind, "__self__", None)
        return A_DATE if program.mark is None and hasattr(catalog, "peers_kind") and catalog.peers_kind(program.table, program.peers) == A_DATE else A_NAME
    if program.entity == ENTITY_LINE and not program.shown:      # the figures themselves
        return A_NUMBER
    if program.entity == ENTITY_GROUP and program.figure:        # the top group's figure
        return A_COUNT if program.function == COUNT else A_NUMBER
    if program.entity == ENTITY_GROUP and program.bands:         # a stated range, by its writing
        return A_NAME
    if program.entity == ENTITY_GROUP and program.also is not None:      # a pair of keys answers as two shown columns do
        return _type_of_shown((program.key, program.also), column_kind)
    if program.entity == ENTITY_GROUP and program.grain == GRAIN_HOUR:      # an hour of the day, 0 to 23
        return A_NUMBER
    return _type_of_column(program.key, column_kind) if program.entity == ENTITY_GROUP else _type_of_shown(program.shown, column_kind)


def _type_of_shown(shown: tuple[Col, ...], column_kind) -> str:
    """Several columns shown answer as their kinds together, whichever stands first on the sheet: a figure if any is one, else a date, else a name."""
    kinds = {_type_of_column(column, column_kind) for column in shown}
    return A_NUMBER if A_NUMBER in kinds else A_DATE if A_DATE in kinds else A_NAME


def _type_of_column(column: Col, column_kind) -> str:
    if column.position == SECTION:
        return A_NAME
    kind = column_kind(column)
    return A_NUMBER if kind == "number" else A_DATE if kind in ("date", "period") else A_NAME


__all__ = ["Absent", "Across", "Agg", "CompareLength", "CompareOwn", "OWN_BOUNDS", "OWN_ENDS", "change_sides", "day_spread", "group_average", "Either", "Groups", "Named", "SUMMED_IN", "condition_count", "stated_conditions", "Stated", "STATED_POWERS", "STATED_PLACES_MOST", "Taken", "Between", "Breakdown", "Calc", "Check", "OneOf", "Col", "Compare", "CompareColumns", "CompareLine", "Condition", "Contains", "DateOf", "Equals", "InPeriod", "InYears", "InSection", "IsBlank", "IsNumber", "LineOrder", "Measure", "NotEquals", "OnLine", "PercentOf", "PeriodSpan", "Program", "Rank", "RowArithmetic", "SECTION", "Show", "Size", "Words",
           "TOGETHER", "addresses_labels", "addresses_printed", "answer_type_of", "coordinates", "shown_together", "shows_its_choice", "conditions_of", "form_of", "measure_columns", "tables_of", "peers_name"]
__all__.append("weighted_average")
__all__ += ["InHours"]
__all__ += ["Both"]
__all__ += ["CompareDays", "DaysBetween"]
__all__ += ["group_gap"]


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


__all__ += ["shape_of"]
