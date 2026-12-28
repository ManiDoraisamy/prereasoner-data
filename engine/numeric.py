"""Exact numeric parsing, SQLite execution helpers, and wire normalization.

PostgreSQL has an exact ``NUMERIC`` type. SQLite does not: values with a decimal
point are normally coerced to binary ``REAL`` during arithmetic. The typed AST
therefore has a SQLite decimal dialect whose functions are registered here.
Fractional results that cannot be represented exactly as a JSON float cross the
wire as canonical decimal strings; integral results remain JSON integers.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Context, Decimal, DivisionByZero, InvalidOperation, localcontext
from functools import lru_cache
import math
import re
import sqlite3
import statistics
import json
from typing import Any, Iterable


MAX_INTEGER_DIGITS = 38
MAX_DECIMAL_SCALE = 20
DECIMAL_PRECISION = 128
DIVISION_SCALE = 20
MIN_STORAGE_INTEGER = -(2**63)
MAX_STORAGE_INTEGER = 2**63 - 1
MAX_JSON_SAFE_INTEGER = 2**53 - 1
# A comma inside a number groups its digits: in threes ("1,234,567"), or in pairs above the last three as
# Indian lakhs and crores are written ("12,34,567"); a group never starts with 0. Any other comma is not
# grouping: "1,50" and "1.234,56" use it as the decimal point, and dropping every comma read them as 150
# and 1.23456 (release review, 2026-10-07). Such a value is not a number until its format is known.
GROUPED_DIGITS = r"[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d?(?:,\d{2})+,\d{3}"
# A plain decimal as a question or a cell writes it: a minus sign, digits (grouped or not), a fraction.
NUMBER_TEXT = re.compile(rf"^-?(?:\d+|{GROUPED_DIGITS})(?:\.\d+)?$")
_GROUPED_NUMBER = re.compile(rf"[+-]?(?:{GROUPED_DIGITS})(?:\.\d*)?")
# A number as one word of a question or a cell: digits, grouped or not, and a decimal fraction, not inside
# a longer word or number ("1,000" and "2.5"; not the "1" of "1st" or of "1.2.3"). The word splitters of
# questions, cells and the completeness check (sql_expansion.words, sql_schema.normalize_value,
# query_contract.lexical_words) keep it whole: "over 1,000" and "over 2.5" were read as 1 then 000 and 2
# then 5, and no query was found (release review, revision 2, 2026-10-07).
NUMBER_WORD = rf"(?<![\w.,])(?:{GROUPED_DIGITS}|\d+)(?:\.\d+)?(?!\w|[.,]\d)"


def wire_document(value: Any) -> Any:
    """Keep integer digits exact in browser HTTP, live traces and saved snapshots."""
    if type(value) is int and abs(value) > MAX_JSON_SAFE_INTEGER:
        return str(value)
    if isinstance(value, Decimal):
        return wire_document(wire_decimal(value))
    if isinstance(value, dict):
        return {key: wire_document(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [wire_document(item) for item in value]
    return value


def json_dumps(value: Any, **kwargs) -> str:
    return json.dumps(wire_document(value), **kwargs)


def has_integer_padding(value: Any) -> bool:
    """Whether numeric conversion would discard a zero-padded source code."""
    return isinstance(value, str) and re.fullmatch(r"[+-]?0[0-9]+", value.strip()) is not None


def stored_as_numbers(values: Iterable[Any]) -> bool:
    """Whether a column is stored as numbers: it has a filled cell and every filled one is a number (a blank
    is None or whitespace). Any other column is stored as text, cell by cell as str(value). The planner's
    schema (TableQuery._schema) stores columns this way, and join keys (relations.join_keys) are read by it."""
    filled = [value for value in values if value is not None and str(value).strip() != ""]
    if not filled:
        return False
    for value in filled:
        if has_integer_padding(value):
            return False
        try:
            parse_decimal(value)
        except (TypeError, ValueError):
            return False
    return True


def observed_numeric_affinity(values: Iterable[Any]) -> str:
    """Choose storage from every observed value, with exact decimal promotion at integer bounds.

    A large numeric identifier must not crash unrelated queries. PostgreSQL BIGINT and SQLite
    INTEGER share these bounds; larger finite values use the existing exact NUMERIC/text dialect.
    Invalid/out-of-contract cells remain text, preserving them instead of casting them to NULL.
    """
    fractional = False
    for value in values:
        if has_integer_padding(value):
            return "TEXT"
        try:
            number = parse_decimal(value)
        except (TypeError, ValueError):
            return "TEXT"
        if ("." in str(value) or number != number.to_integral_value()
                or not MIN_STORAGE_INTEGER <= number <= MAX_STORAGE_INTEGER):
            fractional = True
    return "REAL" if fractional else "INTEGER"


def parse_decimal(value: Any, *, enforce_input_bounds: bool = True) -> Decimal:
    """Parse a finite numeric value without introducing binary-float error.

    Uploaded operands are bounded to the PostgreSQL column contract. Exact
    calculation results may legitimately grow wider, so result-normalization
    callers explicitly disable that input check.
    """
    if isinstance(value, bool):
        raise ValueError("booleans are not numeric values")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("numeric values must be finite")
        result = Decimal(str(value))
    else:
        text = str(value).strip()
        if text.startswith("$"):
            text = text[1:].strip()
        if text.endswith("%"):
            text = text[:-1].strip()
        if "," in text:
            if not _GROUPED_NUMBER.fullmatch(text):
                raise ValueError(f"invalid numeric value: {value!r} (its comma does not group digits)")
            text = text.replace(",", "")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"invalid numeric value: {value!r}") from exc
    if not result.is_finite():
        raise ValueError("numeric values must be finite")
    if enforce_input_bounds:
        _validate_input_bounds(result)
    return result


def _validate_input_bounds(value: Decimal) -> None:
    _sign, digits, exponent = value.as_tuple()
    scale = max(-exponent, 0)
    integer_digits = max(len(digits) + exponent, 0)
    if scale > MAX_DECIMAL_SCALE or integer_digits > MAX_INTEGER_DIGITS:
        raise ValueError(
            f"numeric values support at most {MAX_INTEGER_DIGITS} integer digits and "
            f"{MAX_DECIMAL_SCALE} fractional digits"
        )


def canonical_decimal(value: Decimal) -> str:
    """Return a stable non-exponent decimal representation."""
    if not value:
        return "0"
    text = str(value)     # the same digits, and quicker, where it writes no exponent
    if "E" in text:
        text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


class DecimalText(str):
    """An exact number as an answer prints it (its canonical decimal text) that keeps the number: every rule that reads
    an answer's cells as text reads it as before (a group's spelling, the sheet's own writing of a figure, a verdict),
    and the wire carries it as the number it is (``wire_value``). The own-data path printed its figures as text and
    the wire carried them as strings, "180" where the world routes answered 180 (owner, 2026-12-09: numbers come back
    as numbers)."""

    __slots__ = ("decimal",)

    def __new__(cls, value: Decimal):
        text = super().__new__(cls, canonical_decimal(value))
        text.decimal = value
        return text


def coerce_numeric(value: Any, affinity: str) -> int | Decimal | None:
    if value is None:
        return None
    try:
        numeric = parse_decimal(value)
    except ValueError:
        return None
    if affinity == "INTEGER":
        if numeric != numeric.to_integral_value():
            return None
        return int(numeric)
    return numeric


def sqlite_numeric(value: Any, affinity: str) -> int | str | None:
    """Use integer storage or canonical text so SQLite never rounds on insert."""
    value = coerce_numeric(value, affinity)
    if value is None or isinstance(value, int):
        return value
    return canonical_decimal(value)


def wire_decimal(value: Decimal) -> int | float | str:
    """Return an exact JSON-safe scalar, preferring ordinary JSON numbers."""
    if value == value.to_integral_value():
        return int(value)
    as_float = float(value)
    if math.isfinite(as_float) and Decimal.from_float(as_float) == value:
        return as_float
    return canonical_decimal(value)


def wire_value(value: Any) -> Any:
    if isinstance(value, DecimalText):
        return wire_decimal(value.decimal)
    return wire_decimal(value) if isinstance(value, Decimal) else value


def wire_rows(rows: Iterable[Iterable[Any]]) -> list[list[Any]]:
    return [["" if value is None else wire_value(value) for value in row] for row in rows]


# The one context every line's sum, difference, product and quotient is made in: entering a context of its own for each
# cost more than the sum. Its flags are never read.
_EXACT = Context(prec=DECIMAL_PRECISION)
_DIVISION_UNIT = Decimal(1).scaleb(-DIVISION_SCALE)


def decimal_divide(left: Decimal, right: Decimal) -> Decimal:
    """The one exact division: the quotient rounded half up to DIVISION_SCALE places. SQLite's
    decimal_div and decimal_avg and the Python emitter's DIVIDE and AVG all divide here. SQLite rounded
    half to even and left an average unrounded, so the two backends differed in the last place:
    1 / 2097152 was ...0312 in one and ...0313 in the other (release review, 2026-10-07)."""
    return _EXACT.divide(left, right).quantize(_DIVISION_UNIT, rounding=ROUND_HALF_UP, context=_EXACT)


def decimal_round(value: Decimal, places: int) -> Decimal:
    """The one rounding of a figure to a stated number of decimal places, halves away from zero as a person rounds a
    price or a rate. SQLite's decimal_round and the Python emitter's ROUND both round here."""
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        return value.quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_HALF_UP)


def decimal_median(values: Iterable[Decimal]) -> Decimal | None:
    """The middle of ``values`` in their order; of an even count, the mean of the two middle ones (decimal_divide);
    None of none. SQLite's decimal_median and the Python emitter's MEDIAN both take it here."""
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        return decimal_divide(ordered[middle - 1] + ordered[middle], Decimal(2))


def decimal_deviation(values: Iterable[Decimal]) -> Decimal | None:
    """The sample standard deviation of ``values``, as a spreadsheet's STDEV gives it: the square root of their squared
    distances from their mean, summed and divided by one less than their count; None of fewer than two. The variance is
    one exact division of whole sums; its root is taken at DECIMAL_PRECISION digits and rounded half up at the division
    scale, so SQLite's decimal_stdev and the Python emitter's STDEV say the same."""
    held = list(values)
    count = len(held)
    if count < 2:
        return None
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        total = sum(held, Decimal(0))
        squares = sum((value * value for value in held), Decimal(0))
        variance = max(Decimal(0), (count * squares - total * total) / (count * (count - 1)))
        return variance.sqrt().quantize(Decimal(1).scaleb(-DIVISION_SCALE), rounding=ROUND_HALF_UP)


def hundredth(number: float) -> float:
    """A hundredth of a number as its decimals have it: 4.56% is 0.0456. Binary division says 0.045599999999999995, of
    more than a quarter of the percents of two decimals, and the derivation sheet showed the cell "4.56%" so (made-up
    sheets, 2026-12-25). The cells and the question's own numbers are read by this one rule, so a bound of 0.7% keeps the
    cells that say 0.7%, and the 0.007 of another column."""
    return float(Decimal(repr(float(number))).scaleb(-2)) if math.isfinite(number) else number


def decimal_percentile(values: Iterable[Decimal], level: Decimal) -> Decimal | None:
    """The number that stands ``level`` (a fraction from 0 to 1) of the way through ``values`` in their order, as a
    spreadsheet's PERCENTILE gives it: the one at position level x (count - 1), counted from 0, and where the position
    falls between two of them, the lower one and that fraction of the step up to the higher (rounded half up at the
    division scale); None of none, or of a level outside 0 to 1. The position and the step are exact. SQLite's
    decimal_percentile and percentile and the Python emitter's PERCENTILE all take it here."""
    ordered = sorted(values)
    if not ordered or not 0 <= level <= 1:
        return None
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        position = level * (len(ordered) - 1)
        below = int(position)
        if position == below:
            return ordered[below]
        between = ordered[below] + (ordered[below + 1] - ordered[below]) * (position - below)
        return between.quantize(Decimal(1).scaleb(-DIVISION_SCALE), rounding=ROUND_HALF_UP)


