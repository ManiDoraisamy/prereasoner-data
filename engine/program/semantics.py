"""The semantics a program does not choose: one reading of a cell, and of a number a question states. No word of any language: a question's sign, period and unit words are the learned readers' to read.

Each rule here came from running 186 hand-written programs over real workbooks and flipping the rule to see which answers depend on it (design/program_language.txt, section 4). SEMANTIC_COUNTS holds those question counts beside the
rule, so a read-as line or a test can cite why a rule is what it is. No score reaches this module: the same slots always give the same program and the same answer.
"""
from __future__ import annotations

import functools
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from decimal import Decimal

from engine.numeric import canonical_decimal, hundredth
from engine.program.names import (GE, LE, SEM_BLANKS, SEM_FOLD, SEM_MIXED, SEM_PARTIAL, SEM_PERIODS, SEM_PRINTED, SEM_REPEATED, SEM_SIGNS, SEM_TIES, SEM_UNITS)
from engine.sheet.model import Cell
from engine.sheet.names import OPENS, STARTS, V_BLANK, V_DATE, V_MARKER, V_NUMBER, V_PERIOD
from engine.sheet.values import DURATION, HOUR_SECONDS, clock_seconds, column_times, digits_kept, duration_seconds, parse_number, serial_to_date, stamp_seconds

SEMANTIC_COUNTS = {
    SEM_SIGNS: "37 questions; 15 of 18 direction or size programs fail if read as the plain largest signed value",
    SEM_BLANKS: "19 programs keep a line with a blank measure; 2 fail if a blank counts 0",
    SEM_PRINTED: "28 exclude printed lines, 35 read one as the answer; 10 fail if printed lines count as data",
    SEM_TIES: "1 question: its answer changes if ties break by sheet order",
    SEM_PERIODS: "32 programs use a period, 55 more name one the tab already is",
    SEM_UNITS: "21 questions",
    SEM_PARTIAL: "20 fail if a word must be the whole cell",
    SEM_FOLD: "37 questions hold a value differing from its cell only by case; 3 fail against the stored spelling",
    SEM_MIXED: "10 measure columns hold text among their data lines",
    SEM_REPEATED: "3 reads hit several lines, 1 distinct count, 1 latest version, 6 tables repeat their header inside the data",
}

# Numbers in this range, whole, unformatted, in a column of them, are spreadsheet serial days: 1954 to 2064.
SERIAL_DAY_FIRST = 20000
SERIAL_DAY_LAST = 60000


# ISO 4217's active currency codes, folded. A column whose every filled cell is one of these, holding at least two, names
# the currency of its line's amounts (a payments export's "Currency": usd, inr, eur): amounts in different currencies do
# not add, so a figure over such lines is given per currency.
CURRENCY_CODES = frozenset("""aed afn all amd ang aoa ars aud awg azn bam bbd bdt bgn bhd bif bmd bnd bob brl bsd btn bwp byn bzd
cad cdf chf clp cny cop crc cup cve czk djf dkk dop dzd egp ern etb eur fjd fkp gbp gel ghs gip gmd gnf gtq gyd hkd hnl htg huf
idr ils inr iqd irr isk jmd jod jpy kes kgs khr kmf kpw krw kwd kyd kzt lak lbp lkr lrd lsl lyd mad mdl mga mkd mmk mnt mop mru
mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd omr pab pen pgk php pkr pln pyg qar ron rsd rub rwf sar sbd scr sdg sek sgd shp
sle sos srd ssp stn svc syp szl thb tjs tmt tnd top try ttd twd tzs uah ugx usd uyu uzs ves vnd vuv wst xaf xcd xof xpf yer zar
zmw zwl""".split())


def fold(value: object) -> str:
    """Compare folded: trimmed, spaces collapsed, case ignored. A text folding leaves as it is is given back itself: the
    catalog keeps a fold of every cell (catalog.py CatalogTable.folds); with its text and written form held as one
    string where they are equal, DataBench test's 068_WorldBank_Awards (4.8 million cells) peaked 0.53 GiB lower in
    its preparation (2026-12-21)."""
    text = str(value)
    folded = " ".join(text.split()).casefold()
    return text if folded == text else folded


def _is_word_character(character: str) -> bool:
    """What a regular expression's \\w matches in a str: a letter or digit of any script, or the underscore."""
    return character.isalnum() or character == "_"


def _whole_at(text: str, held: str) -> int:
    """Where held first stands in text as a whole, at a place where no word character touches it on either side; -1
    nowhere. The same answer as searching (?<!\\w)held(?!\\w), without building and compiling a pattern for each of a
    table's values: on a table of 20,776 lines that took 47 of a question's 54 seconds (31,314 patterns past the regular
    expressions' cache)."""
    at = text.find(held)
    while at != -1:
        end = at + len(held)
        if (at == 0 or not _is_word_character(text[at - 1])) and (end == len(text) or not _is_word_character(text[end])):
            return at
        at = text.find(held, at + 1)
    return -1


