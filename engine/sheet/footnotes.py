"""What the lines around a tab's tables say: the notes a sheet signs its names and figures with, and each thing its titles
and notes state.

A printed table sets a sign on a name or a figure and says under the table what it means: "Belgium \\3" over "\\3 2004
data.", "California5" over "5 State has a plan amendment.", "Elm*" over "* Estimated". The lines that carry a sign are told
apart by nothing else on the sheet, so "which countries' figures are from 2004?" listed all 29 of them (sa_12s1345, the
generated sweep, 2026-12-25). A sign counts only where a note of the sheet opens with that very one: the digit of "Table 3"
or "Form 1065" is the name's own. Signs are digits, marks and single letters, set as the sheet writes them; no word of any
language is read here."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from engine.sheet.model import Cell, Said
from engine.sheet.names import V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT
from engine.sheet.values import POINT, NumberReading, figures_of, parse_number, year_number

_MARK = "*†‡§¶#^~"
_RAISED = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_LOWERED = str.maketrans(_RAISED, "0123456789")
_HELD = rf"\d{{1,2}}|[A-Za-z]{{1,3}}|[{_MARK}]{{1,3}}"      # what a bracket holds that is a sign: "(1)", "[a]", "(NA)", "(**)"
# How a note opens with its sign. Digits and marks are read however they are set, so "¹" over "(1) ..." is one sign; letters
# are the sign their writing makes them: "Gary (IN)" is no carrier of "IN - Insufficient data".
_NOTE_OPENS = re.compile(
    rf"(?:\\(?P<slashed>\d{{1,2}})\s*|(?P<bracket>\((?:{_HELD})\)|\[(?:{_HELD})\])\s*|(?P<over>\d{{1,2}})/(?!\d)\s*|(?P<mark>[{_MARK}]{{1,3}})\s*|(?P<raised>[{_RAISED}]{{1,2}})\s*"
    r"|(?P<listed>\d{1,2})[.):]\s+(?=[^\W\d_])|(?P<bare>\d{1,2})\s*(?=[\"“'‘(]?[^\W\d_a-zà-öø-ÿ])|(?P<letter>[a-z])(?:[.):]?\s+(?=[^\W\d_a-zà-öø-ÿ])|(?:\s*[=:]|\s+[-–—]\s)\s*(?=[^\W\d_])))")
# How a name or a figure ends with one. The digits right after a word ("California5") are a raised digit whose place above the
# line an export lost, and so is the letter right after a figure ("13.1e").
_CARRIED = re.compile(
    rf"(?:\s?\\(?P<slashed>\d{{1,2}})|\s?(?P<bracket>\((?:{_HELD})\)|\[(?:{_HELD})\])|\s?(?<![\d/])(?P<over>\d{{1,2}}(?:,\s?\d{{1,2}})*)/|\s?(?P<mark>[{_MARK}]{{1,3}})"
    rf"|(?P<raised>[{_RAISED}]{{1,2}}(?:[,\s][{_RAISED}]{{1,2}})*)|(?<=[^\W\d_]{{3}})(?P<bare>\d{{1,2}}(?:,\s?\d{{1,2}})*)|(?:\s|(?<=\d))(?P<letter>[a-z]))$")
_CARRIED_FIRST = re.compile(rf"^(?P<mark>[{_MARK}]{{1,3}}|[{_RAISED}]{{1,2}})\s*(?=\w)")
_WITHIN = re.compile(r"\s?\\(?P<slashed>\d{1,2})(?!\d)")      # the one way of setting a sign that is nothing else inside a cell: "Ann Lee \\4 (R) 2013"
_WEAK = ("bare", "bracket", "letter")      # as often the name's own: "Store1", "Ann Lee (18)", "Gary (IN)", "Vitamin a"
_AGAIN = re.compile(rf"(?<=\S)\s+(?P<sign>\((?:{_HELD})\)|\[(?:{_HELD})\]|\d{{1,2}}/)\s+(?=[^\W\d_a-zà-öø-ÿ])")      # a further note of one cell: "(a) Advance estimate (p) Preliminary estimate"
_DATED = re.compile(r"(?=.*\d)[^:]{1,30}")      # a few words that hold a figure: "October 28,2025" after "Compiled with data on hand as of"
_ENDS_SENTENCE = re.compile(r"[.!?][\"”’')\]}>]*$")
_LABELLED = re.compile(r"^(?:[^:.]{2,40}:(?:\s+|$)|[^\s:=]{1,12}(?: \([^()]*\))?\s+(?:[-–—=]|--)\s+(?=\S))")      # "Source: ...", "ppm - parts per million", "D = Democrat"
# The end of a sentence inside a text: a full stop after a word of three letters or more (an initial, "U.S.", "Mt." and
# "No." end none) before a capital, before a figure only after a word of five; or a question or exclamation mark.
_SENTENCES = re.compile(r"(?:(?<=[^\W\d_]{3}\.)|(?<=[\d%)\]\"”][.])|(?<=[!?])|(?<=\.[\"”)\]]))\s+(?=[\"“(\[]?[^\W\d_a-zà-öø-ÿ])|(?<=[^\W\d_]{5}\.)\s+(?=\d)")

# How a line spells out the codes a sheet writes, one a line or several: "KX = work at the harbor site", "1: very good", "ODK - WORK
# AT KARAI", "Gender: 1 = male, 2 = female"; or the words before the number: "Male = 1, Female = 2".
_SPELLED = tuple(re.compile(rf"(?:^|(?<=[\s,;|(/]))(?P<code>[^\s=:,;()|/]{{1,12}}){mark}\s*") for mark in (r"\s*=", r":(?=\s)", r"\s[-–—](?=\s)"))
_SPELLED_LAST = re.compile(r"(?P<words>[^\W\d_][^=:,;|\d]*?)\s*=\s*(?P<code>\d{1,2})(?=\s*(?:[,;|.)]|$))")

_YEAR = r"(?:19|20)\d{2}"
_NAMED = r"(?=[^\W\d_a-zà-öø-ÿ])[^\W\d_]{3,}\.?"      # a word set with a capital: the month of a date, in whatever language
# The dates a sentence writes, told by how they are set: "September 4, 2026", "4 September 2026", "31 de diciembre de 2023",
# "9/30/2011", "2026-09-04", "1990 to 2009", "August 2016", "December 31"; and a number with its fraction, "4 1/2", which is
# one figure.
_DATES = re.compile(rf"{_NAMED} \d{{1,2}}(?:, ?| ){_YEAR}(?!\d)|(?<![\d.,])\d{{1,2}}[^\W\d_]{{0,2}}\.?(?:(?P<of> [^\W\d_]{{2}}) [^\W\d_]{{3,}}(?P=of)?| [^\W\d_]{{3,}}\.?,?) {_YEAR}(?!\d)|(?<![\d./\\-])\d{{1,2}}(?P<mark>[/.\\-])\d{{1,2}}(?P=mark)(?:\d{{4}}|\d{{2}})(?!\d)"
                    rf"|(?<!\d)\d{{4}}-\d{{2}}-\d{{2}}(?!\d)|(?<![\w.,/-]){_YEAR}(?:\s?[-–—/]\s?(?:{_YEAR}|\d{{2}})| [^\W\d_]{{1,8}} {_YEAR})(?![\w%]|[.,]\d)|{_NAMED} {_YEAR}(?!\d)"
                    rf"|{_NAMED} \d{{1,2}}(?![\w/]|[.,]\d)|(?<![\w.,/-])\d+ \d{{1,2}}/\d{{1,2}}(?![\d/])")
_LONE_YEAR = re.compile(rf"(?<!\d){_YEAR}(?!\d)")
_OF_A_NAME = re.compile(r"[\w/._][-‑–]?$")      # what touches a figure that is part of a name or an address: "NO2", "P-7504206", "CBDRB-FY26-003"
_MONEY_BEFORE = re.compile(r"[^\w\s()\[\],.;:/\\+<>=#*'\"“”‘’–—‑-]\s?$")      # the sign of a currency, set before its figure


def _sign_of(match: re.Match) -> list[str]:
    """The signs one writing holds, each as its digits, its marks, or its letters as they are set: "4,5/" is 4 and 5."""
    way, held = next((way, held) for way, held in match.groupdict().items() if held is not None)
    if way == "bracket":
        inner = held[1:-1]
        return [held if inner.isalpha() else inner]
    return [part for part in re.split(r"[,\s]+", held.translate(_LOWERED)) if part]


def _signs_in(match: re.Match, notes: Mapping[str, str]) -> list[str]:
    """The signs of a cell's writing as ``notes`` holds them: the writing itself where a note opens with it, so "[1]" is not
    the "(1)" of the same sheet, else what it is a sign by ("³" of "(3) ...")."""
    written = match.group().strip()
    return [written] if written in notes else _sign_of(match)


def _words(cell: Cell) -> str:
    """A cell of a title or note line as its words: what the sheet wrote."""
    if isinstance(cell.raw, str):
        return " ".join(cell.raw.split())
    if cell.kind in (V_DATE, V_PERIOD) and cell.period is not None and cell.period.start is not None:
        return cell.period.start
    return f"{cell.value:g}" if cell.kind == V_NUMBER and not isinstance(cell.value, bool) else " ".join(str(cell.value).split())


def _runs_on(above: str, below: str) -> bool:
    """Whether a line's words go on from those of the line above it: a sentence the sheet breaks over its rows."""
    return not _ENDS_SENTENCE.search(above) and (above[-1:] in ",:;-–(" or below[:1].islower() or below[:1] in "(<")


