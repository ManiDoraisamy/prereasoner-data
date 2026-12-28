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

import itertools
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import NamedTuple
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from engine.program.catalog import Catalog
from engine.program.decoder import Decoder
from engine.program.index import TableIndex, index_of, words_of
from engine.program.language import Col, PeriodSpan, TOGETHER, peers_name
from engine.program.names import (SLOT_CALC_LEFT, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_FILTER, SLOT_KEY, SLOT_LINE, SLOT_MEASURE, SLOT_NUMBER, SLOT_PEERS, SLOT_PERIOD,
                                  SLOT_SECTION, SLOT_SHOWN, SLOT_TABLE, SLOT_VALUE, coordinate)
from engine.program.scoring import Reading
from engine.numeric import hundredth
from engine.program.quantities import kind_of, ratio
from engine.program.semantics import CLOCK_STATED, DIGITS_WRITTEN, AS_PERCENT, POWER_WRITTEN, TIME_STATED, Band, bands_name, clock_numbers, exact_wins, fold, number_text, stands_whole, stated_number
from engine.program.names import SLOT_BANDS
from engine.sheet.names import P_DAY, P_MONTH, P_RANGE, P_YEAR
from engine.sheet.values import APOSTROPHES, COMMA, CURRENCY_CODES, POINT, SPACES, day_figures, day_first_period, days_first, duration_seconds, in_ascii, parse_period, plain_number, uncased

_TOKEN = re.compile(r"[^\W_]+")      # a word of any script, as index.words_of reads the sheet's words
# A year the question writes in digits. A comma or a full stop beside it is the sentence's ("In fiscal year 2023, which
# ...", "... no later than 1960."), a number's only with a digit on its other side ("2,020", "2020.5"): until 2026-11-28
# either one beside a year left it unread, as a period and as a number both.
_YEAR = re.compile(r"(?<![\w/:-])(?<!\d[.,])((?:19|20)\d{2})(?![\w/:-]|[.,]\d)")
# A year ending in 0 written with letters glued on ("the 1970s", "1800's", "1970er", "1970年代"): the ten or hundred years
# it begins, which the stated period question offers (engine/program/closed.py); its digits are no amount.
YEARS_FROM = re.compile(r"(?<![\w.,/:-])((?:1\d|20)\d0)['’]?(?=[^\W\d_])")
# A number of two digits, the last a 0, with letters glued on ("the 80s", "the '90s", "in den 80ern"): the last two of the
# first of ten years where the question means years (WrittenNumbers), as well as ages from 50 to 59.
TENS_GLUED = re.compile(r"(?<![\w.,/:-])['’]?(\d0)(['’]?[^\W\d_]+)")
_TENS_ENDS = re.compile(r"(?<![\w.,/:-])\d0$")
_TENS_LETTERS = 2     # of a script that parts no words, the letters after the digits that are shown with them: "80年代"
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
WRITTEN_WHOLE = 1.0          # a value the question writes whole; one it writes some words of reads by their share, below it
# Of two named columns under - or /, the one named first reads as the left: a word order, breaking what would otherwise be a tie.
LEFT_BY_WORD_ORDER = 0.05
# A condition beyond what the question's words can read costs this; one they read and the program leaves out, this.
EXTRA_CONDITION = 1.0
UNREAD_CONDITION = 0.3
# A word held by more than this share of a table's distinct values (and by more than COMMON_FEWEST of them), or by at least
# this share of its column names (and by COMMON_FEWEST), is common in that table and alone reads nothing.
COMMON_SHARE = 0.2
COMMON_FEWEST = 3


