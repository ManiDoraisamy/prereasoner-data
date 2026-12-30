"""The one parser for numbers and the one parser for dates and periods, plus what a number format says.

No word of any language is read here: a number is digits with its signs, currency marks, percent and grouping, its
decimals after a point or after a comma, as its column's cells show (engine/sheet/grid.py); a date or a period is
digits and separators (2019-04-30, 4/30/2019, 2019-04, 4/2019, 2019), and a date the file stores as a serial day reads
through its number format. A month or a quarter written in words stays text: its meaning is the learned readers' to
read. The two-digit year window is Excel's: 00-29 are 20xx and 30-99 are 19xx. A day alone is month first (US), unless
the first figure cannot be a month; a column of them stands in the order its cells show (days_first). Everything here
is pure and deterministic.
"""
from __future__ import annotations

import datetime as dt
import math
import re
import unicodedata
from calendar import monthrange
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from engine.numeric import GROUPED_DIGITS, has_integer_padding, hundredth
from engine.sheet.names import (ENDS, F_CURRENCY, F_DATE, F_DURATION, F_GENERAL, F_NUMBER, F_PERCENT, F_TEXT, F_TIME, OPENS, P_DAY, P_MONTH, P_RANGE, P_YEAR, STARTS)

_ERROR = re.compile(r"^#(?:NULL!|DIV/0!|VALUE!|REF!|NAME\?|NUM!|N/A|ERROR!|GETTING_DATA)$", re.I)     # the file format's own error codes
_MARKER = re.compile(r"^([-‐‑‒–—―−.?*…])\1{0,2}$")     # one mark written once to three times ("-", "—", "..", "***"), never a word: a filled cell saying there is no value
_LETTER = r"[^\W\d_]"     # a letter of any script
MINUS_SIGN = "−"     # the minus sign itself (U+2212), as typeset tables print a negative number
EN_DASH = "–"        # the dash typeset tables as often print for it ("–6" under a golf table's "To par")
_MINUS = ("-", MINUS_SIGN, EN_DASH)
_SIGN_OPENS = frozenset("([,;:/")     # after one of these a minus that touches a figure is its sign, as at a cell's opening


# A number's decimals stand after a point or after a comma, by the country, and its thousands apart by the other of the two, by
# a space (a plain, a no-break or a thin one) or by an apostrophe, one of them throughout a number.
POINT, COMMA = ".", ","
SPACES = " \u00a0\u2009\u202f"
APOSTROPHES = "'\u2019"
_APART = rf"[1-9]\d{{0,2}}(?P<apart>[{SPACES}{APOSTROPHES}])\d{{3}}(?:(?P=apart)\d{{3}})*"
_WHOLE = {POINT: rf"\d+|{GROUPED_DIGITS}|{_APART}", COMMA: rf"\d+|[1-9]\d{{0,2}}(?:\.\d{{3}})+|{_APART}"}
_WRITTEN = {mark: re.compile(rf"(?P<whole>{whole})(?:{re.escape(mark)}(?P<decimals>\d+))?") for mark, whole in _WHOLE.items()}


def plain_number(digits: str, mark: str) -> str | None:
    """Digits and the marks among them as the number they write where ``mark`` stands before the decimals (POINT or COMMA),
    written plainly: a comma between its thousands where the text sets them apart, a point before its decimals. By the
    comma "1.234,56" is "1,234.56" and "1.234" is "1,234"; by the point "1.234" is itself. None where they write no number
    so ("38,40,42", "1.10.200")."""
    found = _WRITTEN[mark].fullmatch(digits)
    if found is None:
        return None
    whole = "".join(character for character in found["whole"] if character.isdigit())
    return (whole if whole == found["whole"] else f"{int(whole):,}") + (f".{found['decimals']}" if found["decimals"] else "")


_MARKED = re.compile(rf"\d(?:[\d.,]|[{SPACES}{APOSTROPHES}](?=\d{{3}}))*(?<=\d)")     # a written number's digits and the marks among them


def decimal_mark(text: str, value: float | None = None) -> str | None:
    """The mark a text shows to stand before the decimals of its number: POINT of "1,234.56 €", COMMA of "1.234,56 €" and
    "12,5"; None where it writes no number or several, or one that reads by either mark ("1.234", "1 234", "12"). value:
    the number the text was read as, which says which of two marks read it: COMMA where "1.234" is 1234."""
    runs = _MARKED.findall(text)
    if len(runs) != 1:
        return None
    read = {mark: plain for mark in (POINT, COMMA) if (plain := plain_number(runs[0], mark)) is not None}
    if value is not None and len(set(read.values())) == 2:
        read = {mark: plain for mark, plain in read.items() if float(plain.replace(",", "")) == abs(value)}
    return next(iter(read)) if len(read) == 1 else None


def by_point(text: str) -> str:
    """A text whose number is read by a comma before its decimals (decimal_mark), as the point reads it: "1.234,56 €" as
    "1,234.56 €"."""
    return _MARKED.sub(lambda run: plain_number(run.group(), COMMA) or run.group(), text)


