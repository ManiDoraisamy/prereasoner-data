"""Dates a sheet writes as text, typed as days once, when the workbook is loaded.

The sheet compiler types a cell as a day only when it is written in digits in a few forms (engine/sheet/values.py
parse_period); "March 23 2021", "25-Sep-2024", "Oct22" and "1999/07/01" stay text, so no date condition, range or order
can be built on their column. A month's name is the model's to read, never a list here.
Closed questions to the Decisions API (engine/llm.py decide), at most two rounds per column:

  1. per text column not typed as days whose examples hold a digit: does it hold calendar dates written as text?
  2. per distinct word of such a column: which month does it name (01 to 12, or none)? Each cell is then parsed by rule:
     its one month word, its first four-digit group as the year, its first one- or two-digit group as the day.

A cell written in digits alone (three groups, one a four-digit year, before any time of day; or two, "9/14") is parsed by
rule. Whether the month or the day comes first in one with its year last, or with none, is its column's own cells' to show
(engine/sheet/values.py days_first), then its table's and its workbook's; where none does, the API is asked that once for
the workbook, shown the column with its header and what stands beside it (_DayOrder). So are the days in digits the compiler
did type, which it reads month first where their column shows no order.

A time of day a word stands beside ("17:20 Uhr", "\uc624\ud6c4 5:20") takes the word to read: one call asks each such word of
the workbook which half of the day it puts the time in, and each cell's time is read by rule (clock_times). The twelve-hour
clock's own marks are read by rule alone (values.marked_seconds).

``typed_dates`` returns cell text -> the ISO day or month it names, a day no cell of its column gives a year written
"--02-21", and the time of day a word tells; engine/sheet compile_workbook(workbook, days) then reads every cell of that text
as that period, keeping its own text, and the times are laid on the cells (engine/program/answer.py prepare).
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import NamedTuple

from engine.llm import decide
from engine.program.catalog import Catalog, CatalogTable
from engine.sheet.compiler import MONTH_ALONE, heading_years
from engine.sheet.grid import clean
from engine.sheet.names import V_DATE
from engine.sheet.values import TWELVE_HOURS, day_first_period, days_first, full_year, marked_seconds, unmarked, year_last

COLUMN_QUESTION = ("Does this column hold calendar dates or date-times written as text (a day, or a month with its year)? other for "
                   "anything else: names, codes, amounts, plain years, durations.")
COLUMN_OPTIONS = {"date": "calendar dates or date-times written as text", "other": "anything else"}
COLUMNS_MOST = 60          # text columns asked about per workbook
EXAMPLES = 5               # a column's examples in the column question and the month question
ORDER_EXAMPLES = 8         # a column's examples in the order question and the short-year question
BESIDE_COLUMNS = 12        # the columns shown beside it in the order question, and each one's examples
BESIDE_EXAMPLES = 3
EXAMPLE_CHARS = 40
HEADER_CHARS = 60
YEARS = (1600, 2199)       # a column whose every figure is a whole number in this span is one of plain years

LEAP_YEAR = 2004           # a year with every day of any year: "February 29" is a day of some year

TIME_OF_DAY = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,]\d+)?)?")
DIGITS = re.compile(r"\d+")
WORD = re.compile(r"[^\W\d_]+")      # a run of letters of any script
DAY_AND_MONTH = re.compile(r"(\d{1,2})/(\d{1,2})")
DAYS_RUN = re.compile(r"(?<!\d)(\d{1,2})[^\W\d_]{0,2}\s*[-–—/]\s*(\d{1,2})(?!\d)")     # "4–5" of "November 4–5, 1835", "5th-9th"
SHORT_YEAR_LAST = re.compile(r"(?<!\d)\d{2}\W*$")      # "25-Sep-24", "Sep 5 '09"
ORDER_QUESTION = "These dates are written in digits with {year}. Which comes first in them: the month or the day of the month?"
ORDER_OPTIONS = {"month": "the month comes first", "day": "the day of the month comes first"}

# A time of day with a word beside it ("16.05.2024 21:48 Uhr", "2024. 5. 22. \uc624\ud6c4 5:20:00") was not read at all: "when
# was badge V210 scanned" gave the day alone, and "which badge was scanned last" everyone of the last day (the generated
# questions over sheets of times, 2026-12-25). Asked of each such word of the workbook, as each month's name is; a word
# that names neither half (a zone's name, "Uhr") leaves the time as it is written.
MARK_QUESTION = ("In these cells the mark stands beside a time of day. Which half of the day does it put that time in, as the marks of a "
                 "twelve-hour clock do, in any language? none if it names neither half (a time zone, a word for hours).")
MARK_OPTIONS = {"before": "the half before noon, from midnight on", "after": "the half from noon on, to midnight"}
NO_HALF = "none"
MARK_FLOOR = 0.9           # a mark read less firmly leaves its cells their day alone: the Swedish "fm" and "em" at 0.70 and 0.50, each the
#                            wrong half, and the Vietnamese "SA" and "CH" as neither at 0.67 and 0.56; AM and PM, their Korean, Chinese,
#                            Greek, Turkish, German and Spanish and the zones asked stood at 0.97 and above (2026-12-25)
NOON = 12                  # the hour a twelve-hour clock writes first in either half: 12:30 before noon is 0:30
MARK_DOTS = re.compile(r"(?<![^\W\d_])([^\W\d_])\.\s?(?=[^\W\d_](?![^\W\d_]))")     # "p. m." is the one mark "pm"
WORD_BEFORE = re.compile(r"([^\W\d_]+)\W*$")
ISO_MARKS = frozenset({"T", "Z"})     # the letters the date format itself writes around a time ("2024-05-22T08:30:00Z"), no words

WORDS_MOST = 80            # distinct words of one column asked which month they name, and of a workbook which half of the day
MONTH_QUESTION = "Which month of the year does this word name, in any language, in full or shortened? none if it names no month."
SHORT_YEAR_QUESTION = ("In these dates one two-digit number stands beside the month. What is it? y20 = a year of this century (20xx); "
                       "y19 = a year of the last century (19xx); day = the day of the month.")
SHORT_YEAR_OPTIONS = {"y20": "a year of 20xx", "y19": "a year of 19xx", "day": "the day of the month"}


def _examples(table: CatalogTable, position: int, most: int = EXAMPLES) -> list[str]:
    """A column's first distinct filled cells, clipped."""
    out: list[str] = []
    for text in table.texts[position]:
        if text and text not in out:
            out.append(str(text)[:EXAMPLE_CHARS])
        if len(out) >= most:
            break
    return out