# ------------------------------------------------------------------------------------ the question's numbers, in plain digits
# A question writes its numbers as its language does: "über 1.000 Euro", "plus de 5 000 €", "2,5 %", "上位3店舗", "5万円以上".
# Every reader of its digits reads them from one plain form of it (WrittenNumbers.plain), in which each is written as those
# readers take it: ASCII digits, a comma between thousands and nowhere else, a point before the decimals, and a space beside
# a letter of a script that sets no space between words. Until 2026-12-25 they read the question as it stood, on any sheet:
# "über 1.000 Euro" above 1, "dépassent 5 000 €" above 5, "über 2,5 %" and "上位3店舗" with no number (of 37 phrases in
# fourteen languages, English among them, the numbers of 11 were read, and of nine years five).
# The sizes a numeral sign of Chinese or Japanese written after digits multiplies them by ("5万" is 50,000), by Unicode's own
# numeric value of the sign. Larger ones differ by country (兆 is a million or a trillion): the magnitude questions read those.
_NUMERAL_SIZES = (100, 1_000, 10_000, 100_000_000)
_NUMERAL_WHOLE = 10_000     # from it on a sign multiplies all that stands before it ("3千万"), below it the digits alone ("2千5百")
_NUMERAL_DIGITS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_RUN = re.compile(rf"(?<![\w.,/:{APOSTROPHES}])(?:[1-9]\d{{0,2}}(?:[{SPACES}]\d{{3}})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,{APOSTROPHES}]\d+)+)(?!\d|[/:]\d)")
_LED_BY_POINT = re.compile(r"(?<![\w.,/:])\.\d+(?!\w|[.,/:]\d)")     # ".9", "$.75", ".5%": nothing written before the decimals
_LIST_NUMBER = re.compile(r"(?:0|[1-9]\d*)(?:\.\d+)?")
_DASHES = "[-\u2013\u2014\u301c\uff5e~]"     # between the two ends of a range
_DASH_BEFORE, _DASH_AFTER = re.compile(rf"(\d+(?:\.\d+)?)\s?{_DASHES}\s?$"), re.compile(rf"\s?{_DASHES}\s?(\d+(?:\.\d+)?)")
_THOUSANDS = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?")     # a number as English groups it
# A year's digits written against a letter that no space sets apart ("2020年", "2000円"): a year, or as many of something.
_YEAR_DIGITS = r"(?<![\w.,/:-])((?:19|20)\d\d|1[0-8]\d0)"
_YEAR_AGAINST = re.compile(rf"{_YEAR_DIGITS}(?=[^\W\d_])")
_YEAR_ENDS = re.compile(rf"{_YEAR_DIGITS}$")
_MONEY_AGAINST = re.compile(rf"(?<![^\W\d_])([^\W\d_]{{1,3}})(?=(?:[1-9]\d{{0,2}}(?:[.,{APOSTROPHES}]\d{{3}})+|[1-9]\d?(?:,\d\d)+,\d{{3}})(?!\d))")     # "Rp500.000", "CHF10'000", "Rs1,50,000": up to three letters against a number its thousands' marks show
_CODE_AGAINST = re.compile(r"(?<![^\W\d_])([A-Z]{3})(?=\d+(?:[.,]\d+)*(?!\w))")     # "USD500": three capitals against a number, money where they are a currency's code (as in a cell: values.led_number)
_SHORT_AGAINST = re.compile(r"(?<=[^\W\d_]{2}\.)(?=\d)")     # "Rs.500", "Nr.5": a word cut short, its full stop against a number
_LETTERS_AGAINST = re.compile(rf"(?<![\w.])([^\W\d_]+)(\d+(?:[.,{APOSTROPHES}]\d+)*)(?!\w)")     # "top5", "Rs500"
_PERCENT_BEFORE = re.compile(r"(?<![\w%])%(\d+(?:[.,]\d+)*)(?![\d%])")     # "%12,5", as Turkish writes a percent
# What of an ASCII question may be written so: marks or spaces among digits, a percent sign before them, letters against them.
_WRITTEN_OTHERWISE = re.compile(r"\d[.,' ]\d|%\d|[^\W\d_]\.?\d")


def _numeral(character: str) -> int:
    """What a numeral sign multiplies the digits before it by, 0 for any other character."""
    size = unicodedata.numeric(character, 0) if unicodedata.category(character) == "Lo" else 0
    return int(size) if size in _NUMERAL_SIZES else 0


def _spaced_numbers(question: str, catalog: Catalog | None) -> str:
    """The question with its digits and marks as ASCII writes them, and a space between a number, with the numeral signs
    that belong to it, and a letter of a script without case beside it, or the letters of its money. A numeral sign or a
    year against such a letter is left as it stands, for WrittenNumbers to read. Beside the sheets of ``catalog`` the
    letters of a unit they state stand apart too ("Rs500" of a "Price (Rs)"), and so does a word written small against up
    to four digits ("the top5 items"), unless the sheets write the two as one word: "type1", a column's name. A square and
    a cube are of their letters ("m2", "co2"), as one letter against one digit is ("H1"), and a code is written large
    ("B12", "BU1032")."""
    out: list[str] = []
    inside = False     # within a number: its digits and the signs after them
    for character in question:
        character = in_ascii(character)
        before = out[-1][-1:] if out else ""
        if character.isdigit():
            if before and not inside and uncased(before):
                out.append(" ")
            elif before == "-" and len(out) > 1 and uncased(out[-2][-1:]):     # "ל-100": the hyphen joins a word to the number
                out[-1] = " "
            inside = True
        elif inside and uncased(character):
            if not _numeral(character):
                if not _numeral(before) and not _YEAR_ENDS.search("".join(out[-5:])) and not _TENS_ENDS.search("".join(out[-3:])):
                    out.append(" ")
                inside = False
        elif inside and character not in f".,{APOSTROPHES}":
            inside = False
        out.append(character)
    text = _CODE_AGAINST.sub(lambda match: match.group() + " " * (match.group().casefold() in CURRENCY_CODES), "".join(out))
    text = _SHORT_AGAINST.sub(" ", _MONEY_AGAINST.sub(r"\1 ", text))
    if catalog is not None:
        text = _LETTERS_AGAINST.sub(lambda match: f"{match[1]} {match[2]}" if _stand_apart(match[1], match[2], catalog) else match.group(), text)
    return _PERCENT_BEFORE.sub(r"\1%", text)


def _stand_apart(letters: str, digits: str, catalog: Catalog) -> bool:
    """Whether letters against digits are a word of their own beside a number (_spaced_numbers)."""
    if len(letters) < 3 and digits in ("2", "3") or len(letters) == len(digits) == 1:
        return False
    word = fold(letters + digits)
    return ((fold(letters) in catalog.units_stated or letters[1:].islower() and digits.isdigit() and len(digits) <= 4)
            and not any(word in held for table in catalog.tables for index in (index_of(table),) for held in (index.name_counts, index.title_words, index.value_words)))


@dataclass(frozen=True, slots=True)
class WrittenNumber:
    """One number of a question that is not written plainly: where it stands in WrittenNumbers.text, and what its writing can
    say, each reading as (what the API is told of it, its plain digits). ``thousands``: written as English groups a
    number, which it is unless the sheet or the question shows otherwise (closed.numbers_record). ``sized``: the plain
    digits of its first reading hold the numeral signs after it. ``tens``: two digits that may begin ten years ("the 80s")."""
    start: int
    end: int
    text: str
    readings: tuple[tuple[str, str], ...]
    thousands: bool = False
    sized: bool = False
    tens: bool = False