def stands_whole(text: str, held: str) -> bool:
    """held stands in text as a whole (_whole_at)."""
    return _whole_at(text, held) >= 0


def written_whole(text: str, values: Iterable[str], spelled: Mapping[str, str]) -> list[str]:
    """Which of a column's values the text writes out, each as a whole, in the order it writes them (``values``: folded;
    ``spelled``: each as its cell writes it). A value of one letter or two is written as the cell writes it ("S", not the
    "a" of "a sick day"), and one within a longer one that is written ("York" of "New York") is not."""
    low, named = fold(text), []
    for value in sorted((value for value in values if value and value in low), key=lambda value: (-len(value), value)):
        at = _whole_at(low, value)
        if at >= 0 and (len(value) > 2 or stands_whole(text, spelled[value])):
            low = low.replace(value, " " * len(value))
            named.append((at, value))
    return [value for _at, value in sorted(named)]


def part_sought(text: str, anchor: str) -> tuple[str, str]:
    """A part of a text as a cell's fold is searched for it, and the end of the cell it must sit at: a word the cell opens
    with (OPENS: the "at" of "at Elm") is the start "at ", which "Atlas" does not have. The masks, the query and the sheet
    formula all read a part by this, so the three keep the same lines."""
    return (fold(text) + " ", STARTS) if anchor == OPENS else (fold(text), anchor)


def number_text(value: float | int | Decimal) -> str:
    """A number as exact text: 36.0 is "36", 0.1 is "0.1"."""
    return canonical_decimal(Decimal(str(value)))


# A number's digits as a question writes them: its thousands parted by commas ("1,000", or "10,00,000" as India parts
# them), or plain. A comma between other digits parts the numbers of a list: "grades 6,7,8" is three numbers, and until
# 2026-12-26 it was read as one that is no number, so none was.
DIGITS_WRITTEN = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d{1,2}(?:,\d{2})+,\d{3}(?!\d)|\d+)"
# The ranges a question states for a number's groups, each as it writes them by signs alone: "<18" (under 18), "<=10",
# "18-30", ">50" and "50+", lowest first; "50k-100k" where it writes thousands so, "-20 to -10" below zero.
_END = r"-?\d+(?:\.\d+)?k?"
_BAND = re.compile(rf"(?P<below><=?)?(?P<low>{_END})(?:(?:-| to )(?P<high>{_END})|(?P<open>\+))?|>(?P<above>{_END})")
# What a column's figures are counted in where the ranges part them (language.Rank.band_unit): in percent, of a column held
# out of one; in hours, minutes or seconds, of a column of times; a power of ten of them ("e3": a column in thousands under
# ranges written in full). None: as the column holds them.
IN_PERCENT_OF_ONE = "%"
RANGE_SECONDS = {"h": HOUR_SECONDS, "min": 60, "s": 1}
_RANGE_UNIT = re.compile(rf"{IN_PERCENT_OF_ONE}|{'|'.join(RANGE_SECONDS)}|e-?[1-9]\d?")


def bands_name(bands: tuple[str, ...]) -> str:
    """Stated ranges as one name, lowest first: "0-18|18-30|30-50|50+"."""
    return "|".join(bands)


def bands_named(name: str) -> tuple[str, ...]:
    """bands_name's inverse."""
    return tuple(name.split("|"))


def _end(text: str) -> Decimal:
    """The number one end of a stated range is: 50,000 for "50k"."""
    return Decimal(text.removesuffix("k")) * (1000 if text.endswith("k") else 1)


def _next(low: str, high: str) -> bool:
    """Whether the second of two ends is the next number after the first as they are written: 18 after 17, 10 after 9.99,
    "50k" after "49k"."""
    places = (Decimal(1000 if text.endswith("k") else 1).scaleb(-len(text.removesuffix("k").partition(".")[2])) for text in (low, high))
    return 0 < _end(high) - _end(low) <= min(places)


@functools.lru_cache(maxsize=256)
def band_ends(bands: tuple[str, ...]) -> tuple[tuple[float, float, bool, bool], ...]:
    """Each range's lowest and highest number, and whether it holds them; a number alone ("0" of "0, 1-5, 6+") is a range
    of itself. A ValueError where they are not two ranges or more, lowest first, none reaching into the next, an open one
    at either end alone."""
    out = []
    for at, band in enumerate(bands):
        read = _BAND.fullmatch(band)
        if read is None or read["below"] and (read["high"] or read["open"]):
            raise ValueError(f"no range: {band}")
        if read["below"]:
            ends = -math.inf, float(_end(read["low"])), False, read["below"] == "<="
        elif read["above"] or read["open"]:
            ends = float(_end(read["low"] or read["above"])), math.inf, read["open"] is not None, False
        else:
            ends = float(_end(read["low"])), float(_end(read["high"] or read["low"])), True, True
        if (ends[0] > ends[1] or ends[0] == ends[1] and read["high"] or (ends[0] == -math.inf and at) or (ends[1] == math.inf and at + 1 < len(bands))
                or (out and (ends[0] < out[-1][1] or ends[0] == ends[1] == out[-1][1]))):
            raise ValueError("stated ranges stand lowest first, none reaching into the next")
        out.append(ends)
    if len(out) < 2:
        raise ValueError("a question states two ranges or more as groups")
    return tuple(out)