def _as_written(table: CatalogTable, position: int) -> list[str]:
    """A column's examples as its cells write them: a cell typed as a day shows its own text, not the day read of it."""
    if not any(table.days[position]):
        return _examples(table, position)
    raws = (cell.raw for line in table.lines if (cell := line.cells.get(position)) is not None)
    out: list[str] = []
    for text in (str(raw)[:EXAMPLE_CHARS] for raw in raws if isinstance(raw, str)):
        if text not in out:
            out.append(text)
        if len(out) >= ORDER_EXAMPLES:
            break
    return out or _examples(table, position)


def _mixed(text: str) -> bool:
    """Digits with letters or date marks: a cell that may write a date."""
    return any(ch.isdigit() for ch in text) and any(ch.isalpha() or ch in "/-:" for ch in text)


def _beside_years(table: CatalogTable, position: int) -> list[str]:
    """The first distinct cells that may write a date in a column of plain years, clipped: "Jun 30, 2021" of a column
    that writes most contracts' ends as "2021". Its first cells are years, so it was never asked about, and "how many
    contracts run out in 2021" left out the 646 that write the day (Fifa: 4,558 for 5,204). None for any other column."""
    numbers = table.numbers[position]
    held = [number for number in numbers if number is not None]
    if not held or any(number != int(number) or not YEARS[0] <= number <= YEARS[1] for number in held):
        return []
    texts = (str(text) for text, number, day in zip(table.texts[position], numbers, table.days[position]) if text and number is None and day is None)
    return [text[:EXAMPLE_CHARS] for text in dict.fromkeys(texts) if _mixed(text)][:EXAMPLES]


def date_columns(catalog: Catalog) -> list[tuple[CatalogTable, int]]:
    """(table, position) of each text column the API reads as dates written as text: one call, one question per column
    not typed as days whose examples mix digits with letters or date marks; and one more call for the columns of plain
    years some of whose other cells do (_beside_years), so that the first asks of every other workbook what it asked."""
    asked: list[tuple[CatalogTable, int, list[str]]] = []
    beside: list[tuple[CatalogTable, int, list[str]]] = []
    for table in catalog.tables:
        for position in range(len(table.columns)):
            examples = _examples(table, position)
            if not any(table.days[position]) and len(examples) >= 2 and any(_mixed(e) for e in examples):
                asked.append((table, position, examples))
            elif len(examples := _beside_years(table, position)) >= 2:
                beside.append((table, position, examples))
    return _read_as_dates(asked) + _read_as_dates(beside)