NO_YEARS = "no ten years of the calendar: ages, an amount, a time, a place in an order or a name"


class WrittenNumbers:
    """A question's numbers as it writes them, and the question with each written plainly. A writing that says one number is
    read by rule: "12.500,50", "1 234 567", "1'000", "3,4,5" (three numbers), "5万". One that says more than one is the
    API's to read, by the question's language and what it asks (closed.numbers_record): "1.000" (a thousand, or one to
    three decimals), "12,5" (a decimal, or two numbers), "1 500" (one number, or two), "2000円" (a year, or as many),
    "5百貨店" (500, or 5 of what begins with the sign). Unasked, the first of its readings stands. ``catalog``: the sheets it
    is asked of, whose units and words tell letters from the number against them (_spaced_numbers), and one of whose cells
    may hold the writing as a text: "600 123 456", a telephone's, is that text and no number. ``layouts``: the same sheets'
    tables laid out another way, which hold as cells the years the sheets write in their headings, read only of a question
    that writes two digits so (_tens)."""

    def __init__(self, question: str, catalog: Catalog | None = None, layouts: Iterable[Catalog] = ()):
        self.text = question if question.isascii() and not _WRITTEN_OTHERWISE.search(question) else _spaced_numbers(question, catalog)
        dated = [match.span() for match in _DATE_FORMS.finditer(self.text)]
        found = [number for number in (*self._years(), *self._with_numerals(), *self._runs(), *self._led_by_point(catalog), *self._tens(catalog, layouts))
                 if not any(start < number.end and number.start < end for start, end in dated) and not (catalog is not None and catalog.holds_text(number.text))]
        self.numbers: list[WrittenNumber] = []
        for number in sorted(found, key=lambda number: (number.start, -number.end)):
            if not self.numbers or number.start >= self.numbers[-1].end:
                self.numbers.append(number)

    def _years(self):
        for match in _YEAR_AGAINST.finditer(self.text):
            text = match.group(1)
            if uncased(self.text[match.end()]):     # kept against its letter, a year that ends in 0 is offered as the ten years it begins (YEARS_FROM)
                year, amount = (f"the year {text}", text if text.endswith("0") else f"{text} "), (f"the number {text}", f"{int(text):,} ")
                yield WrittenNumber(match.start(), match.end(), text, (year, amount) if text >= "1900" else (amount, year))

    def _with_numerals(self):
        """The numbers with numeral signs after their digits: digits, a sign, and as many more of both as make one number."""
        text, end = self.text, 0
        for match in _NUMERAL_DIGITS.finditer(text):
            if match.start() < end or text[match.start() - 1:match.start()] in (".", ","):
                continue
            total = section = Decimal(0)
            held, at, last = Decimal(match.group().replace(",", "")), match.end(), 0
            while at < len(text) and (size := _numeral(text[at])) and (not last or size < last or size >= _NUMERAL_WHOLE > last):
                if size < _NUMERAL_WHOLE:
                    section += (held or 1) * size
                else:
                    total, section = total + (section + held) * size, Decimal(0)
                held, last, at = Decimal(0), size, at + 1
                more = _NUMERAL_DIGITS.match(text, at)
                if more is not None and (value := Decimal(more.group().replace(",", ""))) < size:
                    held, at = value, more.end()
            if not last:
                continue
            end, plain = at, f"{(total + section + held).normalize():,f}"
            close = " " if text[at:at + 1].isalpha() else ""
            readings = ((_told(plain), plain + close),)
            if held == 0 and last < _NUMERAL_WHOLE and close:     # "5百貨店": the sign may begin the word after it
                readings += ((_told(match.group()), f"{match.group()} {text[match.end():at]}"),)
            yield WrittenNumber(match.start(), at, text[match.start():at], readings, sized=True)

    def _tens(self, catalog: Catalog | None, layouts: Iterable[Catalog]):
        """The two digits, the last a 0, with letters glued on, that may begin ten years the sheets hold one of
        (Catalog.years_from): as they stand ("patients in their 50s", "50km"), or those years, written in full: "the
        80s" as "the 1980s", which every reader takes for the ten years (YEARS_FROM). "Did he make more films in the 80s
        than in the 90s?" was read of the figures 80 to 89 and 90 to 99, and no film is of such a year (the generated
        sweep, 2026-12-26)."""
        glued = [match for match in TENS_GLUED.finditer(self.text) if not _numeral(match.group(2)[0])]     # "80万" is one number
        sheets = [catalog, *layouts] if glued and catalog is not None else ()
        for match in glued:
            letters = match.group(2)
            joined = uncased(letters[0])
            letters = letters[:_TENS_LETTERS] if joined else letters
            text = self.text[match.start():match.end(1)] + letters
            years = sorted({year for held in sheets for year in held.years_from(int(match.group(1)))})
            if years or joined:
                yield WrittenNumber(match.start(), match.start() + len(text), text, ((NO_YEARS, f"{match.group(1)} {letters}" if joined else text), *((f"the ten years {year} to {year + 9}", f"{year}{letters}") for year in years)), tens=True)

    def in_years(self, text: str, said: Mapping[str, str]) -> str:
        """The question, or a part of it, with each two digits that ``said`` holds to be ten years written so in full."""
        for number in self.numbers:
            if number.tens and (full := said.get(number.text)) in {plain for _told, plain in number.readings[1:]}:
                own = lambda found, text=text: not (before := text[found.start() - 1:found.start()]) or uncased(before) or not before.isalnum()     # noqa: E731
                text = re.sub(rf"(?<![\d.,/:-]){re.escape(number.text)}", lambda found, full=full, own=own: full if own(found) else found.group(), text)
        return text

    def _runs(self):
        for match in _RUN.finditer(self.text):
            text = match.group()
            by_point, by_comma = plain_number(text, POINT), plain_number(text, COMMA)
            thousands = _THOUSANDS.fullmatch(text) is not None
            # three digits after each comma group a number; they are numbers apart where the first has three too ("orders 101,102")
            apart = _numbers_apart(text) if not thousands or text[3] == "," and "." not in text else ()
            readings = [(_told(plain), plain) for plain in dict.fromkeys((by_point, by_comma)) if plain is not None and not self._ends_two_ranges(match, apart)]
            if apart:
                count = "two" if len(apart) == 2 else len(apart)
                readings.append((f"{count} numbers apart: {', '.join(apart[:-1])} and {apart[-1]}", ", ".join(apart)))
            if readings:
                yield WrittenNumber(match.start(), match.end(), text, tuple(readings), thousands)

    def _led_by_point(self, catalog: Catalog | None):
        """The numbers that write nothing before their point: "less than .9 viewers" was read with no number, and by the one
        cell nearest to it (WikiTableQuestions' find set, 2026-12-28). One a cell of the sheets writes so within its text
        is of a name: ".45 ACP"."""
        for match in _LED_BY_POINT.finditer(self.text):
            if catalog is None or not catalog.holds_in_text(match.group()):
                yield WrittenNumber(match.start(), match.end(), match.group(), ((_told(f"0{match.group()}"), f"0{match.group()}"),))

    def _ends_two_ranges(self, match, apart: tuple[str, ...]) -> bool:
        """Whether a run of digits is the end of one range and the beginning of the next ("0-10,10-20"), and so two numbers:
        a dash and a number on either side, the four of them in order."""
        before, after = _DASH_BEFORE.search(self.text, 0, match.start()), _DASH_AFTER.match(self.text, match.end())
        if len(apart) != 2 or before is None or after is None:
            return False
        first, end, begins, last = (float(digits) for digits in (before.group(1), *apart, after.group(1)))
        return first < end <= begins < last

    def plain(self, said: Mapping[str, str] | None = None) -> str:
        """The question with each number in plain digits: as ``said`` ({a number's writing: its plain digits}), else as its
        first reading."""
        said, out, at = said or {}, [], 0
        for number in self.numbers:
            out += [self.text[at:number.start], said.get(number.text, number.readings[0][1])]
            at = number.end
        return "".join((*out, self.text[at:]))

    def sized(self, said: Mapping[str, str] | None = None) -> bool:
        """Whether a magnitude the question writes after a number is in that number's plain digits."""
        return any(number.sized and (said or {}).get(number.text, number.readings[0][1]) == number.readings[0][1] for number in self.numbers)


