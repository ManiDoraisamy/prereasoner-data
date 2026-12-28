"""The one parser for numbers and the one parser for dates and periods, plus what a number format says.

No word of any language is read here: a number is digits with its signs, currency marks, percent and grouping; a date
or a period is digits and separators (2019-04-30, 4/30/2019, 2019-04, 4/2019, 2019), and a date the file stores as a
serial day reads through its number format. A month or a quarter written in words stays text: its meaning is the
learned readers' to read. The two-digit year window is Excel's: 00-29 are 20xx and 30-99 are 19xx. A day alone is month
first (US), unless the first figure cannot be a month; a column of them stands in the order its cells show (days_first).
Everything here is pure and deterministic.
"""
from __future__ import annotations

import datetime as dt
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from engine.numeric import has_integer_padding, hundredth
from engine.sheet.names import (ENDS, F_CURRENCY, F_DATE, F_DURATION, F_GENERAL, F_NUMBER, F_PERCENT, F_TEXT, F_TIME, OPENS, P_DAY, P_MONTH, P_RANGE, P_YEAR, STARTS)

# A currency mark: any sign Unicode files as money ($, €, £, ₹, ₩, ₽ ...), up to three capital letters before it saying
# whose ("US$57,500.00", "A$728", "R$ 12"). The cent signs are none: they write a hundredth of their money ("50¢").
_SIGN_OF_MONEY = "[" + "".join(re.escape(chr(code)) for code in range(0x10000) if unicodedata.category(chr(code)) == "Sc" and chr(code) not in "¢￠") + "]"
_MONEY = rf"(?:(?:[A-Z]{{1,3}}\s?)?{_SIGN_OF_MONEY})"
_DIGITS = r"\d[\d,'’]*"      # a figure's digits, and what parts its thousands: commas, or the apostrophes of a Swiss sheet
_NUMBER = re.compile(rf"^(?P<open>\(?)\s*(?P<lead>[-+−–]?)\s*(?P<money>{_MONEY}?)\s*(?P<sign>[-+−–]?)\s*(?P<body>{_DIGITS}(?:\.\d*)?|\.\d+)(?:[eE](?P<exp>[-+]?\d+))?\s*"
                     rf"(?P<after>{_SIGN_OF_MONEY}?)\s*(?P<pct>%?)\s*(?P<trail>-?)\s*(?P<close>\)?)$")
_PARTED = re.compile(r"[,'’]")
_GROUPED = r"(?:\d{1,3}(?:(?:,\d{3})+|(?:['’]\d{3})+)|\d{1,2}(?:,\d{2})+,\d{3})"      # by three, or as India parts them: "1,23,456"
_THOUSANDS_OK = re.compile(rf"^{_GROUPED}(?:\.\d*)?$")
_DOT_AND_THREE = re.compile(r"^\d{1,3}\.\d{3}$")
_ERROR = re.compile(r"^#(?:NULL!|DIV/0!|VALUE!|REF!|NAME\?|NUM!|N/A|ERROR!|GETTING_DATA)$", re.I)     # the file format's own error codes
_MARKER = re.compile(r"^([-‐‑‒–—―−.?*…])\1{0,2}$")     # one mark written once to three times ("-", "—", "..", "***"), never a word: a filled cell saying there is no value
_LETTER = r"[^\W\d_]"     # a letter of any script
MINUS_SIGN = "−"     # the minus sign itself (U+2212), as typeset tables print a negative number
EN_DASH = "–"        # the dash typeset tables as often print for it ("–6" under a golf table's "To par")
_MINUS = ("-", MINUS_SIGN, EN_DASH)
_SIGN_OPENS = frozenset("([,;:/")     # after one of these a minus that touches a figure is its sign, as at a cell's opening
_WITH_WORD = re.compile(rf"^(?P<number>\(?[-+−–]?\s*{_MONEY}?\s*{_DIGITS}(?:\.\d+)?\)?%?)\s+\(?{_LETTER}[\w /.-]*\)?$")


@dataclass(frozen=True, slots=True)
class NumberReading:
    """A number read from text: value holds the sign and the magnitude, and a percent as its fraction."""
    value: float
    percent: bool = False
    currency: str = ""


def sum_in_order(values, start=0):
    """The sum of `values` added one after another, left to right, each addition rounded as it is made: what Python 3.11's
    sum() returns. From 3.12, sum() compensates a run of floats (Neumaier), so a sheet's figures could add to another
    last digit under another interpreter: a tie or a total read under the tolerance on one side and not the other (2 of
    5,750 swept tabs under 3.14 against the container's 3.11, 2026-12-18). Every figure the sheet compiler adds is added
    here, so the compiler reads alike under every interpreter. Never math.fsum: that is a third rounding, and would move
    production's 3.11 readings."""
    total = start
    for value in values:
        total = total + value
    return total


def parse_number(text: str) -> NumberReading | None:
    """A cell's text as a number, or None. "1,23" and "12,34,5" are not numbers: thousands must group by three, with commas
    or apostrophes ("1'234'567"), or as India groups them ("1,23,456"; both texts until 2026-12-26). An en
    dash writes a minus as the minus sign does ("–6", "–0.4%"), except before a bare year, where it opens a span whose
    start is unwritten ("–1954": until 1954). Its currency mark stands before the figure ("$1,234", "US$57,500.00") or
    after it ("500 €"), never on both sides; after it, one dot and three digits ("1.200 €") are thousands as often as
    decimals, so the text says no one number. Before 2026-12-25 only a bare $, €, £ or ¥ before the figure was read: a
    pay column written "US$57,500.00" was text, and no question could add it."""
    m = _NUMBER.match(text.strip())
    if m is None:
        return None
    body, money, after = m.group("body"), m.group("money"), m.group("after")
    if after and (money or _DOT_AND_THREE.search(body)):
        return None
    if EN_DASH in (m.group("lead"), m.group("sign")) and body.isdigit() and year_number(float(body)) and not (
            money or after or m.group("pct") or m.group("open")):
        return None
    if _PARTED.search(body) and not _THOUSANDS_OK.match(body):
        return None
    if bool(m.group("open")) != bool(m.group("close")):
        return None
    value = float(_PARTED.sub("", body) + (f"e{m.group('exp')}" if m.group("exp") else ""))
    percent = bool(m.group("pct"))
    if percent:
        value = hundredth(value)
    negative = bool(m.group("open")) ^ any(mark in (m.group("lead"), m.group("sign"), m.group("trail")) for mark in _MINUS)
    if not math.isfinite(value):
        return None
    return NumberReading(-value if negative else value, percent, money or after)


_DIGITS_APART = 15     # a number keeps any two whole numbers of so many digits apart


_POWER_CODE = re.compile(r"\s*\d+[eE]\d+\s*")      # "1E2", "12e4": a bin or a part number, no "1.5E+05"


def digits_kept(text: str) -> bool:
    """Whether a cell writes digits a number does not give back: a zero before them, as a postcode, an office's code or
    a telephone number has ("02139", "0452", "07700900123"), a letter e among them ("1E2", which a number reads as 100), or
    more of them than a number keeps apart (an account of nineteen digits). Such a cell counts as the number it says, and
    is shown, grouped and found as it is written: "02139" was given as 2139, five accounts that differ in their last
    digits were counted as two (review, 2026-12-25), and the bin "1E2" held the items of bin 100 (2026-12-26)."""
    digits = text.strip().lstrip("+-")
    if digits[:1] != "0" and len(digits) <= _DIGITS_APART and "e" not in digits and "E" not in digits:
        return False     # most cells, told at a glance: a sheet asks this of every number in it
    if has_integer_padding(text) or _POWER_CODE.fullmatch(text):
        return True
    return len(digits) > _DIGITS_APART and digits.isascii() and digits.isdigit() and (len(digits) > 300 or int(float(digits)) != int(digits))


_DIGIT_GROUP = re.compile(r"\d+")
_PADDED_GROUP = re.compile(r"(?<![\d.,:])0\d{2,}(?![\d.,:]*\d)")      # "020", "0101", and no "1,007", "0.005" or "10:005"
_GROUPS_PART = re.compile(r"[\s()+/\-\N{NON-BREAKING HYPHEN}\N{EN DASH}]*")      # what may stand between the groups of a number written in them
_GROUPS_DIGITS = 7         # the fewest digits a number written in groups has ("555-0134")
_PADDED_SHARE = 0.05