def _read_as_dates(columns: list[tuple[CatalogTable, int, list[str]]]) -> list[tuple[CatalogTable, int]]:
    """Of columns with their examples, the ones the API reads as dates written as text: one call for them all."""
    held = {f"c{at:03d}": column for at, column in enumerate(columns[:COLUMNS_MOST])}
    if not held:
        return []
    state = {"columns": {key: {"header": table.columns[position].name[:HEADER_CHARS], "examples": examples} for key, (table, position, examples) in held.items()}}
    questions = {key: {"instructions": f"Column {key}. {COLUMN_QUESTION}", "criteria": dict(COLUMN_OPTIONS)} for key in held}
    return [held[key][:2] for key, p in decide(state, questions).fields.items() if p["date"] > p["other"]]


def _day_of(text: str, marks: Collection[str] = ()) -> str:
    """What a cell writes before its time of day, without the word beside the time where it is one of ``marks``."""
    if (written := TIME_OF_DAY.search(text)) is None:
        return text
    date = text[:written.start()]
    beside = WORD_BEFORE.search(MARK_DOTS.sub(r"\1", date)) if marks else None
    return MARK_DOTS.sub(r"\1", date)[:beside.start()] if beside is not None and beside[1].casefold() in marks else date


def _digit_parts(text: str, marks: Collection[str] = ()) -> tuple[int, int, int, bool] | None:
    """(first, second, year, year first) of a date written in digits alone before any time of day and the word beside it
    (``marks``): three groups with one four-digit year, or None. "01/02/1947 - 12:00" is (1, 2, 1947, False);
    "1999/07/01" is (7, 1, 1999, True)."""
    date = _day_of(text, marks)
    if any(ch.isalpha() for ch in date):
        return None
    groups = DIGITS.findall(date)
    if len(groups) != 3 or sum(len(group) == 4 for group in groups) != 1 or len(groups[1]) == 4:
        return None
    first = len(groups[0]) == 4
    a, b = (int(groups[1]), int(groups[2])) if first else (int(groups[0]), int(groups[1]))
    return a, b, int(groups[0] if first else groups[2]), first


def _figures_alone(text: str) -> tuple[int, int, None, bool] | None:
    """The two figures of a date written as a month and a day alone ("9/14"), as _digit_parts gives those of one with a year."""
    return (int(held[1]), int(held[2]), None, False) if (held := DAY_AND_MONTH.fullmatch(unmarked(text))) else None


def _in_digits(texts: Iterable[str], marks: Collection[str] = ()) -> dict[str, tuple[int, int, int | None, bool]]:
    """{cell text: its figures} of the cells of one column written in digits alone (_digit_parts); a column that writes none
    of them with a year writes days of a year it does not say (_figures_alone)."""
    texts = list(texts)
    return ({text: held for text in texts if (held := _digit_parts(text, marks)) is not None}
            or {text: held for text in texts if (held := _figures_alone(text)) is not None})


def digit_dates(parts: Mapping[str, tuple[int, int, int | None, bool]], day_first: bool) -> dict[str, str]:
    """{cell text: ISO day} for the cells of one column written in digits alone (_in_digits), parsed by rule. With the year
    first the month follows it; with the year last, or with none ("9/14", a day of a year the column does not say:
    "--09-14"), a figure above 12 is the day, and day_first says which is where neither is."""
    out = {}
    for text, (a, b, year, first) in parts.items():
        month, day = (b, a) if not first and (a > 12 or (day_first and b <= 12)) else (a, b)
        if (named := _day_named(year, month, day)) is not None:
            out[text] = named
    return out


def _figures(date: str) -> tuple[list[str], list[str]]:
    """(its year, its one- and two-digit groups) of a text that names one month. A run of days in it is the day it begins:
    "14–17 Jan" is 14 January. Of two short figures the one that closes the text is the year, 2024 of "25-Sep-24" and 2009
    of "Sep 5 '09" (values.full_year): so a sheet's program writes a day into a CSV, and a column of them stayed texts,
    with no month, no year and no order (2026-12-25)."""
    date = DAYS_RUN.sub(lambda run: run[1] if int(run[1]) < int(run[2]) else run[0], date)
    groups = DIGITS.findall(date)
    four, short = [group for group in groups if len(group) == 4], [group for group in groups if len(group) <= 2]
    if not four and len(short) == 2 and SHORT_YEAR_LAST.search(date):
        return [str(full_year(short[1]))], short[:1]
    return four, short


