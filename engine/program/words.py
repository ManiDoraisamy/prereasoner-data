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

import math
import re

from engine.program.catalog import Catalog
from engine.program.decoder import Decoder
from engine.program.index import TableIndex, words_of
from engine.program.language import Col, PeriodSpan, TOGETHER, peers_name
from engine.program.names import (SLOT_CALC_LEFT, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_FILTER, SLOT_KEY, SLOT_LINE, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD,
                                  SLOT_SECTION, SLOT_SHOWN, SLOT_TABLE, SLOT_VALUE, coordinate)
from engine.program.scoring import Reading
from engine.program.semantics import DURATION, bands_name, duration_seconds, exact_wins, fold, number_text, stated_number
from engine.program.names import SLOT_BANDS
from engine.sheet.names import P_DAY, P_MONTH, P_RANGE, P_YEAR
from engine.sheet.values import parse_period

_TOKEN = re.compile(r"[^\W_]+")      # a word of any script, as index.words_of reads the sheet's words
# A year the question writes in digits. A comma or a full stop beside it is the sentence's ("In fiscal year 2023, which
# ...", "... no later than 1960."), a number's only with a digit on its other side ("2,020", "2020.5"): until 2026-11-28
# either one beside a year left it unread, as a period and as a number both.
_YEAR = re.compile(r"(?<![\w/:-])(?<!\d[.,])((?:19|20)\d{2})(?![\w/:-]|[.,]\d)")
# A year ending in 0 written with letters glued on ("the 1970s", "1800's", "1970er", "1970年代"): the ten or hundred years
# it begins, which the stated period question offers (engine/program/closed.py); its digits are no amount.
YEARS_FROM = re.compile(r"(?<![\w.,/:-])((?:1\d|20)\d0)['’]?(?=[^\W\d_])")
# Two years joined by a hyphen, the second more than one after the first ("2015-2019", "2022 - 2033"): the two ends of a
# run of years, each read as a year, as the same run written with a dash or with "to" is. A hyphen beside a year
# otherwise leaves it unread (a date's part, "fiscal 2020-21"), and one year after the first is one school or fiscal
# year's name ("2025-2026"), read as before. Until 2026-12-04 the run's first year alone was read, as an amount, and
# the reading held every year from it on ("average spending 2015-2019": fresh dev, three questions of 507).
_YEAR_RUN = re.compile(r"(?<![\w/:.,-])((?:19|20)\d{2})\s?-\s?((?:19|20)\d{2})(?![\w/:-]|[.,]\d)")
# A date the question writes in digits. A full stop after it is the sentence's where nothing goes on from it ("Today is
# Saturday, 2026-12-26."), as after a year (_YEAR); a version's or a longer number's has a digit behind it ("1.2.20.5").
# Until 2026-12-26 a full stop left the whole date unread, its year taken for the amount 2026: a question that ends by
# saying what day it is asked on named no day, so "last month" could only be read as that month of every year.
_DATE_FORMS = re.compile(r"(?<![\w/.-])(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-](?:\d{4}|\d{2})|\d{4}[-/]\d{1,2}|\d{1,2}/\d{4})(?![\w/-]|\.\w)")
WRITTEN_YEAR = 0.9     # the score of a year the question writes in digits
# A number the question writes in digits. A comma is the number's only with a digit after it ("1,000"); one the sentence
# puts after a number ("grades 6 through 8, what ...") is no part of it: until 2026-12-13 "8," read as no number at all.
_NUMBER = re.compile(r"(?<![\w/.-])[$€£¥]?\d(?:\d|,(?=\d))*(?:\.\d+)?\s*%?")
_TIME_STATED = re.compile(r"(?<![\w.:])" + DURATION.pattern + r"(?![\w:])")
# A time of day the question writes by the twelve-hour clock ("6 pm", "6:30 p.m.", "11am"): the hour and the minutes a
# sheet's time cell writes as 18:00, which a column of times reads as 18 * 60 (semantics.duration_seconds) and one that
# writes its seconds as sixty times that (decoder._in_seconds). Until 2026-12-22 "after 6 pm" read the amount 6, and a
# column of times kept every line above 0:06.
_CLOCK_STATED = re.compile(r"(?<![\w.:])(1[0-2]|0?[1-9])(?::([0-5]\d))?\s?([ap])\.?m\b\.?")
# A two-digit number ending in 0 with an s glued on ("in their 50s", "the 40's"): the ten numbers it begins, 50 to 59,
# whose two ends the question states. A year written so is a period (YEARS_FROM). Until 2026-12-22 it read the number
# 50 alone, and "patients in their 50s" counted the patients aged 50.
_TENS_STATED = re.compile(r"(?<![\w.,/:-])([1-9]0)['’]?s\b")
# A number written with a minus sign before its digits ("over -1", "colder than −5"): below zero. _NUMBER's own digits
# begin after no hyphen, so a range's second end ("18-30") is no amount; until 2026-12-24 a minus sign hid its number
# too, and "does every patient have a pregnancies over -1" read no number at all (the generated sweep's second round:
# 11 of 15 such questions about every line answered No, each gold Yes). A hyphen after a word, a digit or a sign is no
# minus ("top-5", "18-30").
_SIGNED_STATED = re.compile(r"(?<![\w/.,:+\-\u2212])[-\u2212][$€£¥]?\d(?:\d|,(?=\d))*(?:\.\d+)?\s*%?")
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


