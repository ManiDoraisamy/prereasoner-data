"""The semantics a program does not choose: one reading of a cell, and of a number a question states. No word of any language: a question's sign, period and unit words are the learned readers' to read.

Each rule here came from running 186 hand-written programs over real workbooks and flipping the rule to see which answers depend on it (design/program_language.txt, section 4). SEMANTIC_COUNTS holds those question counts beside the
rule, so a read-as line or a test can cite why a rule is what it is. No score reaches this module: the same slots always give the same program and the same answer.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from typing import NamedTuple

from engine.numeric import canonical_decimal, hundredth
from engine.program.names import ENDS, GRAIN_HALF, GRAIN_QUARTER, GRAIN_WEEK, STARTS
from engine.program.names import (SEM_BLANKS, SEM_FOLD, SEM_MIXED, SEM_PARTIAL, SEM_PERIODS, SEM_PRINTED, SEM_REPEATED, SEM_SIGNS, SEM_TIES, SEM_UNITS)
from engine.sheet.model import Cell
from engine.sheet.names import OPENS, V_BLANK, V_DATE, V_MARKER, V_NUMBER, V_PERIOD
from engine.sheet.values import DURATION, HOUR_SECONDS, clock_seconds, column_times, digits_kept, duration_seconds, parse_number, serial_to_date, stamp_seconds, writes_number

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

WEEKDAY, WEEKEND = "Weekday", "Weekend"     # the two groups of names.GRAIN_WEEKEND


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


# The scripts that write no space between words (Thai, Lao, Burmese, Khmer, Japanese, Chinese): each of their characters
# is a word of its own here, so a text of theirs is found wherever it stands
_UNSPACED = re.compile("([\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff])")
_BETWEEN_WORDS = re.compile(r"[\W_]+")


def spaced(text: object) -> str:
    """A text as its words, in any script: folded, every run of characters that belong to no word (a space, a comma, an
    apostrophe) one space, and one more at each end. A letter's marks belong to its word. "Crazy in Love, Again" is
    " crazy in love again ", which holds " love " where " the glove maker " does not. " " for a text of no word."""
    body = fold(text)
    if body.isascii():
        words = _BETWEEN_WORDS.sub(" ", body).strip()
    else:
        words = " ".join("".join(letter if _of_a_word(letter) else " " for letter in _UNSPACED.sub(r" \1 ", body)).split())
    return f" {words} " if words else " "


def _of_a_word(letter: str) -> bool:
    return letter.isalnum() or unicodedata.category(letter)[0] == "M"


def is_worded(text: object) -> bool:
    """Whether a text can stand in a cell as words of its own: it begins and ends with a character of a word. "C++" does
    not: as its words it is "c", which other cells hold too."""
    body = fold(text)
    return bool(body) and _of_a_word(body[0]) and _of_a_word(body[-1])


def holds_words(cell: str, words: str, place: str) -> bool:
    """Whether a cell holds a text as words of its own, both as ``spaced`` writes them: anywhere, first or last."""
    return cell.startswith(words) if place == STARTS else cell.endswith(words) if place == ENDS else words in cell


def number_text(value: float | int | Decimal) -> str:
    """A number as exact text: 36.0 is "36", 0.1 is "0.1"."""
    return canonical_decimal(Decimal(str(value)))


def exact(number: float | int | Decimal) -> Fraction:
    """A stated number exactly: a multiple of a third as the fraction it is, since no decimal ends on one ("more than a
    third of the orders" over a table where exactly a third are: held against 0.3333333333333333 the programs' decimals
    stood above it, and the sheets said yes under an answer of no); any other as its one decimal (number_text)."""
    third = Fraction(number).limit_denominator(3)
    return third if third.denominator == 3 and float(third) == number else Fraction(number_text(number))


# A number's digits as a question writes them: its thousands parted by commas ("1,000", or "10,00,000" as India parts
# them), or plain. A comma between other digits parts the numbers of a list: "grades 6,7,8" is three numbers, and until
# 2026-12-26 it was read as one that is no number, so none was.
DIGITS_WRITTEN = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d{1,2}(?:,\d{2})+,\d{3}(?!\d)|\d+)"


def number_words(number: float | int | Decimal) -> str:
    """A stated number as a line words it: "1/3", or its one exact decimal."""
    held = exact(number)
    return str(held) if held.denominator == 3 else number_text(number)


class Band(NamedTuple):
    """A range of numbers as a question states it, from ``low`` to ``high``, an open end infinite.
    held   whether an open range holds the end it writes, as "50+" and "up to 17" do and "over 50" and "under 18" do not;
           a range of two ends holds both.
    apart  whether numbers lie between it and the next that neither holds: "1980-1985 and 1995-1999" says nothing of 1990.
    way    how its ends are written: as plain numbers, a figure of a hundredth in percent (AS_PERCENT: 0.25 is "25%"), or
           a number of seconds or of hours as a clock writes a length of time (AS_SECONDS "0:05:00", AS_HOURS "8:15")."""
    low: float
    high: float
    held: bool = True
    apart: bool = False
    way: str = ""


AS_PERCENT, AS_SECONDS, AS_HOURS = "%", "::", ":"


def _end_text(number: float, way: str) -> str:
    """One end of a range as its way writes it; a length of time of a part of a second, or a part of a minute in hours,
    as the plain number."""
    size, sign = abs(number), "-" if number < 0 else ""
    if way == AS_PERCENT:
        return f"{number_text(float(Decimal(repr(number)).scaleb(2)))}%"
    if way == AS_SECONDS and float(size).is_integer():
        return f"{sign}{int(size) // 3600}:{int(size) // 60 % 60:02d}:{int(size) % 60:02d}"
    if way == AS_HOURS and float(minutes := round(size * 60, 6)).is_integer():
        return f"{sign}{int(minutes) // 60}:{int(minutes) % 60:02d}"
    return number_text(number)


def _end_named(text: str) -> tuple[float, str]:
    """_end_text's inverse: (the number, the way)."""
    if text.endswith("%"):
        return hundredth(float(text[:-1])), AS_PERCENT
    if ":" in text:
        sign, parts = -1 if text.startswith("-") else 1, [int(part) for part in text.lstrip("-").split(":")]
        return (sign * float(parts[0] * 3600 + parts[1] * 60 + parts[2]), AS_SECONDS) if len(parts) > 2 else (sign * float(Fraction(parts[0] * 60 + parts[1], 60)), AS_HOURS)
    return float(text), ""