def digits_in_groups(texts: Collection[str]) -> bool:
    """Whether a column's cells write digits in groups that say no amounts, as telephone numbers, sort codes and serial
    numbers do ("020 5550 0101", "(555) 234-5678", "06 12 34 56 78"): one cell in twenty or more writes a group of three
    digits or more with a zero before them, or every cell as many groups of the same lengths, seven digits or more in
    all, parted by nothing but spaces, hyphens and brackets, three groups or more or two of different lengths: "1990-1994"
    is a span of years. "What is Omar's phone number" had "Phone #1", "Phone #2" and "Phone #3" to answer by, and
    "who is older than Dan" was read of the third (made-up sheets, 2026-12-26)."""
    if sum(_PADDED_GROUP.search(text) is not None for text in texts) >= max(1, _PADDED_SHARE * len(texts)):
        return True
    only: tuple[int, ...] | None = None
    for text in texts:
        widths = tuple(map(len, _DIGIT_GROUP.findall(text))) if _GROUPS_PART.fullmatch(_DIGIT_GROUP.sub("", text)) is not None else ()
        if not widths or only is not None and widths != only:
            return False     # a cell of no such groups, or of others than the cells before it
        only = widths
    return only is not None and sum(only) >= _GROUPS_DIGITS and (len(only) >= 3 or len(set(only)) > 1)


def is_error(text: str) -> bool:
    return bool(_ERROR.match(text.strip()))


def is_marker(text: str) -> bool:
    """A filled cell that says there is no value: a mark such as "-" or "?"."""
    return bool(_MARKER.match(text.strip()))


def number_with_word(text: str) -> NumberReading | None:
    """A number with a word after it, as 300,000 (MAQ): the number, or None. The cell stays a stray of its column."""
    m = _WITH_WORD.match(text.strip())
    return parse_number(m.group("number")) if m else None


_ASIDE = re.compile(rf"^(?P<number>[-+−]?\s*{_MONEY}?\s*{_DIGITS}(?:\.\d+)?%?)\s*\((?P<aside>[^()]+)\)?$")
_UNIT_ASIDE = re.compile(r"^(?P<before>[^()]*\S)\s*\([^()]*\d[^()]*\)$")     # what stands before a bracket holding a figure
_QUANTITY = re.compile(rf"^(?P<number>\(?[-+−–]?\s*{_MONEY}?\s*{_DIGITS}(?:\.\d+)?\)?)\s+(?P<unit>{_LETTER}[^\W\d_/.-]*[/.-]?(?:[ /.-]?{_LETTER}[^\W\d_/.-]*){{0,2}})$")


def aside_number(text: str) -> NumberReading | None:
    """A number with a second figure in brackets after it, as "41(11)" or "38 (100)": the bracket holds another reading
    of it (another unit) or a part of it, so the cell reads as its first number; None otherwise. Only figures: a bracket
    holding words ("4 (last: 1958)", "300,000 (MAQ)") is no aside of a number. The bracket may be left open: three HiTab
    train tables print a coefficient and its error as "0.796 (0.161", and the lines of figures were read as lines of the
    header (2026-12-25)."""
    m = _ASIDE.match(" ".join(text.split()))
    if m is None or parse_number(m.group("aside")) is None:
        return None
    return parse_number(m.group("number"))


# What a printed table sets on a figure without changing it: a note's sign after it (an asterisk, a dagger, a raised
# figure, a letter or a number in square brackets, a number after a backslash as the Statistical Abstract writes it), a
# tie ("2="), a doubt ("4?"), "and more" ("2,000+"), the raised letters of an ordinal ("3ª", "1º"), or, before it,
# "about" ("~6", "±150") or "number" ("#14").
_MARKS_BEFORE = re.compile(r"^[*†‡§¶^~≈=#±]+\s*")
_MARKS_AFTER = re.compile(r"(?:\s*(?:[*†‡§¶^~≈=#±+?ªº⁰¹²³⁴⁵⁶⁷⁸⁹]|\[[^\[\]\s]{1,3}\]|\\\d{1,2}))+$")

# A half, a quarter, a third written as one sign, alone or after a whole number: "½", "6½", "2 ¾".
_FRACTION_SIGN = "[" + "".join(chr(code) for code in range(0x10000) if unicodedata.decomposition(chr(code)).startswith("<fraction>") and unicodedata.numeric(chr(code)) < 1) + "]"
_WITH_FRACTION = re.compile(rf"(?P<whole>.*\d)? ?(?P<part>{_FRACTION_SIGN})")
_THOUSANDS_APART = re.compile(r"(?<![\d.,])\d{1,3}(?: \d{3})+(?! ?\d)")
_ORDINAL = re.compile(rf"^(?P<number>{_DIGITS})(?P<letters>{_LETTER}{{2}}){_LETTER}?(?: ?\([^()\d]*\))?$")


# More letters than any cell that is one figure writes before its first bracket: three of a currency, an exponent's one,
# and the twelve of a suffix or a prefix (_SUFFIXED, _PREFIXED) or the twenty of a unit (quantity_of).
_FIGURE_LETTERS = 40
_FIGURE_RUNS = 12          # ...and more runs of digits: the threes of a number of 36 digits
_SAYS_MORE = re.compile(rf"(?:[\W\d_]*+{_LETTER}){{{_FIGURE_LETTERS + 1}}}|(?:\D*+\d++){{{_FIGURE_RUNS + 1}}}")


def _says_more(text: str) -> bool:
    """Whether a text writes more letters than one figure and its unit do (_FIGURE_LETTERS), or more figures (_FIGURE_RUNS),
    so that no reader of such a cell need go over it. Each went over all of it, and several of them, each time a sheet was
    compiled: 23 of the 72 seconds that took of 42,656 reviews (DataBench 061_Disneyland, 2026-12-27)."""
    if len(text) <= _FIGURE_LETTERS:
        return False
    bracket = text.find("(")
    return _SAYS_MORE.match(text, 0, len(text) if bracket < 0 else bracket) is not None


def unmarked(text: str) -> str:
    """A text without the marks a sheet sets on it: "March 30" of "March 30†", "11/09/2013" of "11/09/2013 [2]", "6" of "~6"."""
    return _MARKS_AFTER.sub("", _MARKS_BEFORE.sub("", text.strip()))


def marked_number(text: str) -> NumberReading | None:
    """A number with such marks set on it ("43*", "2008†", "2=", "159+", "1,234[5]", "2010 \\2", "#14"), its thousands set apart
    by spaces ("18 520", "1 420 436"), a fraction's sign after it ("6½"), or written as the place it names, with the letters that number takes and any note
    after them ("18th", "4th (t)", "27thq"): the number, or None where the text is a plain number or none. One such cell says
    nothing, "#14" being a name as often as a rank and "555 123" a telephone's: a column of numbers does
    (compiler._type_column). A bound ("<500", ">0.01") is no such mark: it says on which side the value lies, not the
    value (_BOUND_MARK)."""
    if _says_more(text):
        return None
    text = " ".join(text.split())
    bare = unmarked(text)
    ordinal = _ORDINAL.match(bare)
    reading = parse_number(ordinal.group("number")) if ordinal is not None else None
    if reading is not None and ordinal.group("letters").casefold() == ordinal_suffix(reading.value):
        return reading
    if (fraction := _WITH_FRACTION.fullmatch(bare)) is not None:
        whole = parse_number(fraction.group("whole") or "0")
        return None if whole is None else replace(whole, value=whole.value + math.copysign(unicodedata.numeric(fraction.group("part")), whole.value))
    bare = _closed_up(bare)
    return parse_number(bare) if bare != text else None


def _closed_up(text: str) -> str:
    """A text with the spaces between the thousands of its figures left out: "18 520", "1 234 567 kr"."""
    return _THOUSANDS_APART.sub(lambda figure: figure.group().replace(" ", ""), " ".join(text.split()))


_WITH_COMMA = re.compile(r"(?<![\d.,'’])(?P<whole>\d{1,3}(?:(?:\.\d{3})+|(?: \d{3})+|(?:['’]\d{3})+)|\d+)(?:,(?P<part>\d+))?(?![\d.,'’]| \d{3}(?!\d))")


def commas_read(text: str) -> str | None:
    """A text whose one figure has its decimals after a comma, its thousands set apart by dots or spaces, with that figure
    as this module reads one ("4,02", "1.234,56 kr", "1 234,50 €": "4.02", "1234.56 kr", "1234.50 €"), or None where it
    writes no figure so ("1.38"). Asked of a column that says it writes numbers so (Grid.commas): "1,234" is 1,234 as
    often as 1.234."""
    text = " ".join(text.split())
    figures = _WITH_COMMA.finditer(text)
    figure = next(figures, None)
    if figure is None or next(figures, None) is not None:
        return None
    whole, part = re.sub(r"\D", "", figure.group("whole")), figure.group("part")
    return f"{text[:figure.start()]}{whole}{'.' + part if part else ''}{text[figure.end():]}"


def comma_number(text: str) -> NumberReading | None:
    """The number a text writes so (commas_read), or None."""
    read = None if _says_more(text) else commas_read(text)
    return None if read is None else parse_number(read)