_FOREIGN_MARKS = {"\u066b": POINT, "\u066c": COMMA, "\u066a": "%"}     # the Arabic decimal point, thousands mark and percent sign
WIDE_COMMA = "\uff0c"     # the full-width comma


def in_ascii(character: str) -> str:
    """A digit or a mark of any script as ASCII writes it; any other character as it stands. The full-width comma too: in a
    sentence it sets its parts apart, and only a cell that is one number holds it between thousands (_plainly)."""
    if character.isascii():
        return character
    if character.isdecimal():
        return str(unicodedata.decimal(character))
    if character in _FOREIGN_MARKS:
        return _FOREIGN_MARKS[character]
    return unicodedata.normalize("NFKC", character) if character != WIDE_COMMA and unicodedata.east_asian_width(character) == "F" else character


def uncased(character: str) -> bool:
    """A letter of a script that has no capitals. Those scripts set no space between a word and a number (上位3店舗, 5만원,
    เกิน5000บาท, 1,234円), where a Latin letter against a digit is part of a name or a code (Q3, T00)."""
    return character.isalpha() and character.lower() == character.upper()


_NUMBER_CHARS = 48     # no cell takes more to write one number


def _plainly(text: str) -> str:
    """A cell's text with its digits and marks as ASCII writes them."""
    if text.isascii() or len(text) > _NUMBER_CHARS:
        return text
    return "".join(map(in_ascii, text)).replace(WIDE_COMMA, COMMA)


# A currency mark: any sign Unicode files as money ($, €, £, ₹, ₩, ₽ ...), up to three letters before it saying whose
# ("US$57,500.00", "A$728", "R$ 12"), capitals a space apart too ("US $5"). The cent signs are none: they write a hundredth of
# their money ("50¢").
_SIGN_OF_MONEY = "[" + "".join(re.escape(chr(code)) for code in range(0x10000) if unicodedata.category(chr(code)) == "Sc" and chr(code) not in "¢￠") + "]"
_MONEY = rf"(?:(?:[A-Z]{{1,3}}\s|{_LETTER}{{0,3}}){_SIGN_OF_MONEY})"
# How an amount is closed in rupees and in shillings, with its decimals or without: "12,500/-", "12,500.00/-", "12,500/=".
_CLOSED = "(?:/[-–—=])?"
# What stands where a number is: its whole part, then its decimals, or the dash a price without any is closed with ("12,-").
_BODY = {POINT: rf"(?:(?:{_WHOLE[POINT]})(?:\.[-–—]{{1,2}}|\.\d*)?|\.\d+){_CLOSED}", COMMA: rf"(?:{_WHOLE[COMMA]})(?:,[-–—]{{1,2}}|,\d+)?"}
_NUMBER = {mark: re.compile(rf"(?P<open>\(?)\s*(?P<lead>[-+−–]?)\s*(?P<ahead>%?)\s*(?P<money>(?:{_MONEY})?)\s*(?P<sign>[-+−–]?)\s*(?P<body>{body})(?:[eE](?P<exp>[-+]?\d+))?\s*"
                            rf"(?P<pct>%?)\s*(?P<trail>-?)\s*(?P<after>(?:{_MONEY})?)\s*(?P<close>\)?)") for mark, body in _BODY.items()}

# What a cell's writing says of how its column's numbers are written (number_alone), each named by a number written so. The
# column's cells together, or its workbook's, say what one alone cannot (engine/sheet/grid.py Grid._read_marks).
BY_POINT = "1,234.5"           # only a point before the decimals reads it
BY_COMMA = "1.234,5"           # only a comma before the decimals reads it, and nothing but one number is written so
COMMA_ZERO = "0,75"            # only the comma reads it, two decimals or more, and a 0 begins them or stands before them: one number, unless the column lists several
COMMA_PAIR = "12,5"            # only the comma reads it: one number, or two ("0,5" may be a score)
POINT_THREE = "1.234"          # each mark reads it, as another number
COMMA_THREE = "1,234"          # the same
SPACED = "1 234"               # either mark reads it as one number, or it is a code
POINTED = "1.234.567"          # only the comma reads it as one number, or it is a code
SEVERAL_BY_COMMA, SEVERAL_BY_POINT, SEVERAL_SPACED = "1,2,3", "1.2.3", "1 2 3"     # no one number: a list, a version, a telephone number
_SEVERAL = re.compile(rf"\+?\d+(?:[.,{SPACES}]\s?\d+)+")
_DIGITS_WRITTEN = re.compile(rf"\d+(?:[.,{SPACES}{APOSTROPHES}]\d+)*")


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


def _number_match(text: str, mark: str) -> re.Match | None:
    m = _NUMBER[mark].fullmatch(text)
    if m is None or bool(m["open"]) != bool(m["close"]) or m["money"] and m["after"]:
        return None
    body = m["body"]
    if EN_DASH in (m["lead"], m["sign"]) and body.isdigit() and year_number(float(body)) and not (m["ahead"] or m["money"] or m["pct"] or m["after"] or m["open"]):
        return None
    return m