def _begins(date: str, month_of: dict[str, str]) -> tuple[str, list[str], list[str]] | None:
    """(month, its year, its day) of the day a stretch of days written with both its months begins, as _figures gives those
    of a day: "28 Aug – 2 Sep 2013" begins on 28 August 2013, "6 May - 31 May" on 6 May, "December 28 – January 3, 2011"
    on 28 December 2010, the one year written being its end's. None for a text that names no month, one alone or more than
    two, or whose first day cannot be told from its second."""
    words = [word for word in WORD.finditer(date) if word.group().casefold() in month_of]
    if len(words) != 2:
        return None
    before, between, after = (DIGITS.findall(part) for part in (date[:words[0].start()], date[words[0].end():words[1].start()], date[words[1].end():]))
    first, last = (month_of[word.group().casefold()] for word in words)
    day = [group for group in before or between if len(group) <= 2][:1]
    if not before and bool(day) != any(len(group) <= 2 for group in after):      # "May – 5 June": the day is June's
        return None
    if year := [group for group in (*before, *between) if len(group) == 4][:1]:
        return first, year, day
    ends = [group for group in after if len(group) == 4][:1]
    return first, [f"{int(ends[0]) - (first > last):04d}"] if ends else [], day


def _day_named(year: int | None, month: int, day: int) -> str | None:
    """A day as the ISO text the compiler reads (values.typed_period): "2013-02-21", or "--02-21" with no year; None
    where the calendar has no such day."""
    try:
        named = dt.date(LEAP_YEAR if year is None else year, month, day).isoformat()
    except ValueError:
        return None
    return MONTH_ALONE + named[5:] if year is None else named


def worded_dates(texts: list[str], examples: list[str]) -> dict[str, str]:
    """{cell text: ISO day or month} for the cells of one column that write the month as a word, parsed by rule from one
    reading of the column's words: each distinct word of the column is asked once which month it names (01 to 12 or
    none), so the same word gives the same month in every cell. A cell with one month word reads its first four-digit
    group as the year, or the two figures that close it after a day ("25-Sep-24"), and its first one- or two-digit group
    from 1 to 31 as the day (none: the month alone; _figures). Where the cells hold a month word and a single two-digit
    number and no year ("Oct22"), the API is asked once for the column whether that number is a year of 20xx, of 19xx, or
    a day; a day of a column none of whose cells writes a year ("February 21", "Mar 30†") is a day of a year the sheet
    does not say, "--02-21". Until 2026-12-25 it was left a text, and a season's races had no months and no order. A
    stretch of days is the day it begins, one over two months too (_begins): left a text among other days, it was on no
    line of its year or its month, and "how many battles were there in 1836" left out the siege of "February 23 – March 6,
    1836", with no warning (WikiTableQuestions csv/204-csv/429.csv, 2026-12-25). One from a year to another ("May 1861 –
    June 1864") is a term, as much its end as its beginning, and a column most of whose cells are terms stays texts.
    Asking the API every cell's month and day gave the wrong month in about 1 cell of 100 (9 of 1,377 and 8 of 749
    against an independent parser, decisions-probe-20261118)."""
    dates = {text: unmarked(text[:match.start()] if (match := TIME_OF_DAY.search(text)) else text) for text in texts}
    words: dict[str, str] = {}
    for date in dates.values():
        for word in WORD.findall(date):
            words.setdefault(word.casefold(), word)
    if not words:
        return {}
    month_of = _month_words(words, examples)
    read, stretches, terms, runs = {}, {}, 0, False
    for text, date in dates.items():
        if (begins := _begins(date, month_of)) is not None:
            stretches[text] = begins
            terms += len({group for group in DIGITS.findall(date) if len(group) == 4}) > 1
        elif len(named := {month_of[word.casefold()] for word in WORD.findall(date) if word.casefold() in month_of}) == 1:
            read[text] = (named.pop(), *_figures(date))
            runs |= DAYS_RUN.search(date) is not None
    if terms * 2 <= len(read) + len(stretches):
        read.update(stretches)
        runs |= bool(stretches)
    century = None
    if not runs and any(not four and len(short) == 1 for _, four, short in read.values()):      # beside a run of days a figure is a day
        number = decide({"column examples": list(examples)[:ORDER_EXAMPLES]},
                        {"number": {"instructions": SHORT_YEAR_QUESTION, "criteria": dict(SHORT_YEAR_OPTIONS)}}).fields["number"]
        century = max(number, key=number.get)
    with_year = any(four for _, four, _ in read.values())
    out = {}
    for text, (month, four, short) in read.items():
        days = [int(group) for group in short if 1 <= int(group) <= 31]
        if four:
            year = four[0]
        elif len(short) == 1 and century in ("y20", "y19"):
            year, days = century[1:] + short[0].zfill(2), []
        elif len(short) == 1 and days and not with_year:
            if (named := _day_named(None, int(month), days[0])) is not None:
                out[text] = named
            continue
        else:
            continue
        out[text] = (_day_named(int(year), int(month), days[0]) if days else None) or f"{year}-{month}"
    return out