@functools.lru_cache(maxsize=256)
def _band_reaches(bands: tuple[str, ...]) -> tuple[float, ...]:
    """How far each range goes past its own highest number: to where the next begins, where that is the next number as the
    two are written (17.5 is "12-17"'s before "18-34", 49,500 "0-49k"'s before "50k-99k"), and no further before a gap."""
    ends, read = band_ends(bands), [_BAND.fullmatch(band) for band in bands]
    return tuple(ends[at + 1][0] if at + 1 < len(ends) and _next(read[at]["high"] or read[at]["low"], read[at + 1]["low"] or read[at + 1]["above"]) else high
                 for at, (_low, high, _holds_low, _holds_high) in enumerate(ends))


def band_numbers(bands: tuple[str, ...], unit: str = "") -> dict[float, int]:
    """The numbers stated ranges are written with, and how often; under a ``unit``, each as the figures of a column counted
    in it may write it (0.25 for "25%", 180 seconds and 0.05 hours for 3 minutes)."""
    numbers = Counter(end for low, high, _, _ in band_ends(bands) for end in ({low, high} if low == high else (low, high)) if math.isfinite(end))
    if unit == IN_PERCENT_OF_ONE:
        return {hundredth(number): times for number, times in numbers.items()}
    if unit in RANGE_SECONDS:
        return {held: times for number, times in numbers.items() for held in (number * RANGE_SECONDS[unit], number * RANGE_SECONDS[unit] / HOUR_SECONDS)}
    return {float(Decimal(number_text(number)).scaleb(-int(unit[1:]))): times for number, times in numbers.items()} if unit else dict(numbers)


def band_labels(bands: tuple[str, ...], unit: str = "") -> tuple[str, ...]:
    """Stated ranges as an answer names them: as the question writes them, with the percent or the unit of time it states
    them in ("0-25%", "3-5 min"), and in the column's own figures where those stand at another power of ten ("50-100" of
    salaries in thousands, for 50,000 to 100,000)."""
    if not unit:
        return bands
    if unit in RANGE_SECONDS or unit == IN_PERCENT_OF_ONE:
        return tuple(f"{band} {unit}" if unit in RANGE_SECONDS else f"{band[:-1]}%+" if band.endswith("+") else f"{band}%" for band in bands)
    scaled = lambda match: number_text(_end(match.group()).scaleb(-int(unit[1:])))     # noqa: E731
    return tuple(_NUMBER_OF_BAND.sub(scaled, band) for band in bands)


_NUMBER_OF_BAND = re.compile(r"(?:(?<![\dk])-)?\d+(?:\.\d+)?k?")     # a range's own dash is no sign of the number after it


def is_range_unit(unit: str) -> bool:
    """Whether ranges can be counted in ``unit`` (RANGE_SECONDS, IN_PERCENT_OF_ONE, a power of ten, or as they are)."""
    return not unit or _RANGE_UNIT.fullmatch(unit) is not None


def counted_in(number: float | None, unit: str, in_hours: bool = False) -> float | None:
    """A column's figure as the ranges stated in ``unit`` count it: 0.45 is 45 in percent, 225 seconds are 3.75 minutes.
    ``in_hours``: the column holds its times in hours (clock_hours)."""
    if number is None or not unit:
        return number
    if unit in RANGE_SECONDS:
        return (round(number * HOUR_SECONDS) if in_hours else number) / RANGE_SECONDS[unit]
    return float(Decimal(number_text(number)).scaleb(2 if unit == IN_PERCENT_OF_ONE else int(unit[1:])))


def band_of(number: float | None, bands: tuple[str, ...]) -> str | None:
    """The stated range a number is in, the first that holds it as written, or None outside them all: 18 is in "0-18",
    as a range written so holds its own ends, and in "18-30" after "<18". A number between one range and the next
    ("12-17, 18-34") is the lower one's, and one in a gap between two ("20-29 and 40-49") is in none."""
    if number is None:
        return None
    for band, (low, high, holds_low, holds_high), reach in zip(bands, band_ends(bands), _band_reaches(bands)):
        if (number > low or holds_low and number == low) and (number < high or holds_high and number == high or high <= number < reach):
            return band
    return None