def _reading(m: re.Match, mark: str) -> NumberReading | None:
    whole, _, decimals = m["body"].partition(mark)
    digits, decimals = ("".join(character for character in part if character.isdigit()) for part in (whole, decimals))
    value = float(f"{digits or 0}.{decimals or 0}" + (f"e{m['exp']}" if m["exp"] else ""))
    percent = bool(m["ahead"] or m["pct"])
    if percent:
        value = hundredth(value)
    if not math.isfinite(value):
        return None
    negative = bool(m["open"]) ^ any(sign in (m["lead"], m["sign"], m["trail"]) for sign in _MINUS)
    return NumberReading(-value if negative else value, percent, m["money"] or m["after"])


def parse_number(text: str, mark: str = POINT) -> NumberReading | None:
    """A cell's text as the number it writes where ``mark`` stands before the decimals (POINT or COMMA), or None. By the point
    "1,23" and "12,34,5" are no numbers: thousands group by three, or in pairs above the last three as India writes them. By
    the comma "1.234,56 €" is 1234.56 and "1.234" is 1234. By either mark a space or an apostrophe may stand between the
    thousands ("1 234", "1'234"). An en dash writes a minus as the minus sign does ("–6", "–0.4%"), except before a bare
    year, where it opens a span whose start is unwritten ("–1954": until 1954)."""
    m = _number_match(_plainly(text.strip()), mark)
    return None if m is None else _reading(m, mark)


def written_digits(text: str) -> str:
    """The first number a cell writes, by its digits and the marks among them alone: "1.250" of "1.250 kg", "12.50" of "Rs. 12.50"."""
    m = _DIGITS_WRITTEN.search(_plainly(text))
    return "" if m is None else m[0]


def writes_number(text: str) -> bool:
    """Whether a text writes one number and nothing beside it, whichever mark stands before its decimals."""
    return parse_number(text) is not None or parse_number(text, COMMA) is not None


def number_alone(text: str) -> tuple[NumberReading | None, str | None]:
    """A cell's text as a number, as far as the cell alone says it, and what its writing says of its column's numbers (one of
    the ways above; None where it says nothing: "850", "$12"). A number that either mark reads is read by the point until its
    column shows the comma. "12,5", "0,75", "612 345 678" and "12.345.678" are read by their column alone."""
    text = _plainly(text.strip())
    by_point, by_comma = _number_match(text, POINT), _number_match(text, COMMA)
    m = by_point or by_comma
    if m is None:
        several = _SEVERAL.fullmatch(text)
        return None, None if several is None else SEVERAL_BY_COMMA if COMMA in text else SEVERAL_SPACED if any(space in text for space in SPACES) else SEVERAL_BY_POINT
    way = _way(m["body"], by_point is not None, by_comma is not None, bool(m["ahead"] or m["money"] or m["pct"] or m["after"]))
    if way == SPACED and m["lead"] == "+":     # "+34 612 345 678"
        return None, SEVERAL_SPACED
    if way in (COMMA_ZERO, COMMA_PAIR, SPACED, POINTED):
        return None, way
    return _reading(m, POINT if by_point is not None else COMMA), way


def _way(body: str, by_point: bool, by_comma: bool, amount: bool) -> str | None:
    """What digits and the marks among them say, by the marks that read them. amount: a currency or a percent sign stands
    beside them, so they are one number."""
    spaced = any(space in body for space in SPACES)
    if by_point and by_comma:
        return POINT_THREE if POINT in body else COMMA_THREE if COMMA in body else SPACED if spaced and not amount else None
    if by_point:
        return None if body.endswith(POINT) else BY_POINT     # "3.": a place in an order as often as a number
    whole, comma, decimals = body.partition(COMMA)
    if not comma:
        return BY_COMMA if amount else POINTED
    if amount or not whole.isdigit() or not decimals.isdigit():     # "1.234,56", "1 234,5", "12,-"
        return BY_COMMA
    return COMMA_ZERO if len(decimals) > 1 and (whole == "0" or decimals[0] == "0") else COMMA_PAIR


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


def failed(text: str) -> bool:
    """Whether an error cell stands for an amount whose formula failed: the file format ends such a code with a mark of its own
    ("#DIV/0!", "#REF!", "#NAME?"). "#N/A" and "#GETTING_DATA" say that there is no value, or none yet, as "N/A" does."""
    return is_error(text) and text.strip()[-1] in "!?"


def is_marker(text: str) -> bool:
    """A filled cell that says there is no value: a mark such as "-" or "?"."""
    return bool(_MARKER.match(text.strip()))


