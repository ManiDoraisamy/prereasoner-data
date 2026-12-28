"""Typed, immutable SQL AST for deterministic SQL search.

The tree is recursive: SELECT blocks may contain scalar and membership subqueries,
compound queries, aliased self-joins, and derived-table sources.  Validation is
scope-aware and always runs before rendering.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass, replace
from decimal import Decimal
from enum import Enum
import math
from numbers import Integral, Real
import re
from typing import Any, Iterable, TypeAlias


class SQLType(str, Enum):
    UNKNOWN = "unknown"
    TEXT = "text"
    INTEGER = "integer"
    REAL = "real"
    BOOLEAN = "boolean"
    DATE = "date"

    @property
    def numeric(self) -> bool:
        return self in (SQLType.INTEGER, SQLType.REAL)


@dataclass(frozen=True, order=True)
class ColumnRef:
    # ``table`` is the SQL qualifier.  It is a physical table name for ordinary
    # queries and an alias inside aliased/self-join or derived-table scopes.
    table: str
    name: str
    type: SQLType = SQLType.UNKNOWN


@dataclass(frozen=True)
class Star:
    pass


@dataclass(frozen=True)
class Literal:
    value: Any
    type: SQLType = SQLType.UNKNOWN


@dataclass(frozen=True)
class Aggregate:
    function: str
    operand: "ColumnRef | Star | BinaryExpr | Abs"
    distinct: bool = False
    # The second argument of the two aggregates that take one (TWO_ARGUMENT_AGGREGATES): a PERCENTILE's level, a number
    # above 0 and below 1 (0.9 is the 90th percentile), and the other number column of a CORREL.
    second: "ColumnRef | Literal | None" = None
    # The rows this figure alone reads of those its query keeps, COUNT(*) FILTER (WHERE ...): one grouped statement
    # gives each region's returned orders beside all of its orders. None reads every row the query keeps.
    where: "Predicate | None" = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "function", self.function.upper())


@dataclass(frozen=True)
class ScalarSubquery:
    query: "Query"


ARITHMETIC_OPERATORS = frozenset({"+", "-", "*", "/"})
ROUND_PLACES_MOST = 6      # a figure is rounded to this many decimal places at most, or to the ten, the hundred ... the million (-1 to -6) (Rounded)
# A verdict compares two numbers and is 1 (true) or 0 (false): a program's yes or no (engine.program's Check).
VERDICT_OPERATORS = frozenset({">", ">=", "<", "<=", "=", "<>"})


@dataclass(frozen=True)
class BinaryExpr:
    """Numeric arithmetic at row or aggregate scope.

    Both ``SUM(amount * rate)`` and ``SUM(gdp) / SUM(population)`` are represented without
    falling back to SQL strings. Nested aggregates remain invalid because ``Aggregate.operand``
    cannot itself be an aggregate.
    """
    left: "ScalarExpr"
    operator: str
    right: "ScalarExpr"


@dataclass(frozen=True)
class DatePart:
    """One calendar field or period of a date column: the ``month`` of '2026-08-04' is the integer 8, its ``year`` the
    integer 2026, its ``year_month`` the text '2026-08' and its ``weekday`` the integer 2 (Monday 1 to Sunday 7).

    "How many transfers were signed in August?" compares the month of each date, and "total amount by month"
    groups by the year-month (2026-10-02). Both SQLite and PostgreSQL read them from the date's ISO text
    (month_of_date_sql, year_month_of_date_sql). Like Lower, it names its column's table and name for the
    rewrites that read a query's columns."""
    part: str
    operand: ColumnRef

    @property
    def table(self) -> str:
        return self.operand.table

    @property
    def name(self) -> str:
        return self.operand.name


DATE_PARTS = frozenset({"month", "year", "year_month", "weekday"})
DATE_PARTS |= {"day"}     # the day of the month, 1 to 31: '2026-08-04' -> 4 (day_of_date_sql)
# The days of the week by DatePart's weekday, Monday 1 to Sunday 7, as an answer, a read-as line and a sheet name them.
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def weekday_name(value):
    """A DatePart weekday (Monday 1 to Sunday 7) as the day's name; any other value, a name among them, as it is."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)) or value != int(value) or not 1 <= int(value) <= 7:
        return value
    return WEEKDAY_NAMES[int(value) - 1]


@dataclass(frozen=True)
class Lower:
    """The lower-case text of a column. A "contains" filter compares LOWER(column) LIKE '%west%', which
    SQLite, PostgreSQL and the Python program read alike: PostgreSQL's LIKE alone is case-sensitive and
    SQLite's is not (2026-10-02). It names its column's table and name for the rewrites that group a
    query's comparisons by column."""
    operand: ColumnRef

    @property
    def table(self) -> str:
        return self.operand.table

    @property
    def name(self) -> str:
        return self.operand.name


# The length of each unit a span is read in, in days: a month is a twelfth of a year of 365.25 days.
DAYS_PER_UNIT = {"day": 1.0, "week": 7.0, "month": 30.4375, "year": 365.25}
SECONDS_PER_DAY = 86400.0
# The same in seconds, with the parts of a day a timed span is read in, and a span of days may be told in.
SECONDS_PER_UNIT = {"second": 1.0, "minute": 60.0, "hour": 3600.0, **{unit: days * SECONDS_PER_DAY for unit, days in DAYS_PER_UNIT.items()}}
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class DateSpan:
    """How long a row lasted, in ``unit``s: the days from ``start``'s date to ``end``'s, or to ``until`` (the
    date the question is asked) when ``end`` is empty or not given, over the unit's length in days.

    "How many users wanted neartail for greater than 6 months" asked how long each subscription lasted, and the
    search read "6 months" as a billing interval of 'month' and a quantity above 6 (2026-10-05). A span compares
    the days from each subscription's start to its end, or to today while it runs, with 6 months of 30.4375 days.
    The days come from each date's ISO digits by the Julian day number formula in integer arithmetic
    (day_number_sql), which SQLite, PostgreSQL and the Python program compute alike, so no engine's calendar
    arithmetic decides how long a month is. It names its start column's table and name for the rewrites that
    group a query's comparisons by column.

    A calculation's span runs between two days that scalar queries read ("how many days between the earliest and the
    latest order": the days from (SELECT MIN(day)) to (SELECT MAX(day))), as a spreadsheet subtracts two dates, or
    between two moments ("how many hours between the first call and the last"). It names no column and runs until no
    date (``until`` is None): no day stands in for a day a query did not find.

    A line's span between two of its own date columns runs until no date as well ("the days from order date to ship
    date": the end's day less the start's, as a spreadsheet's =B2-A2): a line with no day in either column has none,
    and the lines' spans may be totalled, averaged or ranged over (SPAN_AGGREGATES).

    timed: such a span to the second, a line's or a calculation's, from one moment to another, each ISO text of a day
    and a time of day ("2023-01-05 17:23:45"): "how many trips took more than an hour", whose days from pickup to
    dropoff are 0 or 1. The seconds come from the same integer arithmetic, a day being 86,400."""
    start: "ColumnRef | ScalarSubquery"
    end: "ColumnRef | ScalarSubquery | None"
    unit: str
    until: str | None
    timed: bool = False

    @property
    def table(self) -> str:
        return self.start.table

    @property
    def name(self) -> str:
        return self.start.name


# The figures of the lines' spans between two of their date columns (a DateSpan of two columns until no date): each
# span is a number of days.
SPAN_AGGREGATES = frozenset({"SUM", "AVG", "MIN", "MAX", "MEDIAN", "STDEV"})


@dataclass(frozen=True)
class Abs:
    """A number's size, its sign dropped: "the biggest driver" ranks |Change| and "biggest by size" ranks |SUM(x)|. It reads
    a row expression, or at aggregate scope an aggregate (the sheet programs of engine/program; noted for the cut-over)."""
    operand: "ColumnRef | BinaryExpr | Aggregate | BlankAsZero | RowAverage"


@dataclass(frozen=True)
class BlankAsZero:
    """A number whose blank counts 0: in row arithmetic of + and -, one blank side of a line still leaves the other side
    (the sheet programs of engine/program; noted for the cut-over). A line blank on both sides is the caller's filter.
    Of a total it is 0 where none of a group's lines meets the total's own condition (Aggregate.where)."""
    operand: "ColumnRef | Aggregate"


@dataclass(frozen=True)
class RowAverage:
    """The average of a row's cells in several of its number columns, each once: the blank ones are none of them, and a row
    blank in all has none ("whose average over the four tests is below their goal"; the sheet programs of engine/program)."""
    operands: tuple[ColumnRef, ...]