# A minus stands before a number where no number, percent or bracket stands before it: "-20 to -10", and no "10-20" or "10 -20".
_BAND_NUMBER = re.compile(rf"(?<![\w./:+])(?P<sign>[<>]=?)?\s?(?P<minus>(?<![\d%)\]]\s)(?<![\w%)\]])[-\u2212])?[$€£¥]?(?P<digits>{DIGITS_WRITTEN}(?:\.\d+)?)(?P<thousand>k(?![^\W_]))?(?P<open>\+(?![\w+]))?(?!\d)")
_BAND_JOIN = re.compile(r"[^\d,;:/()\[\]|\n&?!.]{1,14}")     # what stands between a range's two ends: a dash, or "to" in whatever language


def bands_stated(text: str, taken=(), apart: bool = False) -> tuple[str, ...]:
    """The ranges a question states for a number's groups, lowest first: "0-18, 18-30, 30-50 and 50+", "under 18, 18 to 30,
    30 to 50 or over 50", "$0-$9.99, $10-$19.99, $20 and up". Two ranges or more written from one number to another, each
    beginning where the last ends or at the next number as it is written, joined alike or, where that makes more of them,
    as each is ("18-30, 31 to 50, 51-70"); and beside them the open ones, below the lowest or above the highest: a number alone that is their end, whatever word says which side of it
    is meant. One such range is a condition (a number between two), unless an open one stands on either side of it, or
    beside it in signs ("18-64, 65+"). Numbers each the next one's before them, or before an open one in signs, are groups
    of one number each ("1, 2, 3-5 and 6+", "0, 1 or 2+"), and a 0 is one alone. Of two ways to pair the numbers, the one
    that takes more of them, then the one of more ranges: "rounds 1-2 and 3-4" is two, and no 2 and 3 between a 1 and a 4.
    ``taken``: where the question writes dates and years, which state none. ``apart``: ranges with a gap between them too,
    where none that meet are stated ("aged 20-29 and 40-49").

    No word is read: until 2026-12-25 only ranges in signs that share their edges were, and "which age group has the most
    people: under 18, 18-30, 30-50 or over 50" was answered among the two in the middle."""
    found = [match for match in _BAND_NUMBER.finditer(text) if not any(start <= match.start("digits") < end for start, end in taken)]
    # "30-50k" is thirty thousand to fifty: an end below the other's digits is in its thousands
    thousands = {one.start() for one, other in zip(found, found[1:]) if other["thousand"] and not (one["thousand"] or one["open"] or other["sign"])
                 and 0 < float(one["digits"].replace(",", "")) < float(other["digits"].replace(",", "")) and _BAND_JOIN.fullmatch(text[one.end():other.start()])}
    scale = lambda match: 1000.0 if match["thousand"] or match.start() in thousands else 1.0     # noqa: E731
    value = lambda match: float(match["digits"].replace(",", "")) * scale(match) * (-1.0 if match["minus"] else 1.0)     # noqa: E731
    written = lambda match: ("-" if match["minus"] else "") + number_text(match["digits"].replace(",", "")) + ("k" if scale(match) > 1 else "")     # noqa: E731
    between = lambda part: f"{written(part[0])}{' to ' if part[0]['minus'] or part[1]['minus'] else '-'}{written(part[1])}"     # noqa: E731
    step = lambda *held: min(scale(match) * 10.0 ** -len(match["digits"].partition(".")[2]) for match in held)     # noqa: E731 (the last place they are written to)
    meets = lambda one, other: value(one) == value(other) or 0 < value(other) - value(one) <= step(one, other) * 1.000001     # noqa: E731
    joins = {at: text[one.end():other.start()].strip().casefold() or text[one.end():other.start()] for at, (one, other) in enumerate(zip(found, found[1:]))
             if not (one["open"] or other["open"] or one["sign"] or other["sign"]) and value(one) < value(other) and _BAND_JOIN.fullmatch(text[one.end():other.start()])}

    def run_before(parts, match) -> list:
        """The numbers alone the question writes right before one, each the next one's: 1 and 2 before the 3 of "1, 2 or 3+"."""
        at, held = next(at for at, part in enumerate(parts) if part[0] is match), []
        while at and len(parts[at - 1]) == 1 and not (parts[at - 1][0]["sign"] or parts[at - 1][0]["open"]) and value(parts[at - 1][0]) < value(match) and meets(parts[at - 1][0], match):
            at, match = at - 1, parts[at - 1][0]
            held.insert(0, match)
        return held
    best: tuple = ()
    most = (0, 0, 0)     # whether its ranges meet, the numbers they take, and how many run from one number to another
    for join in (*dict.fromkeys(joins.values()), None):     # last those joined any way
        parts, at = [], 0      # the question's numbers in its order: a range of two, or one alone
        while at < len(found):
            pair = at in joins and join in (None, joins[at])
            parts.append(tuple(found[at:at + 1 + pair]))
            at += 1 + pair
        for top in (part[0] for part in parts if len(part) == 1 and (part[0]["open"] or part[0]["sign"] == ">")):
            run = run_before(parts, top)
            if len(run) >= 2 and (1, len(run) + 1, 0) > most:
                best, most = (*map(written, run), f">{written(top)}" if top["sign"] else f"{written(top)}+"), (1, len(run) + 1, 0)
        for first in range(len(parts)):
            for last in range(first, len(parts)):
                if len(parts[last]) == 1:
                    break
                closed = sorted(parts[first:last + 1], key=lambda part: value(part[0]))
                if not all(meets(one[1], other[0]) for one, other in zip(closed, closed[1:])):
                    if apart and len(closed) > 1 and all(value(one[1]) < value(other[0]) for one, other in zip(closed, closed[1:])) and (0, 2 * len(closed), len(closed)) > most:
                        best, most = tuple(map(between, closed)), (0, 2 * len(closed), len(closed))
                    continue
                alone = [part[0] for at, part in enumerate(parts) if len(part) == 1 and (first - 2 <= at <= last + 2 or part[0]["sign"] or part[0]["open"])]
                below = next((match for match in alone if (value(match) >= 0 or value(match) == value(closed[0][0])) and meets(match, closed[0][0])
                              and not match["open"] and not (match["sign"] or "<").startswith(">")), None)
                above = next((match for match in alone if match is not below and meets(closed[-1][1], match) and not (match["sign"] or ">").startswith("<")), None)
                signed = any(match is not None and (match["sign"] or match["open"]) for match in (below, above))
                if len(closed) < 2 and not (below is not None and above is not None or signed):
                    continue
                said = list(map(between, closed))
                run = [] if below is None or below["sign"] or value(below) == value(closed[0][0]) else run_before(parts, below)
                if below is not None:
                    itself = run or not value(below)
                    said[:0] = [*map(written, run), f"{below['sign'] or ('<' if value(below) == value(closed[0][0]) else '' if itself else '<=')}{written(below)}"]
                if above is not None:
                    over = not above["open"] and (above["sign"] == ">" or not above["sign"] and value(above) == value(closed[-1][1]))
                    said.append(f">{written(above)}" if over else f"{written(above)}+")
                if (1, len(said) + len(closed), len(closed)) > most:
                    best, most = tuple(said), (1, len(said) + len(closed), len(closed))
    return best