# A number inside a text: its sign, its currency mark, and its digits with the marks among them.
_AMOUNT = rf"\(?[-+−–]?\s*(?:{_MONEY})?\s*[-+−–]?\s*\d(?:[\d.,{SPACES}{APOSTROPHES}]*\d)?{_CLOSED}\)?"
_WITH_WORD = re.compile(rf"(?P<number>{_AMOUNT}%?)\s+\(?{_LETTER}[\w /.-]*\)?")
_ASIDE = re.compile(rf"(?P<number>{_AMOUNT}\s?%?)\s*\((?P<aside>[^()]+)\)?")
_UNIT_ASIDE = re.compile(r"(?P<before>[^()]*\S)\s*\([^()]*\d[^()]*\)")     # what stands before a bracket holding a figure
_UNIT_AFTER = re.compile(rf"(?P<number>{_AMOUNT})\s+(?P<unit>{_LETTER}[^\W\d_/.-]*[/.-]?(?:[ /.-]?{_LETTER}[^\W\d_/.-]*){{0,2}})")
_UNIT_CHARS = 20


def number_with_word(text: str, mark: str = POINT) -> NumberReading | None:
    """A number with a word after it, as 300,000 (MAQ): the number, or None. The cell stays a stray of its column."""
    m = _WITH_WORD.fullmatch(text.strip())
    return parse_number(m["number"], mark) if m else None


def _beside_aside(text: str) -> str | None:
    """What stands before a second figure in brackets ("41(11)": "41"), or None."""
    m = _ASIDE.fullmatch(" ".join(text.split()))
    return m["number"] if m is not None and writes_number(m["aside"]) else None


def aside_number(text: str, mark: str = POINT) -> NumberReading | None:
    """A number with a second figure in brackets after it, as "41(11)" or "38 (100)": the bracket holds another reading
    of it (another unit) or a part of it, so the cell reads as its first number; None otherwise. Only figures: a bracket
    holding words ("4 (last: 1958)", "300,000 (MAQ)") is no aside of a number. The bracket may be left open: three HiTab
    train tables print a coefficient and its error as "0.796 (0.161", and the lines of figures were read as lines of the
    header (2026-12-25)."""
    number = _beside_aside(text)
    return None if number is None else parse_number(number, mark)


def _unit_after(text: str) -> re.Match | None:
    text = " ".join(text.split())
    aside = _UNIT_ASIDE.fullmatch(text)
    m = _UNIT_AFTER.fullmatch(aside["before"] if aside else text)
    return m if m is not None and len(m["unit"]) <= _UNIT_CHARS else None


def with_unit(text: str) -> bool:
    """Whether a text writes a number with a unit beside it, as "12,5 kg", "kr 250" or "1,234円"."""
    return len(text) <= _NUMBER_CHARS and (_unit_after(text) is not None or _unit_against(text) is not None)


def quantity_of(text: str, mark: str = POINT) -> tuple[float, str] | None:
    """A number with a unit after it, as "1,370 tons" or "20 knots", the same unit's figure in another unit after it in
    brackets or not ("1.90 m (6 ft 3 in)"): (the number, the unit folded: lower case, a final full stop dropped), or
    None. A column holding one unit throughout reads as numbers of it (compiler._type_column)."""
    m = _unit_after(text)
    reading = parse_number(m["number"], mark) if m is not None else None
    return None if reading is None else (reading.value, m["unit"].casefold().rstrip("."))


# ISO 4217's active currency codes, folded.
CURRENCY_CODES = frozenset("""aed afn all amd ang aoa ars aud awg azn bam bbd bdt bgn bhd bif bmd bnd bob brl bsd btn bwp byn bzd
cad cdf chf clp cny cop crc cup cve czk djf dkk dop dzd egp ern etb eur fjd fkp gbp gel ghs gip gmd gnf gtq gyd hkd hnl htg huf
idr ils inr iqd irr isk jmd jod jpy kes kgs khr kmf kpw krw kwd kyd kzt lak lbp lkr lrd lsl lyd mad mdl mga mkd mmk mnt mop mru
mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd omr pab pen pgk php pkr pln pyg qar ron rsd rub rwf sar sbd scr sdg sek sgd shp
sle sos srd ssp stn svc syp szl thb tjs tmt tnd top try ttd twd tzs uah ugx usd uyu uzs ves vnd vuv wst xaf xcd xof xpf yer zar
zmw zwl""".split())
# A currency's name cut short or its code before a number ("kr 1 913,20", "Rp1.731.000", "Rs. 500", "CHF 1'234.50"), and a unit
# that a script without capitals sets against its number ("1,234円").
_LED = re.compile(rf"(?P<unit>{_LETTER}[^\W\d_]{{0,3}}(?:/\.|[./])?)\s*(?P<number>[-+−–]?\s?\d(?:[\d.,{SPACES}{APOSTROPHES}]*\d)?(?:[.,][-–—]{{1,2}})?{_CLOSED})")
_AGAINST = re.compile(rf"(?P<number>{_AMOUNT})(?P<unit>{_LETTER}[^\W\d_]{{0,3}})")


def _unit_against(text: str) -> re.Match | None:
    text = " ".join(_plainly(text).split())
    m = _LED.fullmatch(text) or _AGAINST.fullmatch(text)
    return m if m is not None and (m.re is _LED or uncased(m["unit"][0])) else None