def _told(plain: str) -> str:
    """A number in plain digits as the API is told it: without marks between its thousands and with no zero after its decimals."""
    return f"the number {number_text(float(plain.replace(',', '')))}"


def _numbers_apart(text: str) -> tuple[str, ...]:
    """The numbers a run of digits writes one after another: "3,4,5"; "5 100", where the second could stand alone. None of them
    where a part is no number so, or one that reads more than one way by itself."""
    if "," in text:
        parts = text.split(",")
        whole = parts[0] != "0" or len(parts) > 2
    else:
        parts = text.split(" ")
        whole = len(parts) == 2 and "." not in text and not parts[1].startswith("0")
    return tuple(parts) if len(parts) > 1 and whole and all(_LIST_NUMBER.fullmatch(part) and plain_number(part, COMMA) in (None, part) for part in parts) else ()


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
    (Catalog.day_first), else the way that names more days among those the sheets hold (Catalog.reaches). Where both name
    as many, month first, but for a day written with full stops ("04.05.2026"), which no country writes so. A date cell reaches the engine as its day alone, in no order: "how many orders were placed
    before 10/05/2026", of orders from 4 May to 22 July, was read as 5 October and answered with all 12 for 2, with no
    warning (a made-up list, 2026-12-25)."""
    days = [day for match in _DATE_FORMS.finditer(low) if day_figures(day := match.group(0))]
    shown = days_first(figures for day in days for figures in day_figures(day))
    shown = catalog.day_first if shown is None else shown
    if shown is not None or not days:
        return bool(shown)
    read = [(parse_period(day), day_first_period(day)) for day in days]
    ahead = sum(catalog.reaches(second.start) - catalog.reaches(first.start) for first, second in read if first is not None and second is not None)
    return ahead > 0 if ahead else all("." in day for day in days)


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


def _bands(low: str, out: dict[str, float]) -> None:
    """The ranges a question states for a number's groups, where its writing alone says so (ranges_read)."""
    stated = written_ranges(low, told=False)
    if stated is not None:
        out[coordinate(SLOT_BANDS, stated.name)] = BANDS_STATED