def two_sides(low: tuple[float, str], high: tuple[float, str]) -> tuple[str, str]:
    """The two groups on either side of a number, or of two ("under 60 and 60 and over", "under 30 and over 50"): each a
    number and its comparison."""
    return f"{'<=' if low[1] == LE else '<'}{number_text(low[0])}", f"{number_text(high[0])}+" if high[1] == GE else f">{number_text(high[0])}"


def cell_number(cell: Cell | None) -> float | None:
    """A number column reads numbers; every other cell is blank for a measure, so a text NaN among figures neither counts nor stops a sum. A date is not a number."""
    if cell is None or cell.kind != V_NUMBER or isinstance(cell.value, bool):
        return None
    return float(cell.value)


def clock_hours(texts: list[str | None]) -> list[float | None]:
    """The cells of a column whose times are hours and minutes (Column.times OF_DAY, IN_HOURS), each as the number of
    hours it writes, 8.25 for "8:15" and 0 for a plain 0; None for a blank and for a cell that writes no time ("OFF" on a
    line of a rota). In hours, "under 4 hours" is below 4 and an hourly rate times the hours worked is the pay."""
    read = column_times(texts, lambda text: 0.0 if text == "0" else clock_seconds(text))
    return [None if seconds is None else seconds / HOUR_SECONDS for seconds in read]


def duration_numbers(texts: list[str | None], said: bool = False) -> list[float | None] | None:
    """A text column's cells as durations, when at least 4 in 5 of its 3 or more filled cells are one (a race time, a
    time spent), or half of them where the loading ``said`` that its times are lengths (Column.times), the others being
    those who did not finish: each cell's duration, or None. None when the column is no such column."""
    filled = [text for text in texts if text is not None]
    if len(filled) < 3:
        return None
    read = column_times(texts, duration_seconds)
    return read if sum(value is not None for value in read) * (2 if said else 5) >= len(filled) * (1 if said else 4) else None


def cell_day(cell: Cell | None) -> str | None:
    """The first ISO day a cell names: a date, a period with a year, or a whole number in the serial-day range. A number is a day only where a condition reads it as one."""
    if cell is None:
        return None
    if cell.kind in (V_DATE, V_PERIOD):
        return cell.period.start if cell.period is not None else None
    if cell.kind == V_NUMBER and is_serial_day(cell.value):
        day = serial_to_date(float(cell.value))
        return day.isoformat() if day is not None else None
    return None