_MONEY_MARK = re.compile(rf"(?:(?<!{_LETTER})(?:[A-Z]{{1,3}}\s|{_LETTER}{{0,3}}))?{_SIGN_OF_MONEY}")
_THREE_CAPITALS = re.compile(rf"(?<!{_LETTER})[A-Z]{{3}}(?!{_LETTER})")
_BESIDE_DIGITS = {at: None for at in range(0x2100) if unicodedata.category(chr(at)) in ("Nd", "Pd", "Pe", "Po", "Ps", "Sm") and chr(at) != "/"}


def money_written(text: str) -> str:
    """The mark a text writes a currency by: a sign with the letters that say whose, no space between them ("€" of "1.234,56
    €", "US$" of "US $5"), or an ISO 4217 code in capitals where it writes no sign, or no other letters beside one ("GBP"
    of "GBP 300", "CAD" of "$300 CAD"); empty where it writes neither."""
    text = _plainly(text)
    sign = _MONEY_MARK.search(text)
    code = next((code for code in _THREE_CAPITALS.findall(text) if code.casefold() in CURRENCY_CODES), "")
    return code if sign is None or code and sum(map(str.isalpha, text)) == len(code) else "".join(sign[0].split())


def money_marks(cells: Sequence[str]) -> list[str]:
    """The mark each of a column's cells writes its currency by (money_written). The cells are read together, once for each
    way they write something beside their digits: nearly every one of a column writes the same, or nothing."""
    text = "\n".join(cells)
    if text.count("\n") >= len(cells):
        text = "\n".join(" ".join(cell.split()) for cell in cells)
    read: dict[str, str] = {}
    return [read[beside] if beside in read else read.setdefault(beside, money_written(beside)) for beside in text.translate(_BESIDE_DIGITS).split("\n")] if cells else []


def led_quantity(text: str, mark: str = POINT) -> tuple[float, str, bool] | None:
    """A number with a few letters before it or against it: (the number, the letters as written, whether its writing says it
    is an amount), or None. What stands so names a thing as often as a unit ("T 12", "Wk 4", "10月", "Sec. 4.12"), so a
    column of them is numbers only where its cells say so (compiler._quantities): one writes its thousands apart, or its
    decimals after a comma, as a name's number never is; or the letters are a currency's code in capitals."""
    m = _unit_against(text)
    reading = parse_number(m["number"], mark) if m is not None else None
    if reading is None:
        return None
    digits = m["number"].strip("+−–- ")
    written = plain_number(digits, mark)
    unit = m["unit"].rstrip("./")
    amount = written is None or COMMA in written or mark == COMMA and POINT in written
    return reading.value, unit, amount or unit.isupper() and unit.casefold() in CURRENCY_CODES


LED_POINT = "Rs. 12.50"        # letters, then a number with two decimals after a point: an amount, or the number of a thing ("Sec. 4.12")


def unit_way(text: str) -> str | None:
    """What a number with a unit beside it says of its column's numbers, as number_alone tells it of a number by itself.
    Letters before a number whose point no comma goes with ("v1.2", "Sec. 4.12") name the number of a thing by its parts,
    unless it has two decimals, as money does."""
    if len(text) > _NUMBER_CHARS:
        return None
    if (m := _unit_after(text)) is not None:
        way = number_alone(m["number"])[1]
        return None if way in (SPACED, POINTED) else way
    if (m := _unit_against(text)) is None:
        number = _beside_aside(text)
        return None if number is None else number_alone(number)[1]
    way = number_alone(m["number"])[1]
    if way != BY_POINT or COMMA in m["number"] or any(mark in m["number"] for mark in SPACES + APOSTROPHES) or m["number"][-1] in "-–—=":
        return way
    return LED_POINT if len(m["number"].rpartition(POINT)[2]) == 2 else SEVERAL_BY_POINT


# What a printed table sets on a figure without changing it: a note's sign after it (an asterisk, a dagger, a raised
# figure, a letter or a number in square brackets, a number after a backslash as the Statistical Abstract writes it), a
# tie ("2="), a doubt ("4?"), "and more" ("2,000+"), the raised letters of an ordinal ("3ª", "1º"), or, before it,
# "about" ("~6", "±150") or "number" ("#14").
_MARKS_BEFORE = re.compile(r"^[*†‡§¶^~≈=#±]+\s*")
_MARKS_AFTER = re.compile(r"(?:\s*(?:[*†‡§¶^~≈=#±+?ªº⁰¹²³⁴⁵⁶⁷⁸⁹]|\[[^\[\]\s]{1,3}\]|\\\d{1,2}))+$")

# A half, a quarter, a third written as one sign, alone or after a whole number: "½", "6½", "2 ¾".
_FRACTION_SIGN = "[" + "".join(chr(code) for code in range(0x10000) if unicodedata.decomposition(chr(code)).startswith("<fraction>") and unicodedata.numeric(chr(code)) < 1) + "]"
_WITH_FRACTION = re.compile(rf"(?P<whole>.*\d)? ?(?P<part>{_FRACTION_SIGN})")
_ORDINAL = re.compile(rf"^(?P<number>\d[\d.,]*)(?P<letters>{_LETTER}{{2}}){_LETTER}?(?: ?\([^()\d]*\))?$")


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