def said_around(lines: Iterable[tuple[str, Sequence[Cell]]]) -> list[Said]:
    """Each thing the title and note lines of a tab say, in the order of the sheet (``lines``: each line's role and its
    cells, left to right). A cell opens with its sign or stands beside one alone in the cell before it; a cell of several
    signed notes is one for each; a sentence broken over several rows of one column is whole; a label and the figure, the
    date or the words in the cell after it are one ("Compiled with data on hand as of" | "October 28, 2025")."""
    out: list[Said] = []
    last: dict[int, tuple[int, int]] = {}      # column -> (the row it was last read on, which of ``out`` its words went to)
    for role, cells in lines:
        cells = [cell for cell in cells if cell.kind not in (V_ERROR, V_MARKER) and _words(cell)]
        alone = len(cells) == 2 and (match := _NOTE_OPENS.fullmatch(_words(cells[0]) + " ") or re.fullmatch(r"(?P<bare>\d{1,2})", _words(cells[0]))) is not None and cells[1].kind == V_TEXT
        if alone:
            out.append(Said(_words(cells[1]), _sign_of(match)[0], cells[1], _words(cells[0]), role))
            last[cells[1].col] = (cells[1].row, len(out) - 1)
            continue
        if len(cells) == 2 and cells[0].kind == V_TEXT and (_words(cells[0])[-1:] == ":" or cells[1].kind != V_TEXT or _DATED.fullmatch(_words(cells[1]))):
            out.append(Said(f"{_words(cells[0])} {_words(cells[1])}", "", cells[1], role=role))
            continue
        for cell in cells:
            text = _words(cell)
            row, at = last.get(cell.col, (-1, 0))
            opened = _NOTE_OPENS.match(text)
            if opened is None and row == cell.row - 1 and cell.kind == V_TEXT and _runs_on(out[at].text, text) and not _LABELLED.match(text):
                out[at] = replace(out[at], text=f"{out[at].text} {text}")
                last[cell.col] = (cell.row, at)
                continue
            for part in _parts(text):
                opened = _NOTE_OPENS.match(part)
                sign, written = (_sign_of(opened)[0], opened.group().strip()) if opened is not None else ("", "")
                if words := part[opened.end():] if opened is not None else part:
                    out.append(Said(words, sign, cell, written, role))
                    last[cell.col] = (cell.row, len(out) - 1)
    return out