def _month_words(words: dict[str, str], examples: list[str]) -> dict[str, str]:
    """{folded word: "MM"} for the words (folded -> as written) the API reads as naming a month: one call, one question
    per word, at most WORDS_MOST words."""
    listed = list(words.items())[:WORDS_MOST]
    months = {f"o{month:02d}": f"{month:02d}" for month in range(1, 13)}
    keys = list(_word_keys())[:len(listed)]
    questions = {key: {"instructions": f'The word "{shown}". {MONTH_QUESTION}', "criteria": {**months, "none": "no month"}}
                 for key, (_, shown) in zip(keys, listed)}
    fields = decide({"column examples": list(examples)[:EXAMPLES]}, questions).fields
    month_of = {}
    for key, (folded, _) in zip(keys, listed):
        p = fields[key]
        best = max(months, key=lambda option: p.get(option, 0.0))
        if p.get(best, 0.0) > p.get("none", 0.0):
            month_of[folded] = months[best]
    return month_of


SECTION_MONTH_TEXTS_MOST = 40     # distinct cells of one column under year headings; more and it holds no months alone


def section_months(catalog: Catalog, typed: dict[str, str]) -> dict[str, str]:
    """{cell text: "--MM"} for the text cells that name a month and no year (no digit) on lines under a heading that
    names one year (engine/sheet/compiler.py heading_years): "January" under "Year 2024", "August (r)" under "2026". The
    sheet compiler gives each such line its heading's year (compiler._section_months). The words are read as
    worded_dates reads them, one call for the workbook; only columns not typed as days with 3 to
    SECTION_MONTH_TEXTS_MOST distinct such cells are asked about."""
    texts: list[str] = []
    examples: list[str] = []
    for table in catalog.tables:
        years = heading_years(table.lines)
        for position in range(len(table.columns)):
            if any(table.days[position]):
                continue
            column = [table.texts[position][i] for i, line in enumerate(table.lines) if (line.tab, line.row) in years]
            held = [text for text in dict.fromkeys(column) if text and text not in typed and not any(ch.isdigit() for ch in text) and WORD.search(text)]
            if 3 <= len(held) <= SECTION_MONTH_TEXTS_MOST:
                texts.extend(text for text in held if text not in texts)
                examples = examples or held[:EXAMPLES]
    if not texts:
        return {}
    words: dict[str, str] = {}
    for text in texts:
        for word in WORD.findall(text):
            words.setdefault(word.casefold(), word)
    month_of = _month_words(words, examples)
    out = {}
    for text in texts:
        named = {month_of[word.casefold()] for word in WORD.findall(text) if word.casefold() in month_of}
        if len(named) == 1:
            out[text] = MONTH_ALONE + named.pop()
    return out