def marked_number(text: str, mark: str = POINT) -> NumberReading | None:
    """A number with such marks set on it ("43*", "2008†", "2=", "159+", "1,234[5]", "2010 \\2", "#14"), a
    fraction's sign after it ("6½"), or written as the place it names, with the letters that number takes and any note after
    them ("18th", "4th (t)", "27thq"): the number, or None where the text is a plain number or none. One such cell says
    nothing, "#14" being a name as often as a rank: a column of numbers does (compiler._type_column). mark: what stands
    before a figure's decimals, as the column writes them. A bound ("<500", ">0.01") is no such mark: it says on which side the value lies, not the
    value (_BOUND_MARK)."""
    if _says_more(text):
        return None
    text = " ".join(text.split())
    bare = unmarked(text)
    ordinal = _ORDINAL.match(bare)
    reading = parse_number(ordinal.group("number"), mark) if ordinal is not None else None
    if reading is not None and ordinal.group("letters").casefold() == ordinal_suffix(reading.value):
        return reading
    if (fraction := _WITH_FRACTION.fullmatch(bare)) is not None:
        whole = parse_number(fraction.group("whole") or "0", mark)
        return None if whole is None else replace(whole, value=whole.value + math.copysign(unicodedata.numeric(fraction.group("part")), whole.value))
    return parse_number(bare, mark) if bare != text else None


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


def same_word(one: str, other: str) -> bool:
    """Whether two words are one, or one that the other goes on by a letter or two, as a word's forms do ("mile",
    "miles")."""
    return one == other or min(len(one), len(other)) >= 3 and abs(len(one) - len(other)) <= 2 and (one.startswith(other) or other.startswith(one))


def same_unit(suffixes: Iterable[str]) -> bool:
    """Whether the letters after a column's numbers are one unit, written alike or in a word's forms ("1 week", "3
    weeks", "2 wks." being another)."""
    first, *others = [suffix.casefold().rstrip(".") for suffix in suffixes]
    return all(same_word(first, other) for other in others)


_SUFFIXED = re.compile(rf"^(?P<number>[-+−–]?\s*{_MONEY}?\s*\d(?:[\d.,{SPACES}{APOSTROPHES}]*\d)?)(?P<apart> ?)(?P<suffix>{_LETTER}{{1,12}}\.?)(?: ?{_SIGN_OF_MONEY})?$")
_SUFFIX_CELLS = 3       # a column says what stands after its numbers by this many cells
_SUFFIXES_MOST = 6      # and by this many different letters at most: more are a code's
_SUFFIX_FIRST = 100     # a column half of whose first different cells are no numbers, letters after them or not, is not read on


def suffixed_number(text: str, mark: str = POINT) -> tuple[float, str, bool] | None:
    """A number with letters after it, touching it or a space apart ("€110.5M", "565K", "2.4m", "$1.2 billion", "565 Mio.
    €"): (the number, the letters as written, whether they touch it). None where they are a mark on it, as an ordinal's are
    ("18th", "3ª": marked_number). mark: what stands before its decimals, as the column writes them ("€110,5M")."""
    m = _SUFFIXED.match(" ".join(text.split()))
    reading = parse_number(m.group("number"), mark) if m is not None and marked_number(text, mark) is None else None
    return None if reading is None else (reading.value, m.group("suffix"), not m.group("apart"))


_PREFIXED = re.compile(rf"(?P<open>\(?)(?P<lead>[-+−–]?) ?(?P<unit>{_LETTER}{{1,12}}(?:/\.|[./])?)(?P<apart> ?)(?P<number>[-+−–]?\d(?:[\d.,{SPACES}{APOSTROPHES}]*\d)?(?:[.,][-–—]{{1,2}})?{_CLOSED})(?P<close>\)?)")


def led_number(text: str, mark: str = POINT) -> tuple[float, str, bool] | None:
    """A number with letters before it, a space apart or touching it, as money is written with the letters of its currency
    ("USD 1,234.50", "Rs. 1,23,456", "kr 40", "(CHF 1'200.00)"): (the number, the letters as written, whether the cell
    alone leaves open what they are: "Room 12", "Week 3" and "May 5" are names; led_quantity). None where they touch a plain
    whole number, a code ("C4101", "A-1200"). mark: what stands before its decimals."""
    text = " ".join(_plainly(text).split())
    m = _PREFIXED.fullmatch(text)
    if m is None or not m["apart"] and m["unit"][-1] not in "./" and m["number"].lstrip("+−–-").isdigit():
        return None
    reading, led = parse_number(f"{m['open']}{m['lead']}{m['number']}{m['close']}", mark), led_quantity(text, mark)
    return None if reading is None else (reading.value, m["unit"], led is None or not led[2])


def lettered_number(text: str, mark: str = POINT) -> tuple[float, str, bool] | None:
    """A number with letters after it or before it (suffixed_number, led_number): the third says whether the cells alone
    leave open what the letters are."""
    return suffixed_number(text, mark) or led_number(text, mark)