def _parts(text: str) -> list[str]:
    """A cell's words parted at each further signed note it holds."""
    at = [0, *(match.start("sign") for match in _AGAIN.finditer(text)), len(text)]
    return [piece for start, end in zip(at, at[1:]) if (piece := text[start:end].strip())]


def signed_notes(said: Iterable[Said], last_row: int) -> dict[str, str]:
    """{a sign, and the way its note writes it: what it means} for a table that ends on ``last_row``. Of two notes one sign
    opens, the first under the table: a tab of several tables starts its signs anew under each."""
    out: dict[str, str] = {}
    for one in sorted((one for one in said if one.sign), key=lambda one: one.cell.row <= last_row):
        out.setdefault(one.sign, one.text)
        out.setdefault(one.written, one.text)
    return out


def carried_signs(text: str, notes: Mapping[str, str]) -> tuple[str, list[tuple[str, str]]]:
    """(a cell's text without the signs it ends or opens with that a note explains, those signs in the order written, each
    with the way it is set)."""
    signs: list[tuple[str, str]] = []
    bare = text.rstrip()
    while (match := _CARRIED.search(bare)) is not None and match.start() and all(sign in notes for sign in _signs_in(match, notes)):
        way = next(way for way, held in match.groupdict().items() if held is not None)
        signs[:0] = [(sign, way) for sign in _signs_in(match, notes)]
        bare = bare[:match.start()].rstrip()
    within = [match for match in _WITHIN.finditer(bare) if match.start() and _signs_in(match, notes)[0] in notes]
    signs[:0] = [(_signs_in(match, notes)[0], "slashed") for match in within]
    for match in reversed(within):
        bare = bare[:match.start()] + bare[match.end():]
    if (match := _CARRIED_FIRST.match(bare)) is not None and all(sign in notes for sign in _signs_in(match, notes)):
        signs[:0] = [(sign, "mark") for sign in _signs_in(match, notes)]
        bare = bare[match.end():]
    return bare, signs