_PAIR = re.compile(r"(?P<first>[1-9]\d*),(?P<second>[1-9]\d*)")


_PAIR_APART = 10      # two things a cell lists by their numbers stand nearer than this in more of the cells than not


def pairs_in_order(texts: Sequence[str]) -> bool:
    """Whether the texts of a column, or of a sheet, can be two whole numbers in order with a comma between them, no number
    with decimals: "1,2" and "3,4", the episodes on each disc, never "4,02" nor "7,4". Prices below ten stand so by
    chance ("2,50", "8,75", "6,20"), two figures after every comma and far more than the ones before it: they are prices."""
    pairs = [(int(m.group("first")), int(m.group("second"))) if (m := _PAIR.fullmatch(text.strip())) is not None else None for text in texts]
    if not pairs or any(pair is None or pair[0] >= pair[1] for pair in pairs):
        return False
    return min(second for _first, second in pairs) < 10 or sum(second - first < _PAIR_APART for first, second in pairs) * 2 > len(pairs)


def _pairs_of_all_lengths(texts: Sequence[str]) -> bool:
    """Whether every one of the texts can be two whole numbers with a comma between them, more digits after it in some
    than in others: the numbers two players wear ("41,7", "35,12"). Percentages to one place ("12,5", "3,1") and prices
    ("2,50") write as many in each."""
    after = {len(m.group("second")) if (m := _PAIR.fullmatch(text.strip())) is not None else 0 for text in texts}
    return 0 not in after and len(after) > 1


DOTTED_CELLS = 3     # so many cells that can be read no other way say that a sheet writes its decimals after a comma
_DOT_GROUPS = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:\.\d{3})+(?![\d.])")      # "1.200", "1.234.567", "1.234,56", never "0.875"
_DOT_AND_DIGITS = re.compile(r"\d\.\d{3}")      # what every one of them holds, looked for from digit to digit
_AFTER_POINT = re.compile(r"\d\.(?:\d{1,2}|\d{4,})(?!\d)|(?<!\d)\.\d|\d,\d{3}[.,]\d|(?<![\d.,])0\d*\.\d")      # "1.38", ".5", "1,234,567", "1,234.5", "0.875"
_WHOLE_ALONE = re.compile(r"[^\d.,]*(\d+)[^\d.,]*")


def thousands_dotted(text: str) -> bool:
    """Whether a text writes one figure that may set its thousands apart by dots ("1.200", also 1.2; "1.234.567 kg")."""
    return _DOT_AND_DIGITS.search(text) is not None and _DOT_GROUPS.search(text) is not None and commas_read(text) is not None


def dotted_columns(columns: Mapping[int, Sequence[str]]) -> frozenset[int]:
    """The columns of a sheet ({column: its cells' texts}) that set their thousands apart by dots, each by its own cells
    where they say. "1.38" and "0.875" write decimals after a point, whatever the next column writes: the commas of
    "3,1" and "7,2", the places of four samples, made 875 of a mass of 0.875 (the review of 2026-12-26). "1.234.567" and
    "1.234,56" can be read no other way; and where every number from a thousand on has a dot and none below it has one, as
    in "1.200", "950", "12.800", the dot is no decimals': a village of 950 was the largest beside one of 12.800. A column
    of nothing but "1.200" and "2.375" says neither, and the sheet's others do: its dots part thousands where
    DOTTED_CELLS of theirs or more can be read no way but with decimals after a comma ("2,50"; whole numbers in order,
    "1,2" and "3,4", say nothing, nor do pairs such as "41,7" and "35,12": beside them an ERA of "3.125" was 3,125, the
    review of 2026-12-26). The quantities beside prices written "2,50" added up to 428.68 for 4,105 (a made-up
    price list, 2026-12-25)."""
    commas, unsaid, out = 0, [], set()
    for column, texts in columns.items():
        marked = [text for text in texts if "." in text or "," in text]
        if not marked:
            continue
        sure = [text for text in marked if comma_number(text) is not None and parse_number(text) is None]
        after_comma = [text for text in sure if "," in text]
        commas += 0 if pairs_in_order(after_comma) or _pairs_of_all_lengths(after_comma) else len(after_comma)
        dotted = {text for text in marked if thousands_dotted(text)}
        if not dotted or any(parse_number(text) is not None and _AFTER_POINT.search(text) is not None for text in marked):
            continue
        figures = [text for text in texts if any(map(str.isdigit, text))]
        if sum(writes_figure(text) or _writes_by_comma(text) for text in figures) * 5 < len(figures) * 4:
            continue     # an address of four numbers, a version: cells that write no one figure
        whole = [int(held.group(1)) for text in figures if len(text) <= _DIGITS_APART and (held := _WHOLE_ALONE.fullmatch(text.strip())) is not None]
        if not dotted.isdisjoint(sure) or len(dotted) >= DOTTED_CELLS and whole and max(whole) < 1000 and sum(number >= 100 for number in whole) * 2 >= len(whole):
            out.add(column)
        else:
            unsaid.append(column)
    return frozenset(out.union(unsaid) if commas >= DOTTED_CELLS else out)


_SIGN_BEFORE = re.compile(r"^([@*†‡§¶^~≈+#])(?=\s*[^\W\d_])")      # a sign before a name ("@ Elm"); before a figure it is the figure's ("+1:06", "#14")
_SIGN_AFTER = re.compile(r"(?<=[\w).])\s?([*†‡§¶^~])$|(?<=[a-zà-öø-ÿ])\s?([+#])$")      # after a name or a figure ("Elm*", "43*"); "A+", "C#" and "65+" are values of their own
_WORD_BEFORE = re.compile(r"^([^\W\d_]+\.?)\s+(?=[^\W_]|#)")
_MARKED_FEWEST = 3        # a mark tells cells apart where this many of them, and one in ten, have it, and as many have not
_MARKED_SHARE = 0.1
_OPENS_LARGE = 0.8        # a word is one where this share of the names it opens, and of the others, open with no small letter


def _mark_of(text: str, place: str) -> str | None:
    if place == OPENS:
        return m.group(1) if not (text[:1].isupper() or text[:1].isdecimal()) and (m := _WORD_BEFORE.match(text)) and m.group(1).islower() else None
    if text[:1].isalnum() if place == STARTS else text[-1:].isalnum():      # no sign
        return None
    m = _SIGN_BEFORE.match(text) if place == STARTS else _SIGN_AFTER.search(text)
    return m.group(m.lastindex) if m else None


def without_marks(text: str, marks: Iterable[tuple[str, str]]) -> str:
    """A cell's text without the marks of its column (cell_marks) it opens or closes with: "Elm" of "@ Elm" and "Elm*"."""
    for mark, place in marks:
        if _mark_of(text, place) == mark:
            text = text[:-len(mark)].rstrip() if place == ENDS else text[len(mark):].lstrip()
    return text


def cell_marks(texts: Iterable[str], plain: int = 0) -> tuple[tuple[str, str], ...]:
    """Each mark that tells some of a column's cells from the others, and where in the cell it stands, those most cells
    have first: a sign before a name or after it ("@ Elm" beside "Elm" is ("@", STARTS), "Ann Lee*" is ("*", ENDS)), or
    a word in small letters before what the other cells open with, a capital or a figure ("at Elm" beside "Elm", "c. 1850"
    beside "1850": ("at", OPENS)). What it says is of the line (a game away from home, a year not sure), and the rest of
    the cell is the name the others write. None where all but a few cells have it, where the cells that have it write one
    name, and no word of cells that are words of small letters throughout ("the elm hall", "an ash hall"). ``plain``: the
    column's other cells, numbers and days as the sheet holds them, which have none."""
    counts = Counter(texts)
    every = sum(counts.values()) + plain
    fewest = max(_MARKED_FEWEST, _MARKED_SHARE * every)
    large = {text for text in counts if not text[len(_mark_of(text, OPENS) or ""):].lstrip()[:1].islower()}     # the name opens with no small letter, whatever word stands before it
    found: list[tuple[int, str, str]] = []
    for place in (STARTS, OPENS, ENDS):
        held: dict[str, list[str]] = {}
        for text in counts:
            if (mark := _mark_of(text, place)) is not None:
                held.setdefault(mark, []).append(text)
        for mark, marked in held.items():
            having = sum(counts[text] for text in marked)
            if not fewest <= having <= every - fewest or len({without_marks(text, ((mark, place),)).casefold() for text in marked}) < 2:
                continue
            large_of = sum(counts[text] for text in marked if text in large)
            if place == OPENS and (large_of < _OPENS_LARGE * having or plain + sum(counts[text] for text in large) - large_of < _OPENS_LARGE * (every - having)):
                continue
            found.append((-having, mark, place))
    return tuple((mark, place) for _having, mark, place in sorted(found))