def column_mark(texts: Iterable[str]) -> str:
    """What stands before the decimals of the numbers these cells of one column write: a comma where more of them show it
    than a point (decimal_mark), else a point."""
    shown = Counter(map(decimal_mark, texts))
    return COMMA if shown[COMMA] > shown[POINT] else POINT


def unsettled_suffixes(texts: Iterable[str]) -> dict[str, list[str]]:
    """{the letters a column writes after its numbers, or before them: the first different cells that write them}, the
    letters most cells hold first: 4 in 5 of its cells are numbers, _SUFFIX_CELLS or more with letters beside them. The cells
    do not say what these are: "$1.2 million" and "$3 million" hold one word apart after every number, as "1,370 tons" do,
    and "how much did each region raise" was 1.7 (made-up startups, 2026-12-26). {} for any other column: most are told by
    their first cells, and only where half of those are numbers by one mark or the other is the column's own looked for in
    them all (column_mark)."""
    held = Counter(text for text in texts if not is_marker(text) and not is_error(text))
    first = list(held)[:_SUFFIX_FIRST]
    numbers = lambda mark: sum(lettered_number(text, mark) is not None or parse_number(text, mark) is not None for text in first) * 2 >= max(len(first), 1)     # noqa: E731
    if not any(map(numbers, (POINT, COMMA))) or not numbers(mark := column_mark(held.elements())):
        return {}
    read = {text: found for text in held if (found := lettered_number(text, mark)) is not None}
    written: Counter = Counter()
    for text, (_number, suffix, _touches) in read.items():
        written[suffix] += held[text]
    if written.total() < _SUFFIX_CELLS or len(written) > _SUFFIXES_MOST or sum(times for text, times in held.items() if text in read or parse_number(text, mark) is not None) * 5 < held.total() * 4:
        return {}
    return {suffix: [text for text, found in read.items() if found[1] == suffix] for suffix in sorted(written, key=lambda suffix: (-written[suffix], suffix))}


# ------------------------------------------------------------------------------------------- periods
# The time of day a stamp writes after its day, by either clock: "1/7/2023 17:59", "01/07/2023 05:59:00 PM", and then at most
# two short words beside it ("17:20 Uhr", "5:20 PM EST") and a zone's offset. The day is read by its digits alone, whatever the
# words say; what they say of the time is read when the workbook is loaded (engine/program/dates.py), but for the twelve-hour
# clock's own marks (TWELVE_HOURS). A sentence that opens with a day is no day. A mark left the stamp a text, and a counter's
# 122,675 hours, more than the loading reads as texts, had no days (2026-12-25).
_TIME = rf"(?:,?\s+\d{{1,2}}:\d{{2}}(?::\d{{2}}(?:[.,]\d+)?)?(?:\s?\(?{_LETTER}[^\s\d]{{0,9}}){{0,2}}(?:\s?[+-]\d{{2}}:?\d{{2}})?)?"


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
    """A stretch of time a cell names. start and end are ISO days, or None when the text gives no year; month, quarter and word then say what it does give.
    clock is the time of day beside a day, in seconds, of a cell whose time takes a word to read ("17:20 Uhr"): laid on it when the workbook is loaded (engine/program/catalog.py lay_clocks)."""
    kind: str
    start: str | None = None
    end: str | None = None
    month: int | None = None
    day: int | None = None
    quarter: int | None = None
    word: str | None = None
    clock: int | None = None


def full_year(text: str) -> int:
    year = int(text)
    if len(text) >= 4:
        return year
    return 2000 + year if year < 30 else 1900 + year


def _span(kind: str, year: int, first_month: int, last_month: int, **named) -> Period | None:
    if not 1 <= year <= 9999:
        return None
    return Period(kind, f"{year:04d}-{first_month:02d}-01", f"{year:04d}-{last_month:02d}-{monthrange(year, last_month)[1]:02d}", **named)


def _day(year: int, month: int, day: int) -> Period | None:
    try:
        iso = dt.date(year, month, day).isoformat()
    except ValueError:
        return None
    return Period(P_DAY, iso, iso, month=month, day=day)


def _month_day_year(first: int, second: int, year: int) -> Period | None:
    return _day(year, second, first) if first > 12 else _day(year, first, second)


_DAY_MARKS = "/.-"
_YEAR_LAST = _rx(r"(\d{1,2})([/.\-])(\d{1,2})\2(\d{2}|\d{4})(?:,? .*)?")     # whatever time follows the day


def year_last(text: str) -> tuple[int, int] | None:
    """The two figures before the year of a day a text writes in digits with the year last ("16/05/2026" and "16.5.26 8:41
    PM" are 16 and 5), or None: which of them is the month, the cells of its column say (days_first)."""
    m = _YEAR_LAST.match(re.sub(r"\s+", " ", text.strip()))
    return (int(m[1]), int(m[3])) if m else None


DAY_DIGITS = re.compile(r"\d[/.\-]\d")     # stand in every text that writes such a day (day_figures)