# A number of the ranges a question writes out: digits, a comma only between thousands, any letters glued on ("100k",
# "39歳"), a percent sign, a minus sign or the sign of an open range before it ("<50", "≥ 65") and a plus after it ("65+").
# A time's digits and a fraction's are none.
_RANGE_END = re.compile(r"(?<![^\W\d_])(?<![\d.,])(?<!\d[:/])(?:(?P<sign>[<>]=?|[\u2264\u2265])\s?)?(?P<minus>(?<![\w)\]%])(?<!\d\s)[-\u2212](?=[$€£¥]?\d))?[$€£¥]?"
                        r"(?P<digits>\d(?:\d|,(?=\d{3}(?!\d)))*(?:\.\d+)?)(?P<glued>[^\W\d_]*)(?P<percent>\s?%)?(?P<up>\+(?![\w+]))?(?![\w%]|[.,:/]\d)")
_RANGE_DASH = re.compile(rf"\s?{_DASHES}\s?")
_RANGE_JOIN = re.compile(r"[^\d,;:/()\[\]|\n&?!.]+")     # what stands between a range's two ends: a dash, or "to" in whatever language
_JOIN_WRITTEN, _JOIN_TOLD = 14, 24     # the longest it is, by the writing alone and where the question is read to list ranges ("from 18 years up to 30")
_SENTENCE_MARKS = re.compile(r"[:?!]|\.(?!\d)|[\u3002\uff1a\uff1f]")     # what no list of ranges is written over
_WAYS_MOST = 8     # the most ways of reading a question's ranges that are told apart (closed.RANGES_QUESTION)


class _End(NamedTuple):
    """A number of a question that a range may begin or end with: the last place it is written to (``step``: 1 of "18", 0.01
    of "9.99", 1,000 of "10k"), where it stands, the sign of the open range it ends (">=" of "65+", "" for none), the
    letters glued to it, what it is multiplied by (0 where nothing says) and the unit it is in, a percent sign or the
    units call's ("" where nothing says)."""
    number: float
    step: float
    start: int
    end: int
    sign: str
    glued: str
    times: float
    unit: str


class RangesRead(NamedTuple):
    """One way of reading a question's ranges: the ranges, lowest first; for each the places among its numbers of the two it
    is written by (None for an open end) and whether it holds the end it writes; whether the numbers alone read so (else
    it is the units call's to say); and the unit it states them in ("" for none)."""
    bands: tuple[Band, ...]
    ends: tuple[tuple[int | None, int | None, bool], ...]
    written: bool
    unit: str = ""

    @property
    def name(self) -> str:
        """The ranges as a coordinate and a grain spell them (semantics.bands_name), with their unit after them."""
        return bands_name(self.bands) + (f" {self.unit}" if self.unit else "")


def written_ranges(question: str, told: bool = True) -> RangesRead | None:
    """The ranges a question writes out for the groups of a number, two or more, as its numbers read (ranges_read); None
    where it writes none."""
    return next((read for read in ranges_read(question, told) if read.written), None)


def ranges_read(question: str, told: bool = True, stated: Mapping[str, tuple[float, str]] = MappingProxyType({})) -> tuple[RangesRead, ...]:
    """The ways a question's numbers read as ranges it sorts something into, the likeliest by its writing first, in any
    language: no word is read. Two ranges or more, none reaching into the next, an open one below the lowest, above the
    highest or both.

    By its writing alone (_ranges_listed): "under 18, 18-30, 30-50 or over 50". Where the units call reads that the
    question writes ranges out (``told``: closed.group_scores), also those two of which stand apart with a dash in both
    ("1980-1985 and 1995-1999"). The numbers do not tell whether one beside the ranges is a condition's ("of the members
    over 18, how many are 18-30, 30-50 or 50+"), whether ranges that stand apart in words are any ("under 20, 30-39 and
    over 70"), nor whether an open one that no other begins or ends beside holds the number it writes ("over 70", "70 or
    more"): each such way is one more, for the units call to tell apart (closed.RANGES_QUESTION).

    ``stated``: what each number is read to be multiplied by, 0 where nothing says, and the unit it is stated in ({"5":
    (0, "minutes")}, {"2": (1000000, "")}). A "k" is a thousand where nothing says otherwise. A size, a unit or a percent
    sign written of one number may be that of the others that say none (_lent): the likeliest way holds the most ranges,
    and of those the most that meet, and the same numbers are at what they say themselves where nothing is won by
    another's ("a fee of 0-20 or 20-40 and a rate over 5%" are no percents of a fee). In two units, each is in the smaller
    ("under 30 minutes, 30-60 minutes, 1-2 hours")."""
    low = question.lower()
    taken = [match.span() for match in _DATE_FORMS.finditer(low) if len(set(re.findall(r"[/.-]", match.group()))) == 1]     # "0-9.99" is a range, no day
    if not told:     # a run of years is a period, unless the question is read to write ranges out
        taken += [match.span() for match in (*_YEAR.finditer(low), *YEARS_FROM.finditer(low), *_year_runs(low))]
    ends = []
    for match in _RANGE_END.finditer(low):
        if not any(start <= match.start("digits") < end for start, end in taken):
            digits = match["digits"].replace(",", "")
            sign = ">=" if match["up"] else {"\u2264": "<=", "\u2265": ">="}.get(match["sign"], match["sign"] or "")
            times, unit = stated.get(number_text(float(digits)), (0.0, ""))
            times = times or (1000.0 if match["glued"] == "k" else 0.0)
            ends.append(_End(float(digits) * (-1.0 if match["minus"] else 1.0), 10.0 ** -len(digits.partition(".")[2]), match.start(), match.end(), sign, match["glued"], times, AS_PERCENT if match["percent"] else unit))
    ways: list[RangesRead] = []
    joined = [_RANGE_DASH.fullmatch(low[one.end:after.start]) is not None for one, after in zip(ends, ends[1:])]
    for lent in _lent(ends, joined):
        kinds = [end.unit if end.unit in ("", AS_PERCENT) else kind_of(end.unit) for end in lent]
        parted = {place for at, dash in enumerate(joined) if dash and kinds[at] != kinds[at + 1] for place in (at, at + 1)}     # a dash between two kinds writes no range
        for what in dict.fromkeys(kind for place, kind in enumerate(kinds) if place not in parted):
            at = [place for place, kind in enumerate(kinds) if kind == what and place not in parted]
            unit = min({lent[place].unit for place in at}, key=lambda unit: (ratio(unit, lent[at[0]].unit), unit)) if what not in ("", AS_PERCENT) else what
            sized = [end._replace(number=end.number * size, step=end.step * size) for end in map(lent.__getitem__, at) for size in ((end.times or 1.0) * float(ratio(end.unit, unit) if end.unit != unit else 1),)]
            for places, (bands, written) in _ways_of(sized, low, told).items():
                way = tuple((None if first is None else at[first], None if last is None else at[last], held) for first, last, held in places)
                in_percent = lambda band: band._replace(low=hundredth(band.low), high=hundredth(band.high), way=AS_PERCENT)     # noqa: E731
                ways.append(RangesRead(tuple(map(in_percent, bands)) if what == AS_PERCENT else bands, way, written, "" if what == AS_PERCENT else unit))
    likeliest: dict[tuple, RangesRead] = {}     # of each way's numbers
    for way in sorted(ways, key=lambda way: (len(way.bands), sum(not band.apart for band in way.bands), way.written), reverse=True):
        likeliest.setdefault(way.ends, way)
    return tuple(likeliest.values())[:_WAYS_MOST]


