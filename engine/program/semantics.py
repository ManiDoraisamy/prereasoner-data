"""The semantics a program does not choose: one reading of a cell, and of a number a question states. No word of any language: a question's sign, period and unit words are the learned readers' to read.

Each rule here came from running 186 hand-written programs over real workbooks and flipping the rule to see which answers depend on it (design/program_language.txt, section 4). SEMANTIC_COUNTS holds those question counts beside the
rule, so a read-as line or a test can cite why a rule is what it is. No score reaches this module: the same slots always give the same program and the same answer.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal

from engine.numeric import canonical_decimal
from engine.program.names import (SEM_BLANKS, SEM_FOLD, SEM_MIXED, SEM_PARTIAL, SEM_PERIODS, SEM_PRINTED, SEM_REPEATED, SEM_SIGNS, SEM_TIES, SEM_UNITS)
from engine.sheet.model import Cell
from engine.sheet.names import V_BLANK, V_DATE, V_MARKER, V_NUMBER, V_PERIOD
from engine.sheet.values import parse_number, serial_to_date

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


def number_text(value: float | int | Decimal) -> str:
    """A number as exact text: 36.0 is "36", 0.1 is "0.1"."""
    return canonical_decimal(Decimal(str(value)))


def bands_name(bands: tuple[float, ...]) -> str:
    """Stated ranges by their edges, lowest first, an open last one a plus: (0, 18, 30, 50, inf) is "0|18|30|50|+"."""
    return "|".join("+" if edge == math.inf else number_text(edge) for edge in bands)


def bands_named(name: str) -> tuple[float, ...]:
    """bands_name's inverse."""
    return tuple(math.inf if edge == "+" else float(edge) for edge in name.split("|"))


def band_labels(bands: tuple[float, ...]) -> tuple[str, ...]:
    """Each range as a question writes it: "0-18", "18-30", "30-50", "50+"."""
    edges = [number_text(edge) for edge in bands if edge != math.inf]
    return tuple(f"{low}-{high}" for low, high in zip(edges, edges[1:])) + ((f"{edges[-1]}+",) if bands[-1] == math.inf else ())


def band_of(number: float | None, bands: tuple[float, ...]) -> str | None:
    """The stated range a number is in, or None outside them all. An edge two ranges share is the lower one's: 18 is
    in "0-18", as a range written "0-18" holds its own end, and the lowest edge is in the first."""
    if number is None or number < bands[0]:
        return None
    for label, high in zip(band_labels(bands), bands[1:]):
        if number <= high:
            return label
    return None


def cell_number(cell: Cell | None) -> float | None:
    """A number column reads numbers; every other cell is blank for a measure, so a text NaN among figures neither counts nor stops a sum. A date is not a number."""
    if cell is None or cell.kind != V_NUMBER or isinstance(cell.value, bool):
        return None
    return float(cell.value)


DURATION = re.compile(r"(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(\.\d+)?")


def duration_seconds(text: str) -> float | None:
    """A time written as h:mm:ss, m:ss or m:ss.f ("2:05:31", "35:00", "1:23.45") as one number of its smallest unit:
    h:mm:ss reads as seconds, a:b as a * 60 + b. The same reading for a sheet's cells and a question's words, so "at
    least 35:00" keeps the cells it says. A clock time with am or pm is not one. None when the text is no such time."""
    m = DURATION.fullmatch(text.strip())
    if m is None:
        return None
    first, second, third, fraction = m.groups()
    value = int(first) * 3600 + int(second) * 60 + int(third) if third else int(first) * 60 + int(second)
    return value + (float(fraction) if fraction else 0.0)


def duration_numbers(texts: list[str | None]) -> list[float | None] | None:
    """A text column's cells as durations, when at least 4 in 5 of its 3 or more filled cells are one (a race time, a
    time spent): each cell's duration, or None. None when the column is no such column."""
    filled = [text for text in texts if text is not None]
    if len(filled) < 3:
        return None
    read = [None if text is None else duration_seconds(text) for text in texts]
    return read if sum(value is not None for value in read) * 5 >= len(filled) * 4 else None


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