class _DayOrder:
    """Which of the two figures before the year is the day, in each column of a workbook whose days are written in digits with
    the year last or with none: what the column's own cells show (values.days_first), else its table's other days, else the
    workbook's (a rota with a tab a week shows it in most weeks), else the API's answer to one question about the first
    column that needs it, shown its header and what stands beside it: the language of a sheet, its currency and its places
    say who wrote it. Shown the dates alone the API told the two orders apart no better than a coin (0.36 to 0.66, right or
    wrong), and ten invoices of a German sheet and ten bookings in Leeds, Bath and York were read month first with no
    warning; shown the rest it gave the day 0.71 to 0.96 where it comes first and 0.06 to 0.33 where it does not
    (2026-12-25)."""

    def __init__(self, catalog: Catalog, dated: Mapping[tuple[str, int], Mapping[str, tuple[int, int, int | None, bool]]]):
        self.tables = {table.id: table for table in catalog.tables}
        self.typed: dict[tuple[str, int], dict[str, tuple[int, int]]] = {}     # a column the compiler typed as days -> its cells so written, by their text
        for table in catalog.tables:
            for position, column in enumerate(table.columns):
                if column.kind == V_DATE:
                    texts = (cell.raw for line in table.lines if (cell := line.cells.get(position)) is not None and cell.kind == V_DATE and isinstance(cell.raw, str))
                    self.typed[(table.id, position)] = {clean(text): held for text in dict.fromkeys(texts) if (held := year_last(unmarked(text))) is not None}
        self.figures = {key: list(held.values()) for key, held in self.typed.items()} | {key: [part[:2] for part in parts.values() if not part[3]] for key, parts in dated.items()}
        self.said: bool | None = None

    def of(self, key: tuple[str, int]) -> bool:
        """Whether the day comes first in a column."""
        for figures in (self.figures[key], [pair for (table_id, _at), pairs in self.figures.items() if table_id == key[0] for pair in pairs], [pair for pairs in self.figures.values() for pair in pairs]):
            if (shown := days_first(figures)) is not None:
                return shown
        if self.said is None:
            self.said = self._asked(self.tables[key[0]], key[1])
        return self.said

    def _asked(self, table: CatalogTable, position: int) -> bool:
        beside = [at for at in range(len(table.columns)) if at != position][:BESIDE_COLUMNS]
        examples = _as_written(table, position)
        state = {"sheet": table.tab[:HEADER_CHARS], "column": table.columns[position].name[:HEADER_CHARS], "column examples": examples,
                 "beside it": {table.columns[at].name[:HEADER_CHARS]: _as_written(table, at)[:BESIDE_EXAMPLES] for at in beside}}
        alone = any(DAY_AND_MONTH.fullmatch(unmarked(text)) for text in examples)
        order = decide(state, {"order": {"instructions": ORDER_QUESTION.format(year="no year" if alone else "the year last"), "criteria": dict(ORDER_OPTIONS)}}).fields["order"]
        return order["day"] > order["month"]

    def turned(self) -> dict[str, str]:
        """{cell text: ISO day} for the days in digits the compiler typed month first in a column no cell of which shows the
        order ("04/05/2026" to "08/05/2026": five days of May, or the fifths of five months), where the day comes first."""
        out = {}
        for key, held in self.typed.items():
            shows = any((first > 12) != (second > 12) for first, second in held.values())
            unsaid = [] if shows else [text for text, (first, second) in held.items() if first != second]
            if unsaid and self.of(key):
                out.update({text: period.start for text in unsaid if (period := day_first_period(unmarked(text))) is not None})
        return out