def quantity_of(text: str) -> tuple[float, str] | None:
    """A number with a unit after it, as "1,370 tons" or "20 knots", the same unit's figure in another unit after it in
    brackets or not ("1.90 m (6 ft 3 in)"): (the number, the unit folded: lower case, a final full stop dropped), or
    None. Spaces may part its thousands ("1 234 kr"). A column holding one unit throughout reads as numbers of it
    (compiler._type_column)."""
    if _says_more(text):
        return None
    text = _closed_up(text)
    aside = _UNIT_ASIDE.match(text)
    m = _QUANTITY.match(aside.group("before") if aside else text)
    if m is None or len(m.group("unit")) > 20:
        return None
    reading = parse_number(m.group("number"))
    if reading is None:
        return None
    return reading.value, m.group("unit").casefold().rstrip(".")


def same_word(one: str, other: str) -> bool:
    """Whether two words are one, or one that the other goes on by a letter or two, as a word's forms do ("mile",
    "miles")."""
    return one == other or min(len(one), len(other)) >= 3 and abs(len(one) - len(other)) <= 2 and (one.startswith(other) or other.startswith(one))


def same_unit(suffixes: Iterable[str]) -> bool:
    """Whether the letters after a column's numbers are one unit, written alike or in a word's forms ("1 week", "3
    weeks", "2 wks." being another)."""
    first, *others = [suffix.casefold().rstrip(".") for suffix in suffixes]
    return all(same_word(first, other) for other in others)


_SUFFIXED = re.compile(rf"^(?P<number>[-+−–]?\s*{_MONEY}?\s*{_DIGITS}(?:\.\d+)?)(?P<apart> ?)(?P<suffix>{_LETTER}{{1,12}}\.?)(?: ?{_SIGN_OF_MONEY})?$")
_PREFIXED = re.compile(rf"^(?P<open>\(?)(?P<lead>[-+−–]?) ?(?P<prefix>{_LETTER}{{1,12}}/?\.?)(?P<apart> ?)(?P<number>[-+−–]?{_DIGITS}(?:\.\d+)?)(?P<close>\)?)$")
_AMOUNT = re.compile(r"\d[,.'’]\d")      # a figure with decimals, or with its thousands parted
_SUFFIX_CELLS = 3       # a column says what stands after its numbers by this many cells
_SUFFIXES_MOST = 6      # and by this many different letters at most: more are a code's
_SUFFIX_FIRST = 100     # a column half of whose first different cells are no numbers, letters after them or not, is not read on


def suffixed_number(text: str) -> tuple[float, str, bool] | None:
    """A number with letters after it, touching it or a space apart ("€110.5M", "565K", "2.4m", "$1.2 billion", "565 Mio.
    €"): (the number, the letters as written, whether they touch it). None where they are a mark on it, as an ordinal's are
    ("18th", "3ª": marked_number)."""
    m = _SUFFIXED.match(_closed_up(text))
    reading = parse_number(m.group("number")) if m is not None and marked_number(text) is None else None
    return None if reading is None else (reading.value, m.group("suffix"), not m.group("apart"))


def prefixed_number(text: str) -> tuple[float, str, bool] | None:
    """A number with letters before it, a space apart or touching it, as money is written with the letters of its
    currency ("USD 1,234.50", "Rs. 1,23,456", "kr 40", "(CHF 1'200.00)"): (the number, the letters as written, True: the
    cells alone never say what they are, "Room 12", "Week 3" and "May 5" being names, which the workbook's loading asks); None
    where they touch a plain whole number, a code ("C4101"). Until 2026-12-26 a column of such amounts was
    text, and nothing could add, rank or compare it."""
    bare = _closed_up(text)
    m = _PREFIXED.match(bare)
    if m is None or not (m.group("apart") or m.group("prefix")[-1] in "./" or _AMOUNT.search(m.group("number"))):
        return None
    reading = parse_number(f"{m.group('open')}{m.group('lead')}{m.group('number')}{m.group('close')}")
    return None if reading is None else (reading.value, m.group("prefix"), True)


def lettered_number(text: str) -> tuple[float, str, bool] | None:
    """A number with letters after it or before it (suffixed_number, prefixed_number): the third says whether the cells
    alone leave open what the letters are."""
    return None if _says_more(text) else suffixed_number(text) or prefixed_number(text)


def writes_figure(text: str) -> bool:
    """Whether a text is one figure, alone or beside the letters of its unit, its currency or its magnitude."""
    return parse_number(text) is not None or lettered_number(text) is not None or quantity_of(text) is not None


def _writes_by_comma(text: str) -> bool:
    """Whether a text is one figure whose decimals stand after a comma, its thousands parted by dots or spaces (commas_read)."""
    return not _says_more(text) and (read := commas_read(text)) is not None and writes_figure(read)


def number_marks_of(text: str, number: float) -> set[str]:
    """The marks a cell read as ``number`` writes it with that English writes otherwise: "," before its decimals, "." or " "
    between its thousands. A cell of a magnitude ("1,2 Mio.", 1,200,000) writes its figure so many powers of ten smaller;
    its marks are told only where the English reading of it is no such figure ("1.2m" writes its decimals after a point)."""
    if not (marks := _MARKS_HELD.findall(text)):
        return set()
    out = {" "} if _THOUSANDS_APART.search(" ".join(text.split())) else set()
    read = commas_read(text) if "." in marks or "," in marks else None
    figure = _FIGURE.search(read) if read is not None else None
    if figure is None:
        return out
    value = float(_PARTED.sub("", figure.group()))
    if value not in (abs(number), abs(number) * 100) and not (_in_magnitude(value, number) and any(map(str.isalpha, text)) and ((plain := lettered_number(text)) is None or not _in_magnitude(plain[0], number))):     # a percent is held as its hundredth
        return out
    return out | ({","} if "," in text else set()) | ({"."} if thousands_dotted(text) else set())


def _in_magnitude(value: float, number: float) -> bool:
    """Whether a number is a figure in thousands, in millions or in any power of ten between and above."""
    return bool(value) and any(math.isclose(abs(number), abs(value) * 10 ** power, rel_tol=1e-12) for power in range(3, 14))


_MARKS_HELD = re.compile(r"(?<=\d)[.,\s](?=\d)")
COMMA_CELLS = 3     # a column says it writes its decimals after a comma where this many of its cells can be read no other way


def decimals_after_comma(texts: Sequence[str]) -> bool:
    """Whether the column that writes these texts has its decimals after a comma: COMMA_CELLS of them or more are a figure
    that can be read no other way ("4,02", "1.234,56", "2,10 kg"), 4 in 5 from the first of those to the last are figures,
    and not every one of those could be two whole numbers in order ("1,2", "3,4"). A cell that reads both ways ("1,234",
    "1.200") then reads as the others do, unless more of the column read both ways than one, wherever they stand in it."""
    sure = [at for at, text in enumerate(texts) if "," in text and _writes_by_comma(text) and not writes_figure(text)]
    if len(sure) < COMMA_CELLS or pairs_in_order([texts[at] for at in sure]):
        return False
    run = texts[sure[0]:sure[-1] + 1]
    either = sum(1 for text in texts if (one := parse_number(text)) is not None and (other := comma_number(text)) is not None and one.value != other.value)
    return either <= len(sure) and sum(writes_figure(text) or _writes_by_comma(text) for text in run) * 5 >= len(run) * 4


def unsettled_suffixes(texts: Iterable[str]) -> dict[str, list[str]]:
    """{the letters a column writes after its numbers, or before them: the first different cells that write them}, the
    letters most cells hold first: 4 in 5 of its cells are numbers, _SUFFIX_CELLS or more with letters beside them. The cells
    do not say what these are: "$1.2 million" and "$3 million" hold one word apart after every number, as "1,370 tons" do,
    and "how much did each region raise" was 1.7 (made-up startups, 2026-12-26). {} for any other column."""
    held = Counter(text for text in texts if not is_marker(text) and not is_error(text))
    first = list(held)[:_SUFFIX_FIRST]
    if sum(lettered_number(text) is not None or parse_number(text) is not None for text in first) * 2 < max(len(first), 1):
        return {}
    read = {text: found for text in held if (found := lettered_number(text)) is not None}
    written: Counter = Counter()
    for text, (_number, suffix, _touches) in read.items():
        written[suffix] += held[text]
    if written.total() < _SUFFIX_CELLS or len(written) > _SUFFIXES_MOST or sum(times for text, times in held.items() if text in read or parse_number(text) is not None) * 5 < held.total() * 4:
        return {}
    return {suffix: [text for text, found in read.items() if found[1] == suffix] for suffix in sorted(written, key=lambda suffix: (-written[suffix], suffix))}