# A time of day as a day cell writes it: hours on the 24-hour clock and minutes, with seconds where written, after the
# day ("2023-01-07T17:23:11.000", "4/27/1966 14:30"), and nothing after it but a zone written in marks and digits ("Z",
# "+05:30"). A time a word follows (a 12-hour clock's mark, a zone's name) is not read: telling the half of the day
# takes the word, and no word of any language is read here.
_TIME_WRITTEN = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?::\d{2}(?:[.,]\d+)?)?")
_TIME_ZONE = re.compile(r"(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?)?")
DAY_SECONDS = 86400


def cell_time(cell: Cell | None) -> int | None:
    """The time of day a day cell writes, in minutes after midnight: the time it writes after its day (17:23 is 1043;
    "00:00" written is midnight, 0) or a serial day's fraction (0.75 is 18:00). None for a cell that writes no time
    (a day alone, a whole serial day: a submission whose day alone is known was made at no hour the question can
    keep), for a cell that is no day, and for one whose time a word follows. Until 2026-12-23 no reading of a cell
    kept its time: "how many respondents have a submitted at before 6 am" counted every line."""
    seconds = cell_seconds(cell)
    return None if seconds is None else seconds // 60


def cell_seconds(cell: Cell | None) -> int | None:
    """The time of day a day cell writes, in seconds after midnight, as cell_time reads it (17:23:11 is 62591), the
    seconds written after the minutes, a fraction of a second dropped; None where cell_time reads none. Lines taken by a
    column's latest times read them to the second (language.Taken.by): the ten latest trips by tpep pickup datetime,
    three of them in one minute, read to the minute took another trip's distance (the generated sweep over DataBench's
    training tables, 2026-12-23)."""
    if cell is None or cell.kind != V_DATE:
        return None
    raw = cell.raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if not math.isfinite(raw):
            return None
        seconds = round((raw - math.floor(raw)) * DAY_SECONDS)     # to the second, so 17:00 (0.7083...) is not 16:59
        return min(seconds, DAY_SECONDS - 1) if seconds else None
    if not isinstance(raw, str):
        return None
    if ":" not in raw:
        return None
    written = _TIME_WRITTEN.search(raw)
    if written is None or int(written[1]) > 23 or int(written[2]) > 59 or not _TIME_ZONE.fullmatch(raw[written.end():].strip()):
        return None
    parts = written[0].split(":")
    second = min(int(parts[2][:2]), 59) if len(parts) > 2 else 0
    return int(written[1]) * 3600 + int(written[2]) * 60 + second


def cell_text(cell: Cell | None) -> str | None:
    """A cell as an answer shows it: a number as exact text, a date as its ISO day, anything else as the sheet wrote it, spaces cleaned. A blank is None."""
    if cell is None or cell.kind == V_BLANK:
        return None
    if cell.kind == V_NUMBER and not isinstance(cell.value, bool):
        if isinstance(cell.raw, str) and parse_number(cell.raw) is None:     # "1,370 tons": its number read, its words shown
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


# ------------------------------------------------------------------------------------------------------------ units
def stated_number(text: str, percent_column: bool = False) -> float | None:
    """A number a question states, as the cells store it: 10% is 0.1, $1,000 is 1000, 30M is 30000000. A bare 10 against a percent column reads 0.1, since percent cells hold fractions."""
    reading = parse_number(text.strip())
    if reading is None:
        return None
    if percent_column and not reading.percent and abs(reading.value) > 1:
        return reading.value / 100.0
    return reading.value


def share_forms(value: float) -> tuple[float, ...]:
    """A share may be stated either way: the fraction, and the percent it is."""
    return (value, value * 100.0)