def decimal_correlation(pairs: Iterable[tuple[Decimal, Decimal]]) -> Decimal | None:
    """Pearson's correlation of the two numbers of each of ``pairs``, as a spreadsheet's CORREL gives it: how closely
    the one rises and falls with the other, from -1 to 1; None of fewer than two pairs, and None where either side's
    numbers are all one number (it has no spread to compare). Each side's spread and what the two share are whole
    sums; the root of the spreads' product is taken at DECIMAL_PRECISION digits and the quotient rounded half up at the
    division scale, as decimal_deviation takes its root, so SQLite's decimal_correl and correl and the Python
    emitter's CORREL say the same."""
    held = list(pairs)
    count = len(held)
    if count < 2:
        return None
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        left = sum((first for first, _second in held), Decimal(0))
        right = sum((second for _first, second in held), Decimal(0))
        left_spread = count * sum((first * first for first, _second in held), Decimal(0)) - left * left
        right_spread = count * sum((second * second for _first, second in held), Decimal(0)) - right * right
        if left_spread <= 0 or right_spread <= 0:
            return None
        shared = count * sum((first * second for first, second in held), Decimal(0)) - left * right
        return (shared / (left_spread * right_spread).sqrt()).quantize(Decimal(1).scaleb(-DIVISION_SCALE), rounding=ROUND_HALF_UP)