# ------------------------------------------------------------------------------------------- periods
# The time of day a stamp writes after its day, by either clock: "1/7/2023 17:59", "01/07/2023 05:59:00 PM". Its mark left
# the stamp a text, and a counter's 122,675 hours, more than the loading reads as texts, had no days (2026-12-25).
_TIME = r"(?:,?\s+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s?[AaPp]\.?\s?[Mm]\.?)?)?"


def _rx(pattern: str) -> re.Pattern:
    return re.compile(rf"^{pattern}$")


_ISO = _rx(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ]\d{1,2}:\d{2}.*)?")
_MDY = _rx(rf"(\d{{1,2}})([/.\-])(\d{{1,2}})\2(\d{{2}}|\d{{4}}){_TIME}")
_MD = _rx(r"(\d{1,2})/(\d{1,2})")
_YEAR = _rx(r"((?:19|20)\d{2})")
_YEAR_MONTH = _rx(r"(?:(\d{4})[-/](\d{1,2})|(\d{1,2})/(\d{4}))")
_ISO_MONTH = _rx(r"(\d{4})-(\d{2})")
_DAY_ALONE = _rx(r"--(\d{2})-(\d{2})")
_RANGE_SPLIT = re.compile(r"\s+[-–]\s+|(?<=\d)-(?=\d{1,2}/)")


@dataclass(frozen=True, slots=True)
class Period:
    """A stretch of time a cell names. start and end are ISO days, or None when the text gives no year; month, quarter and word then say what it does give."""
    kind: str
    start: str | None = None
    end: str | None = None
    month: int | None = None
    day: int | None = None
    quarter: int | None = None
    word: str | None = None


def full_year(text: str) -> int:
    year = int(text)
    if len(text) >= 4:
        return year
    return 2000 + year if year < 30 else 1900 + year


def _last_day(year: int, month: int) -> int:
    return (dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)).day


def _span(kind: str, year: int, first_month: int, last_month: int, **named) -> Period | None:
    if not 1 <= year <= 9998:
        return None
    return Period(kind, f"{year:04d}-{first_month:02d}-01", f"{year:04d}-{last_month:02d}-{_last_day(year, last_month):02d}", **named)


def _day(year: int, month: int, day: int) -> Period | None:
    try:
        iso = dt.date(year, month, day).isoformat()
    except ValueError:
        return None
    return Period(P_DAY, iso, iso, month=month, day=day)


def _month_day_year(first: int, second: int, year: int) -> Period | None:
    return _day(year, second, first) if first > 12 else _day(year, first, second)


_YEAR_LAST = _rx(r"(\d{1,2})([/.\-])(\d{1,2})\2(\d{2}|\d{4})(?:,? .*)?")     # whatever time follows the day


def year_last(text: str) -> tuple[int, int] | None:
    """The two figures before the year of a day a text writes in digits with the year last ("16/05/2026" and "16.5.26 8:41
    PM" are 16 and 5), or None: which of them is the month, the cells of its column say (days_first)."""
    m = _YEAR_LAST.match(re.sub(r"\s+", " ", text.strip()))
    return (int(m[1]), int(m[3])) if m else None


def days_first(days: Iterable[tuple[int, int]]) -> bool | None:
    """Whether such days put the day before the month, by those that show it: a first figure above 12 is a day, and so is
    a second one. The order most of them show, since one cell of a long column may be typed the other way (1 of 26:
    WikiTableQuestions csv/204-csv/277.csv); None where none shows it, or as many show the one as the other."""
    shown = [first > 12 for first, second in days if (first > 12) != (second > 12)]
    ahead = 2 * sum(shown) - len(shown)
    return ahead > 0 if ahead else None


def day_first_period(text: str) -> Period | None:
    """The day such a text writes with the day before the month ("04/05/2026" is 4 May 2026), or None where it writes none
    so, or the calendar has none."""
    m = _YEAR_LAST.match(re.sub(r"\s+", " ", text.strip()))
    return _day(full_year(m[4]), int(m[3]), int(m[1])) if m else None


def _whole_range(left: Period, right: Period) -> Period | None:
    if left.start is None or right.end is None or left.start > right.end:
        return None
    return Period(P_RANGE, left.start, right.end)


@lru_cache(maxsize=65536)
def parse_period(text: str) -> Period | None:
    """A cell's text as a day or a period written in digits, or None. Only the whole cell counts: a sentence holding a date is not a date."""
    s = re.sub(r"\s+", " ", text.strip())
    if not s or len(s) > 48:
        return None
    if m := _ISO.match(s):
        return _day(int(m[1]), int(m[2]), int(m[3]))
    if m := _MDY.match(s):
        return _month_day_year(int(m[1]), int(m[3]), full_year(m[4]))
    if m := _MD.match(s):
        first, second = int(m[1]), int(m[2])
        month, day = (second, first) if first > 12 else (first, second)
        return Period(P_DAY, month=month, day=day) if 1 <= month <= 12 and 1 <= day <= 31 else None
    if m := _YEAR_MONTH.match(s):
        # "2019-04", "2019/4", "4/2019": a month; "2011-12" and "2001-02" are a season or a fiscal year (the month is the
        # next year's last two digits), as before
        year, month = (int(m[1]), int(m[2])) if m[1] else (int(m[4]), int(m[3]))
        if 1900 <= year <= 2100 and 1 <= month <= 12 and not (m[1] and month == (year + 1) % 100):
            return _span(P_MONTH, year, month, month, month=month)
    if m := _YEAR.match(s):
        return _span(P_YEAR, int(m[1]), 1, 12)
    if len(parts := _RANGE_SPLIT.split(s)) == 2:
        left, right = parse_period(parts[0]), parse_period(parts[1])
        if left and right and left.kind in (P_DAY, P_MONTH) and right.kind in (P_DAY, P_MONTH):
            return _whole_range(left, right)
    return None


def marked_period(text: str) -> Period | None:
    """The day or month a text writes with a sheet's marks set on it ("11/09/2013*", "2019-04†", "4/30/2019 [2]"), or None
    where it writes none, or no mark. A year under a mark is a number (marked_number)."""
    bare = unmarked(text)
    period = parse_period(bare) if bare != text.strip() else None
    return period if period is not None and period.start is not None and period.kind != P_YEAR else None


def in_year(period: Period, year: int) -> Period | None:
    """A day written with no year as that day of a year, or None where the year has none (February 29)."""
    return _day(year, period.month, period.day)


def iso_month(text: str) -> bool:
    """Whether a text writes a year and a month's number and nothing else: "2011-12"."""
    return bool((m := _ISO_MONTH.match(text.strip())) and 1 <= int(m[2]) <= 12)


def month_or_season(text: str) -> bool:
    """Whether such a text may be a season or a fiscal year as well, its second number the next year's: "2011-12"."""
    return iso_month(text) and parse_period(text) is None


def typed_period(text: str) -> Period | None:
    """The day or month a cell's text was read as at the workbook's loading (engine/program/dates.py), written by the
    engine itself as ISO text: "2008-09" is September 2008 there, never the season a sheet may write so (parse_period).
    Read as a sheet's own text, a series of months named in words lost one month of each year from February 2001 to
    December 2011: "average monthly imports in 2008" was the average of eleven (the generated sweep, 2026-12-25). A day
    the cell writes with no year ("February 21") is written "--02-21", as ISO writes one."""
    if m := _DAY_ALONE.match(text.strip()):
        return Period(P_DAY, month=int(m[1]), day=int(m[2]))
    if m := _ISO_MONTH.match(text.strip()):
        year, month = int(m[1]), int(m[2])
        return _span(P_MONTH, year, month, month, month=month) if 1 <= month <= 12 else None
    return parse_period(text)


# ------------------------------------------------------------------------------------------- times and lengths of time
DAY_SECONDS = 86400
HOUR_SECONDS = 3600
# A time as a cell writes it: "4:08", "2:05:31", "1:23.45", a length past a day ("27:30").
DURATION = re.compile(r"(\d{1,4}):([0-5]\d)(?::([0-5]\d))?(\.\d+)?")
# A time of day by the twelve-hour clock, its marks the clock's own notation: "8:15 AM", "8 p.m.", "12:30pm".
TWELVE_HOURS = re.compile(r"(1[0-2]|0?\d)(?::([0-5]\d))?(?::([0-5]\d))?\s?([ap])\.?\s?m\.?", re.I)
TIME_SIGN = re.compile(r"[:mM]")      # one of these stands in every time of either form
# The days a program that writes sheets begins its count of days at: a time is a part of a day to it, so one with no day
# stands on such a day (a spreadsheet's serial 0, which Excel shows as "1/0/1900", the web app's importer as 1899-12-31
# and a 1904 workbook as 1904-01-01).
DAYS_ZERO = frozenset({"1899-12-30", "1899-12-31", "1900-01-01", "1904-01-01"})
_DAY_ZERO_SHOWN = ("1/0/1900 ", "01/00/1900 ", "1/0/00 ", "1/1/1900 ", "12/30/1899 ", "12/31/1899 ")
_TIME_AFTER_DAY = re.compile(r"[T ] ?(\d{1,2}):([0-5]\d)(?::([0-5]\d(?:\.\d+)?))?Z?$")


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