def is_serial_day(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and SERIAL_DAY_FIRST <= value <= SERIAL_DAY_LAST and float(value).is_integer()


def cell_time(cell: Cell | None) -> int | None:
    """The time of day a day cell writes, in minutes after midnight: the time it writes after its day (17:23 is 1043;
    "00:00" written is midnight, 0) or a serial day's fraction (0.75 is 18:00). None for a cell that writes no time
    (a day alone, a whole serial day: a submission whose day alone is known was made at no hour the question can
    keep), for a cell that is no day, and for one whose time a word follows. Until 2026-12-23 no reading of a cell
    kept its time: "how many respondents have a submitted at before 6 am" counted every line."""
    seconds = cell_seconds(cell)
    return None if seconds is None else seconds // 60


def cell_seconds(cell: Cell | None) -> int | None:
    """The same in seconds after midnight (values.stamp_seconds)."""
    return None if cell is None or cell.kind != V_DATE else stamp_seconds(cell.raw)


def cell_text(cell: Cell | None) -> str | None:
    """A cell as an answer shows it: a number as exact text, or as the sheet wrote it where that would not give its digits back (values.digits_kept), a
    date as its ISO day, anything else as the sheet wrote it, spaces cleaned. A blank is None."""
    if cell is None or cell.kind == V_BLANK:
        return None
    if cell.kind == V_NUMBER and not isinstance(cell.value, bool):
        if isinstance(cell.raw, str) and (parse_number(cell.raw) is None or digits_kept(cell.raw)):     # "1,370 tons": its number read, its words shown; "02139": its own digits
            return _cleaned(cell.raw)
        return number_text(cell.value)
    if cell.kind == V_DATE and cell.value is not None:
        return str(cell.value)
    if cell.kind == V_PERIOD and cell.period is not None and cell.period.start is not None and not isinstance(cell.raw, str):
        return cell.period.start          # a serial day formatted to show a month or a year: its day, not its serial
    return _cleaned(str(cell.raw)) or None


def _cleaned(raw: str) -> str:
    """A text with its spaces cleaned (trimmed, each run one space): the text itself where it has none to clean, so a
    cell's reading holds the sheet's own text rather than a copy of it."""
    text = " ".join(raw.split())
    return raw if text == raw else text


LAYOUT = " \t\r\n\x0b\x0c\u2028\u2029"      # the sheet's layout inside a cell: plain spaces, tabs and line breaks
_LAYOUT_RUN = re.compile(f"[{LAYOUT}]+")


def cell_written(cell: Cell | None, text: str | None = None) -> str | None:
    """A cell as an answer prints it, one line per cell: a line break inside the cell and a run of plain spaces are
    the sheet's layout and print as one space (none at either end); every other character prints as the sheet wrote
    it, a no-break space included. Where more than spacing sets the cell apart from cell_text, cell_text (``text``,
    when the caller has read it: that object, not another of it). Matching and lookups read cell_text and its fold, so
    a question still finds the cell however it is spaced."""
    if text is None:
        text = cell_text(cell)
    raw = None if cell is None else cell.raw
    if text is None or not isinstance(raw, str) or raw == text:
        return text
    if " ".join(raw.split()) != text:
        return text
    return _LAYOUT_RUN.sub(" ", raw).strip(LAYOUT)


def cell_fold(cell: Cell | None) -> str | None:
    text = cell_text(cell)
    return None if text is None else fold(text)


def is_filled(cell: Cell | None) -> bool:
    """A blank can be asked for; a marker such as "-" or "n/a" is a filled cell."""
    return cell is not None and (cell.kind == V_MARKER or cell_text(cell) is not None)


def exact_wins(text: str, cells: set[str]) -> bool:
    """A partial word reads as the whole cell when some cell is exactly it: Transco is not Transcolorado."""
    return fold(text) in cells


def item_forms(text: str, mark: str) -> tuple[tuple[str, str], ...]:
    """How a cell that lists its items by ``mark`` can write ``text`` as one of them, each a way and the piece it holds
    that way: the whole cell, its start, its end or anywhere in it. The masks, the query and the sheet formula all read
    an item by these, so the three keep the same lines."""
    if mark == "'":     # a list in brackets quotes each item; a list of one is written as its item
        return (("is", text), ("holds", f"'{text}'"), ("holds", f'"{text}"'))
    mark, bracket = mark[0], mark[1:]
    afters = (mark, f" {mark}", *([f" {bracket}"] if bracket else []))     # "python, r", "python ,r", "python (3), r"
    spaced = [(before + text, text + after, before + text + after) for before in (mark, f"{mark} ") for after in afters]
    return (("is", text), *(("starts", first) for first in dict.fromkeys(first for _, first, _ in spaced)), *(("ends", last) for last in dict.fromkeys(last for last, _, _ in spaced)),
            *(("holds", within) for _, _, within in spaced))


def lists_item(cell: str, text: str, mark: str) -> bool:
    """Whether a folded cell lists a folded text as an item."""
    return text in cell and any(cell == piece if way == "is" else cell.startswith(piece) if way == "starts" else cell.endswith(piece) if way == "ends" else piece in cell
               for way, piece in item_forms(text, mark))


_QUOTED_ITEM = re.compile("'([^']*)'|\"([^\"]*)\"")


def items_listed(cell: str):
    """Each item a folded cell lists: the pieces item_forms reads."""
    for mark in (",", ";", "|", "/"):
        if mark in cell:
            pieces = cell.split(mark)
            for at, piece in enumerate(pieces):
                yield piece[at > 0 and piece[:1] == " ":len(piece) - (at + 1 < len(pieces) and piece[-1:] == " ")]
    if cell[:1] == "[":
        for single, double in _QUOTED_ITEM.findall(cell):
            yield single or double


def item_mark(text: str, cells) -> str | None:
    """The mark by which the cells of a column no list was read of (CatalogTable.list_forms) list ``text`` as an item: of
    the longer ones that write the text as words of their own, more than half list it by that mark. "python" stands in
    every such cell as an item of "python, r"; "cozy" is an item of "cozy, quiet room" and a word of most other names
    that hold it, so a name lists nothing."""
    longer = [cell for cell in cells if len(cell) > len(text) and text in cell]
    if not longer:
        return None
    whole = re.compile(rf"(?<!\w){re.escape(text)}(?!\w)")
    held = [cell for cell in longer if whole.search(cell)]
    counts = {mark: sum(mark in cell and (mark != "'" or cell[:1] == "[") and lists_item(cell, text, mark) for cell in held) for mark in (",", ";", "|", "/", "'")}
    mark = max(counts, key=lambda each: (counts[each], each == "'"))
    return mark if counts[mark] * 2 > len(held) else None


# ------------------------------------------------------------------------------------------------------------ units
def stated_number(text: str, percent_column: bool = False) -> float | None:
    """A number a question states, as the cells store it: 10% is 0.1, $1,000 is 1000, 30M is 30000000. A bare 10 against a percent column reads 0.1, since percent cells hold fractions."""
    reading = parse_number(text.strip())
    if reading is None:
        return None
    if percent_column and not reading.percent and abs(reading.value) > 1:
        return hundredth(reading.value)
    return reading.value


def share_forms(value: float) -> tuple[float, ...]:
    """A share may be stated either way: the fraction, and the percent it is."""
    return (value, value * 100.0)



POWER_WRITTEN = r"(?:[eE][+-]?\d{1,2}(?![\w.]))?"      # "1e6" is a million, and the bin "1E2" is no bin 1
_WRITTEN_NUMBER = re.compile(rf"(?<![\w./]){DIGITS_WRITTEN}(?:\.\d+)?{POWER_WRITTEN}")


# A time of day the question writes by the twelve-hour clock ("6 pm", "6:30 p.m.", "11am"): the hour and the minutes a
# sheet's time cell writes as 18:00, which a column of times reads as 18 * 60 (semantics.duration_seconds) and one that
# writes its seconds as sixty times that (decoder._in_seconds). Until 2026-12-22 "after 6 pm" read the amount 6, and a
# column of times kept every line above 0:06.
CLOCK_STATED = re.compile(r"(?<![\w.:])(1[0-2]|0?[1-9])(?::([0-5]\d))?\s?([ap])\.?m\b\.?")


def clock_numbers(match) -> tuple[int, ...]:
    """The numbers a sheet's cell can write a clock time as: its minutes after midnight, as a column of times reads
    (10 pm is 1320), and, on the hour, the hour of the 24-hour clock a column of whole hours writes ("how many
    complaints came in at 10 pm or later" over an hour column of 0 to 23: 22)."""
    hour, minutes = int(match.group(1)) % 12 + (12 if match.group(3) == "p" else 0), int(match.group(2) or 0)
    return (hour * 60 + minutes,) if minutes else (hour * 60, hour)


def clock_times(question: str) -> list[tuple[int, ...]]:
    """Each time the question writes by the twelve-hour clock, as the numbers it can be (clock_numbers)."""
    return [clock_numbers(match) for match in CLOCK_STATED.finditer(fold(question))]


# A time the question writes with a colon, as a sheet's cell writes one ("8:15", "35:00", "2:05:31").
TIME_STATED = re.compile(r"(?<![\w.:])" + DURATION.pattern + r"(?![\w:])")


def times_written(question: str) -> dict[float, tuple[str, float, bool]]:
    """{a number a reading holds a time the question writes as: (its text, that time in hours, whether the question says
    which half of the day it is in)}: "8:15" is read as 495 (duration_seconds), as a sheet of minutes and seconds holds
    it, and is 8.25 hours; "8:15 pm" as 1,215, or 495 where its mark is not read, and is 20.25; "8 pm" as 1,200 and 20,
    or 8, and is 20."""
    low, out, taken = fold(question), {}, []
    for match in CLOCK_STATED.finditer(low):
        taken.append(match.span())
        hours = clock_numbers(match)[0] / 60
        alone = int(match.group(1)) * 60 + int(match.group(2)) if match.group(2) else int(match.group(1))
        out.update((float(number), (match.group(0), hours, True)) for number in (alone, *clock_numbers(match)))
    for match in TIME_STATED.finditer(low):
        if not any(start <= match.start() < end for start, end in taken) and (seconds := clock_seconds(match.group(0))) is not None:
            hours = seconds / HOUR_SECONDS
            out[duration_seconds(match.group(0))] = (match.group(0), hours, hours >= 13)     # past noon by itself on a clock of 24 hours
    return out


# A number's thousands parted otherwise than by commas, where no other reading of it is a number a question writes: by
# apostrophes, by dots with two groups or more, or by spaces with a last group of three noughts, or with two groups or more.
_THOUSANDS_PARTED = re.compile(r"(?<![\d.,/'’])(?:\d{1,3}(?:['’]\d{3})+|\d{1,3}(?:\.\d{3}){2,}|\d{1,3}(?:[ \u00a0\u202f]\d{3})*[ \u00a0\u202f]000|\d{1,3}(?:[ \u00a0\u202f]\d{3}){2,})(?![\w]|[.,]\d)")
_BY_MARKS = {".": re.compile(r"(?<![\w.,/])\d{1,3}(?:\.\d{3})+(?:,\d+)?(?![\w.]|,\d)"),                              # "1.200", "1.234,56"
             " ": re.compile(r"(?<![\w.,/])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:,\d+)?(?![\w.]|,\d|[ \u00a0\u202f]\d)"),  # "18 520", "1 234,50"
             ",": re.compile(r"(?<![\w.,/])\d+,\d{1,2}(?![\w.]|,\d)")}                                               # "7,50"
# One dot and three digits after it: a thousand and a half of cars in one language, a gram and a half in another.
_ONE_DOT = re.compile(r"(?<![\w.,/'’])[1-9]\d{0,2}\.\d{3}(?![\w]|[.,]\d)")
_LETTERS_TOUCHING = re.compile(r"(?<![\w.])([^\W\d_]{1,12}\.?)(?=\d)")      # "Rs.500", "No.5", "CHF10'000"


def dotted_once(question: str, marks: Collection[str]) -> list[str]:
    """The numbers a question writes with one dot and three digits after it ("1.000 kg", "1.000 Stück") that nothing tells
    the size of: none where the sheets write numbers of their own in points or commas (``marks``: in_points)."""
    return [] if {".", ","}.intersection(marks) else list(dict.fromkeys(_ONE_DOT.findall(question)))


def in_points(question: str, marks: Collection[str], units: Collection[str] = (), written: Callable[[str], bool] = lambda figure: False, thousands: Collection[str] = ()) -> str:
    """A question with each number it writes with dots, spaces or apostrophes between its thousands, or a comma before its
    decimals, written as the engine reads one, "1.234,56" as "1234.56". Of a sheet that writes its own numbers with those
    ``marks`` (Catalog.number_marks) every such number, "1.200" and "18 520" among them; of any other only one that is no
    number else, and those of ``thousands``, which the question itself means so ("mehr als 1.000 Stück"; closed.digits_record). A number touching letters before it stands apart from them where a full stop
    ends them ("Rs.500") or they are a currency's code or one of the sheets' ``units`` (folded): "CHF10'000" was no number.
    What a cell holds so as a text is one (``written``): the telephone number "600 123 456"."""
    plain = lambda figure: figure.group() if written(figure.group()) else re.sub(r"[.'’\s]", "", figure.group()).replace(",", ".")     # noqa: E731
    for mark in (mark for mark in _BY_MARKS if mark in marks or mark == "." and "," in marks):
        question = _BY_MARKS[mark].sub(plain, question)
    question = _ONE_DOT.sub(lambda figure: plain(figure) if figure.group() in thousands else figure.group(), question)
    apart = lambda letters: letters[0] + " " * (letters[1].endswith(".") or fold(letters[1]) in CURRENCY_CODES or fold(letters[1]) in units)     # noqa: E731
    return _LETTERS_TOUCHING.sub(apart, _THOUSANDS_PARTED.sub(plain, question))


def numbers_whole(text: str) -> str:
    """A text with the commas between the thousands of its numbers left out: "Cases per 100,000" ends in 100000, and its
    words hold no 100."""
    return _WRITTEN_NUMBER.sub(lambda figure: figure.group(0).replace(",", ""), text)


def digits_stated(question: str) -> list[float]:
    """The numbers a question writes in digits, as written, in its order."""
    return [float(match.group(0).replace(",", "")) for match in _WRITTEN_NUMBER.finditer(question)]


def times_stated(question: str, number: float) -> int:
    """How often a question writes a number in digits, at whatever thousand, million or billion it writes after it."""
    size = abs(number)
    forms = {size, size * 100.0, *(size / 10 ** power for power in (3, 6, 9))}
    return sum(any(abs(written - form) < 1e-9 for form in forms) for written in digits_stated(question))