def day_figures(text: str) -> tuple[tuple[int, int], ...]:
    """The two figures of each day a text writes in digits with the year last or with no year, one of which is the day and
    the other the month: ((24, 3),) of "24.03.2022" and of "24/3", two of a range between such days ("03/05/2022 -
    09/05/2022"), () of any other text."""
    s = " ".join(text.split()) if len(text) <= 60 else ""
    if len(s) < 3 or not s[0].isdigit() or not (s[1] in _DAY_MARKS or s[2] in _DAY_MARKS):
        return ()
    if len(ends := _RANGE_SPLIT.split(s)) == 2:
        held = [day_figures(end) for end in ends]
        return held[0] + held[1] if all(len(figures) == 1 for figures in held) else ()
    if m := _MD.match(s):
        return ((int(m[1]), int(m[2])),)
    return () if (figures := year_last(s)) is None else (figures,)


def days_first(days: Iterable[tuple[int, int]]) -> bool | None:
    """Whether such days put the day before the month, by those that show it: a first figure above 12 is a day, and so is
    a second one. The order most of them show, since one cell of a long column may be typed the other way (1 of 26:
    WikiTableQuestions csv/204-csv/277.csv); None where none shows it, or as many show the one as the other."""
    shown = [first > 12 for first, second in days if (first > 12) != (second > 12)]
    ahead = 2 * sum(shown) - len(shown)
    return ahead > 0 if ahead else None


def day_first_period(text: str) -> Period | None:
    """The day such a text writes with the day before the month ("04/05/2026" is 4 May 2026, "4/5" a 4 May of no year), or
    the days between two such, or None where it writes none so, or the calendar has none."""
    s = " ".join(text.split())
    if len(ends := _RANGE_SPLIT.split(s)) == 2 and all(map(day_figures, ends)):
        first, last = map(day_first_period, ends)
        return _whole_range(first, last) if first and last else None
    if m := _MD.match(s):
        day, month = int(m[1]), int(m[2])
        return Period(P_DAY, month=month, day=day) if 1 <= month <= 12 and 1 <= day <= 31 else None
    m = _YEAR_LAST.match(s)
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
# "+05:30"), or by the twelve-hour clock with its own mark. A time any other word stands beside ("17:20 Uhr", a zone's
# name) is not read here, where no word of any language is: telling the half of the day takes the word, which the
# workbook's loading reads (engine/program/dates.py clock_times) and lays on the cell (Period.clock).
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
    return seconds_written(raw) if isinstance(raw, str) else None


def marked_seconds(text: str) -> int | None:
    """The time of day a text closes with by the twelve-hour clock, its own mark after it ("6/8/2024 5:20 PM" is 17:20), in
    seconds after midnight; None where it closes with none."""
    twelve = _TWELVE_AFTER_DAY.search(text.strip())
    return None if twelve is None else int(clock_seconds(twelve[0]))


def seconds_written(text: str) -> int | None:
    """The time of day a text writes after its day, in seconds after midnight, by rule; None where it writes none, or one
    that takes a word to read."""
    if TIME_SIGN.search(text) is None:
        return None
    if (twelve := marked_seconds(text)) is not None:
        return twelve
    if ":" not in text:
        return None
    written = _TIME_WRITTEN.search(text)
    if written is None or int(written[1]) > 23 or int(written[2]) > 59 or not _TIME_ZONE.fullmatch(text[written.end():].strip()):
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
_FIGURE = {POINT: re.compile(rf"(?<![\d.,])((?:\d{{1,3}}(?:,\d{{3}})+|{GROUPED_DIGITS})(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d])"),
           COMMA: re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d+(?!\d|,\d)|\d+)(?![\d])"),
           "": re.compile(r"(\d+)")}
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


def figures_of(text: str, mark: str = POINT) -> list[tuple[float, int, int]]:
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
    employees" passed "500 or more" (regress/sets/fresh_dev FD-0353, FD-0354, 2026-12-01). mark: what stands before a
    figure's decimals, as the sheet writes them: by the comma "12,5 x 3,4" is (12.5, 3.4); none in a cell of whole numbers
    with a mark between them, "3,1" for three to one."""
    if holds_time(text):
        return []
    out: list[tuple[float, int, int]] = []
    previous = None
    for match in _FIGURE[mark].finditer(text):
        body, start = match.group(1), match.start(1)
        if _mark_before(text, start) in _BOUND_MARK:
            continue
        value = float(body.replace(COMMA if mark == POINT else POINT, "").replace(COMMA, POINT))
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


def cell_places(text: str, numbered: frozenset[str] = frozenset(), mark: str = POINT) -> tuple[Place, ...]:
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
    figures = figures_of(text, mark)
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
    base = dt.date(1904, 1, 1) if date1904 else dt.date(1899, 12, 30)
    if not math.isfinite(serial) or not 0 <= math.floor(serial) <= (dt.date.max - base).days:
        return None
    return base + dt.timedelta(days=math.floor(serial))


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