def clock_seconds(text: str) -> float | None:
    """A cell of a column whose times are hours and minutes (Column.times OF_DAY, IN_HOURS), in seconds: "8:15" and
    "8:15 AM" are 29,700, "8:15 PM" and "20:15" 72,900, "27:30" 99,000, "2:05:31" 7,531. None when it writes no time."""
    if m := TWELVE_HOURS.fullmatch(text.strip()):
        hour, minutes, seconds, half = m.groups()
        return float((int(hour) % 12 + 12 * (half in "pP")) * 3600 + int(minutes or 0) * 60 + int(seconds or 0))
    read = duration_seconds(text)
    return read if read is None or text.count(":") > 1 else read * 60 if float(read).is_integer() else None


_TIME_LED = re.compile(r"\d{1,4}(?::[0-5]\d|\s?[ap]\.?\s?m)", re.I)
# A time with a word set behind it that changes nothing of it, in brackets or not: the record a race's time was ("1:20:34
# PB", "2:08:33 (WR)"), the zone of its clock ("7:00 pm EDT"), its unit ("20:00 h"). An a or a p alone is the clock's own
# mark as some write it ("8:15p"), and no such word.
_NOTED_TIME = re.compile(rf"(?P<time>{TWELVE_HOURS.pattern}|{DURATION.pattern}|[0-5]?\d\.\d+) ?(?!\(?[ap]\b)(?P<note>{_LETTER}{{1,5}}\.?|\({_LETTER}{{1,5}}\.?\))", re.I)
_PAST_NOON = 13 * HOUR_SECONDS      # no clock of twelve hours writes a time from here on
SECONDS_ALONE = re.compile(r"[0-5]?\d(?:\.\d+)?")      # a time under a minute as a column of longer ones may write it: "46.62"


def twelve_hours(text: str) -> str | None:
    """The time by the twelve-hour clock a cell writes, without a word behind it: "7:00 pm" of "7:00 pm EDT"; None where it
    writes none."""
    if TWELVE_HOURS.fullmatch(text := text.strip()):
        return text
    noted = _NOTED_TIME.fullmatch(text)
    return noted["time"] if noted is not None and TWELVE_HOURS.fullmatch(noted["time"]) else None


def column_times(texts: Sequence[str | None], read: Callable[[str], float | None]) -> list[float | None]:
    """The time each cell of a column writes, by ``read`` (clock_seconds or duration_seconds), None for one that writes
    none, with those a cell alone does not say and its column does:

    - a time with a note's sign or a word behind it. "1:20:34 PB" among a walker's times was no time, and "how many times
      did they finish in under an hour and 25 minutes" lost the fastest of them (WikiTableQuestions csv/203-csv/734.csv,
      2026-12-25). In some language a word there tells the half of the day ("3:15 CH"), so it is read past only where the
      sheet shows it does not: the time stands by the twelve-hour clock, or as many times of the column stand bare, or
      they pass 13:00 and share a few words ("20:00 h").
    - seconds alone, "46.62", where every other time is written to a part of a second ("3:00.32")."""
    said = {text: read(text) for text in dict.fromkeys(texts) if text is not None}       # each different text read once
    out = [said.get(text) for text in texts]
    longer = [text for text, seconds in said.items() if seconds is not None]
    alone = bool(longer) and all("." in text for text in longer)      # seconds may stand alone beside them

    def time_of(text: str) -> float | None:
        return float(text) if alone and SECONDS_ALONE.fullmatch(text) else read(text)
    if alone:
        said = {text: time_of(text) for text in said}
        out = [said.get(text) for text in texts]
    noted: dict[int, tuple[float, str, bool]] = {}      # where -> its time, the word behind it, and whether that time passes noon
    for at, text in enumerate(texts):
        if text is None or out[at] is not None or not (_TIME_LED.match(text) or alone and text[:1].isdigit()):
            continue
        if (seconds := time_of(unmarked(text))) is not None:
            out[at] = seconds
        elif (m := _NOTED_TIME.fullmatch(text.strip())) is not None and (seconds := time_of(m["time"])) is not None:
            if TWELVE_HOURS.fullmatch(m["time"]):
                out[at] = seconds
            else:
                noted[at] = seconds, m["note"], (clock_seconds(m["time"]) or 0.0) >= _PAST_NOON
    bare, late = sum(seconds is not None for seconds in out), any(late for _seconds, _note, late in noted.values())
    if noted and (len(noted) <= bare or late and len({note for _seconds, note, _late in noted.values()}) * 2 <= len(noted)):
        out = [noted[at][0] if at in noted else seconds for at, seconds in enumerate(out)]
    return out


def time_written(seconds: float, whole: bool = False) -> str:
    """Seconds as a sheet writes a length of time: hours past a day and all ("81:04"), its seconds where it has any or
    ``whole`` says the column writes them ("4:06:14", "8:00:00"), to a thousandth."""
    thousandths = round(abs(seconds) * 1000)
    minutes, rest = divmod(thousandths, 60000)
    text = f"{minutes // 60}:{minutes % 60:02d}"
    if whole or rest:
        text += f":{rest // 1000:02d}" + (f".{rest % 1000:03d}".rstrip("0") if rest % 1000 else "")
    return "-" + text if seconds < 0 and thousandths else text


def twelve_hour_written(seconds: float, like: str, whole: bool = False) -> str:
    """Seconds after midnight as a cell written ``like`` "8:15 AM" writes a time of day: "8:15 PM" for 72,900, its half of
    the day marked as that cell marks it ("8 p.m." gives "8:15 p.m.", "9:30am" "8:15pm")."""
    marks = re.search(r"\s?[ap]\.?\s?m\.?$", like.strip(), re.I)[0]
    at = re.search(r"[ap]", marks, re.I).start()
    half = "p" if seconds % DAY_SECONDS >= DAY_SECONDS / 2 else "a"
    hour, _, rest = time_written(seconds % DAY_SECONDS, whole).partition(":")
    return f"{int(hour) % 12 or 12}:{rest}{marks[:at]}{half.upper() if marks[at].isupper() else half}{marks[at + 1:]}"


def seconds_after_day(text: str) -> float:
    """The time a date cell's text writes after its day, in seconds ("1899-12-31T04:08:00.000": 14,880); 0 for a day alone."""
    m = _TIME_AFTER_DAY.search(text.strip())
    return 0.0 if m is None else int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3] or 0)


# A time of day as a day cell writes it: hours on the 24-hour clock and minutes, with seconds where written, after the
# day ("2023-01-07T17:23:11.000", "4/27/1966 14:30"), and nothing after it but a zone written in marks and digits ("Z",
# "+05:30"). A time a word follows (a 12-hour clock's mark, a zone's name) is not read: telling the half of the day
# takes the word, and no word of any language is read here.
_TIME_WRITTEN = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?::\d{2}(?:[.,]\d+)?)?")
_TIME_ZONE = re.compile(r"(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?)?")
_TWELVE_AFTER_DAY = re.compile(rf"(?<=[\s,T]){TWELVE_HOURS.pattern}$", re.I)


def stamp_seconds(raw: object) -> int | None:
    """The time of day a day cell writes, text or serial day, in seconds after midnight (17:23:11 is 62591), the seconds
    written after the minutes, a fraction of a second dropped; None where it writes a day alone, or a word follows its time.
    Lines taken by a column's latest times read them to the second (language.Taken.by): the ten latest trips by tpep
    pickup datetime, three of them in one minute, read to the minute took another trip's distance (the generated sweep
    over DataBench's training tables, 2026-12-23). One by the twelve-hour clock is read with its mark ("1/7/2023 5:59 PM"
    is 17:59), as a cell of times alone is: a service log that a spreadsheet of the United States wrote had no times
    (2026-12-25)."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if not math.isfinite(raw):
            return None
        seconds = round((raw - math.floor(raw)) * DAY_SECONDS)     # to the second, so 17:00 (0.7083...) is not 16:59
        return min(seconds, DAY_SECONDS - 1) if seconds else None
    if not isinstance(raw, str) or TIME_SIGN.search(raw) is None:
        return None
    if (twelve := _TWELVE_AFTER_DAY.search(raw.strip())) is not None:
        return int(clock_seconds(twelve[0]))
    if ":" not in raw:
        return None
    written = _TIME_WRITTEN.search(raw)
    if written is None or int(written[1]) > 23 or int(written[2]) > 59 or not _TIME_ZONE.fullmatch(raw[written.end():].strip()):
        return None
    parts = written[0].split(":")
    second = min(int(parts[2][:2]), 59) if len(parts) > 2 else 0
    return int(written[1]) * 3600 + int(written[2]) * 60 + second


def without_time(text: str) -> str:
    """A cell's text without the time of day it writes after its day, the half of the day it names with it."""
    return _TIME_WRITTEN.sub(" ", _TWELVE_AFTER_DAY.sub("", text.strip()))