@dataclass(frozen=True)
class LongestRun:
    """The most rows in a row, as ``order`` lists them, that ``predicate`` keeps: the longest unbroken run of the rows
    the query's WHERE reads, every one of them kept, and 0 when none is ("how many consecutive wins": the sheet programs
    of engine/program). A row the predicate does not keep, or reads as unknown, ends a run. A query selects it alone."""
    predicate: "Predicate"
    order: ColumnRef


@dataclass(frozen=True)
class Rounded:
    """A number rounded to a stated number of decimal places, halves away from zero: "the average price, rounded to two
    decimal places". It reads the one figure a query computes: an aggregate, an arithmetic expression over figures, a
    scalar subquery or their size (the sheet programs of engine/program state it last, over the whole figure)."""
    operand: "Aggregate | BinaryExpr | ScalarSubquery | Abs | ColumnRef"
    places: int


ScalarExpr: TypeAlias = (ColumnRef | Star | Literal | Aggregate | ScalarSubquery | BinaryExpr | DatePart | Lower
                         | DateSpan | Abs | BlankAsZero | RowAverage | LongestRun | Rounded)


@dataclass(frozen=True)
class Comparison:
    left: ColumnRef | Literal | Aggregate | ScalarSubquery | BinaryExpr | DatePart | Lower | DateSpan | RowAverage
    operator: str
    right: ColumnRef | Literal | Aggregate | ScalarSubquery | BinaryExpr

    def __post_init__(self) -> None:
        object.__setattr__(self, "operator", self.operator.upper())


COUNTED = "COUNTED"     # a boolean expression that counts which of its terms hold (BooleanExpr.held)


@dataclass(frozen=True)
class BooleanExpr:
    """Its terms joined by AND or OR; or, COUNTED, how many of them hold: from the first to the second of ``held``
    ("90 or more in two subjects"). A term that is unknown, a blank cell's comparison, does not hold."""
    operator: str
    terms: tuple["Predicate", ...]
    held: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "operator", self.operator.upper())


def counted_sql(terms: list[str], held: tuple[int, int]) -> str:
    """How many of the rendered terms hold, against the bounds of ``held``: both renderers state it so."""
    low, high = held
    count = "(" + " + ".join(f"CASE WHEN {term} THEN 1 ELSE 0 END" for term in terms) + ")"
    return f"{count} = {low}" if low == high else f"{count} >= {low}" if high == len(terms) else f"{count} BETWEEN {low} AND {high}"


@dataclass(frozen=True)
class InPredicate:
    left: ColumnRef | Aggregate
    source: "Query | tuple[ScalarExpr, ...]"
    negated: bool = False


@dataclass(frozen=True)
class ExistsPredicate:
    query: "Query"
    negated: bool = False


Predicate: TypeAlias = Comparison | BooleanExpr | InPredicate | ExistsPredicate


@dataclass(frozen=True)
class SelectItem:
    expression: ScalarExpr
    alias: str | None = None