def _lent(ends: list[_End], joined: list[bool]) -> list[tuple[_End, ...]]:
    """A question's numbers with the size and the unit some of them say lent to those that say none: between the two a
    dash joins (``joined``: each number to the next), which are in one unit, the second's, whatever was read of the first
    alone ("1-2 hours": the 1 of "30-60 minutes, 1-2 hours" was read in minutes at 0.96); to every one before it ("0-10,
    10-20 and 20-30%"); to those after it too ("$0-49 million, 50-149, 150 or more"); and to none."""
    def lend(lent, at, giver, unit):
        one, by = lent[at], lent[giver]
        times = one.times or by.times
        if one.glued in ("", by.glued) and (times, unit) != (one.times, one.unit):
            lent[at] = one._replace(times=times, unit=unit)
    out = []
    for before, behind in ((False, False), (True, False), (True, True)):
        lent = list(ends)
        for at in reversed(range(len(joined))):
            if joined[at]:
                lend(lent, at + 1, at, lent[at + 1].unit or lent[at].unit)
                lend(lent, at, at + 1, lent[at + 1].unit)
            elif before:
                lend(lent, at, at + 1, lent[at].unit or lent[at + 1].unit)
        for at in range(1, len(lent)) if behind else ():
            lend(lent, at, at - 1, lent[at].unit or lent[at - 1].unit)
        out.append(tuple(lent))
    return list(dict.fromkeys((*out, tuple(ends))))


def _ways_of(ends: list[_End], low: str, told: bool) -> dict[tuple, tuple[tuple[Band, ...], bool]]:
    """The ways one kind of number of a question reads as ranges: {each way's places: (the ranges, whether the numbers
    alone read so)}, the likeliest first."""
    met = [way for way in dict.fromkeys(_ranges_listed(ends, low, told=way) for way in dict.fromkeys((False, told))) if way]
    met.sort(key=len, reverse=True)
    parted = _ranges_listed(ends, low, told=True, apart=True) if told else ()
    ways = [*met, *(less for way in met for less in (*_with_its_lowest_otherwise(way, ends), *_without_its_open(way, ends)))]
    if told:
        ways += _with_its_last_open(ends, low)
    if _numbers_in(parted) > max(map(_numbers_in, met), default=0):
        ways += [parted, *_with_its_lowest_otherwise(parted, ends), *_without_its_open(parted, ends)]
    read: dict[tuple, tuple] = {}
    for at, way in enumerate(ways if told else ways[:1]):
        versions = _versions(way, ends)
        for version in versions:
            bands = _as_bands(version, ends)
            if bands is not None:
                read.setdefault(version, (bands, at < len(met) and len(versions) == 1))
    return read


def _numbers_in(way: tuple) -> int:
    return len({place for part in way for place in part} - {None})


def _meets(one: _End, other: _End) -> bool:
    """Whether a range that ends at one number and the one that begins at the other leave no number between them, as the
    question writes its numbers: the same one, or the next ("18-30, 31-50"; "0-9.99, 10-19.99")."""
    return 0 <= other.number - one.number <= min(one.step, other.step) * 1.000001


def _as_bands(way, ends: list[_End]) -> tuple[Band, ...] | None:
    """The ranges the numbers at a way's places write, or None where they are none: one falls, one reaches into the next,
    or a sign says that its number ends no such range."""
    bands: list[Band] = []
    for at, (first, last, held) in enumerate(way):
        low, high = -math.inf if first is None else ends[first].number, math.inf if last is None else ends[last].number
        signs = {ends[place].sign[:1] for place in (first, last) if place is not None} - {""}
        if not (low < high or first == last) or bands and low < bands[-1].high or not signs <= ({"<"} if first is None else {">"} if last is None else set()):
            return None
        after = way[at + 1][0] if at + 1 < len(way) else None
        bands.append(Band(low, high, held, last is not None and after is not None and not _meets(ends[last], ends[after])))
    return tuple(bands) if len(bands) > 1 else None


