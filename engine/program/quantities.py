"""Units of measure: the closed list a question's unit and a column's unit are read from, and what a figure in one is worth in another.

"How many trips took more than an hour" over a column of minutes keeps the lines above 60, and "the average distance in
kilometres" over a column of miles is its average times 1.609344. Which unit the question writes and which unit a column's
numbers count in are the units call's to read (engine/program/closed.py units_record, held_units_record): its options are the
units below, so a question or a header in any language reads as one of them and no word of either is looked up here. Every
size is exact, by the unit's definition; a month counts 30 days and a year 365, except that a year is 12 months ("a stay of at
least a month" keeps the 30 nights a month's stay is listed as), and a kilobyte is 1,000 bytes. Between two dates a month and a
year are the calendar's own on average, as every span of the engine counts them (engine/sql_ast.py SECONDS_PER_UNIT).
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from engine.program.semantics import exact, number_words
from engine.sql_ast import SECONDS_PER_UNIT

TIME, LENGTH, WEIGHT, AREA, VOLUME, SPEED, TEMPERATURE, DATA = "time", "length", "weight", "area", "volume", "speed", "temperature", "data"
# What a number of each kind states, as the units call's questions name it: "Does each number state a length of time".
KINDS_SAID = {TIME: "a length of time", LENGTH: "a length", WEIGHT: "a weight", AREA: "an area", VOLUME: "a volume", SPEED: "a speed", TEMPERATURE: "a temperature",
              DATA: "an amount of computer data"}


@dataclass(frozen=True, slots=True)
class Unit:
    """One unit: ``name`` as a line words several of it, ``one`` as it words one, what kind of figure it counts, its
    ``size`` in its kind's base unit, and ``zero``, where the base unit's 0 stands on its scale (32 for Fahrenheit).
    ``offered``: its option's text, where that says more than its name."""
    name: str
    one: str
    kind: str
    size: Fraction
    zero: Fraction = Fraction(0)
    offered: str = ""


def _unit(name: str, one: str, kind: str, size: str, zero: str = "0", offered: str = "") -> Unit:
    return Unit(name, one, kind, Fraction(size), Fraction(zero), offered or name)


# Each option of the units questions, and its unit.
OPTIONS: dict[str, Unit] = {
    "ut0": _unit("seconds", "second", TIME, "1"), "ut1": _unit("minutes", "minute", TIME, "60"), "ut2": _unit("hours", "hour", TIME, "3600"),
    "ut3": _unit("days", "day", TIME, "86400", offered="days (or nights)"), "ut4": _unit("weeks", "week", TIME, "604800"),
    "ut5": _unit("months", "month", TIME, "2592000"), "ut6": _unit("years", "year", TIME, "31536000"), "ut7": _unit("milliseconds", "millisecond", TIME, "1/1000"),
    "ul0": _unit("millimetres", "millimetre", LENGTH, "1/1000"), "ul1": _unit("centimetres", "centimetre", LENGTH, "1/100"), "ul2": _unit("metres", "metre", LENGTH, "1"),
    "ul3": _unit("kilometres", "kilometre", LENGTH, "1000"), "ul4": _unit("inches", "inch", LENGTH, "0.0254"), "ul5": _unit("feet", "foot", LENGTH, "0.3048"),
    "ul6": _unit("yards", "yard", LENGTH, "0.9144"), "ul7": _unit("miles", "mile", LENGTH, "1609.344"),
    "um0": _unit("milligrams", "milligram", WEIGHT, "1/1000"), "um1": _unit("grams", "gram", WEIGHT, "1"), "um2": _unit("kilograms", "kilogram", WEIGHT, "1000"),
    "um3": _unit("tonnes", "tonne", WEIGHT, "1000000", offered="tonnes (metric tons)"), "um4": _unit("ounces", "ounce", WEIGHT, "28.349523125"),
    "um5": _unit("pounds", "pound", WEIGHT, "453.59237", offered="pounds, of weight"),
    "ua0": _unit("square metres", "square metre", AREA, "1"), "ua1": _unit("square kilometres", "square kilometre", AREA, "1000000"),
    "ua2": _unit("hectares", "hectare", AREA, "10000"), "ua3": _unit("acres", "acre", AREA, "4046.8564224"), "ua4": _unit("square feet", "square foot", AREA, "0.09290304"),
    "ua5": _unit("square miles", "square mile", AREA, "2589988.110336"),
    "uv0": _unit("millilitres", "millilitre", VOLUME, "1/1000"), "uv1": _unit("litres", "litre", VOLUME, "1"), "uv2": _unit("US gallons", "US gallon", VOLUME, "3.785411784"),
    "uv3": _unit("cubic metres", "cubic metre", VOLUME, "1000"),
    "us0": _unit("kilometres per hour", "kilometre per hour", SPEED, "5/18"), "us1": _unit("miles per hour", "mile per hour", SPEED, "0.44704"),
    "us2": _unit("metres per second", "metre per second", SPEED, "1"), "us3": _unit("knots", "knot", SPEED, "463/900"),
    "uc0": _unit("degrees Celsius", "degree Celsius", TEMPERATURE, "1"), "uc1": _unit("degrees Fahrenheit", "degree Fahrenheit", TEMPERATURE, "5/9", "32"),
    "ud0": _unit("kilobytes", "kilobyte", DATA, "1000"), "ud1": _unit("megabytes", "megabyte", DATA, "1000000"), "ud2": _unit("gigabytes", "gigabyte", DATA, "1000000000"),
    "ud3": _unit("terabytes", "terabyte", DATA, "1000000000000"), "ud4": _unit("bytes", "byte", DATA, "1"),
}
UNITS: dict[str, Unit] = {unit.name: unit for unit in OPTIONS.values()}
SECONDS, MINUTES, HOURS, DAYS = "seconds", "minutes", "hours", "days"
SPANS = tuple(unit.name for unit in OPTIONS.values() if unit.one in SECONDS_PER_UNIT)     # the units the time between two dates is told in
_MONTHS_OF_A_YEAR = {("years", "months"): Fraction(12), ("months", "years"): Fraction(1, 12)}