def explained(texts: Iterable[str], notes: Mapping[str, str] | None) -> dict[str, list[str]]:
    """{a column's cell text: the notes its signs point to, in the order written}, for the texts that carry one. The digits
    a word ends in, those or the letters in a bracket after it and a letter set after it are signs only where every such
    cell of the column has its note and no two cells differ in them alone: "Store1" and "Store2" are two stores, "Ann Lee
    (18)" is a figure of her own. Two figures may ("13.1 e", "13.1 p"): a letter is no part of a figure."""
    if not notes:
        return {}
    different = list(dict.fromkeys(texts))
    own: set[tuple[str, bool]] = set()      # the ways of writing, in digits or not, that are the cells' own words in this column
    ends: dict[tuple[str, bool, str], set[str]] = {}
    for text in different:
        match = _CARRIED.search(text.rstrip())
        way, held = next(((way, held) for way, held in match.groupdict().items() if held is not None), ("", "")) if match is not None else ("", "")
        if way in _WEAK:
            kind = (way, any(map(str.isdigit, held)))
            seen = ends.setdefault((*kind, text[:match.start()].strip().casefold()), set())
            seen.add(held)
            if len(seen) > 1 and (kind[1] or parse_number(text[:match.start()]) is None) or not all(sign in notes for sign in _signs_in(match, notes)):
                own.add(kind)
    out: dict[str, list[str]] = {}
    for text in different:
        held = list(dict.fromkeys(notes[sign] for sign, way in carried_signs(text, notes)[1] if (way, any(map(str.isdigit, sign))) not in own))
        if held:
            out[text] = held
    return out


def signed_number(text: str, notes: Mapping[str, str], mark: str = POINT) -> NumberReading | None:
    """The number a cell writes under signs that notes explain ("13.1 e" over "e Estimated.", "1,204 (2)"), or None. mark:
    what stands before its decimals, as its column writes them."""
    bare, signs = carried_signs(text, notes)
    return parse_number(bare, mark) if signs else None


def _legend(text: str) -> tuple[str, dict[str, str]]:
    """The codes a line spells out: (the words before the first, {code: its words}): ("Gender", {"1": "male", "2":
    "female"}) of "Gender: 1 = male, 2 = female"."""
    if last := list(_SPELLED_LAST.finditer(text)):
        return text[:last[0].start()].strip(" :,;("), {match["code"]: match["words"].strip() for match in last}
    found = max((list(way.finditer(text)) for way in _SPELLED), key=len)
    held = [(match, words) for match, end in zip(found, [*(match.start() for match in found[1:]), len(text)])
            if (words := text[match.end():end].strip(" \t,;|/.)"))]
    return (text[:held[0][0].start()].strip(" :,;("), {match["code"]: words for match, words in held}) if held else ("", {})


def codes_spelled(said: Iterable[Said], names: Iterable[str]) -> dict[str, dict[str, str]]:
    """{a column's name: {a code: the words the titles and notes spell it out in}}. A line that opens with a column's name
    speaks of that column alone; the others speak of every column, and a code two of them spell out differently of none."""
    names = list(names)
    own: dict[str, dict[str, str]] = {}
    common: dict[str, set[str]] = {}
    for one in said:
        opens, codes = _legend(_unbracketed(f"{one.written} {one.text}".strip()))
        if named := [name for name in names if opens and name.casefold() == opens.casefold()]:
            for name in named:
                own.setdefault(name, {}).update(codes)
        else:
            for code, words in codes.items():
                common.setdefault(code, set()).add(words)
    shared = {code: next(iter(words)) for code, words in common.items() if len(words) == 1}
    return {name: own.get(name, shared) for name in names}


