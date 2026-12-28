"""A reading of the question from the sheet's own text and the question's digits. No word of any language is written here.

What it fills, from what holds in any language:
- a column, a stored value, a contained phrase, a printed line's label, a band, a table, a group of peer columns: where
  the question's own characters hold the sheet's own text (whole words of any script, case aside), scored by how much
  of that text the question covers; a question word one or two edits from a word of the sheet reads as that word;
- numbers and times the question writes in digits (signs, currency marks, the percent sign, grouping);
- a day, a month or a year the question writes in digits (2019, 2019-04, 4/30/2019).
How common a word is, is read from the sheet itself: a word most of a table's names or values hold says little.
What a question means beyond its digits and the sheet's own words (its form, its aggregate, a comparison, a negation, a
period written in words, a synonym) is the learned readers' to read; this reading is their floor and the decoder's test
harness. Scores are in 0..1.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from engine.program.catalog import Catalog
from engine.program.decoder import Decoder
from engine.program.index import TableIndex, index_of, words_of
from engine.program.language import Col, PeriodSpan, TOGETHER, peers_name
from engine.program.names import (SLOT_CALC_LEFT, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_FILTER, SLOT_KEY, SLOT_LINE, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD,
                                  SLOT_SECTION, SLOT_SHOWN, SLOT_TABLE, SLOT_VALUE, coordinate)
from engine.program.scoring import Reading
from engine.program.semantics import CLOCK_STATED, DIGITS_WRITTEN, POWER_WRITTEN, TIME_STATED, bands_name, bands_stated, clock_numbers, exact_wins, fold, number_text, stands_whole, stated_number
from engine.program.names import SLOT_BANDS
from engine.sheet.names import P_DAY, P_MONTH, P_RANGE, P_YEAR
from engine.sheet.values import day_first_period, days_first, duration_seconds, parse_period, year_last

_TOKEN = re.compile(r"[^\W_]+")      # a word of any script, as index.words_of reads the sheet's words
# A year the question writes in digits. A comma or a full stop beside it is the sentence's ("In fiscal year 2023, which
# ...", "... no later than 1960."), a number's only with a digit on its other side ("2,020", "2020.5"): until 2026-11-28
# either one beside a year left it unread, as a period and as a number both.
_YEAR = re.compile(r"(?<![\w/:-])(?<!\d[.,])((?:19|20)\d{2})(?![\w/:-]|[.,]\d)")
# A year ending in 0 written with letters glued on ("the 1970s", "1800's", "1970er", "1970年代"): the ten or hundred years
# it begins, which the stated period question offers (engine/program/closed.py); its digits are no amount.
YEARS_FROM = re.compile(r"(?<![\w.,/:-])((?:1\d|20)\d0)['’]?(?=[^\W\d_])")
# A number of two digits, the last a 0, with letters glued on ("the 80s", "the '90s", "in den 80ern"): the last two of the
# first of ten years where the question means years (engine/program/closed.py digits_record), as well as ages from 50 to 59.
TENS_GLUED = re.compile(r"(?<![\w.,/:-])['’]?(\d0)['’]?[^\W\d_]+")
# Two years joined by a hyphen, the second more than one after the first ("2015-2019", "2022 - 2033"): the two ends of a
# run of years, each read as a year, as the same run written with a dash or with "to" is. A hyphen beside a year
# otherwise leaves it unread (a date's part, "fiscal 2020-21"), and one year after the first is one school or fiscal
# year's name ("2025-2026"), read as before. Until 2026-12-04 the run's first year alone was read, as an amount, and
# the reading held every year from it on ("average spending 2015-2019": fresh dev, three questions of 507).
_YEAR_RUN = re.compile(r"(?<![\w/:.,-])((?:19|20)\d{2})\s?-\s?((?:19|20)\d{2})(?![\w/:-]|[.,]\d)")
# A number of four digits written as either would be: a year where the sheet's own days say so (_own_years).
_FOUR_DIGITS = re.compile(r"(?<![\w/:-])(?<!\d[.,])(\d{4})(?:\s?-\s?(\d{4}))?(?![\w/:-]|[.,]\d)")
# A date the question writes in digits. A full stop after it is the sentence's where nothing goes on from it ("Today is
# Saturday, 2026-12-26."), as after a year (_YEAR); a version's or a longer number's has a digit behind it ("1.2.20.5").
# Until 2026-12-26 a full stop left the whole date unread, its year taken for the amount 2026: a question that ends by
# saying what day it is asked on named no day, so "last month" could only be read as that month of every year.
# It parts its day, month and year by one mark: "10-49.99" is a range of prices (made-up sheets, 2026-12-25).
_DATE_FORMS = re.compile(r"(?<![\w/.-])(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}(?P<mark>[/.-])\d{1,2}(?P=mark)(?:\d{4}|\d{2})|\d{4}[-/]\d{1,2}|\d{1,2}/\d{4})(?![\w/-]|\.\w)")
WRITTEN_YEAR = 0.9     # the score of a year the question writes in digits
# A number the question writes in digits. A comma is the number's only with a digit after it ("1,000"); one the sentence
# puts after a number ("grades 6 through 8, what ...") is no part of it: until 2026-12-13 "8," read as no number at all.
_NUMBER = re.compile(rf"(?<![\w/.-])[$€£¥]?{DIGITS_WRITTEN}(?:\.\d+)?{POWER_WRITTEN}\s*%?")
# A two-digit number ending in 0 with an s glued on ("in their 50s", "the 40's"): the ten numbers it begins, 50 to 59,
# whose two ends the question states. A year written so is a period (YEARS_FROM). Until 2026-12-22 it read the number
# 50 alone, and "patients in their 50s" counted the patients aged 50.
_TENS_STATED = re.compile(r"(?<![\w.,/:-])([1-9]0)['’]?s\b")
# A number written with a minus sign before its digits ("over -1", "colder than −5"): below zero. _NUMBER's own digits
# begin after no hyphen: a range's second end ("18-30") is _HYPHEN_RANGE's; until 2026-12-24 a minus sign hid its number
# too, and "does every patient have a pregnancies over -1" read no number at all (the generated sweep's second round:
# 11 of 15 such questions about every line answered No, each gold Yes). A hyphen after a word, a digit or a sign is no
# minus ("top-5", "18-30").
_SIGNED_STATED = re.compile(rf"(?<![\w/.,:+\-\u2212])[-\u2212][$€£¥]?{DIGITS_WRITTEN}(?:\.\d+)?\s*%?")
# Two numbers joined by a hyphen, the first the smaller ("aged 18-35", "$10-$20", "5-10 km"): the two ends of a range,
# each a number the question states, as the same range written with a dash or with "to" is. Until 2026-12-26 the first
# alone was read, and "how many people are aged 18-35" counted every line. What the question says with each, a range's
# end or a part of a name, a code or a score, is asked of each (closed.compared_record).
_HYPHEN_RANGE = re.compile(rf"(?<![\w./:+\-\u2212])[$€£¥]?({DIGITS_WRITTEN}(?:\.\d+)?)\s?%?k?\s?-\s?[$€£¥]?({DIGITS_WRITTEN}(?:\.\d+)?)(?![\d/:-]|\.\d)(\s?%)?")
# Zeros alone: how a sheet and a question write the unit their figures count in ("($000)", "in 000s"), no amount.
_ZEROS_ALONE = re.compile(r"0{2,}")

# A column's name in a question says little about a condition on it until a value is read there too.
FILTER_NAME_SHARE = 0.2
# A word only one column's name holds says which column it means, however long the name.
ONLY_NAME_WITH_WORD = 0.6
# A number the question states is weak evidence of a condition until a reader says which.
NUMBER_ALONE = 0.3
# Each column shown beside the first costs this: most questions ask for one thing, and a word that asks for two reads the second's link higher than this.
SHOWN_MORE = 2.5
# A number the question states that a number column holds as it stands.
STATED_NUMBER_HELD = 0.8
# Of two named columns under - or /, the one named first reads as the left: a word order, breaking what would otherwise be a tie.
LEFT_BY_WORD_ORDER = 0.05
# A condition beyond what the question's words can read costs this; one they read and the program leaves out, this.
EXTRA_CONDITION = 1.0
UNREAD_CONDITION = 0.3
# A word held by more than this share of a table's distinct values (and by more than COMMON_FEWEST of them), or by at least
# this share of its column names (and by COMMON_FEWEST), is common in that table and alone reads nothing.
COMMON_SHARE = 0.2
COMMON_FEWEST = 3


def _own_years(low: str, catalog: Catalog) -> dict[tuple[int, int], tuple[str, ...]]:
    """{where the question writes it: the year, or the two of a run} of each number of four digits before 1900 or after
    2099 that lies between the first and the last year some date column of the sheet holds a day in: 1794 is a year over
    by-elections of 1790 to 1795 and 1500 customers are none. Read as a number, "was 1794 busier than 1795" had no
    condition to hold and "in 1791, how many" was answered for every year (the generated sweep, 2026-12-25)."""
    written = {match.span(): tuple(year for year in match.groups() if year) for match in _FOUR_DIGITS.finditer(low)}
    written = {span: years for span, years in written.items() if not any(_YEAR.fullmatch(year) for year in years)}
    spans = [span for table in catalog.tables for span in index_of(table).year_spans] if written else []
    return {span: years for span, years in written.items() if any(first <= min(years) and max(years) <= last for first, last in spans)}


def _day_first(low: str, catalog: Catalog) -> bool:
    """Whether the days a question writes in digits with the year last ("10/05/2026") put the day before the month, all of
    them one way: as one of them shows ("from 05/06/2026 to 20/06/2026"), else as the sheets write theirs
    (Catalog.day_first), else the way that names more days among those the sheets hold (Catalog.reaches), month first
    where both name as many. A date cell reaches the engine as its day alone, in no order: "how many orders were placed
    before 10/05/2026", of orders from 4 May to 22 July, was read as 5 October and answered with all 12 for 2, with no
    warning (a made-up list, 2026-12-25)."""
    days = [day for match in _DATE_FORMS.finditer(low) if year_last(day := match.group(0)) is not None]
    shown = days_first(map(year_last, days))
    shown = catalog.day_first if shown is None else shown
    if shown is not None or not days:
        return bool(shown)
    read = [(parse_period(day), day_first_period(day)) for day in days]
    return sum(catalog.reaches(second.start) - catalog.reaches(first.start) for first, second in read if first is not None and second is not None) > 0


def _periods(low: str, out: dict[str, float], own_years: Mapping[tuple[int, int], tuple[str, ...]] = MappingProxyType({}), day_first: bool = False) -> None:
    """Days, months and years the question writes in digits, ``own_years`` those the sheet alone says are years.
    day_first: its days put the day before the month (_day_first), "on 04/05/2026" is 4 May."""
    for years in own_years.values():
        out.update({coordinate(SLOT_PERIOD, year): 0.9 for year in years})
    for match in _DATE_FORMS.finditer(low):
        period = day_first and day_first_period(match.group(0)) or parse_period(match.group(0))
        if period is not None and period.start is not None:
            _span_score(period, out, 1.0)
    for match in (*_YEAR.finditer(low), *YEARS_FROM.finditer(low)):
        out.setdefault(coordinate(SLOT_PERIOD, match.group(1)), WRITTEN_YEAR)
    for match in _year_runs(low):
        for year in match.groups():
            out.setdefault(coordinate(SLOT_PERIOD, year), WRITTEN_YEAR)


def written_days(question: str) -> list[tuple[str, int, int]]:
    """The days the question writes in digits, in its order: (the ISO day, where its characters begin, where they end)."""
    out = []
    for match in _DATE_FORMS.finditer(question):
        period = parse_period(match.group(0))
        if period is not None and period.kind == P_DAY and period.start is not None:
            out.append((period.start, match.start(), match.end()))
    return out


def without_day(question: str, day: str) -> str:
    """The question without the digits that say it is asked on ``day`` (engine/program/closed.py asked_on): what is left
    is what it says of its rows. A question that writes the day twice says it of its rows too ("the orders of
    2026-12-26. Today is Saturday, 2026-12-26."), so one writing alone, the last, is taken out."""
    at = next(((start, end) for written, start, end in reversed(written_days(question)) if written == day), None)
    return question if at is None else question[:at[0]] + question[at[1]:]


def _year_runs(low: str) -> list:
    """The runs of years the question writes with a hyphen (_YEAR_RUN): the second year more than one after the first."""
    return [match for match in _YEAR_RUN.finditer(low) if int(match.group(2)) > int(match.group(1)) + 1]


def _span_score(period, out: dict[str, float], score: float) -> None:
    kind = period.kind if period.kind in (P_DAY, P_MONTH, P_YEAR) else P_RANGE
    out[coordinate(SLOT_PERIOD, PeriodSpan(kind, period.start, period.end).name)] = score


def _numbers(low: str, out: dict[str, float], late: bool = False, own_years: Mapping[tuple[int, int], tuple[str, ...]] = MappingProxyType({})) -> None:
    """Numbers and times the question writes in digits. A date's digits and a year state no amount, and neither do
    zeros alone: "collections exceeding 100 million dollars ($000)" names thousands as its sheet's title does, and
    read as the amount 0 the question kept every line above 0 (FD-0453, 2026-12-04)."""
    taken = [*own_years, *(match.span() for match in (*_DATE_FORMS.finditer(low), *_YEAR.finditer(low), *YEARS_FROM.finditer(low), *_year_runs(low)))]
    for match in CLOCK_STATED.finditer(low) if late else ():     # "6:30 pm": the time of day a cell writes 18:30
        if any(start <= match.start() < end for start, end in taken):
            continue
        taken.append(match.span())
        out.update({coordinate(SLOT_NUMBER, number_text(number)): NUMBER_ALONE for number in clock_numbers(match)})
    clocks = list(taken) if late else []
    for match in TIME_STATED.finditer(low):     # "35:00": a time, read as a sheet's time cells are
        if any(start <= match.start() < end for start, end in clocks):
            continue
        taken.append(match.span())
        out[coordinate(SLOT_NUMBER, number_text(duration_seconds(match.group(0))))] = NUMBER_ALONE
    for match in _TENS_STATED.finditer(low) if late else ():
        if any(start <= match.start() < end for start, end in taken):
            continue
        taken.append(match.span())
        for end in (int(match.group(1)), int(match.group(1)) + 9):
            out[coordinate(SLOT_NUMBER, number_text(end))] = NUMBER_ALONE
    for match in _SIGNED_STATED.finditer(low) if late else ():
        if any(start <= match.start() < end for start, end in taken):
            continue
        taken.append(match.span())
        text = match.group(0).strip()
        value = stated_number(text)
        if value is None or value == 0:
            continue
        out[coordinate(SLOT_NUMBER, number_text(value))] = NUMBER_ALONE
        if text.endswith("%"):
            out[coordinate(SLOT_NUMBER, number_text(value * 100))] = NUMBER_ALONE / 2
    for match in _hyphen_ranges(low) if late else ():
        if any(start <= match.start(2) < end for start, end in taken):
            continue
        percent = (match.group(3) or "").strip()
        for end in match.group(1, 2) if percent else (match.group(2),):     # "10-20%": both are percents
            value = stated_number(end + percent)
            out[coordinate(SLOT_NUMBER, number_text(value))] = NUMBER_ALONE
            if percent:
                out[coordinate(SLOT_NUMBER, number_text(value * 100))] = NUMBER_ALONE / 2
    for match in _NUMBER.finditer(low):
        if any(start <= match.start() < end for start, end in taken):
            continue
        text = match.group(0).strip()
        value = stated_number(text)
        if value is None or _ZEROS_ALONE.fullmatch(text.strip("$€£¥% ")):
            continue
        out[coordinate(SLOT_NUMBER, number_text(value))] = NUMBER_ALONE
        if text.endswith("%"):
            out[coordinate(SLOT_NUMBER, number_text(value * 100))] = NUMBER_ALONE / 2


def _hyphen_ranges(low: str) -> list:
    """The ranges of numbers the question writes with a hyphen (_HYPHEN_RANGE): the second number above the first."""
    return [match for match in _HYPHEN_RANGE.finditer(low) if stated_number(match.group(1)) < stated_number(match.group(2))]


BANDS_STATED = 1.0     # ranges the question writes out: as sure as a word of the sheet's it names


def _bands(low: str, out: dict[str, float], late: bool = False) -> None:
    """The ranges a question states for a number's groups (semantics.bands_stated). A date's digits state none; the years of
    a run ("1980-1989, 1990-1999") do on the late lists, and so do ranges with a gap between them and tens, each written
    by the number it begins with ("in their 20s, 30s and 40s", "the 1980s and the 1990s")."""
    years = () if late else (*_YEAR.finditer(low), *_year_runs(low))
    bands = bands_stated(low, [match.span() for match in (*_DATE_FORMS.finditer(low), *YEARS_FROM.finditer(low), *years)], apart=late)
    if late and not bands:
        tens = next((tens for form in (_TENS_STATED, YEARS_FROM) if len(tens := sorted({int(match.group(1)) for match in form.finditer(low)})) > 1), ())
        bands = tuple(f"{ten}-{ten + 9}" for ten in tens)
    if bands:
        out[coordinate(SLOT_BANDS, bands_name(bands))] = BANDS_STATED


def _common_values(index: TableIndex) -> frozenset[str]:
    distinct = sum(len(lines) for lines in index.value_lines.values())
    most = max(COMMON_FEWEST, COMMON_SHARE * distinct)
    return frozenset(word for word, held in index.value_words.items() if len(held) > most)


def _common_names(index: TableIndex) -> frozenset[str]:
    most = max(COMMON_FEWEST, COMMON_SHARE * len(index.name_words))
    return frozenset(word for word, count in index.name_counts.items() if count >= most)


def _phrases(words: list[str], common: frozenset[str]) -> list[tuple[str, ...]]:
    out = []
    for size in (4, 3, 2, 1):
        for at in range(len(words) - size + 1):
            phrase = tuple(words[at:at + size])
            if phrase[0] not in common and phrase[-1] not in common:
                out.append(phrase)
    return out


def _covered(text: str, question_words: set[str]) -> float:
    """How much of a label the question's words cover: a whole word counts 1, a label word a question word begins (Transco, Transcontinental) counts half."""
    words = words_of(text)
    if not words:
        return 0.0
    total = 0.0
    for word in words:
        if word in question_words:
            total += 1.0
        elif any(len(asked) >= 4 and word.startswith(asked) for asked in question_words):
            total += 0.5
    return total / len(words)


def _table_words(table_id: str, index: TableIndex, question_words: set[str], raw_words: list[str], low: str, out: dict[str, float], *, periods: bool, numbers: bool) -> None:
    """The sheet's own words in the question, on one table: names, then values, then printed labels and bands."""
    table = index.table
    title = index.title_words
    spelled = [index.spelled_as(word) for word in question_words if word not in index.name_counts and word not in index.value_words]
    if any(spelled):                           # a misspelled word reads as the word of this sheet it means
        question_words = question_words | {word for word in spelled if word}
    common_names, common_values = _common_names(index), _common_values(index)
    if title:
        hits = (title & question_words)
        if hits:
            out[coordinate(SLOT_TABLE, table_id)] = len(hits) / max(3, len(title))
    for position, name in index.name_words.items():
        telling = name - common_names or name
        held = telling & question_words
        if not held:
            continue
        share = len(held) / len(telling)
        if any(index.name_counts[word] == 1 for word in held):
            share = max(share, ONLY_NAME_WITH_WORD)
        col = Col(table_id, position).name
        for slot in (SLOT_MEASURE, SLOT_KEY, SLOT_SHOWN):
            out[coordinate(slot, col)] = share
        out[coordinate(SLOT_FILTER, col)] = share * FILTER_NAME_SHARE
    named = [(min((raw_words.index(word) for word in raw_words if word in name), default=len(raw_words)), position) for position, name in index.name_words.items() if (name - common_names) & question_words]
    for place, (_, position) in enumerate(sorted(named, key=lambda item: item[0])):
        if place == 0 and len(named) >= 2:
            out[coordinate(SLOT_CALC_LEFT, coordinate(SLOT_MEASURE, Col(table_id, position).name))] = LEFT_BY_WORD_ORDER
    # a number the question states, standing in a number column: a key such as an id or a year may be asked for as itself
    stated = [name.split(":", 1)[1] for name in out if name.startswith(f"{SLOT_NUMBER}:")]
    for text in stated:
        value = float(text)
        for position in index.number_columns:
            if value and any(number == value for number in table.numbers[position]):
                # among codes, the cell the question writes out ("00123" beside "123")
                written = {folded for folded, number in zip(table.folds[position], table.numbers[position]) if number == value and folded in table.codes.get(position, ()) and stands_whole(low, folded)}
                for held in sorted(written) or [number_text(value)]:
                    out[coordinate(SLOT_VALUE, Col(table_id, position).name, held)] = STATED_NUMBER_HELD
    # an axis: its members' names in the question
    for axis in table.table.axes:
        names = [index.name_words.get(position, frozenset()) for position in axis.positions]
        share = sum(bool((name - common_names) & question_words) for name in names) / max(1, len(names))
        if share:
            out[coordinate(SLOT_PEERS, table_id, peers_name(tuple(axis.positions)))] = round(share, 4)
    # columns one cell of their headers tells apart: those cells' words in the question
    for held in index.header_sets:
        level = table.header_level(held)
        cells = [frozenset(words_of(table.columns[position].path[level])) for position in held]
        share = sum(bool(cell & question_words) for cell in cells) / len(cells)
        if share:
            name = coordinate(SLOT_PEERS, table_id, peers_name(held))
            out[name] = max(out.get(name, 0.0), round(share, 4))
    # values: every value holding a telling question word, by how much of it the question covers; a whole value always reads
    seen: set[tuple[int, str]] = set()
    told: set[tuple[int, str]] = set()      # those holding a telling word of the question
    value_words = index.value_words
    for word in question_words:
        for position, folded in value_words.get(word, ()):
            seen.add((position, folded))
            if word not in common_values:
                told.add((position, folded))
    for position, folded in seen:
        whole = len(folded) <= len(low) and stands_whole(low, folded)
        if not whole and (position, folded) not in told:
            continue      # only words common to its column's values reach it (42,000 reviews holding "reviews"): its own words are never read
        telling = [word for word in words_of(folded) if word not in common_values]
        share = sum(word in question_words for word in telling) / len(telling) if telling else 0.0
        out[coordinate(SLOT_VALUE, Col(table_id, position).name, folded)] = 1.0 if whole else 0.8 * share
    # a phrase inside longer cells: the partial match, whole words first, then a word's prefix
    phrases = _phrases(raw_words, common_values)
    for position, lines in index.value_lines.items():
        if table.columns[position].kind == "number":
            continue
        col = Col(table_id, position).name
        for phrase in phrases:
            if not all(word in value_words for word in phrase):
                continue
            text = " ".join(phrase)
            holders = {f for p, f in value_words[phrase[0]] if p == position}
            if any(text in folded for folded in holders) and not exact_wins(text, lines):
                out[coordinate(SLOT_CONTAINS, col, text)] = min(1.0, 0.5 + 0.1 * len(phrase))
    for word in set(raw_words) - common_values:
        if len(word) < 3:
            continue
        for longer in index.words_with_prefix(word):
            if longer == word:
                continue
            for position, folded in value_words[longer]:
                name = coordinate(SLOT_CONTAINS, Col(table_id, position).name, word)
                if word in folded and not exact_wins(word, index.value_lines[position]):
                    out.setdefault(name, 0.4)
    # printed labels and bands
    for label in index.printed_labels:
        if label:
            share = _covered(label, question_words)
            if share:
                out[coordinate(SLOT_LINE, table_id, label)] = share
    for band in index.bands:
        share = _covered(band, question_words)
        if share:
            out[coordinate(SLOT_SECTION, table_id, band)] = share
    # how many conditions this table can read from the question: a program with more says what was not asked, with fewer leaves words unread
    prefixes = (f"{SLOT_VALUE}:{table_id}.", f"{SLOT_CONTAINS}:{table_id}.")
    columns = {name.split(".", 1)[1].split("=", 1)[0] for name, score in out.items() if name.startswith(prefixes) and score >= 0.8}
    asked = len(columns) + (1 if periods and index.date_columns else 0) + (1 if numbers and index.number_columns else 0)
    asked += 1 if any(name.startswith((f"{SLOT_LINE}:{table_id}=", f"{SLOT_SECTION}:{table_id}=")) and score >= 0.8 for name, score in out.items()) else 0
    for count in range(7):
        out[coordinate(SLOT_CONDITIONS, table_id, count)] = -EXTRA_CONDITION * max(0, count - asked) - UNREAD_CONDITION * max(0, asked - count)


def restated(question: str, catalog: Catalog) -> bool:
    """Whether the late reading reads a number of the question another way than the stock reading does: a time by the
    twelve-hour clock, the ten numbers a two-digit ten begins, a number below zero, the second end of a range written
    with a hyphen, or a year only the sheet's own days say is one (read_question's ``late``)."""
    low = fold(question)
    return any(form.search(low) is not None for form in (CLOCK_STATED, _TENS_STATED, _SIGNED_STATED)) or bool(_hyphen_ranges(low)) or bool(_own_years(low, catalog))


def read_question(question: str, catalog: Catalog, decoder: Decoder, late: bool = False) -> Reading:
    """The question's reading from its digits and the sheet's own words. late: a clock time, a two-digit ten, a number
    below zero, a range's second end after a hyphen (_numbers) and a year of the sheet's own days (_own_years) are read as the late list reads them; the stock
    reading keeps the digits as written."""
    low = fold(question)
    raw_words = _TOKEN.findall(low)
    question_words = set(raw_words)
    out: dict[str, float] = {coordinate(SLOT_SHOWN, TOGETHER, count): -SHOWN_MORE * (count - 1) for count in (2, 3)}
    own_years = _own_years(low, catalog) if late else {}
    _periods(low, out, own_years, _day_first(low, catalog))
    _numbers(low, out, late, own_years)
    _bands(low, out, late)
    periods = any(name.startswith(f"{SLOT_PERIOD}:") for name in out)
    numbers = any(name.startswith(f"{SLOT_NUMBER}:") for name in out)
    for table in catalog.tables:
        if table.lines:
            _table_words(table.id, decoder.indexes[table.id], question_words, raw_words, low, out, periods=periods, numbers=numbers)
    return Reading(out, question)


__all__ = ["WRITTEN_YEAR", "read_question", "restated", "without_day", "written_days"]