def bands_name(bands: tuple[Band, ...]) -> str:
    """Stated ranges by their ends, lowest first, an open end left out and marked where the range does not hold it: "under
    18, 18-30 or over 50" is "..<18|18..30||50<..", its last two standing apart."""
    ends = ("..".join(("" if math.isinf(band.low) else _end_text(band.low, band.way) + "<" * (not band.held),
                       "" if math.isinf(band.high) else "<" * (not band.held) + _end_text(band.high, band.way))) for band in bands)
    return "".join(f"{spelled}{'||' if band.apart else '|'}" for spelled, band in zip(ends, bands)).rstrip("|")


def bands_named(name: str) -> tuple[Band, ...]:
    """bands_name's inverse. Of ranges put on a column's own scale, those of the column (own_ranges)."""
    parts = re.split(r"(\|\|?)", name.partition("=")[0].partition(" ")[0])
    out = []
    for spelled, apart in zip(parts[::2], [*parts[1::2], ""]):
        (low, low_way), (high, high_way) = (_end_named(end.strip("<")) if end else (None, "") for end in spelled.split(".."))
        out.append(Band(-math.inf if low is None else low, math.inf if high is None else high, "<" not in spelled, apart == "||", low_way or high_way))
    return tuple(out)


def own_ranges(bands: tuple[Band, ...], stated: str) -> str:
    """The ranges a question states (``stated``: bands_name of them, with the unit it states them in: "..<5|5..15
    minutes") as one column's own figures hold them, spelled with what was stated: "..<0:05:00|0:05:00..0:15:00=..<5|5..15
    minutes". By the one a line's figure is in is read, by the other the question (stated_ranges)."""
    own = bands_name(bands)
    return own if own == stated else f"{own}={stated}"