def without_day_zero(text: str) -> str | None:
    """The time a text shows after the day a sheet's count of days begins at ("1/0/1900 8:15:00 AM"), or None."""
    if not text.startswith(_DAY_ZERO_SHOWN):
        return None
    rest = text.partition(" ")[2].strip()
    return rest if clock_seconds(rest) is not None else None


# ------------------------------------------------------------------------------------------------- figures in a text
_FIGURE = re.compile(rf"(?<![\d.,])({_GROUPED}(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d])")
_SPAN_MARK = frozenset("-–—/")     # what joins a span written short ("1996–97", "2010/11")
_TIME_MARK = re.compile(r"\d:\d")
_BOUND_MARK = frozenset("<>≤≥")    # a figure one of these opens is a bound, not a value ("<500 employees")
FIGURE_SHARE = 0.3                 # a cell is figures, not prose that holds one, when this share of its marks are digits


def holds_time(text: str) -> bool:
    """Whether a text writes a time ("2:05.19", "8:33.95"), whose digits are no figures."""
    return _TIME_MARK.search(text) is not None


def _mark_before(text: str, at: int) -> str:
    """The last mark before a place of a text, spaces aside; "" where none stands there."""
    while at and text[at - 1].isspace():
        at -= 1
    return text[at - 1:at]


def figures_of(text: str) -> list[tuple[float, int, int]]:
    """The figures a text cell writes, in order, each with where its digits start and end, read by digits and marks only:
    "3–2" is (3, 2), "W 55-7" (55, 7),
    "12.9 (55.2)" (12.9, 55.2), "1st" (1,), "1,370" (1370,). A minus (the hyphen, the minus sign or an en dash) that
    touches a figure is its sign where nothing touches the minus on its left: at the cell's opening, after a bracket, a
    comma, a semicolon, a colon or a slash, or after a space that follows no figure ("268 (–12)" is (268, -12),
    "(40.88, -73.88)" (40.88, -73.88)); between two figures it joins them, and an en dash before a bare year at the
    cell's opening opens a span ("–1954" is (1954,)). A span written short ("1996–97", "2010/11") reads its second figure
    whole (1997, 2011), as a later year of the same century. A time ("2:05.19") holds no figures here: its reading is
    a duration's (duration_seconds). A figure a bound mark opens ("<500", "> 20") is no
    figure: it says on which side the cell's values lie, not one of them; read as 500, a size class of "02: <500
    employees" passed "500 or more" (regress/sets/fresh_dev FD-0353, FD-0354, 2026-12-01)."""
    if holds_time(text):
        return []
    out: list[tuple[float, int, int]] = []
    previous = None
    for match in _FIGURE.finditer(text):
        body, start = match.group(1), match.start(1)
        if _mark_before(text, start) in _BOUND_MARK:
            continue
        value = float(_PARTED.sub("", body))
        before = text[start - 1] if start else ""
        if before in _MINUS:
            left = _mark_before(text, start - 1)
            opens_span = before == EN_DASH and left == "" and body.isdigit() and year_number(value)
            if not opens_span and (left == "" or left in _SIGN_OPENS or (text[start - 2].isspace() and not left.isdigit())):
                value = -value
        if previous is not None and len(out) == 1:
            first, between = previous, text[previous.end(1):start].strip()
            whole = first.group(1)
            if (between in _SPAN_MARK and len(whole) == 4 and whole.isdigit() and body.isdigit() and len(body) <= 2):
                century = int(whole[:2]) * 100
                value = float(century + int(body) if century + int(body) > int(whole) else century + 100 + int(body))
        out.append((value, start, match.end(1)))
        previous = match
    return out


@dataclass(frozen=True, slots=True)
class Place:
    """One figure a cell writes and what the cell sets beside it. ``word``: the words that say what it counts, as
    written ("km" of "3 miles (4.8 km)", "years" of "68 years, 3 days", "Episode" of "Season 4, Episode 12"), "%" for a
    percent (its value then the fraction), "" where none touches it. ``closed``: the mark right after it, "" where a
    letter, a digit or nothing follows. ``apart``: whether a mark sets it apart from the cell's words: the cell opens with
    it and one of _SET_APART closes it ("1843 (completed)", unlike the house number of "10 Main St"), a bracket holds it
    with no letter beside it ("Ann Lee (18)", both figures of "Perry (6-7)"), or a bracket's end or a line break parts it
    from the last of them, its own unit aside ("Ann Lee (USA) 11.03", both of "Ann Lee (USA) 6–4", "P" over "5.0")."""
    value: float
    word: str = ""
    closed: str = ""
    apart: bool = False


_UNIT_WORD = rf"°?(?![ªº]){_LETTER}+(?:[/·.]{_LETTER}+)*[23²³]?(?![^\W_]|[-_][^\W_])"      # "km", "km/h", "lb·ft", "km2", "°C"; never the "x" of "3648x2736" nor the "C" of "5C-DRV"
_WORDS_AFTER = re.compile(rf" ?(?P<first>{_UNIT_WORD})(?P<more>(?: {_UNIT_WORD}){{0,2}})(?P<to_figure> ?(?={_MONEY}?\d))?")
_POWER = re.compile(rf"\d ?({_LETTER}+)([0-9]+)(?![^\W_])")      # the letters and the digits right after them that follow a figure: "km2", "Q2"
_WORDS_BEFORE = re.compile(rf"[^\w ]\s*(?P<words>{_LETTER}+(?: {_LETTER}+){{0,2}})[.:]? $")
_JOINED = re.compile(r"\s*(?:[^\w\s()\[\],;:]|x)\s*", re.I)      # what makes two figures one: "29–87", "1/2.9", "3648x2736"
_SPACES = re.compile(r"[^\S\n]+")
_OPENING = re.compile(r"^[\s(]*[-−–]?\s*\d")
_SET_APART = frozenset("([,;")


def numbered_letters(texts: Iterable[str]) -> frozenset[str]:
    """The letters a column writes after a figure with several numbers of their own: "Q" of "2003 Q1", "2003 Q2". What
    follows them is a figure; the 2 of "27 km2", the same in every cell, is its unit's."""
    seen: dict[str, set[str]] = {}
    for text in texts:
        for letters, digits in _POWER.findall(text):
            seen.setdefault(letters, set()).add(digits)
    return frozenset(letters for letters, digits in seen.items() if len(digits) > 1)


def cell_places(text: str, numbered: frozenset[str] = frozenset()) -> tuple[Place, ...]:
    """The figures of a cell (figures_of), each with the words beside it: those before every figure where every figure has
    its own, set apart from the figure before it ("Season 4, Episode 12"; the month of "Sunk 24 January 1945" is not), else
    those after each. A word that runs into another figure says what its figure counts only where that other has a word
    too ("6 ft 3 in", never "12 of 15"), and is then its first alone ("2 wins and 1 draw"); one that touches its figure is
    its unit whatever follows ("1.5 TDCi 100cv Trend"); a line break parts them as a mark does. Two figures one mark joins
    ("29–87 mm", "3–2") have no word each, and neither has an ordinal ("18th") nor a figure inside a code ("9881bc3a").
    ``numbered``: the letters whose digits are a figure of their own (numbered_letters). None for a code that only ends in
    a figure ("p1", "A-123", "Apollo 13") or a name that holds one ("#21 Elm"): it names the thing rather than measures
    it; a figure a bracket sets beside a name ("Ann Lee (18)") is one, and so is one behind a bracket or under the name:
    the winner's mark of "Ann Lee (USA) 11.03" was no figure until 2026-12-25, and "how much faster was Ann Lee in Rome
    than in Oslo" had none to take."""
    text = _SPACES.sub(" ", text.strip())
    figures = figures_of(text)
    if len(figures) >= 2:
        before: list[str] = []
        for at, (_value, start, _end) in enumerate(figures):
            if (m := _WORDS_BEFORE.search(text[figures[at - 1][2]:start] if at else "\n" + text[:start])) is None:
                break
            before.append(m.group("words"))
        if len(before) == len(figures) == len({word.casefold() for word in before}):
            return tuple(Place(value, word, _closed(text, end)) for word, (value, _start, end) in zip(before, figures))
    held: list[tuple[float, int, int, re.Match | None]] = []
    for value, start, end in figures:
        if held and held[-1][3] is not None and start < held[-1][3].end():     # the 2 of "km2" is its unit's
            continue
        m = None if start and text[end:end + 1] != " " and (text[start - 1].isalnum() or text[start - 1] == "_") else _WORDS_AFTER.match(text, end)
        held.append((value, start, end, None if m is not None and m.group("first")[-1:].isdigit() and m.group("first")[:-1] in numbered else m))
    joined = [at + 1 < len(held) and _JOINED.fullmatch(text, held[at][2], held[at + 1][1]) is not None for at in range(len(held))]
    out: list[Place] = []
    brackets: dict[tuple[int, int], bool] = {}
    word_after, touched, opens, words_end = "", False, _OPENING.match(text) is not None, None
    for at in range(len(held) - 1, -1, -1):
        value, start, end, m = held[at]
        touched = m is not None and m.start("first") == end
        if text[end:end + 2].lstrip()[:1] == "%":
            value, word = hundredth(value), "%"
        elif m is None or joined[at] or at and joined[at - 1] or m.group("to_figure") is not None and not (word_after or touched) or touched and m.group("first") == ordinal_suffix(value):
            word = ""
        else:
            word = m.group("first") if touched or m.group("to_figure") is not None else m.group("first") + m.group("more")
        if words_end is None:      # the cell's last letter, the unit of its last figure aside
            words = text.removesuffix(word)
            words_end = next((place for place in range(len(words) - 1, -1, -1) if words[place].isalpha()), -1)
        closed = _closed(text, end)
        behind = words_end >= 0 and (text.find(")", words_end + 1, start) >= 0 or text.find("\n", words_end + 1, start) >= 0)
        out.append(Place(value, word, closed, at == 0 and opens and closed in _SET_APART or _bracketed(text, start, end, brackets) or behind))
        word_after = word
    return tuple(reversed(out)) if len(out) >= 2 or out and (opens or out[0].apart or touched and out[0].word) else ()