def _versions(way: tuple, ends: list[_End]) -> list[tuple]:
    """A way with whether each of its ranges holds the end it writes: one of two numbers does; an open one as its sign says,
    or as the one beside it leaves it, not the number both write ("over 50" after "30-50") and the next one on ("over 50"
    after "31-49"). Where neither says, it is read both ways ("over 70" after "30-39"; "under 18, and 18 or more")."""
    choices = []
    for at, (first, last) in enumerate(way):
        place = last if first is None else first if last is None else None
        beside = way[at + 1] if first is None and at + 1 < len(way) else way[at - 1] if last is None and at else (None, None)
        if place is None:
            choices.append((True,))
        elif ends[place].sign:
            choices.append((ends[place].sign.endswith("="),))
        else:
            other = beside[0] if first is None else beside[1]
            met = other is not None and (_meets(ends[place], ends[other]) if first is None else _meets(ends[other], ends[place]))
            same = met and ends[place].number == ends[other].number
            choices.append((not same,) if met and (None not in beside or not same) else (False, True))
    twice = lambda held: len(way) == 2 and all(None in part for part in way) and all(held) and ends[way[0][1]].number == ends[way[1][0]].number     # noqa: E731
    return [tuple((*part, holds) for part, holds in zip(way, held)) for held in itertools.product(*choices) if not twice(held)]


def _one_list(one: _End, other: _End, low: str) -> bool:
    """Whether two numbers can stand in one list: no mark that ends a sentence, or opens the list, between them."""
    return _SENTENCE_MARKS.search(low[one.end:other.start]) is None


def _ranges_listed(ends: list[_End], low: str, told: bool = False, apart: bool = False) -> tuple:
    """The places of the ranges a question writes one after another, in whatever order: two or more from one number to
    another, each beginning where the last ends or at the next number written, joined alike or, where that makes more of
    them, as each is ("18-30, 31 to 50, 51-70"); and beside them the open ones: a number alone that is the lowest's low
    end or the highest's high one, whatever word says which side of it is meant. One range is a condition (a number
    between two), unless an open one stands on either side of it, or beside it in signs ("18-64, 65+"). Letters glued to a
    number may be its size ("2m"), but where their script sets no space before a word ("39歳"): none are read where such a
    number may be the end of one. Numbers written one after another, each the next one's, before the lowest range or an
    open one are each a range of its own, two or more of them, or a 0 or a 1, which counts begin at ("1, 2, 3-5 or 6+",
    "0, 1-5, 6+": both places of such a one are its number's). ``told`` that the question lists ranges, every number may be the end of one, one open
    range beside one closed is enough, or two ("under 18, and 18 or more"), and two written with dashes may stand apart;
    ``apart``: any may ("under 30 and over 50")."""
    known = [at for at, end in enumerate(ends) if told or end.glued in ("", "k") or uncased(end.glued[0])]
    unsized = [end for at, end in enumerate(ends) if at not in known]
    joins, dashed = {}, set()     # what joins a number to the one after it, and the numbers with a dash between them
    for one, other in zip(known, known[1:]):
        between = low[ends[one].end:ends[other].start]
        dash = _RANGE_DASH.fullmatch(between) is not None
        if dash:
            dashed |= {one, other}
        if not (ends[one].sign or ends[other].sign) and ends[one].number < ends[other].number and _RANGE_JOIN.fullmatch(between) and len(between) <= (_JOIN_TOLD if told else _JOIN_WRITTEN):
            joins[one] = "-" if dash else between.strip().casefold() or between
    may = lambda one, other: apart and ends[one].number < ends[other].number     # noqa: E731
    follows = lambda one, other: _meets(ends[one[1]], ends[other[0]]) or may(one[1], other[0]) or (     # noqa: E731
        told and joins[one[0]] == joins[other[0]] == "-" and ends[one[1]].number < ends[other[0]].number)
    def run_before(parts, at) -> tuple:
        """The numbers alone written right before a part, each the next one's, each a range of its own."""
        held, place = [], parts[at][0]
        while at and len(parts[at - 1]) == 1:
            at, one = at - 1, parts[at - 1][0]
            if ends[one].sign or one in dashed or not (ends[one].number < ends[place].number and _meets(ends[one], ends[place]) and _one_list(ends[one], ends[place], low)):
                break
            held.insert(0, (one, one))
            place = one
        return tuple(held) if len(held) > 1 or held and ends[held[0][0]].number in (0, 1) else ()
    best, most = (), (0, 0)
    for join in (*dict.fromkeys(joins.values()), None):     # last those joined any way
        parts, at = [], 0      # the question's numbers in its order: a range of two, or one alone
        while at < len(known):
            pair = known[at] in joins and join in (None, joins[known[at]])
            parts.append(tuple(known[at:at + 1 + pair]))
            at += 1 + pair
        for at, part in enumerate(parts):
            if len(part) == 1 and ends[part[0]].sign[:1] == ">":
                found = (*run_before(parts, at), (part[0], None))
                if len(found) > (1 if told else 2) and (len(found), 0) > most:
                    best, most = found, (len(found), 0)
        for first in range(len(parts)):
            for last in range(first, len(parts)):
                if len(parts[last]) == 1:
                    break
                closed = sorted(parts[first:last + 1], key=lambda part: ends[part[0]].number)
                if not all(follows(one, other) for one, other in zip(closed, closed[1:])):
                    continue
                if any(_meets(end, ends[closed[0][0]]) or _meets(ends[closed[-1][1]], end) for end in unsized):
                    return ()
                before, after = ends[parts[first][0]], ends[parts[last][1]]
                alone = sorted((first - at if at < first else at - last, part[0]) for at, part in enumerate(parts) if len(part) == 1 and (
                    ends[part[0]].sign or part[0] not in dashed and (first - 2 <= at < first and _one_list(ends[part[0]], before, low) or last < at <= last + 2 and _one_list(after, ends[part[0]], low))))
                below = next((place for _far, place in alone if (_meets(ends[place], ends[closed[0][0]]) or may(place, closed[0][0])) and ends[place].sign[:1] != ">"), None)
                above = next((place for _far, place in alone if place != below and (_meets(ends[closed[-1][1]], ends[place]) or may(closed[-1][1], place)) and ends[place].sign[:1] != "<"), None)
                opened = [place for place in (below, above) if place is not None]
                if len(closed) < 2 and not (len(opened) == 2 or opened and (told or ends[opened[0]].sign)):
                    continue
                found = (*(run_before(parts, parts.index(closed[0])) or (((None, below),) if below is not None else ())), *closed, *(((above, None),) if above is not None else ()))
                if (len(found), len(closed)) > most:
                    best, most = found, (len(found), len(closed))
    if told and not best:
        for one, other in zip(known, known[1:]):
            lower, higher = (one, other) if ends[one].number <= ends[other].number else (other, one)
            if not {one, other} & dashed and (one not in joins and _meets(ends[lower], ends[higher]) or may(lower, higher)) and _one_list(ends[one], ends[other], low):
                return ((None, lower), (higher, None))
    return best