def _word_keys() -> Iterator[str]:
    """The questions' names where each asks one word, in order: letters, for named "w05" the fifth word was read as month
    05 whatever it said (August as 05 on 249 cells of one sheet)."""
    return ("w" + chr(97 + at // 26) + chr(97 + at % 26) for at in range(WORDS_MOST))


def _marked_half(word: str) -> str | None:
    """The half of the day the twelve-hour clock's own mark names ("PM"), by the one rule that reads it (values.TWELVE_HOURS);
    None for any other word, which is asked about."""
    marked = TWELVE_HOURS.fullmatch(f"1 {word}")
    return None if marked is None else "after" if marked[4] in "pP" else "before"


def _beside_a_time(text: str) -> list[str]:
    """The words that stand beside the time of day a cell writes: every one after it, and the one just before it, which a
    time of digits alone may owe its half of the day to; none of a cell that closes with the twelve-hour clock's own mark,
    whose time is read by rule (values.marked_seconds)."""
    if ":" not in text or marked_seconds(text) is not None or ISO_MARKS.issuperset(WORD.findall(text)) or (written := TIME_OF_DAY.search(text)) is None:
        return []
    before = WORD_BEFORE.search(MARK_DOTS.sub(r"\1", text[:written.start()]))
    return [word for word in (*([before[1]] if before else ()), *WORD.findall(MARK_DOTS.sub(r"\1", text[written.end():]))) if word not in ISO_MARKS]


def clock_marks(beside: Mapping[str, list[str]]) -> dict[str, str]:
    """{folded word: the half of the day it puts a time in, "before" noon or "after", or "none"} for the words standing
    beside a time of day (``beside``: cell text -> its such words): the twelve-hour clock's own by rule (_marked_half), each
    other as the API reads it firmly (MARK_QUESTION, MARK_FLOOR): one call, one question per word, at most WORDS_MOST words;
    none where no such word stands beside a time."""
    read: dict[str, str] = {}
    held: dict[str, tuple[str, list[str]]] = {}
    for text, words in beside.items():
        for word in words:
            if (half := _marked_half(word)) is not None:
                read[word.casefold()] = half
                continue
            _shown, cells = held.setdefault(word.casefold(), (word, []))
            if len(cells) < EXAMPLES:
                cells.append(text[:EXAMPLE_CHARS])
    if not held:
        return read
    asked = dict(zip(_word_keys(), list(held.items())[:WORDS_MOST]))
    state = {"marks": {key: {"mark": shown, "cells": cells} for key, (_folded, (shown, cells)) in asked.items()}}
    questions = {key: {"instructions": f'The mark "{shown}". {MARK_QUESTION}', "criteria": {**MARK_OPTIONS, NO_HALF: "neither half"}} for key, (_folded, (shown, _cells)) in asked.items()}
    fields = decide(state, questions).fields
    return read | {folded: half for key, (folded, _said) in asked.items() for half, p in fields[key].items() if p >= MARK_FLOOR}


def clock_times(beside: Mapping[str, list[str]], halves: Mapping[str, str]) -> dict[str, int]:
    """{cell text: its time of day in seconds} for the cells that write a time with words beside it (``beside``), by the
    half of the day the words name (``halves``: clock_marks). A time past noon on the twenty-four-hour clock, or beside
    words that name neither half, is as written; one no clock shows, or beside a word not read, is left out."""
    out = {}
    for text, words in beside.items():
        read = {halves.get(word.casefold()) for word in words}
        if None in read:
            continue
        written = TIME_OF_DAY.search(text)
        hours, minutes, seconds = int(written[1]), int(written[2]), min(int(written[3] or 0), 59)
        named = read - {NO_HALF}
        if named and 1 <= hours <= NOON:
            hours = hours % NOON + (NOON if named == {"after"} else 0)
        if len(named) < 2 and hours <= 23 and minutes <= 59:
            out[text] = (hours * 60 + minutes) * 60 + seconds
    return out


def _days_written(catalog: Catalog) -> dict[str, None]:
    """The texts of the cells the compiler typed as days, each once, that write a time of day."""
    return {clean(cell.raw): None for table in catalog.tables for position in range(len(table.columns)) if any(table.days[position])
            for line in table.lines if (cell := line.cells.get(position)) is not None and isinstance(cell.raw, str) and ":" in cell.raw}


class TypedDates(NamedTuple):
    """What the loading of a workbook reads of its dates. days: cell text -> the ISO day or month it names, for the
    columns the API reads as dates written as text and the days the compiler read in the wrong order (_DayOrder.turned);
    clocks: cell text -> its time of day in seconds, where a word stands beside it (Catalog.lay_clocks)."""
    days: dict[str, str]
    clocks: dict[str, int]


def typed_dates(catalog: Catalog) -> TypedDates:
    """The days and the times of day of a workbook's cells that the sheet compiler does not read (TypedDates), both empty
    when the workbook writes none. Raises LLMUnavailable."""
    dated = {(table.id, position): list(dict.fromkeys(str(text) for text in table.texts[position] if text)) for table, position in date_columns(catalog)}
    beside = {text: words for texts in (*dated.values(), _days_written(catalog)) for text in texts if (words := _beside_a_time(text))}
    halves = clock_marks(beside)
    parts = {key: _in_digits(texts, halves) for key, texts in dated.items()}
    order = _DayOrder(catalog, parts)
    typed: dict[str, str] = {}
    for key, texts in dated.items():
        held = {text: part for text, part in parts[key].items() if text not in typed}
        typed.update(digit_dates(held, any(not first for _a, _b, _year, first in held.values()) and order.of(key)))
        if worded := [text for text in texts if text not in typed]:
            table = order.tables[key[0]]
            typed.update(worded_dates(worded, _examples(table, key[1])))
    typed.update(section_months(catalog, typed))
    typed.update(order.turned())
    return TypedDates(typed, clock_times(beside, halves))


__all__ = ["typed_dates"]
