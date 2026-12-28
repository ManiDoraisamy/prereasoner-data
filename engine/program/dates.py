"""Dates a sheet writes as text, typed as days once, when the workbook is loaded.

The sheet compiler types a cell as a day only when it is written in digits in a few forms (engine/sheet/values.py
parse_period); "March 23 2021", "25-Sep-2024", "Oct22" and "1999/07/01" stay text, so no date condition, range or order
can be built on their column. A month's name is the model's to read, never a list here.
Closed questions to the Decisions API (engine/llm.py decide), at most two rounds per column:

  1. per text column not typed as days whose examples hold a digit: does it hold calendar dates written as text?
  2. per distinct word of such a column: which month does it name (01 to 12, or none)? Each cell is then parsed by rule:
     its one month word, its first four-digit group as the year, its first one- or two-digit group as the day.

Days in digits the compiler did type are read again only where their table never shows whether the month or the day comes
first (_days_turned).

A cell written in digits alone (three groups, one a four-digit year, before any time of day; or two, "9/14") is parsed by
rule; where its column never shows whether the month or the day comes first, the API is asked that once for the column. The
cells of a column that write a month as a word are left as they are where more than VALUES_MOST of them are distinct.

``typed_dates`` returns cell text -> the ISO day or month it names, a day no cell of its column gives a year written
"--02-21"; engine/sheet compile_workbook(workbook, typed) then reads every cell of that text as that period, keeping its
own text (engine/program/answer.py prepare).
"""
from __future__ import annotations

import datetime as dt
import re

from engine.llm import decide
from engine.program.catalog import Catalog, CatalogTable
from engine.sheet.compiler import MONTH_ALONE, heading_years
from engine.sheet.grid import clean
from engine.sheet.names import V_DATE
from engine.sheet.values import day_first_period, days_first, full_year, unmarked, year_last

COLUMN_QUESTION = ("Does this column hold calendar dates or date-times written as text (a day, or a month with its year)? other for "
                   "anything else: names, codes, amounts, plain years, durations.")
COLUMN_OPTIONS = {"date": "calendar dates or date-times written as text", "other": "anything else"}
COLUMNS_MOST = 60          # text columns asked about per workbook
VALUES_MOST = 2000         # distinct cells of one column that name a month by a word; more and they are left as text
EXAMPLES = 5               # a column's examples in the column question and the month question
ORDER_EXAMPLES = 8         # a column's examples in the order question and the short-year question
EXAMPLE_CHARS = 40
HEADER_CHARS = 60
YEARS = (1600, 2199)       # a column whose every figure is a whole number in this span is one of plain years

LEAP_YEAR = 2004           # a year with every day of any year: "February 29" is a day of some year

TIME_OF_DAY = re.compile(r"\d{1,2}:\d{2}(:\d{2})?")
DIGITS = re.compile(r"\d+")
WORD = re.compile(r"[^\W\d_]+")      # a run of letters of any script
DAY_AND_MONTH = re.compile(r"(\d{1,2})/(\d{1,2})")
DAYS_RUN = re.compile(r"(?<!\d)(\d{1,2})[^\W\d_]{0,2}\s*[-–—/]\s*(\d{1,2})(?!\d)")     # "4–5" of "November 4–5, 1835", "5th-9th"
SHORT_YEAR_LAST = re.compile(r"(?<!\d)\d{2}\W*$")      # "25-Sep-24", "Sep 5 '09"
ORDER_QUESTION = "These dates are written in digits with {year}. Which comes first in them: the month or the day of the month?"
ORDER_OPTIONS = {"month": "the month comes first", "day": "the day of the month comes first"}
ORDER_SURE = 0.7           # days the compiler read month first are read day first only where the API is as sure as this: over a list
                           # of any days that show no order it says 0.36 to 0.66, right or wrong; over a week of days it says 0.88 or more
                           # (31 columns of a known order, asked of their undecided cells alone, 2026-12-25)

WORDS_MOST = 80            # distinct words of one column asked which month they name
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