def _with_its_last_open(ends: list[_End], low: str) -> list[tuple]:
    """Numbers written one after another, each the next one's, none with a sign and no two joined by a dash, each a range of
    its own but the last, which begins an open one ("homes with 1, 2, 3 and 4 or more bedrooms"): the longest such run of
    three or more."""
    runs, run = [], []
    for at, end in enumerate(ends):
        if run and (end.sign or not (ends[run[-1]].number < end.number and _meets(ends[run[-1]], end) and _one_list(ends[run[-1]], end, low)) or _RANGE_DASH.fullmatch(low[ends[run[-1]].end:end.start])):
            runs, run = [*runs, run], []
        run = [*run, at] if not end.sign else []
    longest = max((*runs, run), key=len)
    return [(*((at, at) for at in longest[:-1]), (longest[-1], None))] if len(longest) > 2 else []


def _with_its_lowest_otherwise(way: tuple, ends: list[_End]) -> list[tuple]:
    """A way of reading ranges with the one number of its lowest read the other way: that of an open one as a range of its
    own ("2, 3-5 or 6+ rooms"), a 1 alone as an open one's end ("up to 1, 2-3, 4+"). None where a sign says which it is,
    or the next range begins at that number too."""
    (first, last), (after, beyond) = way[0], way[1]
    if ends[last].sign or after is None or after == beyond or not (ends[last].number < ends[after].number and _meets(ends[last], ends[after])):
        return []
    return [((last, last), *way[1:])] if first is None else [((None, last), *way[1:])] if first == last and ends[last].number else []


def _without_its_open(way: tuple, ends: list[_End]) -> list[tuple]:
    """A way of reading ranges without its lowest, its highest or either, where that is an open one no sign says is any:
    the number that ends it may be a condition's."""
    loose = [part for part in (way[0], way[-1]) if None in part and not ends[part[1] if part[0] is None else part[0]].sign] if len(way) > 2 else []
    return [less for left in (loose[:1], loose[1:], loose) if left and len(less := tuple(part for part in way if part not in left)) > 1]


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
        out[coordinate(SLOT_VALUE, Col(table_id, position).name, folded)] = WRITTEN_WHOLE if whole else 0.8 * share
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


def read_question(question: str, catalog: Catalog, decoder: Decoder, late: bool = False, digits: str | None = None) -> Reading:
    """The question's reading from its digits and the sheet's own words. late: a clock time, a two-digit ten, a number
    below zero, a range's second end after a hyphen (_numbers) and a year of the sheet's own days (_own_years) are read as the late list reads them; the stock
    reading keeps the digits as written.
    digits: the question with its numbers in plain digits, as the API read those that say more than one
    (WrittenNumbers); by rule alone where None. The sheet's names and values are matched with the question as asked."""
    low = fold(question)
    digits = WrittenNumbers(question).plain() if digits is None else digits
    plain = low if digits == question else fold(digits)
    raw_words = _TOKEN.findall(low)
    question_words = set(raw_words)
    out: dict[str, float] = {coordinate(SLOT_SHOWN, TOGETHER, count): -SHOWN_MORE * (count - 1) for count in (2, 3)}
    own_years = _own_years(plain, catalog) if late else {}
    _periods(plain, out, own_years, _day_first(plain, catalog))
    _numbers(plain, out, late, own_years)
    _bands(plain, out)
    periods = any(name.startswith(f"{SLOT_PERIOD}:") for name in out)
    numbers = any(name.startswith(f"{SLOT_NUMBER}:") for name in out)
    for table in catalog.tables:
        if table.lines:
            _table_words(table.id, decoder.indexes[table.id], question_words, raw_words, low, out, periods=periods, numbers=numbers)
    return Reading(out, question, digits)


__all__ = ["WrittenNumbers", "WRITTEN_YEAR", "read_question", "restated", "without_day", "written_days"]