def kind_of(unit: str) -> str:
    """What kind of figure a unit counts: "hours" is time."""
    return UNITS[unit].kind


def options_of(kinds) -> dict[str, str]:
    """The options of the units of some kinds of figure, {option: its text}, in the list's order."""
    return {option: unit.offered for option, unit in OPTIONS.items() if unit.kind in kinds}


def ratio(unit: str, other: str) -> Fraction:
    """How many ``other`` one ``unit`` is, exactly: hours to minutes is 60. Both of one kind."""
    if kind_of(unit) != kind_of(other):
        raise ValueError(f"{unit} and {other} count different kinds of figure")
    return _MONTHS_OF_A_YEAR.get((unit, other)) or UNITS[unit].size / UNITS[other].size


def moved(unit: str) -> bool:
    """Whether a unit's scale starts elsewhere than its base unit's: a total of its figures is a total of nothing (degrees)."""
    return kind_of(unit) == TEMPERATURE


def converted(number: float, unit: str, other: str) -> float:
    """A figure in ``unit`` as the number it is in ``other``: 3 hours are 180 minutes, 0 degrees Celsius 32 degrees Fahrenheit."""
    return float((exact(number) - UNITS[unit].zero) * ratio(unit, other) + UNITS[other].zero)


def _written(value: Fraction) -> bool:
    """Whether a number has an end written in decimals: no factor but 2 and 5 in what it is divided by."""
    rest = value.denominator
    for prime in (2, 5):
        while rest % prime == 0:
            rest //= prime
    return rest == 1


def steps(unit: str, other: str) -> tuple[float, float, float, float]:
    """How a figure in ``unit`` is worked out in ``other``: (less, times, over, plus), the figure less the first, times
    the second, over the third, plus the last, each number written exactly in decimals. Minutes to hours is over 60, miles
    to kilometres times 1.609344, Fahrenheit to Celsius less 32, over 1.8."""
    held = ratio(unit, other)
    if _written(held):
        times, over = held, Fraction(1)
    elif _written(1 / held):
        times, over = Fraction(1), 1 / held
    else:
        times, over = Fraction(held.numerator), Fraction(held.denominator)
    return float(UNITS[unit].zero), float(times), float(over), float(UNITS[other].zero)


def span_seconds(unit: str) -> float:
    """How many seconds one unit of time is between two dates: a month 30.4375 days, a year 365.25."""
    return SECONDS_PER_UNIT[UNITS[unit].one]


def said(number: float, unit: str) -> str:
    """A figure in words: "3 hours", "1 hour", "0.5 miles"."""
    return f"{number_words(number)} {UNITS[unit].one if number == 1 else unit}"


__all__ = ["DAYS", "HOURS", "KINDS_SAID", "MINUTES", "OPTIONS", "SECONDS", "SPANS", "TIME", "UNITS", "Unit", "converted", "kind_of", "moved", "options_of", "ratio", "said", "span_seconds",
           "steps"]