@lru_cache(maxsize=1 << 16)
def _number_of(text: str) -> Decimal | None:
    """The number a text is, kept: putting 16,000 of a query's exact sums in order reads each of them some thirty times."""
    try:
        return parse_decimal(text, enforce_input_bounds=False)
    except ValueError:
        return None


def _decimal_arg(value: Any) -> Decimal | None:
    if value is None:
        return None
    kind = type(value)
    if kind is str:
        return _number_of(value)
    if kind is float:
        return Decimal(repr(value)) if math.isfinite(value) else None
    if kind is int:
        return Decimal(value)
    try:
        return parse_decimal(value, enforce_input_bounds=False)
    except ValueError:
        return None




def _own_number(value: Any) -> Decimal | None:
    """One of SQLite's own numbers as the exact decimal it prints as; None of anything else (a text, a blank)."""
    return _decimal_arg(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _binary(operator: str, left: Any, right: Any) -> str | None:
    a, b = _decimal_arg(left), _decimal_arg(right)
    if a is None or b is None:
        return None
    try:
        if operator == "/":
            result = decimal_divide(a, b)
        else:
            result = _EXACT.subtract(a, b) if operator == "-" else _EXACT.multiply(a, b)
    except (DivisionByZero, InvalidOperation, ZeroDivisionError):
        return None
    return canonical_decimal(result)


_WHOLE_FLOAT = 2.0 ** 53     # below it a float without decimals is the whole number it prints as


def _added(*values: Any) -> str | None:
    """The exact sum of a line's figures, none where one of them is none: one after the other, as _binary adds two. Whole
    figures are added as whole numbers: a line of 43 counts took 40 microseconds as decimals, and one question over the
    20,000 lines of DataBench's 057_Spain ran 117 such candidates (2026-12-28)."""
    whole = 0
    for value in values:
        if type(value) is not int and not (type(value) is float and -_WHOLE_FLOAT < value < _WHOLE_FLOAT and value.is_integer()):
            break
        whole += int(value)
    else:
        return str(whole)
    numbers = [_decimal_arg(value) for value in values]
    if any(number is None for number in numbers):
        return None
    try:
        total = numbers[0]
        for number in numbers[1:]:
            total = _EXACT.add(total, number)
        return canonical_decimal(total)
    except InvalidOperation:
        return None


def _absolute(value: Any) -> str | None:
    number = _decimal_arg(value)
    return None if number is None else canonical_decimal(abs(number))


def _rounded(value: Any, places: Any) -> str | None:
    number = _decimal_arg(value)
    return None if number is None or places is None else canonical_decimal(decimal_round(number, int(places)))


def _compare(left: Any, right: Any) -> int | None:
    a, b = _decimal_arg(left), _decimal_arg(right)
    if a is None or b is None:
        return None
    return (a > b) - (a < b)


class _DecimalAggregate:
    mode = "sum"

    def __init__(self) -> None:
        self.values: list[Decimal] = []

    def step(self, value: Any) -> None:
        parsed = _decimal_arg(value)
        if parsed is not None:
            self.values.append(parsed)

    def finalize(self) -> str | None:
        if not self.values:
            return None
        with localcontext() as context:
            context.prec = DECIMAL_PRECISION
            if self.mode == "sum":
                result = sum(self.values, Decimal(0))
            elif self.mode == "avg":
                result = decimal_divide(sum(self.values, Decimal(0)), Decimal(len(self.values)))
            elif self.mode == "min":
                result = min(self.values)
            elif self.mode == "median":
                result = decimal_median(self.values)
            elif self.mode == "stdev":
                result = decimal_deviation(self.values)
            else:
                result = max(self.values)
        return None if result is None else canonical_decimal(result)


class _DecimalAverage(_DecimalAggregate):
    mode = "avg"


class _DecimalMinimum(_DecimalAggregate):
    mode = "min"


class _DecimalMaximum(_DecimalAggregate):
    mode = "max"


class _DecimalMedian(_DecimalAggregate):
    mode = "median"


class _DecimalDeviation(_DecimalAggregate):
    mode = "stdev"


class _Median:
    """MEDIAN over SQLite's own numbers, the dialect the program path's candidates run in (engine/program/execute.py):
    the middle value, the mean of the two middle ones of an even count; a value that is no number is skipped."""

    def __init__(self) -> None:
        self.values: list[float] = []

    def step(self, value: Any) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self.values.append(float(value))

    def finalize(self) -> float | None:
        return statistics.median(self.values) if self.values else None


class _Deviation(_Median):
    """STDEV over SQLite's own numbers: the sample standard deviation, None of fewer than two."""

    def finalize(self) -> float | None:
        return statistics.stdev(self.values) if len(self.values) > 1 else None


class _DecimalPercentile:
    """decimal_percentile(value, level): decimal_percentile of the values that read as numbers, at the level its first
    line states (a query states one), as canonical decimal text."""
    number = staticmethod(_decimal_arg)
    written = staticmethod(canonical_decimal)

    def __init__(self) -> None:
        self.values: list[Decimal] = []
        self.level: Decimal | None = None

    def step(self, value: Any, level: Any) -> None:
        number = self.number(value)
        if number is not None:
            self.values.append(number)
        if self.level is None:
            self.level = _decimal_arg(level)

    def finalize(self) -> Any:
        result = None if self.level is None else decimal_percentile(self.values, self.level)
        return None if result is None else self.written(result)


class _Percentile(_DecimalPercentile):
    """PERCENTILE(value, level) over SQLite's own numbers, the dialect the program path's candidates run in
    (engine/program/execute.py): the same decimal_percentile of them, as a float, so a candidate's figure is the served
    one's; a value that is no number is skipped."""
    number = staticmethod(_own_number)
    written = staticmethod(float)


class _DecimalCorrelation:
    """decimal_correl(first, second): decimal_correlation of the lines where both values read as numbers, as canonical
    decimal text."""
    number = staticmethod(_decimal_arg)
    written = staticmethod(canonical_decimal)

    def __init__(self) -> None:
        self.pairs: list[tuple[Decimal, Decimal]] = []

    def step(self, first: Any, second: Any) -> None:
        pair = (self.number(first), self.number(second))
        if pair[0] is not None and pair[1] is not None:
            self.pairs.append(pair)

    def finalize(self) -> Any:
        result = decimal_correlation(self.pairs)
        return None if result is None else self.written(result)


class _Correlation(_DecimalCorrelation):
    """CORREL(first, second) over SQLite's own numbers: the same decimal_correlation of the lines where both are
    numbers, as a float."""
    number = staticmethod(_own_number)
    written = staticmethod(float)


def register_sqlite_decimal(connection: sqlite3.Connection) -> None:
    connection.create_function("decimal_add", -1, _added, deterministic=True)
    connection.create_function("decimal_sub", 2, lambda a, b: _binary("-", a, b), deterministic=True)
    connection.create_function("decimal_mul", 2, lambda a, b: _binary("*", a, b), deterministic=True)
    connection.create_function("decimal_div", 2, lambda a, b: _binary("/", a, b), deterministic=True)
    connection.create_function("decimal_abs", 1, _absolute, deterministic=True)
    connection.create_function("decimal_round", 2, _rounded, deterministic=True)
    connection.create_function("decimal_cmp", 2, _compare, deterministic=True)
    connection.create_aggregate("decimal_sum", 1, _DecimalAggregate)
    connection.create_aggregate("decimal_avg", 1, _DecimalAverage)
    connection.create_aggregate("decimal_min", 1, _DecimalMinimum)
    connection.create_aggregate("decimal_max", 1, _DecimalMaximum)
    connection.create_aggregate("decimal_median", 1, _DecimalMedian)
    connection.create_aggregate("decimal_stdev", 1, _DecimalDeviation)
    connection.create_aggregate("median", 1, _Median)
    connection.create_aggregate("stdev", 1, _Deviation)
    connection.create_aggregate("decimal_percentile", 2, _DecimalPercentile)
    connection.create_aggregate("decimal_correl", 2, _DecimalCorrelation)
    connection.create_aggregate("percentile", 2, _Percentile)
    connection.create_aggregate("correl", 2, _Correlation)

    def collate(left: str, right: str) -> int:
        if left == right:
            return 0
        a, b = _number_of(left), _number_of(right)
        if a is None or b is None:
            return (left > right) - (left < right)
        return -1 if a < b else int(a > b)

    connection.create_collation("decimal", collate)