def _digit_parts(text: str) -> tuple[int, int, int, bool] | None:
    """(first, second, year, year first) of a date written in digits alone before any time of day: three groups with one
    four-digit year, or None. "01/02/1947 - 12:00" is (1, 2, 1947, False); "1999/07/01" is (7, 1, 1999, True)."""
    date = text[:match.start()] if (match := TIME_OF_DAY.search(text)) else text
    if any(ch.isalpha() for ch in date):
        return None
    groups = DIGITS.findall(date)
    if len(groups) != 3 or sum(len(group) == 4 for group in groups) != 1 or len(groups[1]) == 4:
        return None
    first = len(groups[0]) == 4
    a, b = (int(groups[1]), int(groups[2])) if first else (int(groups[0]), int(groups[1]))
    return a, b, int(groups[0] if first else groups[2]), first


def digit_dates(texts: list[str], examples: list[str]) -> dict[str, str]:
    """{cell text: ISO day} for the cells of one column written in digits alone, parsed by rule. With the year first the
    month follows it. With the year last, the column's own cells decide the order where they show it (values.days_first),
    and the API is asked once for the column where they do not. A column that writes every date as a month and a day
    alone ("9/14") names days of a year it does not say, "--09-14"."""
    parts = {text: held for text in texts if (held := _digit_parts(text)) is not None}
    alone = {} if parts else {text: (int(held[1]), int(held[2]), None, False) for text in texts if (held := DAY_AND_MONTH.fullmatch(unmarked(text)))}
    parts = parts or alone
    if not parts:
        return {}
    last = [held[:2] for held in parts.values() if not held[3]]
    day_first = days_first(last)
    if last and day_first is None:
        order = decide({"column examples": list(examples)[:ORDER_EXAMPLES]},
                       {"order": {"instructions": ORDER_QUESTION.format(year="no year" if alone else "the year last"), "criteria": dict(ORDER_OPTIONS)}}).fields["order"]
        day_first = order["day"] > order["month"]
    out = {}
    for text, (a, b, year, first) in parts.items():
        month, day = (b, a) if day_first and not first else (a, b)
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
    # a question is named by letters and quotes its word: named "w05", the fifth word was read as month 05 whatever it
    # said (August as 05 on 249 cells of one sheet)
    keys = ["w" + chr(97 + at // 26) + chr(97 + at % 26) for at in range(len(listed))]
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


def _days_turned(catalog: Catalog) -> dict[str, str]:
    """{cell text: ISO day} for the days in digits the compiler read month first in a table where no cell shows which comes
    first ("04/05/2026" to "08/05/2026": five days of May, or the fifths of five months), where they are day first: as the
    workbook's other days show (a rota with a tab a week shows it in most weeks), or, where none does, as the API is
    asked once for the workbook and is sure of (ORDER_SURE)."""
    shown: list[tuple[int, int]] = []
    unsaid: list[str] = []
    for table in catalog.tables:
        figures = {}
        for position, column in enumerate(table.columns):
            if column.kind == V_DATE:
                texts = (cell.raw for line in table.lines if (cell := line.cells.get(position)) is not None and cell.kind == V_DATE and isinstance(cell.raw, str))
                figures.update({clean(text): held for text in dict.fromkeys(texts) if (held := year_last(unmarked(text))) is not None})
        if days_first(figures.values()) is None:
            unsaid.extend(text for text, (first, second) in figures.items() if first != second)
        shown.extend(figures.values())
    if not unsaid:
        return {}
    day_first = days_first(shown)
    if day_first is None:
        order = decide({"column examples": unsaid[:ORDER_EXAMPLES]}, {"order": {"instructions": ORDER_QUESTION.format(year="the year last"), "criteria": dict(ORDER_OPTIONS)}}).fields["order"]
        day_first = order["day"] >= ORDER_SURE
    return {text: period.start for text in unsaid if (period := day_first_period(unmarked(text))) is not None} if day_first else {}


def typed_dates(catalog: Catalog) -> dict[str, str]:
    """Cell text -> the ISO day or month it names, for the columns the API reads as dates written as text, and for the days
    the compiler read in the wrong order (_days_turned). Empty when the workbook writes none. Raises LLMUnavailable."""
    typed: dict[str, str] = {}
    for table, position in date_columns(catalog):
        distinct = [text for text in dict.fromkeys(str(text) for text in table.texts[position] if text) if text not in typed]
        by_rule = digit_dates(distinct, _examples(table, position, ORDER_EXAMPLES))
        typed.update(by_rule)
        if len(worded := [text for text in distinct if text not in by_rule]) <= VALUES_MOST:
            typed.update(worded_dates(worded, _examples(table, position)))
    typed.update(section_months(catalog, typed))
    typed.update(_days_turned(catalog))
    return typed


__all__ = ["typed_dates"]