def stated_ranges(spelled: str) -> str:
    """The ranges as the question states them, of a spelling own_ranges makes."""
    return spelled.rpartition("=")[2]


def band_label(band: Band) -> str:
    """A range as a question writes it: "0-18", "10%-25%"; an open one by its one end, "50+" or ">50", "<=17" or "<18"; one
    of a number alone by it, "0"."""
    low, high = (_end_text(end, band.way) if math.isfinite(end) else "" for end in band[:2])
    if low == high:
        return low
    if not high:
        return f"{low}+" if band.held else f">{low}"
    if not low:
        return f"{'<=' if band.held else '<'}{high}"
    return f"{low}{'-' if band.low >= 0 else ' to '}{high}"


def band_labels(bands: tuple[Band, ...]) -> tuple[str, ...]:
    """Each range as a question writes it: "<18", "18-30", "30-50", "50+"."""
    return tuple(map(band_label, bands))


def band_of(number: float | None, bands: tuple[Band, ...]) -> str | None:
    """The stated range a number is in, or None outside them all: the first that holds it, so that an end two ranges share
    is the lower one's (18 is in "0-18", as a range written "0-18" holds its own end, and in "18-30" after "<18"). A
    number between a range and the next, where that one begins at the next number written, is the lower one's: 34.5 is in
    "18-34" before "35-54". Between two that stand apart it is in neither, and a number alone holds no other."""
    if number is None:
        return None
    for at, band in enumerate(bands):
        after = bands[at + 1].low if at + 1 < len(bands) and not band.apart and band.low < band.high else band.high
        if (number > band.low or band.held and number == band.low) and (number < band.high or band.held and number == band.high or band.high <= number < after):
            return band_label(band)
    return None


def width_band(number: float | None, width: float, whole: bool) -> str | None:
    """The one of equally wide ranges, counted from 0, a number is in: "20-29" of whole numbers in tens, "20 to <30"
    where a number of the column is no whole one."""
    if number is None:
        return None
    step = Decimal(str(width))
    low = (Decimal(str(number)) / step).to_integral_value(ROUND_FLOOR) * step
    high = low + step
    if not whole:
        return f"{number_text(low)} to <{number_text(high)}"
    return number_text(low) if width == 1 else band_label(Band(float(low), float(high - 1)))


def day_group(day: str | None, grain: str) -> str | None:
    """The group an ISO day falls in under a grain no column lists (names.DAY_GROUPS): its quarter "2023-Q1", its
    half-year "2023-H1", the Monday its week begins on "2023-04-17", or whether it is a weekday or in a weekend."""
    if day is None:
        return None
    if grain in (GRAIN_QUARTER, GRAIN_HALF):
        part = (int(day[5:7]) - 1) // (3 if grain == GRAIN_QUARTER else 6) + 1
        return f"{day[:4]}-{'Q' if grain == GRAIN_QUARTER else 'H'}{part}"
    held = date.fromisoformat(day[:10])
    if grain == GRAIN_WEEK:
        monday = held.toordinal() - held.weekday()
        return None if monday < 1 else date.fromordinal(monday).isoformat()
    return WEEKEND if held.weekday() >= 5 else WEEKDAY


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
    """The same in seconds after midnight: the time a word tells, which the workbook's loading laid on the cell
    (Period.clock: engine/program/dates.py clock_times), or the one it writes (values.stamp_seconds)."""
    if cell is None or cell.kind != V_DATE:
        return None
    return cell.period.clock if cell.period is not None and cell.period.clock is not None else stamp_seconds(cell.raw)


def cell_text(cell: Cell | None) -> str | None:
    """A cell as an answer shows it: a number as exact text, or as the sheet wrote it where that would not give its digits back (values.digits_kept), a
    date as its ISO day, anything else as the sheet wrote it, spaces cleaned. A blank is None."""
    if cell is None or cell.kind == V_BLANK:
        return None
    if cell.kind == V_NUMBER and not isinstance(cell.value, bool):
        if isinstance(cell.raw, str) and (not writes_number(cell.raw) or digits_kept(cell.raw)):     # "1,370 tons": its number read, its words shown; "02139": its own digits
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