@dataclass(frozen=True)
class Join:
    table: str
    left: ColumnRef
    right: ColumnRef
    kind: str = "INNER"
    alias: str | None = None
    additional: tuple[tuple[ColumnRef, ColumnRef], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", self.kind.upper())
        object.__setattr__(self, "additional", tuple(
            (left, right) for left, right in self.additional
        ))

    @property
    def predicates(self) -> tuple[tuple[ColumnRef, ColumnRef], ...]:
        return ((self.left, self.right),) + self.additional


@dataclass(frozen=True)
class OrderTerm:
    expression: "ColumnRef | Aggregate | BinaryExpr | DatePart | Abs"
    direction: str = "ASC"

    def __post_init__(self) -> None:
        object.__setattr__(self, "direction", self.direction.upper())


@dataclass(frozen=True)
class SubquerySource:
    query: "Query"
    alias: str


@dataclass(frozen=True)
class SelectQuery:
    select: tuple[SelectItem, ...]
    from_table: str | SubquerySource
    joins: tuple[Join, ...] = ()
    where: Predicate | None = None
    # A column, or a period of a date column ("total amount by month" groups by its year-month).
    group_by: tuple[ColumnRef | DatePart, ...] = ()
    having: Predicate | None = None
    order_by: tuple[OrderTerm, ...] = ()
    limit: int | None = None
    # The rows skipped before the kept ones, in the ORDER BY's order ("the second highest": LIMIT 1 OFFSET 1). Only
    # under an ORDER BY and a LIMIT, never WITH TIES: the order must break its ties itself.
    offset: int = 0
    distinct: bool = False
    from_alias: str | None = None
    # FETCH FIRST ``limit`` ROWS WITH TIES: the rows that sort equal to the last kept row on every ORDER BY
    # term are kept too: the program language's ranks keep their ties (engine/program/lowering.py).
    with_ties: bool = False
    # How many leading ORDER BY terms make the groups the LIMIT holds inside, 0 for one over all the rows: "each
    # customer's two largest orders" orders by the customer, then by the amount, and keeps two rows of each customer.
    # The limit's ties and its offset are each group's too. Each such term is a selected column or period.
    within: int = 0

    def referenced_tables(self) -> frozenset[str]:
        out = set()
        if isinstance(self.from_table, SubquerySource):
            out.update(self.from_table.query.referenced_tables())
        else:
            out.add(self.from_table)
        out.update(join.table for join in self.joins)
        for item in self.select:
            out.update(_expr_query_tables(item.expression))
        for term in self.order_by:
            out.update(_expr_query_tables(term.expression))
        out.update(_predicate_query_tables(self.where))
        out.update(_predicate_query_tables(self.having))
        return frozenset(out)


@dataclass(frozen=True)
class SetQuery:
    left: "Query"
    operator: str
    right: "Query"

    def __post_init__(self) -> None:
        object.__setattr__(self, "operator", self.operator.upper())

    def referenced_tables(self) -> frozenset[str]:
        return self.left.referenced_tables() | self.right.referenced_tables()


Query: TypeAlias = SelectQuery | SetQuery


class ASTValidationError(ValueError):
    pass


# MEDIAN and STDEV (the sample standard deviation) are functions of the request's database (engine/numeric.py
# register_sqlite_decimal): no SQL engine names both alike, and only the program path's figures read them. So are the
# two aggregates of two arguments, as a spreadsheet writes them: PERCENTILE(column, level), the number that stands
# that fraction of the way through the column's numbers in their order, and CORREL(column, column), Pearson's
# correlation over the rows where both are numbers.
TWO_ARGUMENT_AGGREGATES = frozenset({"PERCENTILE", "CORREL"})
AGGREGATES = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX", "MEDIAN", "STDEV"}) | TWO_ARGUMENT_AGGREGATES
COMPARISONS = frozenset({"=", "!=", "<>", ">", "<", ">=", "<=", "LIKE", "NOT LIKE", "IS", "IS NOT"})
SET_OPERATORS = frozenset({"UNION", "INTERSECT", "EXCEPT"})
LIKE_ESCAPE = "\\"      # before a character of a LIKE pattern, that character itself: '%a\_b%' holds a_b, never axb


def like_literal(text: str) -> str:
    """A text as a LIKE pattern holds it, each % and _ of it that character and no wildcard. Read as wildcards, "how many
    handles contain an underscore" counted every filled line, and "a_b" was found in "axb" (review, 2026-12-25)."""
    return "".join(LIKE_ESCAPE + character if character in "%_" + LIKE_ESCAPE else character for character in text)


def like_parts(pattern: str) -> tuple[tuple[str, bool], ...]:
    """A LIKE pattern's characters in order, each with whether it is a wildcard."""
    out, escaped = [], False
    for character in pattern:
        if character == LIKE_ESCAPE and not escaped:
            escaped = True
            continue
        out.append((character, character in "%_" and not escaped))
        escaped = False
    return tuple(out)


def like_escape_sql(pattern: Any) -> str:
    """What follows a LIKE's pattern in SQL: the escape it is read with, where it holds one."""
    return f" ESCAPE '{LIKE_ESCAPE}'" if isinstance(pattern, str) and LIKE_ESCAPE in pattern else ""


def column_refs(node: Any) -> Iterable["ColumnRef"]:
    """Every column reference in an AST node or a sequence of nodes, subqueries included, in tree order."""
    if isinstance(node, ColumnRef):
        yield node
    elif is_dataclass(node):
        for field in fields(node):
            yield from column_refs(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from column_refs(item)


def month_of_date_sql(operand: str) -> str:
    """The month of an ISO date as one SQL expression SQLite and PostgreSQL both run: '2026-08-04' -> 8.

    The typed AST renders DatePart with it and the deterministic SQL emitter renders MONTH with it."""
    return f"CAST(SUBSTR(CAST({operand} AS TEXT), 6, 2) AS INTEGER)"


def year_month_of_date_sql(operand: str) -> str:
    """The year-month of an ISO date as one SQL expression SQLite and PostgreSQL both run: '2026-08-04' ->
    '2026-08'. The typed AST renders DatePart with it and the deterministic SQL emitter renders YEAR_MONTH
    with it."""
    return f"SUBSTR(CAST({operand} AS TEXT), 1, 7)"


def year_of_date_sql(operand: str) -> str:
    """The year of an ISO date as one SQL expression SQLite and PostgreSQL both run: '2026-08-04' -> 2026. The typed
    AST renders DatePart with it and the deterministic SQL emitter renders YEAR with it."""
    return f"CAST(SUBSTR(CAST({operand} AS TEXT), 1, 4) AS INTEGER)"


def weekday_of_date_sql(operand: str) -> str:
    """The day of the week of an ISO date, Monday 1 to Sunday 7, as one SQL expression SQLite and PostgreSQL both run:
    '2026-08-04' -> 2. Whole-number arithmetic on the date's year, month and day (neither engine's own calendar
    function is the other's), the arithmetic engine/program/language.py iso_weekday reads the catalog's days with. The
    typed AST renders DatePart with it and the deterministic SQL emitter renders WEEKDAY with it."""
    text = f"CAST({operand} AS TEXT)"
    year, month, day = (f"CAST(SUBSTR({text}, {start}, {length}) AS INTEGER)" for start, length in ((1, 4), (6, 2), (9, 2)))
    shift = f"((14 - {month}) / 12)"
    year, month = f"({year} - {shift})", f"({month} + 12 * {shift} - 2)"
    return f"(({day} + {year} + {year} / 4 - {year} / 100 + {year} / 400 + (31 * {month}) / 12 + 6) % 7 + 1)"


def day_of_date_sql(operand: str) -> str:
    """The day of the month of an ISO date as one SQL expression SQLite and PostgreSQL both run: '2026-08-04' -> 4.
    "How many talks have a recorded date on day 15 of any month" matched the letters "15" in the date, the year 2015
    too (the generated sweep, 2026-12-23). The typed AST renders DatePart with it and the deterministic SQL emitter
    renders DAY with it."""
    return f"CAST(SUBSTR(CAST({operand} AS TEXT), 9, 2) AS INTEGER)"


def date_part_sql(part: str, operand: str) -> str:
    """A DatePart's SQL: the month, the year, the year-month or the day of the week of an ISO date."""
    if part == "day":     # the day of the month
        return day_of_date_sql(operand)
    return {"year_month": year_month_of_date_sql, "year": year_of_date_sql, "weekday": weekday_of_date_sql}.get(part, month_of_date_sql)(operand)


def day_number(text: str) -> int:
    """The Julian day number of an ISO date's first ten characters, by the integer formula day_number_sql
    renders: '2026-10-05' -> 2461319."""
    year, month, day = int(text[0:4]), int(text[5:7]), int(text[8:10])
    shift = (14 - month) // 12
    years, months = year + 4800 - shift, month + 12 * shift - 3
    return day + (153 * months + 2) // 5 + 365 * years + years // 4 - years // 100 + years // 400 - 32045


def day_number_sql(operand: str) -> str:
    """The Julian day number of an ISO date's first ten characters as one SQL expression SQLite and PostgreSQL
    both run, in integer arithmetic over its digits; NULL for an empty or missing date. Every operand is
    positive for a year after 1, so both engines' integer division agrees with day_number's."""
    text = f"NULLIF(SUBSTR(CAST({operand} AS TEXT), 1, 10), '')"
    year, month, day = (f"CAST(SUBSTR({text}, {start}, {width}) AS INTEGER)"
                        for start, width in ((1, 4), (6, 2), (9, 2)))
    shift = f"((14 - {month}) / 12)"
    years, months = f"({year} + 4800 - {shift})", f"({month} + 12 * {shift} - 3)"
    return (f"({day} + (153 * {months} + 2) / 5 + 365 * {years} + {years} / 4 - {years} / 100"
            f" + {years} / 400 - 32045)")


_SPAN_FROM, _SPAN_TO = '"span"."from_day"', '"span"."to_day"'


def time_of_day_sql(operand: str) -> str:
    """The seconds after midnight of a moment, an ISO day and time of day ("2023-01-05 17:23:45": 62625), in integer
    arithmetic over its digits; NULL for a missing one."""
    hour, minute, second = (f"CAST(SUBSTR(CAST({operand} AS TEXT), {start}, 2) AS INTEGER)" for start in (12, 15, 18))
    return f"({hour} * 3600 + {minute} * 60 + {second})"


def date_span_sql(start: str, end: str | None, unit: str, until: str | None, timed: bool = False) -> str:
    """A DateSpan's SQL: the days from ``start``'s date to ``end``'s, or to ``until`` when ``end`` is empty or
    not given, over the unit's length in days; with no ``until``, from the one day to the other and nothing where
    either is missing; ``timed``, the seconds from one moment to the other over the unit's length in seconds. The
    typed AST and the deterministic SQL emitter render a span with it."""
    if until is None:
        days = f"({day_number_sql(end)} - {day_number_sql(start)})"
        if timed:
            return f"(({days} * {SECONDS_PER_DAY!r} + {time_of_day_sql(end)} - {time_of_day_sql(start)}) / {SECONDS_PER_UNIT[unit]!r})"
        return f"({days} / {DAYS_PER_UNIT[unit]!r})" if unit in DAYS_PER_UNIT else f"({days} * {SECONDS_PER_DAY / SECONDS_PER_UNIT[unit]!r})"
    finish = str(day_number(until))
    if end is not None:
        finish = f"COALESCE({day_number_sql(end)}, {finish})"
    return f"(({finish} - {day_number_sql(start)}) / {DAYS_PER_UNIT[unit]!r})"


def expression_type(expr: ScalarExpr) -> SQLType:
    if isinstance(expr, ColumnRef):
        return expr.type
    if isinstance(expr, DatePart):
        return SQLType.TEXT if expr.part == "year_month" else SQLType.INTEGER
    if isinstance(expr, Lower):
        return SQLType.TEXT
    if isinstance(expr, DateSpan):
        return SQLType.REAL
    if isinstance(expr, (Abs, BlankAsZero)):
        return expression_type(expr.operand)
    if isinstance(expr, (Rounded, RowAverage)):
        return SQLType.REAL
    if isinstance(expr, Literal):
        return expr.type
    if isinstance(expr, LongestRun):
        return SQLType.INTEGER
    if isinstance(expr, Aggregate):
        if expr.function == "COUNT":
            return SQLType.INTEGER
        if expr.function in {"AVG", "MEDIAN", "STDEV"} | TWO_ARGUMENT_AGGREGATES:
            return SQLType.REAL
        return expression_type(expr.operand)
    if isinstance(expr, BinaryExpr):
        if expr.operator in VERDICT_OPERATORS:
            return SQLType.INTEGER
        if expr.operator == "/":
            return SQLType.REAL
        if SQLType.REAL in (expression_type(expr.left), expression_type(expr.right)):
            return SQLType.REAL
        return SQLType.INTEGER
    return SQLType.UNKNOWN


def validate_query(query: Query) -> None:
    _validate_query(query, frozenset())


def _validate_query(query: Query, outer_scope: frozenset[str]) -> None:
    if isinstance(query, SetQuery):
        if query.operator not in SET_OPERATORS:
            raise ASTValidationError(f"unsupported set operator: {query.operator}")
        _validate_query(query.left, outer_scope)
        _validate_query(query.right, outer_scope)
        if _has_star_projection(query.left) or _has_star_projection(query.right):
            raise ASTValidationError("set operands cannot use SELECT * without known output arity")
        if _output_arity(query.left) != _output_arity(query.right):
            raise ASTValidationError("set operands must project the same number of columns")
        for operand in (query.left, query.right):
            if isinstance(operand, SelectQuery) and (operand.order_by or operand.limit is not None or operand.offset):
                raise ASTValidationError("ORDER BY/LIMIT belong outside compound-query operands")
        return

    if not query.select:
        raise ASTValidationError("SELECT must contain at least one item")
    if query.limit is not None and query.limit <= 0:
        raise ASTValidationError("LIMIT must be positive")
    if query.with_ties and (not query.order_by or query.limit is None or _has_star_projection(query)):
        raise ASTValidationError("WITH TIES needs ORDER BY, a LIMIT and named projections")
    if type(query.offset) is not int or query.offset < 0:
        raise ASTValidationError("OFFSET must be a nonnegative integer")
    if query.offset and (not query.order_by or query.limit is None):
        raise ASTValidationError("OFFSET needs ORDER BY and a LIMIT")
    if type(query.within) is not int or query.within and (
            not 0 < query.within < len(query.order_by) or query.limit is None or _has_star_projection(query)
            or any(term.expression not in {item.expression for item in query.select} for term in query.order_by[:query.within])
            or (query.distinct and any(item.expression not in {term.expression for term in query.order_by} for item in query.select))):
        raise ASTValidationError("a limit inside groups needs selected ORDER BY terms that make them, another after them, and a LIMIT; of different rows, each ordered by all it selects")
    if isinstance(query.from_table, SubquerySource) and query.from_alias is not None:
        raise ASTValidationError("derived-table aliases belong on SubquerySource")

    if isinstance(query.from_table, SubquerySource):
        if not query.from_table.alias:
            raise ASTValidationError("derived tables require an alias")
        _validate_query(query.from_table.query, frozenset())
        root = query.from_table.alias
    else:
        root = query.from_alias or query.from_table
    joined = {root}

    for join in query.joins:
        if join.kind not in {"INNER", "LEFT"}:
            raise ASTValidationError(f"unsupported join kind: {join.kind}")
        qualifier = join.alias or join.table
        if qualifier in joined:
            raise ASTValidationError(f"duplicate table qualifier: {qualifier}")
        for left, right in join.predicates:
            edge_tables = {left.table, right.table}
            if qualifier not in edge_tables:
                raise ASTValidationError("joined table alias is not present in every ON predicate")
            if not (edge_tables & joined):
                raise ASTValidationError("every ON predicate must connect to the existing FROM graph")
            unknown = edge_tables - joined - {qualifier} - set(outer_scope)
            if unknown:
                raise ASTValidationError(
                    f"join predicate references unknown qualifiers: {sorted(unknown)}"
                )
        joined.add(qualifier)

    visible = frozenset(joined) | outer_scope
    if any(isinstance(item.expression, LongestRun) for item in query.select) and (
            len(query.select) != 1 or query.joins or query.group_by or query.having is not None or query.order_by
            or query.limit is not None or query.offset or query.distinct or isinstance(query.from_table, SubquerySource)):
        raise ASTValidationError("a longest run is selected alone, over one table's rows")
    for item in query.select:
        _validate_expr(item.expression, visible, allow_star=item.alias is None)
    for group in query.group_by:
        if not isinstance(group, (ColumnRef, DatePart)):
            raise ASTValidationError("GROUP BY reads a column or a period of a date column")
        _validate_expr(group, visible)
    for term in query.order_by:
        _validate_expr(term.expression, visible)
        if term.direction not in {"ASC", "DESC"}:
            raise ASTValidationError(f"unsupported order direction: {term.direction}")
    _validate_predicate(query.where, visible)
    _validate_predicate(query.having, visible)
    if _predicate_has_aggregate(query.where):
        raise ASTValidationError("aggregate predicates belong in HAVING, not WHERE")

    referenced = set()
    for item in query.select:
        referenced.update(_expr_tables(item.expression))
    referenced.update(column.table for column in query.group_by)
    for term in query.order_by:
        referenced.update(_expr_tables(term.expression))
    referenced.update(_predicate_tables(query.where))
    referenced.update(_predicate_tables(query.having))
    missing = referenced - set(visible)
    if missing:
        raise ASTValidationError(f"columns reference tables outside visible scope: {sorted(missing)}")

    grouped_query = (
        bool(query.group_by)
        or any(_expr_has_aggregate(item.expression) for item in query.select)
        or any(_expr_has_aggregate(term.expression) for term in query.order_by)
        or _predicate_has_aggregate(query.having)
    )
    if grouped_query:
        groups = set(query.group_by)
        ungrouped = [item.expression for item in query.select
                     if isinstance(item.expression, ColumnRef) and item.expression not in groups]
        if ungrouped:
            names = [f"{column.table}.{column.name}" for column in ungrouped]
            raise ASTValidationError(f"non-aggregate projections must be grouped: {names}")
        unordered = [term.expression for term in query.order_by
                     if isinstance(term.expression, ColumnRef) and term.expression not in groups]
        if unordered:
            names = [f"{column.table}.{column.name}" for column in unordered]
            raise ASTValidationError(f"non-aggregate ordering columns must be grouped: {names}")


def render_query(query: Query, *, dialect: str = "standard") -> str:
    """Render validated SQL.

    ``sqlite_decimal`` is the exact execution dialect of the request's database (engine/prepared.py). Its
    function names are installed by :func:`engine.numeric.register_sqlite_decimal`.
    """
    if dialect not in {"standard", "sqlite_decimal"}:
        raise ValueError(f"unsupported SQL dialect: {dialect}")
    validate_query(query)
    return _render_query(query, dialect)


def render_scalar_expression(expression: ScalarExpr, *, dialect: str = "standard") -> str:
    """Render one typed scalar expression for a larger, externally-owned SELECT.

    Some serving adapters own joins that are not ordinary tenant-table AST nodes, such as the
    request-local world bridge. They may still consume a registered calculation expression without
    translating it back into ad hoc SQL. Validation uses exactly the qualifiers referenced by the
    expression; the owning query remains responsible for making those tables visible.
    """
    if dialect not in {"standard", "sqlite_decimal"}:
        raise ValueError(f"unsupported SQL dialect: {dialect}")
    _validate_expr(expression, frozenset(_expr_tables(expression)))
    return _render_expr(expression, dialect)


def share_of(aggregate: Aggregate, query: SelectQuery) -> BinaryExpr:
    """``aggregate`` over the rows ``query`` keeps, as a fraction of the same aggregate over every row it
    reads: "what share of the total amount comes from Paris" is SUM(amount) of the Paris rows divided by
    SUM(amount) of all of them (2026-10-02). The whole keeps the query's tables and joins and drops its
    filter and grouping."""
    whole = SelectQuery((SelectItem(aggregate),), query.from_table, joins=query.joins,
                        from_alias=query.from_alias)
    return BinaryExpr(aggregate, "/", ScalarSubquery(whole))


def share_aggregate(expression: ScalarExpr, query: SelectQuery) -> Aggregate | None:
    """The aggregate ``expression`` takes ``query``'s share of (``share_of``), else None."""
    if (isinstance(expression, BinaryExpr) and expression.operator == "/"
            and isinstance(expression.left, Aggregate)
            and expression == share_of(expression.left, query)):
        return expression.left
    return None


def share_output(query: Query) -> bool:
    """Whether ``query``'s one output is a share of a whole (``share_of``): a fraction that an answer
    states as a percentage. "What percentage of orders are from Lyon?" was answered "0.3" (Chrome
    gate, 2026-10-02)."""
    return (isinstance(query, SelectQuery) and len(query.select) == 1
            and share_aggregate(query.select[0].expression, query) is not None)


def _render_query(query: Query, dialect: str = "standard") -> str:
    if isinstance(query, SetQuery):
        return f"{_render_query(query.left, dialect)} {query.operator} {_render_query(query.right, dialect)}"
    if isinstance(query.select[0].expression, LongestRun):
        return _render_longest_run(query, dialect)
    if query.with_ties or query.within:
        return _render_ranked(query, dialect)

    select = ", ".join(_render_select(item, dialect) for item in query.select)
    return "SELECT " + ("DISTINCT " if query.distinct else "") + select + _render_rows(query, dialect)


def _render_longest_run(query: SelectQuery, dialect: str) -> str:
    """The longest run (LongestRun) as gaps and islands: within the rows the WHERE reads, a row's place among them less
    its place among the rows kept alike (all kept, or all not) is the same along each unbroken run; the kept runs are
    counted and the longest one answers, 0 when no row is kept. Window functions: SQLite 3.25 and PostgreSQL."""
    item = query.select[0]
    run = item.expression
    hit = f"CASE WHEN {_render_predicate(run.predicate, dialect)} THEN 1 ELSE 0 END"
    order = _render_expr(run.order, dialect)
    lines = (f"SELECT {hit} AS {_qident('__hit')}, ROW_NUMBER() OVER (ORDER BY {order}) - ROW_NUMBER() OVER "
             f"(PARTITION BY {hit} ORDER BY {order}) AS {_qident('__run')}" + _render_rows(query, dialect))
    return (f"SELECT COALESCE(MAX({_qident('__n')}), 0) AS {_qident(item.alias or 'run')} FROM (SELECT COUNT(*) AS "
            f"{_qident('__n')} FROM ({lines}) AS {_qident('__lines')} WHERE {_qident('__hit')} = 1 GROUP BY "
            f"{_qident('__run')}) AS {_qident('__runs')}")


def _render_ranked(query: SelectQuery, dialect: str) -> str:
    """FETCH FIRST n ROWS WITH TIES, which SQLite lacks, and a limit inside each group of rows (``within``): rank the
    rows by the ORDER BY terms, each group's its own, and keep those ranked within the limit, in the same order. With ties
    an offset counts the places, not the rows: rows alike in those terms share one place, so the third place is that of the
    third highest figure, and all who have it stand there."""
    labels = [item.alias or (item.expression.name if isinstance(item.expression, ColumnRef) else None)
              for item in query.select]
    names, taken = [], {"__rank"}
    for index, label in enumerate(labels):
        name = label if label and label.lower() not in taken else f"__c{index}"
        taken.add(name.lower())
        names.append(name)
    order = ", ".join(
        f"{_render_order_expr(term.expression, dialect)} {term.direction}" for term in query.order_by[query.within:]
    )
    inner = ", ".join(
        f"{_render_expr(item.expression, dialect)} AS {_qident(name)}" for item, name in zip(query.select, names)
    )
    groups = query.order_by[:query.within]
    parted = f"PARTITION BY {', '.join(_render_expr(term.expression, dialect) for term in groups)} " if groups else ""
    # different rows ordered by all they hold: one rank each
    ranking = "RANK" if query.with_ties and not query.offset else "DENSE_RANK" if query.with_ties or query.distinct else "ROW_NUMBER"
    inner = ("SELECT " + ("DISTINCT " if query.distinct else "") + inner
             + f", {ranking}() OVER ({parted}ORDER BY {order}) AS {_qident('__rank')}"
             + _render_rows(replace(query, order_by=(), limit=None, with_ties=False, offset=0, within=0), dialect))
    outer = ", ".join(_qident(name) if label in (None, name) else f"{_qident(name)} AS {_qident(label)}"
                      for name, label in zip(names, labels))
    shown = {item.expression: name for item, name in zip(query.select, names)}
    by_group = "".join(f"{_qident(shown[term.expression])}{' COLLATE decimal' if dialect == 'sqlite_decimal' and value_type(term.expression).numeric else ''} {term.direction}, " for term in groups)
    skipped = f"{_qident('__rank')} > {query.offset} AND " if query.offset else ""
    return (f"SELECT {outer} FROM ({inner}) AS {_qident('ranked')} WHERE {skipped}{_qident('__rank')} <= {query.offset + query.limit} "
            f"ORDER BY {by_group}{_qident('__rank')}, {', '.join(_qident(name) for name in names)}")


def _render_rows(query: SelectQuery, dialect: str) -> str:
    """Everything after the SELECT list: FROM, joins, WHERE, GROUP BY, HAVING, ORDER BY and LIMIT."""
    sql = ""
    if isinstance(query.from_table, SubquerySource):
        sql += f" FROM ({_render_query(query.from_table.query, dialect)}) AS {_qident(query.from_table.alias)}"
    else:
        sql += f" FROM {_qident(query.from_table)}"
        if query.from_alias is not None:
            sql += f" AS {_qident(query.from_alias)}"
    for join in query.joins:
        prefix = "LEFT JOIN" if join.kind == "LEFT" else "JOIN"
        sql += f" {prefix} {_qident(join.table)}"
        if join.alias is not None:
            sql += f" AS {_qident(join.alias)}"
        sql += " ON " + " AND ".join(
            _render_comparison(left, "=", right, dialect)
            for left, right in join.predicates
        )
    if query.where is not None:
        sql += " WHERE " + _render_predicate(query.where, dialect)
    if query.group_by:
        sql += " GROUP BY " + ", ".join(_render_expr(column, dialect) for column in query.group_by)
    if query.having is not None:
        sql += " HAVING " + _render_predicate(query.having, dialect)
    if query.order_by:
        sql += " ORDER BY " + ", ".join(
            f"{_render_order_expr(term.expression, dialect)} {term.direction}" for term in query.order_by
        )
    if query.limit is not None:
        sql += f" LIMIT {query.limit}"
        if query.offset:
            sql += f" OFFSET {query.offset}"
    return sql


def and_predicates(predicates: Iterable[Predicate]) -> Predicate | None:
    terms = tuple(predicate for predicate in predicates if predicate is not None)
    if not terms:
        return None
    if len(terms) == 1:
        return terms[0]
    return BooleanExpr("AND", terms)


def _validate_expr(expr: ScalarExpr, visible: frozenset[str], *, allow_star: bool = False) -> None:
    if isinstance(expr, Star):
        if not allow_star:
            raise ASTValidationError("a bare star is only valid as an unaliased SELECT item")
        return
    if isinstance(expr, Abs):
        if not isinstance(expr.operand, (ColumnRef, BinaryExpr, Aggregate, BlankAsZero, RowAverage, DateSpan)):
            raise ASTValidationError("a size reads a column, a row expression, an aggregate or a span")
        _validate_expr(expr.operand, visible)
        return
    if isinstance(expr, Rounded):
        if not isinstance(expr.operand, (Aggregate, BinaryExpr, ScalarSubquery, Abs, ColumnRef, DateSpan)):
            raise ASTValidationError("a rounding reads a figure: an aggregate, arithmetic, a scalar subquery, a size, a column or a span between two days")
        if isinstance(expr.places, bool) or not isinstance(expr.places, int) or not -ROUND_PLACES_MOST <= expr.places <= ROUND_PLACES_MOST:
            raise ASTValidationError(f"a rounding keeps at most {ROUND_PLACES_MOST} decimal places, or a power of ten up to that one")
        _validate_expr(expr.operand, visible)
        return
    if isinstance(expr, BlankAsZero):
        if not isinstance(expr.operand, (ColumnRef, Aggregate)):     # a column's cell, or a group's figure of no row
            raise ASTValidationError("a blank counts as zero only for a column or an aggregate")
        _validate_expr(expr.operand, visible)
        return
    if isinstance(expr, RowAverage):
        columns = expr.operands
        if len(columns) < 2 or len(set(columns)) != len(columns) or not all(isinstance(column, ColumnRef) and column.type.numeric for column in columns) or len({column.table for column in columns}) != 1:
            raise ASTValidationError("a row's average reads two or more different number columns of one table")
        for column in columns:
            _validate_expr(column, visible)
        return
    if isinstance(expr, DatePart):
        if expr.part not in DATE_PARTS:
            raise ASTValidationError(f"unsupported date part: {expr.part}")
        if not isinstance(expr.operand, ColumnRef) or expr.operand.type != SQLType.DATE:
            raise ASTValidationError("a date part reads a date column")
        _validate_expr(expr.operand, visible)
        return
    if isinstance(expr, Lower):
        if not isinstance(expr.operand, ColumnRef):
            raise ASTValidationError("LOWER reads a column")
        _validate_expr(expr.operand, visible)
        return
    if isinstance(expr, DateSpan):
        between = expr.until is None and isinstance(expr.start, ColumnRef) and isinstance(expr.end, ColumnRef)
        if expr.unit not in (SECONDS_PER_UNIT if expr.until is None else DAYS_PER_UNIT):
            raise ASTValidationError(f"unsupported span unit: {expr.unit}")
        if expr.timed and expr.until is not None:
            raise ASTValidationError("a span to the second runs from one moment to another")
        if between:
            # a line's span from one of its date columns to another, until no other date ("the days from order date to
            # ship date", as a spreadsheet's =B2-A2): nothing where either day is missing
            if expr.start.type != SQLType.DATE or expr.end.type != SQLType.DATE or expr.start == expr.end:
                raise ASTValidationError("a line's span runs between two different date columns")
            _validate_expr(expr.start, visible)
            _validate_expr(expr.end, visible)
            return
        if isinstance(expr.start, ScalarSubquery) or isinstance(expr.end, ScalarSubquery) or expr.until is None:
            # a calculation's span: from one scalar query's day to another's, each a date, until no other
            for side in (expr.start, expr.end):
                if not isinstance(side, ScalarSubquery) or value_type(side) != SQLType.DATE:
                    raise ASTValidationError("a span between scalar subqueries reads the day of each")
                _validate_expr(side, visible)
            if expr.until is not None:
                raise ASTValidationError("a span between scalar subqueries runs until no date")
            return
        if not ISO_DAY.fullmatch(expr.until or ""):
            raise ASTValidationError("a span runs until an ISO date")
        for column in (expr.start, expr.end):
            if column is None:
                continue
            if not isinstance(column, ColumnRef) or column.type != SQLType.DATE:
                raise ASTValidationError("a span reads date columns")
            _validate_expr(column, visible)
        return
    if isinstance(expr, LongestRun):
        if not isinstance(expr.order, ColumnRef) or not expr.order.type.numeric:
            raise ASTValidationError("a longest run orders its rows by a number column")
        _validate_expr(expr.order, visible)
        _validate_predicate(expr.predicate, visible)
        if _predicate_has_aggregate(expr.predicate):
            raise ASTValidationError("a longest run keeps rows by their own cells")
        return
    if isinstance(expr, ScalarSubquery):
        _validate_query(expr.query, visible)
        if _output_arity(expr.query) != 1:
            raise ASTValidationError("scalar subqueries must project exactly one column")
        return
    if isinstance(expr, Aggregate):
        if expr.function not in AGGREGATES:
            raise ASTValidationError(f"unsupported aggregate: {expr.function}")
        if (expr.function in TWO_ARGUMENT_AGGREGATES) != (expr.second is not None):
            raise ASTValidationError("PERCENTILE and CORREL take a second argument, and no other aggregate does")
        if expr.where is not None:
            if _predicate_has_aggregate(expr.where) or _predicate_query_tables(expr.where):
                raise ASTValidationError("the rows a figure alone reads are kept by their own cells")
            _validate_predicate(expr.where, visible)
        if expr.function in TWO_ARGUMENT_AGGREGATES:
            if expr.distinct or not isinstance(expr.operand, ColumnRef) or not expr.operand.type.numeric:
                raise ASTValidationError(f"{expr.function} requires a numeric column")
            level = expr.second.value if isinstance(expr.second, Literal) else None
            if expr.function == "PERCENTILE" and (isinstance(level, bool) or not isinstance(level, (Real, Decimal)) or not 0 < level < 1):
                raise ASTValidationError("a percentile's level is a number above 0 and below 1")
            if expr.function == "CORREL" and (not isinstance(expr.second, ColumnRef) or not expr.second.type.numeric or expr.second == expr.operand):
                raise ASTValidationError("a correlation reads two different numeric columns")
            return
        # of a date column's years or months, the different ones counted (COUNT(DISTINCT its year)) and the latest or
        # the earliest (MAX, MIN); no other aggregate reads a date part
        period = isinstance(expr.operand, DatePart) and ((expr.function == "COUNT" and expr.distinct) or (expr.function in ("MIN", "MAX") and not expr.distinct))
        if period:
            _validate_expr(expr.operand, visible)
            return
        # of each line's span between two of its date columns, a number of days, the total, the average, the lowest, the
        # highest, the median and the standard deviation ("the average days from order date to ship date"); no other
        # aggregate reads a span
        if isinstance(expr.operand, DateSpan) and expr.function in SPAN_AGGREGATES and not expr.distinct:
            _validate_expr(expr.operand, visible)
            return
        if not isinstance(expr.operand, (ColumnRef, Star, BinaryExpr, Abs, RowAverage)):
            raise ASTValidationError("aggregate operands must be a column, star, or row expression")
        if isinstance(expr.operand, Star) and expr.function != "COUNT":
            raise ASTValidationError(f"{expr.function}(*) is not valid")
        if isinstance(expr.operand, Star) and expr.distinct:
            raise ASTValidationError("COUNT(DISTINCT *) is not valid")
        if (expr.function in {"SUM", "AVG", "MEDIAN", "STDEV"} and isinstance(expr.operand, ColumnRef)
                and not expr.operand.type.numeric):
            raise ASTValidationError(f"{expr.function} requires a numeric column")
        if isinstance(expr.operand, (BinaryExpr, Abs, RowAverage)):
            if _expr_has_aggregate(expr.operand):
                raise ASTValidationError("nested aggregates are not valid")
            _validate_expr(expr.operand, visible)               # e.g. SUM(amount * rate)
        return
    if isinstance(expr, BinaryExpr):
        if expr.operator not in ARITHMETIC_OPERATORS | VERDICT_OPERATORS:
            raise ASTValidationError(f"unsupported arithmetic operator: {expr.operator}")
        for side in (expr.left, expr.right):
            if not isinstance(side, (ColumnRef, Literal, Aggregate, BinaryExpr, ScalarSubquery, Abs, BlankAsZero, RowAverage, DatePart)):
                raise ASTValidationError(
                    "arithmetic operands must be a column, literal, aggregate, scalar subquery, part of a date, or "
                    "arithmetic expression"
                )
            _validate_expr(side, visible)
            side_type = expression_type(side)
            if expr.operator in ("=", "<>"):      # an equality verdict also compares texts ("is the oldest one male?")
                continue
            if (side_type == SQLType.UNKNOWN and isinstance(side, Literal)
                    and side.value is not None
                    and not (isinstance(side.value, (Real, Decimal)) and not isinstance(side.value, bool))):
                raise ASTValidationError("arithmetic literal operands must be numeric")
            if side_type != SQLType.UNKNOWN and not side_type.numeric:
                raise ASTValidationError("arithmetic operands must be numeric")
        return
    if isinstance(expr, Literal):
        value = expr.value
        if expr.type.numeric and value is not None and not (
            isinstance(value, (Real, Decimal)) and not isinstance(value, bool)
        ):
            raise ASTValidationError("numeric literals require a numeric value")
        if (expr.type == SQLType.BOOLEAN and value is not None
                and not isinstance(value, bool)
                and not (isinstance(value, int) and value in (0, 1))):
            raise ASTValidationError("boolean literals require true, false, 0, or 1")


def _validate_predicate(predicate: Predicate | None, visible: frozenset[str]) -> None:
    if predicate is None:
        return
    if isinstance(predicate, BooleanExpr):
        if predicate.operator not in {"AND", "OR", COUNTED} or len(predicate.terms) < 2:
            raise ASTValidationError("boolean expressions require AND/OR and at least two terms")
        if (predicate.held is not None) != (predicate.operator == COUNTED) or predicate.held is not None and not 0 <= predicate.held[0] <= predicate.held[1] <= len(predicate.terms):
            raise ASTValidationError("a count of the terms that hold runs from none to all of them")
        for term in predicate.terms:
            _validate_predicate(term, visible)
        return
    if isinstance(predicate, ExistsPredicate):
        _validate_query(predicate.query, visible)
        return
    if isinstance(predicate, InPredicate):
        _validate_expr(predicate.left, visible)
        if isinstance(predicate.source, tuple):
            if not predicate.source:
                raise ASTValidationError("IN lists cannot be empty")
            for expression in predicate.source:
                _validate_expr(expression, visible)
        else:
            _validate_query(predicate.source, visible)
            if _output_arity(predicate.source) != 1:
                raise ASTValidationError("IN subqueries must project exactly one column")
        return
    if predicate.operator not in COMPARISONS:
        raise ASTValidationError(f"unsupported comparison: {predicate.operator}")
    _validate_expr(predicate.left, visible)
    _validate_expr(predicate.right, visible)
    left_type, right_type = expression_type(predicate.left), expression_type(predicate.right)
    if predicate.operator in {">", "<", ">=", "<="}:
        comparable = ((left_type.numeric and right_type.numeric) or left_type == right_type
                      or SQLType.UNKNOWN in {left_type, right_type}
                      or {left_type, right_type} <= {SQLType.TEXT, SQLType.DATE})
        if not comparable:
            raise ASTValidationError(
                f"incompatible comparison types: {left_type.value} {predicate.operator} {right_type.value}"
            )


def _render_select(item: SelectItem, dialect: str = "standard") -> str:
    value = _render_expr(item.expression, dialect)
    return value if item.alias is None else f"{value} AS {_qident(item.alias)}"


# the most figures one call of the exact sum takes: SQLite before 3.47 allows a function 127 arguments
_ADDED_AT_ONCE = 100


def _added(expr: BinaryExpr, dialect: str) -> str:
    """A sum as calls of the exact sum, each of as many of its figures as one takes: a sum over the 47 columns of a
    survey's 9,000 lines called it 414,000 times, each time on the text of the sum so far, 4.5 seconds for one listed
    program and a minute for the question (DataBench 057_Spain, 2026-12-27)."""
    figures: list[ScalarExpr] = []
    while isinstance(expr, BinaryExpr) and expr.operator == "+":
        figures.append(expr.right)
        expr = expr.left
    return _added_at_once([_render_expr(figure, dialect) for figure in (expr, *reversed(figures))])


def _added_at_once(figures: list[str]) -> str:
    """Rendered figures as one sum, by as few calls of the exact sum as take them."""
    out = f"decimal_add({', '.join(figures[:_ADDED_AT_ONCE])})"
    for start in range(_ADDED_AT_ONCE, len(figures), _ADDED_AT_ONCE - 1):
        out = f"decimal_add({', '.join((out, *figures[start:start + _ADDED_AT_ONCE - 1]))})"
    return out


def row_average_sql(cells: list[str], exact: bool = False) -> str:
    """A row's rendered cells averaged (RowAverage): their sum, a blank 0 in it, over how many of them are filled, and
    nothing where none is. ``exact``: by the request database's decimal functions, which divide by nothing to nothing.
    Both renderers state it so."""
    filled = "(" + " + ".join(f"CASE WHEN {cell} IS NULL THEN 0 ELSE 1 END" for cell in cells) + ")"
    figures = [f"COALESCE({cell}, 0)" for cell in cells]
    return f"decimal_div({_added_at_once(figures)}, {filled})" if exact else f"(CAST(({' + '.join(figures)}) AS REAL) / NULLIF({filled}, 0))"


def _render_expr(expr: ScalarExpr, dialect: str = "standard") -> str:
    if isinstance(expr, ColumnRef):
        return f"{_qident(expr.table)}.{_qident(expr.name)}"
    if isinstance(expr, Star):
        return "*"
    if isinstance(expr, Literal):
        return _render_literal(expr)
    if isinstance(expr, Aggregate):
        distinct = "DISTINCT " if expr.distinct else ""
        function = expr.function
        if dialect == "sqlite_decimal" and value_type(expr.operand).numeric:
            function = {
                "SUM": "decimal_sum", "AVG": "decimal_avg",
                "MIN": "decimal_min", "MAX": "decimal_max",
                "MEDIAN": "decimal_median", "STDEV": "decimal_stdev",
                "PERCENTILE": "decimal_percentile", "CORREL": "decimal_correl",
            }.get(function, function)
        second = "" if expr.second is None else f", {_render_expr(expr.second, dialect)}"
        kept = "" if expr.where is None else f" FILTER (WHERE {_render_predicate(expr.where, dialect)})"
        return f"{function}({distinct}{_render_expr(expr.operand, dialect)}{second}){kept}"
    if isinstance(expr, BinaryExpr):
        if expr.operator in VERDICT_OPERATORS:
            left, right = _render_expr(expr.left, dialect), _render_expr(expr.right, dialect)
            if _numeric_comparison(expr.left, expr.right, dialect):
                return f"(decimal_cmp({left}, {right}) {expr.operator} 0)"
            return f"({left} {expr.operator} {right})"     # two names too: "is the top region also the one with the most loans"
        if dialect == "sqlite_decimal" and expr.operator == "+":
            return _added(expr, dialect)
        if dialect == "sqlite_decimal":
            function = {"-": "decimal_sub", "*": "decimal_mul", "/": "decimal_div"}[expr.operator]
            return f"{function}({_render_expr(expr.left, dialect)}, {_render_expr(expr.right, dialect)})"
        if expr.operator == "/":
            # SQLite and PostgreSQL perform integer division for integer operands.
            # The AST contract declares division REAL, so force portable real arithmetic. A
            # data-dependent zero denominator yields NULL instead of aborting the whole query.
            right = _render_expr(expr.right, dialect)
            if not (
                isinstance(expr.right, Literal)
                and isinstance(expr.right.value, (Real, Decimal))
                and not isinstance(expr.right.value, bool)
                and expr.right.value != 0
            ):
                right = f"NULLIF({right}, 0)"
            return f"(CAST({_render_expr(expr.left, dialect)} AS REAL) / {right})"
        return f"({_render_expr(expr.left, dialect)} {expr.operator} {_render_expr(expr.right, dialect)})"
    if isinstance(expr, ScalarSubquery):
        return f"({_render_query(expr.query, dialect)})"
    if isinstance(expr, DatePart):
        return date_part_sql(expr.part, _render_expr(expr.operand, dialect))
    if isinstance(expr, Lower):
        return f"LOWER({_render_expr(expr.operand, dialect)})"
    if isinstance(expr, Abs):
        function = "decimal_abs" if dialect == "sqlite_decimal" else "ABS"
        return f"{function}({_render_expr(expr.operand, dialect)})"
    if isinstance(expr, Rounded):
        if dialect == "sqlite_decimal":
            return f"decimal_round({_render_expr(expr.operand, dialect)}, {int(expr.places)})"
        if expr.places < 0:     # ROUND takes no place before the point: the tens, the hundreds are rounded as ones
            return f"(ROUND(({_render_expr(expr.operand, dialect)}) / {10 ** -expr.places}.0) * {10 ** -expr.places})"
        return f"ROUND({_render_expr(expr.operand, dialect)}, {int(expr.places)})"
    if isinstance(expr, BlankAsZero):
        return f"COALESCE({_render_expr(expr.operand, dialect)}, 0)"
    if isinstance(expr, RowAverage):
        return row_average_sql([_render_expr(cell, dialect) for cell in expr.operands], dialect == "sqlite_decimal")
    if isinstance(expr, DateSpan):
        if isinstance(expr.start, ScalarSubquery):     # each scalar query once, its day read by name
            ends = f'{_render_expr(expr.start, dialect)} AS "from_day", {_render_expr(expr.end, dialect)} AS "to_day"'
            return f'(SELECT {date_span_sql(_SPAN_FROM, _SPAN_TO, expr.unit, expr.until, expr.timed)} FROM (SELECT {ends}) AS "span")'
        return date_span_sql(_render_expr(expr.start, dialect),
                             None if expr.end is None else _render_expr(expr.end, dialect), expr.unit, expr.until, expr.timed)
    raise TypeError(f"unsupported expression: {type(expr).__name__}")


def _render_predicate(predicate: Predicate, dialect: str = "standard") -> str:
    if isinstance(predicate, BooleanExpr) and predicate.held is not None:
        return counted_sql([_render_predicate(term, dialect) for term in predicate.terms], predicate.held)
    if isinstance(predicate, BooleanExpr):
        return "(" + f" {predicate.operator} ".join(
            _render_predicate(term, dialect) for term in predicate.terms
        ) + ")"
    if isinstance(predicate, ExistsPredicate):
        prefix = "NOT " if predicate.negated else ""
        return f"{prefix}EXISTS ({_render_query(predicate.query, dialect)})"
    if isinstance(predicate, InPredicate):
        prefix = "NOT " if predicate.negated else ""
        if isinstance(predicate.source, tuple):
            if any(_numeric_comparison(predicate.left, expression, dialect) for expression in predicate.source):
                left = _render_expr(predicate.left, dialect)
                members = " OR ".join(f"decimal_cmp({left}, {_render_expr(expression, dialect)}) = 0"
                                      for expression in predicate.source)
                return f"{prefix}({members})"
            source = ", ".join(_render_expr(expression, dialect) for expression in predicate.source)
        else:
            source = _render_query(predicate.source, dialect)
        return f"{_render_expr(predicate.left, dialect)} {prefix}IN ({source})"
    return _render_comparison(predicate.left, predicate.operator, predicate.right, dialect)


def value_type(expr: ScalarExpr) -> SQLType:
    """The type ``expr``'s value has when it runs: ``expression_type``, with an untyped literal typed by its value
    (the readers write ``Literal(100)``) and a scalar subquery by the one column it projects. Rendering reads it;
    validation keeps ``expression_type``, so what a candidate may be does not change with it."""
    if isinstance(expr, Literal) and expr.type == SQLType.UNKNOWN:
        value = expr.value
        if isinstance(value, bool):
            return SQLType.BOOLEAN
        if isinstance(value, Integral):
            return SQLType.INTEGER
        if isinstance(value, (Real, Decimal)):
            return SQLType.REAL
        return SQLType.TEXT if isinstance(value, str) else SQLType.UNKNOWN
    if isinstance(expr, ScalarSubquery):
        query = expr.query
        while isinstance(query, SetQuery):
            query = query.left
        return value_type(query.select[0].expression) if len(query.select) == 1 else SQLType.UNKNOWN
    if isinstance(expr, Aggregate) and expr.function not in {"COUNT", "AVG", "MEDIAN", "STDEV"} | TWO_ARGUMENT_AGGREGATES:
        return value_type(expr.operand)
    if isinstance(expr, (Abs, BlankAsZero)):
        return value_type(expr.operand)
    if isinstance(expr, Rounded):
        return SQLType.REAL
    if isinstance(expr, BinaryExpr) and expr.operator in VERDICT_OPERATORS:
        return SQLType.INTEGER
    if isinstance(expr, BinaryExpr) and expr.operator != "/":
        return (SQLType.REAL if SQLType.REAL in (value_type(expr.left), value_type(expr.right))
                else SQLType.INTEGER)
    return expression_type(expr)


def _decimal_text(expr: ScalarExpr) -> bool:
    """Whether ``expr`` reads as decimal text in the ``sqlite_decimal`` dialect: a REAL column (stored as canonical
    text, engine/prepared.py), the decimal functions' results (arithmetic, SUM/AVG/MIN/MAX of numbers) and a scalar
    subquery projecting one of them. SQLite orders any text above any number, so such a value compares with a
    number only through ``decimal_cmp``; a REAL column alone would compare by its ``decimal`` collation, but an
    aggregate's or a calculation's value has none."""
    if isinstance(expr, ColumnRef):
        return expr.type == SQLType.REAL
    if isinstance(expr, Aggregate):
        return expr.function != "COUNT" and value_type(expr.operand).numeric
    if isinstance(expr, (BinaryExpr, Abs, BlankAsZero, RowAverage, Rounded)):
        return True
    if isinstance(expr, ScalarSubquery):
        query = expr.query
        while isinstance(query, SetQuery):
            query = query.left
        return len(query.select) == 1 and _decimal_text(query.select[0].expression)
    return False


def _numeric_comparison(left: ScalarExpr, right: ScalarExpr, dialect: str) -> bool:
    """Whether the ``sqlite_decimal`` dialect compares ``left`` and ``right`` through ``decimal_cmp``: both are
    numbers and one of them reads as decimal text. Integers and literals compare exactly as themselves."""
    return (dialect == "sqlite_decimal" and value_type(left).numeric and value_type(right).numeric
            and (_decimal_text(left) or _decimal_text(right)))


def _worked_out(expr: ScalarExpr, worked: frozenset[str]) -> bool:
    """Whether an expression's number is worked out in fractions, where floats go wrong in their last digits: a total,
    average or product of numbers with decimals. A stored number, and one written in a question, read as the same float;
    whole numbers add up, and one divides another, to the float nearest the true figure. worked: the columns of a
    subquery that hold such a number."""
    if isinstance(expr, ColumnRef):
        return expr.name in worked
    if isinstance(expr, Aggregate):
        if expr.function in {"COUNT", "MIN", "MAX"}:
            return expr.function != "COUNT" and _worked_out(expr.operand, worked)
        return expr.function in {"STDEV"} | TWO_ARGUMENT_AGGREGATES or value_type(expr.operand) == SQLType.REAL or _worked_out(expr.operand, worked)
    if isinstance(expr, BinaryExpr):
        if expr.operator in VERDICT_OPERATORS:
            return False
        whole = value_type(expr.left) == value_type(expr.right) == SQLType.INTEGER
        return not whole or _worked_out(expr.left, worked) or _worked_out(expr.right, worked)
    if isinstance(expr, (Abs, BlankAsZero)):
        return _worked_out(expr.operand, worked)
    if isinstance(expr, RowAverage):
        return any(value_type(column) == SQLType.REAL or _worked_out(column, worked) for column in expr.operands)
    if isinstance(expr, ScalarSubquery):
        query = expr.query
        while isinstance(query, SetQuery):
            query = query.left
        return len(query.select) == 1 and _worked_out(query.select[0].expression, worked)
    return False


def _nodes(node: Any) -> Iterable[Any]:
    """Every AST node under ``node``, itself first, subqueries included."""
    if is_dataclass(node):
        yield node
        for field in fields(node):
            yield from _nodes(getattr(node, field.name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from _nodes(item)


def weighs_a_figure(query: Query) -> bool:
    """Whether a query keeps, judges or orders by a number it works out in fractions (_worked_out). On floats three times
    a cost of 9.99 is more than a price of 29.97, and 0.1 and 0.2 come to more than 0.3: such a query is right in the
    ``sqlite_decimal`` dialect alone."""
    nodes = list(_nodes(query))
    worked: frozenset[str] = frozenset()
    while True:     # a column of a subquery over a subquery's column
        named = frozenset(node.alias for node in nodes if isinstance(node, SelectItem) and node.alias and _worked_out(node.expression, worked))
        if named == worked:
            break
        worked = named
    return any(_worked_out(side, worked) for node in nodes
               for side in ((node.left, node.right) if isinstance(node, Comparison) or isinstance(node, BinaryExpr) and node.operator in VERDICT_OPERATORS
                            else (node.expression,) if isinstance(node, OrderTerm) else (node.left,) if isinstance(node, InPredicate) else ()))


def output_types(query: Query) -> tuple[SQLType, ...]:
    """The type of each column a query returns."""
    while isinstance(query, SetQuery):
        query = query.left
    return tuple(value_type(item.expression) for item in query.select)


def _render_comparison(left: ScalarExpr, operator: str, right: ScalarExpr, dialect: str) -> str:
    rendered_left = _render_expr(left, dialect)
    rendered_right = _render_expr(right, dialect)
    if operator in {"=", "!=", "<>", ">", "<", ">=", "<="} and _numeric_comparison(left, right, dialect):
        return f"decimal_cmp({rendered_left}, {rendered_right}) {operator} 0"
    escape = like_escape_sql(right.value) if operator in {"LIKE", "NOT LIKE"} and isinstance(right, Literal) else ""
    return f"{rendered_left} {operator} {rendered_right}{escape}"


def _render_order_expr(expression: ScalarExpr, dialect: str) -> str:
    rendered = _render_expr(expression, dialect)
    if dialect == "sqlite_decimal" and value_type(expression).numeric:
        return f"{rendered} COLLATE decimal"
    return rendered


def _render_literal(literal: Literal) -> str:
    value = literal.value
    if value is None:
        return "NULL"
    if literal.type == SQLType.BOOLEAN or isinstance(value, bool):
        return "1" if bool(value) else "0"
    if isinstance(value, (Real, Decimal)) and not isinstance(value, bool):
        if isinstance(value, Decimal):
            finite = value.is_finite()
        else:
            finite = math.isfinite(float(value))
        if not finite:
            raise ASTValidationError("non-finite numeric literal")
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _qident(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _output_arity(query: Query) -> int:
    if isinstance(query, SetQuery):
        return _output_arity(query.left)
    return len(query.select)


def _has_star_projection(query: Query) -> bool:
    if isinstance(query, SetQuery):
        return _has_star_projection(query.left) or _has_star_projection(query.right)
    return any(isinstance(item.expression, Star) for item in query.select)


def _expr_has_aggregate(expression: ScalarExpr) -> bool:
    if isinstance(expression, BinaryExpr):
        return _expr_has_aggregate(expression.left) or _expr_has_aggregate(expression.right)
    if isinstance(expression, (Abs, BlankAsZero, Rounded)):
        return _expr_has_aggregate(expression.operand)
    return isinstance(expression, Aggregate)


def _predicate_has_aggregate(predicate: Predicate | None) -> bool:
    if predicate is None:
        return False
    if isinstance(predicate, BooleanExpr):
        return any(_predicate_has_aggregate(term) for term in predicate.terms)
    if isinstance(predicate, ExistsPredicate):
        return False
    if isinstance(predicate, InPredicate):
        return _expr_has_aggregate(predicate.left)
    return _expr_has_aggregate(predicate.left) or _expr_has_aggregate(predicate.right)


def _expr_tables(expr: ScalarExpr) -> set[str]:
    if isinstance(expr, ColumnRef):
        return {expr.table}
    if isinstance(expr, LongestRun):
        return {expr.order.table} | _predicate_tables(expr.predicate)
    if isinstance(expr, Aggregate):     # a correlation's two columns, and those that keep the rows a figure alone reads
        second = {expr.second.table} if isinstance(expr.second, ColumnRef) else set()
        return _expr_tables(expr.operand) | second | _predicate_tables(expr.where)
    if isinstance(expr, (DatePart, Lower, Abs, BlankAsZero, Rounded)):
        return _expr_tables(expr.operand)
    if isinstance(expr, RowAverage):
        return {column.table for column in expr.operands}
    if isinstance(expr, BinaryExpr):
        return _expr_tables(expr.left) | _expr_tables(expr.right)
    if isinstance(expr, DateSpan):
        return {column.table for column in (expr.start, expr.end) if isinstance(column, ColumnRef)}
    return set()


def _predicate_tables(predicate: Predicate | None) -> set[str]:
    if predicate is None:
        return set()
    if isinstance(predicate, BooleanExpr):
        out: set[str] = set()
        for term in predicate.terms:
            out.update(_predicate_tables(term))
        return out
    if isinstance(predicate, ExistsPredicate):
        return set()
    if isinstance(predicate, InPredicate):
        out = _expr_tables(predicate.left)
        if isinstance(predicate.source, tuple):
            for expression in predicate.source:
                out.update(_expr_tables(expression))
        return out
    return _expr_tables(predicate.left) | _expr_tables(predicate.right)


def _expr_query_tables(expr: ScalarExpr) -> set[str]:
    if isinstance(expr, ScalarSubquery):
        return set(expr.query.referenced_tables())
    if isinstance(expr, LongestRun):
        return _predicate_query_tables(expr.predicate)
    return set()


def _predicate_query_tables(predicate: Predicate | None) -> set[str]:
    if predicate is None:
        return set()
    if isinstance(predicate, BooleanExpr):
        out: set[str] = set()
        for term in predicate.terms:
            out.update(_predicate_query_tables(term))
        return out
    if isinstance(predicate, ExistsPredicate):
        return set(predicate.query.referenced_tables())
    if isinstance(predicate, InPredicate) and not isinstance(predicate.source, tuple):
        return set(predicate.source.referenced_tables())
    if isinstance(predicate, Comparison):
        return _expr_query_tables(predicate.left) | _expr_query_tables(predicate.right)
    return set()