def _closed(text: str, end: int) -> str:
    while text[end:end + 1].isspace():
        end += 1
    mark = text[end:end + 1]
    return "" if mark.isalnum() else mark


def _bracketed(text: str, start: int, end: int, held: dict[tuple[int, int], bool]) -> bool:
    """Whether the text between ``start`` and ``end`` stands in a bracket that holds no letter. ``held``: what was read
    of the text's brackets already, by where they open and close: a list of a thousand figures in one is read once."""
    opened, closed = text.rfind("(", 0, start), text.find(")", end)
    if opened < 0 or closed < 0:
        return False
    if (opened, closed) not in held:
        inner = text[opened + 1:closed]
        held[(opened, closed)] = "(" not in inner and ")" not in inner and not any(mark.isalpha() for mark in inner)
    return held[(opened, closed)]


def ordinal_suffix(value: float) -> str:
    """The letters a whole number takes as an ordinal: "st" of 21, "nd" of 2, "th" of 12; "" for any other number."""
    if not float(value).is_integer() or value < 0:
        return ""
    return "th" if value % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(int(value % 10), "th")


_ASCII_SPACES = bytes(code for code in range(128) if chr(code).isspace())
_ASCII_SPACES_AND_DIGITS = _ASCII_SPACES + b"0123456789"


def figure_share(text: str) -> float:
    """The share of a text's marks (spaces aside) that are digits. A text of ASCII is counted in two passes of its
    bytes, its only digits 0 to 9 and its only spaces the ten isspace names under 128, no pass of Python over each
    mark: a sheet of 42,656 reviews spent 18 of its compile's 48 seconds here, mark by mark (DataBench dev
    061_Disneyland, 2026-12-16)."""
    if text.isascii():
        raw = text.encode("ascii")
        marks = len(raw.translate(None, _ASCII_SPACES))
        return (marks - len(raw.translate(None, _ASCII_SPACES_AND_DIGITS))) / marks if marks else 0.0
    marks = [mark for mark in text if not mark.isspace()]
    return sum(mark.isdigit() for mark in marks) / len(marks) if marks else 0.0


_SPLIT_YEAR = re.compile(r"(\d{4})\s*[-–/]\s*(\d{2}|\d{4})")


def split_year(text: str) -> int | None:
    """A season or a fiscal year written as the two calendar years it spans ("2016/17", "1999-00", "2016–2017"): its
    first year; None for any other text. A header of such years names a period as a year does (compiler._axes)."""
    m = _SPLIT_YEAR.fullmatch(text.strip())
    if not m:
        return None
    first, second = int(m[1]), int(m[2])
    return first if 1900 <= first <= 2100 and second in (first + 1, (first + 1) % 100) else None


def year_number(value: float) -> bool:
    """A number that reads as a year when it sits where a label sits."""
    return float(value).is_integer() and 1900 <= value <= 2100


def digit_period(value: float) -> Period | None:
    """A whole number that writes a month or a day in digits with no mark between them: 202404 (the year, then the
    month) is April 2024, 20240115 the day; None for any other number. One such number says nothing (202,404 is a
    count): a column of them does (compiler._type_column)."""
    if isinstance(value, bool) or not float(value).is_integer():
        return None
    number = int(value)
    if 180001 <= number <= 210012:
        year, month = divmod(number, 100)
        return _span(P_MONTH, year, month, month, month=month) if 1 <= month <= 12 else None
    if 18000101 <= number <= 21001231:
        year, rest = divmod(number, 10000)
        return _day(year, *divmod(rest, 100))
    return None


def section_year(section: tuple[str, ...]) -> int | None:
    """The one year a line's heading names: the innermost heading written as one group of digits that reads as a year,
    with words or none beside it ("Year 2024", "2026"); None where no heading does, or one names two numbers ("2023 to
    2024", "Table 5 - 2025")."""
    for text in reversed(section):
        groups = _DIGIT_GROUP.findall(text)
        if len(groups) == 1 and len(groups[0]) == 4 and year_number(int(groups[0])):
            return int(groups[0])
        if groups:
            return None
    return None


# ------------------------------------------------------------------------------------------- serial days and formats
_QUOTED = re.compile(r'"[^"]*"|\\.')
_BRACKET = re.compile(r"\[[^\]]*\]")
_ELAPSED = re.compile(r"\[(?:h+|m+|s+)\]", re.I)
_DATE_TOKEN = re.compile(r"[dmy]", re.I)
_TIME_TOKEN = re.compile(r"[hs]|am/pm|a/p", re.I)
_DIGIT_TOKEN = re.compile(r"[0#?]")
_FRACTION_OF_SECOND = re.compile(r"(?<=s)\.0+", re.I)


@lru_cache(maxsize=4096)
def format_kind(number_format: str | None) -> str:
    """What a number format says about the numbers under it."""
    if not number_format or number_format.strip().lower() == "general":
        return F_GENERAL
    fmt = number_format.split(";")[0] if ";" in number_format and not number_format.startswith(";") else number_format
    if _ELAPSED.search(fmt):
        return F_DURATION
    money = "$" in fmt or any(mark in fmt for mark in "€£¥") or "[$" in fmt
    body = _BRACKET.sub("", _QUOTED.sub("", fmt))
    if body.strip() == "@":
        return F_TEXT
    if not _DIGIT_TOKEN.search(_FRACTION_OF_SECOND.sub("", body)):
        has_date = bool(_DATE_TOKEN.search(body))
        has_time = bool(_TIME_TOKEN.search(body))
        if has_date and (not has_time or re.search(r"[dy]", body, re.I)):
            return F_DATE
        if has_time or has_date:
            return F_TIME
    if "%" in body:
        return F_PERCENT
    if money:
        return F_CURRENCY
    if re.search(r"[0#]", body):
        return F_NUMBER
    return F_GENERAL


def serial_to_date(serial: float, date1904: bool = False) -> dt.date | None:
    """A serial day as a date, in the workbook's epoch; Excel's phantom 1900-02-29 reads as the day after it."""
    if not math.isfinite(serial) or serial < 0 or serial > 2958465:
        return None
    base = dt.date(1904, 1, 1) if date1904 else dt.date(1899, 12, 30)
    return base + dt.timedelta(days=int(math.floor(serial)))


def period_of_serial(serial: float, number_format: str | None, date1904: bool = False) -> Period | None:
    """A date-formatted number as a day, or a month or year when its format shows no finer part ("mmm-yy" reads a month)."""
    date = serial_to_date(serial, date1904)
    if date is None:
        return None
    body = _BRACKET.sub("", _QUOTED.sub("", number_format or "")).lower()
    if "d" not in body and "m" in body and "y" in body:
        return _span(P_MONTH, date.year, date.month, date.month, month=date.month)
    if "d" not in body and "m" not in body and "y" in body:
        return _span(P_YEAR, date.year, 1, 12)
    return _day(date.year, date.month, date.day)