def _unbracketed(sentence: str) -> str:
    """A sentence without the bracket a note of several opens before its first and closes after its last ("[Per 100,000
    persons. Data are for 2008, except as indicated]"), or the pair around it alone."""
    opened: list[int] = []
    pairs: dict[int, int] = {}
    lone = set()
    for at, mark in enumerate(sentence):
        if mark in "([":
            opened.append(at)
        elif mark in ")]":
            if opened:
                pairs[opened.pop()] = at
            else:
                lone.add(at)
    start = 0 in opened or pairs.get(0) == len(sentence) - 1
    end = len(sentence) - 1 in lone or pairs.get(0) == len(sentence) - 1
    return sentence[int(start):len(sentence) - int(end)].strip()


def statements(said: Iterable[Said]) -> list[Said]:
    """Each sentence the titles and notes state, as a thing said of its own; one of a word or two ("Table 310.") is of the
    next. A figure, a sign or a word alone states nothing, a date or a year does. A sign that is no number stands before
    its words, as the sheet writes it: "Z Less than 50 establishments." says what Z means."""
    out = []
    for one in said:
        text = one.text if not one.sign or one.sign.isdigit() else f"{one.written} {one.text}"
        held = ""
        for sentence in _SENTENCES.split(text):
            held = f"{held} {sentence.strip()}".strip()
            if len(re.findall(r"\w+", held)) >= 3:
                out.append(replace(one, text=_unbracketed(held)))
                held = ""
        words = re.findall(r"\w+", held)
        if len(words) == 2 and any(map(str.isalpha, words)) or words and one.cell.kind in (V_DATE, V_PERIOD) or held.isdigit() and year_number(float(held)):
            out.append(replace(one, text=_unbracketed(held)))
    return out


def pieces_of(text: str) -> list[str]:
    """What a sentence of a title or a note states that a question may ask for by itself, as the sentence writes it, in
    order: the words after its label ("November 2023" of "Release date: November 2023") or after each code it spells out;
    each date, whole and then its year; each figure with its money sign or percent, alone and then with the word after it,
    which may be part of the number ("$14 million"). None that is part of a name ("NO2", "FY26-003"). "Includes only trees
    5.0-inches in diameter or larger at 4 1/2 feet above the ground." holds "5.0", "5.0-inches" and "4 1/2"."""
    held: list[tuple[int, int, str]] = []
    codes = _legend(text)[1]
    if len(codes) > 1:
        held.extend((text.index(words), -1, words) for words in codes.values())
    elif (label := _LABELLED.match(text)) is not None and text[label.end():]:
        held.append((label.end(), -1, text[label.end():]))
    taken: list[tuple[int, int]] = []
    for match in _DATES.finditer(text):
        taken.append(match.span())
        held.append((match.start(), 0, match.group()))
        held.extend((match.start() + year.start(), 1, year.group()) for year in _LONE_YEAR.finditer(match.group()))
    for value, start, end in figures_of(text):
        before, after = text[:start], text[end:]
        if any(start < stop and end > first for first, stop in taken) or _OF_A_NAME.search(before) or after[:1].isalpha() or after[:1] in "/_" and after[1:2].isalnum() or after[:1] == "-" and after[1:2].isdigit():
            continue
        money = _MONEY_BEFORE.search(before)
        percent = re.match(r"\s?%", after)
        first, last = money.start() if money else start, end + (percent.end() if percent else 0)
        held.append((start, 0, text[first:last]))
        if percent is None and not year_number(value) and (word := re.match(r"[ -][^\W\d_]{2,}(?![\w/])", text[last:])):
            held.append((start, 1, text[first:last + word.end()]))
    return list(dict.fromkeys(piece.strip() for _start, _order, piece in sorted(held)))


__all__ = ["carried_signs", "codes_spelled", "explained", "pieces_of", "said_around", "signed_notes", "signed_number", "statements"]