def _periods(low: str, out: dict[str, float]) -> None:
    """Days, months and years the question writes in digits."""
    for match in _DATE_FORMS.finditer(low):
        period = parse_period(match.group(0))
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


def _numbers(low: str, out: dict[str, float], late: bool = False) -> None:
    """Numbers and times the question writes in digits. A date's digits and a year state no amount, and neither do
    zeros alone: "collections exceeding 100 million dollars ($000)" names thousands as its sheet's title does, and
    read as the amount 0 the question kept every line above 0 (FD-0453, 2026-12-04)."""
    taken = [match.span() for match in (*_DATE_FORMS.finditer(low), *_YEAR.finditer(low), *YEARS_FROM.finditer(low), *_year_runs(low))]
    for match in _CLOCK_STATED.finditer(low) if late else ():     # "6:30 pm": the time of day a cell writes 18:30
        if any(start <= match.start() < end for start, end in taken):
            continue
        taken.append(match.span())
        hour = int(match.group(1)) % 12 + (12 if match.group(3) == "p" else 0)
        out[coordinate(SLOT_NUMBER, number_text(hour * 60 + int(match.group(2) or 0)))] = NUMBER_ALONE
    clocks = list(taken) if late else []
    for match in _TIME_STATED.finditer(low):     # "35:00": a time, read as a sheet's time cells are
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


_BAND = re.compile(r"(?<![\w.,/:+-])(\d+(?:\.\d+)?)\s?[-\u2013]\s?(\d+(?:\.\d+)?)(?![\w/:+-]|[.,]\d)")
_BAND_OPEN = re.compile(r"(?<![\w.,/:+-])(\d+(?:\.\d+)?)\s?\+(?![\w+])")
BANDS_STATED = 1.0     # ranges the question writes out: as sure as a word of the sheet's it names


def _bands(low: str, out: dict[str, float]) -> None:
    """The ranges a question states for a number's groups: "(0-18, 18-30, 30-50, 50+)", in any order. Two ranges or
    more, each from a lower number to a higher, each beginning where the one before it ends, and after them an open
    range that begins where the last ends, if the question writes one. A date's digits and years state none, and one
    range alone is a condition (a number between two), not groups."""
    taken = [match.span() for match in (*_DATE_FORMS.finditer(low), *_YEAR.finditer(low), *YEARS_FROM.finditer(low), *_year_runs(low))]
    free = lambda match: not any(start <= match.start() < end for start, end in taken)     # noqa: E731
    closed = sorted({(float(match.group(1)), float(match.group(2))) for match in _BAND.finditer(low) if free(match)})
    if len(closed) < 2 or any(low_end >= high_end for low_end, high_end in closed) or any(before[1] != after[0] for before, after in zip(closed, closed[1:])):
        return
    edges = [closed[0][0], *(high_end for _, high_end in closed)]
    if any(float(match.group(1)) == edges[-1] for match in _BAND_OPEN.finditer(low) if free(match)):
        edges.append(math.inf)
    out[coordinate(SLOT_BANDS, bands_name(tuple(edges)))] = BANDS_STATED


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


def _is_word_character(character: str) -> bool:
    """What a regular expression's \\w matches in a str: a letter or digit of any script, or the underscore."""
    return character.isalnum() or character == "_"


def stands_whole(text: str, held: str) -> bool:
    """held stands in text as a whole: at some place where no word character touches it on either side. The same answer
    as searching (?<!\\w)held(?!\\w), without building and compiling a pattern for each of a table's values: on a table of
    20,776 lines that took 47 of a question's 54 seconds (31,314 patterns past the regular expressions' cache)."""
    at = text.find(held)
    while at != -1:
        end = at + len(held)
        if (at == 0 or not _is_word_character(text[at - 1])) and (end == len(text) or not _is_word_character(text[end])):
            return True
        at = text.find(held, at + 1)
    return False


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
                out[coordinate(SLOT_VALUE, Col(table_id, position).name, number_text(value))] = STATED_NUMBER_HELD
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


def restated(question: str) -> bool:
    """Whether the late reading reads a number of the question another way than the stock reading does: a time by the
    twelve-hour clock, the ten numbers a two-digit ten begins, or a number below zero (read_question's ``late``)."""
    low = fold(question)
    return any(form.search(low) is not None for form in (_CLOCK_STATED, _TENS_STATED, _SIGNED_STATED))


def read_question(question: str, catalog: Catalog, decoder: Decoder, late: bool = False) -> Reading:
    """The question's reading from its digits and the sheet's own words. late: a clock time, a two-digit ten and a
    number below zero are read as the late list reads them (_numbers); the stock reading keeps the digits as written."""
    low = fold(question)
    raw_words = _TOKEN.findall(low)
    question_words = set(raw_words)
    out: dict[str, float] = {coordinate(SLOT_SHOWN, TOGETHER, count): -SHOWN_MORE * (count - 1) for count in (2, 3)}
    _periods(low, out)
    _numbers(low, out, late)
    _bands(low, out)
    periods = any(name.startswith(f"{SLOT_PERIOD}:") for name in out)
    numbers = any(name.startswith(f"{SLOT_NUMBER}:") for name in out)
    for table in catalog.tables:
        if table.lines:
            _table_words(table.id, decoder.indexes[table.id], question_words, raw_words, low, out, periods=periods, numbers=numbers)
    return Reading(out)


__all__ = ["WRITTEN_YEAR", "read_question", "restated", "without_day", "written_days"]
