"""Which columns list several items in a cell ("Ann Lee, Bo Day", "Elm; Oak", a name to a line), by which mark, and what each cell lists.

A mark alone says nothing: "Elm, Ohio", "Day, Ann" and "10 Main St, Elm" hold one between the parts of a single thing. The
column's own cells decide: the items of a list come back in other cells and change their place there, or stand in a cell of
their own, as the parts of an address or of a name do not. Where they do not show it ("Ann Lee", "Bo Day" on two lines of a
cell, over forty names written once each) the workbook's loading asks (unsettled_mark; engine/program/closed.py
listing_records). The compiler keeps the reading on the column (Column.items), and nothing else reads it off the cells."""
from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from itertools import accumulate
from statistics import median

QUOTES = "'"             # the mark of a list written in brackets, each item quoted ("['Python', 'R']")
LINE = "\n"              # ... of one written an item to a line of the cell
HYPHEN = "-"             # ... of codes one after another ("MN-WI")
LIST_MARKS = (",", ";", LINE, "/", "|", "&", HYPHEN)
NUMBERS = "#"            # opens what the loading read a column of whole numbers with a mark between them to write (numbers_apart): with the mark, several numbers a cell; alone, one thing they tell together
DECIMALS = "."           # ... and with this, one number, the comma before its decimals
WRITTEN_FEWEST = 5       # a column of lists written in brackets: at least this many of its filled text cells are one ...
WRITTEN_SHARE = 0.1      # ... and this share of them
_EDGE = 3                # the words at either end of a piece that what stands there is looked up by
_CELLS_FEWEST = 3        # a list by a mark: this many different cells, and one in ten, hold more than one item
_CELLS_SHARE = 0.1
_CELLS_READ = 2_000      # of a longer column, its first different cells tell
_COMES_BACK = 0.6        # ... this share of what they hold stands in another cell too
_MOVES = 0.2             # ... and this share of it is seen at two places or more, counted from either end, two items or more
_ALONE = 0.5             # ... or this share fills a cell of its own or both opens a cell and follows in one, three items or more
_JOINED = 0.5            # a word joins the last item to the others where this share of the lists of three or more write it there
_NAMED = 0.8             # pieces that may be things of their own: this share of them hold a letter, and half are no longer than ...
_PIECE_CHARS = 40
_BETWEEN = {mark: re.compile(r",(?:(?<!\d,)|(?!\d))" if mark == "," else re.escape(mark)) for mark in LIST_MARKS}      # a comma between two digits parts nothing: "1,500"
_COMMA = re.compile(",")   # ... but in a column read to list whole numbers (ListForm.numbers)
_NUMBERS_BY = {mark: re.compile(rf"\d+(?:\s*{mark}\s*\d+)+") for mark in (",", ";")}
_NUMBERS_FEWEST = 2        # so many different cells, and one in ten, write whole numbers with the mark between them
_NUMBERS_SHARE = 0.1
_NUMBERS_OTHERS = 0.2      # ... and no more of them than this say something else than one whole number
_BRACKET = re.compile(r"[()\[\]]")


@dataclass(frozen=True, slots=True)
class ListForm:
    """How a column lists its items: the mark between them, whether the bracket after an item is none of its name ("Lee
    (2)" and "Lee" are one scorer; "Sweden (SWE)" is always so written), whether the sheet writes an item to a line of
    the cell, where the compiled cell holds the mark (compiler.py _read_lists), the word or sign that joins the last
    item to the others in its cells ("Ann Lee, Bo Day, and Cy Fox"), if one does (_joint), several of them parted by a
    space ("and &"), the items whose own name holds it ("Hall and Oates"; _whole), and whether its items are whole numbers,
    so that a comma between two digits parts them too ("101,102": numbers_apart)."""
    mark: str
    bare: bool = False
    breaks: bool = False
    joint: str = ""
    whole: frozenset[str] = frozenset()
    numbers: bool = False


_QUOTED = r"'[^'\\\r\n\0]*+'"
_QUOTED_LIST = re.compile(rf"\[[ \t]*+(?:{_QUOTED}[ \t]*+(?:,[ \t]*+{_QUOTED}[ \t]*+)*+)?\]")      # names in single quotes with none of the quotes, breaks or signs of escape Python reads otherwise
_NUMBERS_APART = re.compile(r"\[\s*[-+]?\d+(?:\.\d*)?\s+[-+.]*\d")      # numbers with nothing but spaces between them ("[ 585  583"), which neither Python nor JSON writes


def list_items(text: str) -> tuple[str, ...] | None:
    """The items of a cell written as a list of names or numbers ("['Politics', 'Economy']", '["a"]', "[]": none), as
    Python or JSON writes one, each as its text; None for any other text (an interval "[4-6]" is no list)."""
    if len(text) < 2 or text[0] != "[" or text[-1] != "]" or _NUMBERS_APART.match(text):
        return None
    if _QUOTED_LIST.fullmatch(text):      # as nearly every such cell is written
        return tuple(" ".join(item.split()) for item in text.split("'")[1::2])
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    if not isinstance(value, list) or not all(isinstance(item, (str, int, float)) and not isinstance(item, bool) for item in value):
        return None
    return tuple(" ".join(str(item).split()) for item in value)


def split_items(text: str, mark: str, joint: str = "", whole: Collection[str] = (), numbers: bool = False) -> tuple[str, ...]:
    """What a cell holds between its marks, each piece with its spaces cleaned: the cell itself where it holds none. The
    joint opens the last piece ("..., and Cy Fox") or parts it in two ("Ann Lee and Bo Day"), but for the names it stands
    in (``whole``, folded): "Kiss and Hall and Oates" is two acts. ``numbers``: its items are whole numbers (ListForm)."""
    return _with_joint(_parts(text, mark, numbers), joint, whole)


def _parts(text: str, mark: str, numbers: bool = False) -> tuple[str, ...]:
    """What a cell holds between its marks, whatever word joins the last two. A mark whose next bracket closes stands inside
    it and parts nothing: "Ann (Elm, Oak), Bo". The brackets are read once, in order, beside the marks: looked for from
    every mark, those of two thousand talks written out took ten seconds (DataBench 037_Ted, 2026-12-27)."""
    held = [text]
    if mark in text:
        held = (_COMMA if numbers and mark == "," else _BETWEEN[mark]).split(text)
        if len(held) > 1 and (")" in text or "]" in text):
            brackets = [(found.start(), found.group() in ")]") for found in _BRACKET.finditer(text)]
            held, begins, next_one = [], 0, 0
            for found in _BETWEEN[mark].finditer(text):
                while next_one < len(brackets) and brackets[next_one][0] < found.end():
                    next_one += 1
                if next_one == len(brackets) or not brackets[next_one][1]:
                    held.append(text[begins:found.start()])
                    begins = found.end()
            held.append(text[begins:])
    return tuple(piece for part in held if (piece := " ".join(part.split())))


def _with_joint(pieces: tuple[str, ...], joint: str, whole: Collection[str]) -> tuple[str, ...]:
    return (*pieces[:-1], *_joined(pieces[-1], joint.split(), whole)) if joint and pieces else pieces


def _joined(piece: str, joints: Collection[str], whole: Collection[str]) -> list[str]:
    """The items a last piece holds between its joining words, the longest names of ``whole`` kept together."""
    words, out, at = piece.split(), [], 0
    begins = at      # where the item being read begins
    while at < len(words):
        name = next((end for end in range(len(words), at + 2, -1) if " ".join(words[at:end]).casefold() in whole), None) if whole and begins == at else None
        if name is not None:
            out.append(" ".join(words[at:name]))
            begins = at = name
        elif words[at] in joints:
            out.append(" ".join(words[begins:at]))
            begins = at = at + 1
        else:
            at += 1
    return [item for item in (*out, " ".join(words[begins:])) if item]


def cell_items(text: str, form: ListForm) -> list[tuple[str, float | None]]:
    """The items a cell of a column that lists them so holds, each its name and the whole number the bracket after it
    holds, where such a bracket is none of the name."""
    pieces = (listed if (listed := list_items(text)) is not None else (text,)) if form.mark == QUOTES else split_items(text, form.mark, form.joint, form.whole, form.numbers)
    return [item_name(piece) if form.bare else (piece, None) for piece in pieces]


def item_name(piece: str) -> tuple[str, float | None]:
    """A piece without the bracket it ends in, and the whole number that bracket holds: ("Lee", 2) of "Lee (2)", ("Lee",
    None) of "Lee (pen.)" and of "Lee"."""
    opened = piece.rfind("(")
    if piece[-1:] != ")" or opened <= 0 or not piece[:opened].strip():
        return piece, None
    held = piece[opened + 1:-1].strip()
    return piece[:opened].strip(), float(held) if held.isdecimal() else None


def list_form(texts: Iterable[str]) -> ListForm | None:
    """How a column's filled text cells list items, or None: in brackets (WRITTEN_FEWEST cells and WRITTEN_SHARE of them),
    or by the mark most of its cells hold more than one item by, where the items come back and move as things of their own
    do. A cell with no mark is one item."""
    texts = list(texts)
    written = sum(list_items(text) is not None for text in texts)
    if written >= WRITTEN_FEWEST and written >= WRITTEN_SHARE * len(texts):
        return ListForm(QUOTES)
    different = list(dict.fromkeys(texts))
    counts = {mark: _lists_by(different[:_CELLS_READ], mark) for mark in LIST_MARKS}
    mark = max(LIST_MARKS, key=lambda each: counts[each])
    return form_by(different, mark) if counts[mark] else None


def form_by(texts: list[str], mark: str) -> ListForm:
    """How the texts list items by the mark, and by the joining words after it where the workbook's loading was asked of
    them too (", and &": unsettled_mark)."""
    mark, _, said = mark.partition(" ")
    cells = [_parts(text, mark) for text in texts]
    joint = said or _joint(cells)
    whole = _whole(cells, joint)
    pieces = {piece.casefold() for held in cells for piece in _with_joint(held, joint, whole)}
    return ListForm(mark, len({item_name(piece)[0] for piece in pieces}) < len(pieces), joint=joint, whole=whole)


def _whole(cells: list[tuple[str, ...]], joint: str) -> frozenset[str]:
    """The items whose own name holds the joining word, folded: a piece with it that is not its cell's last, where the
    word joins nothing ("Hall and Oates, Queen and Abba"). "How many tours had Hall and Oates" was asked of cells that
    listed Hall and Oates as two acts (made-up sheet of the review, 2026-12-26)."""
    if not joint:
        return frozenset()
    joints = set(joint.split())
    return frozenset(piece.casefold() for pieces in cells for piece in pieces[:-1] if joints & set(piece.split()[1:-1]))


def _joint(cells: list[tuple[str, ...]]) -> str:
    """Of the parts each cell holds by a mark, the word or sign that joins the last item to the others: _CELLS_FEWEST lists
    of three or more, and half of them, open their last piece with it, and no list any other piece; or it stands inside a
    last piece, "French, German and English", with a thing other cells list on either side of it, in most of the last
    pieces that hold it. The column's own, whatever language it is written in; "" where the lists have none. "Who starred
    with Ann Lee?" answered "and Bo Day" (WikiTableQuestions csv/202-csv/122.csv, 2026-12-25)."""
    read = [pieces for pieces in cells if pieces]
    long = [pieces for pieces in read if len(pieces) > 2]
    opens = Counter(words[0] for pieces in long if len(words := pieces[-1].split()) > 1 and (words[0].islower() or not any(map(str.isalnum, words[0]))))
    others = {piece.split()[0] for pieces in long for piece in pieces[:-1]}
    if (word := next((word for word, held in opens.most_common() if held >= max(_CELLS_FEWEST, _JOINED * len(long)) and word not in others), "")):
        return word
    things = {piece.casefold() for pieces in read for piece in pieces}
    opened, closed = {}, {}      # the first _EDGE words of a thing of more, or its last ones -> how long the things are that begin so, or end so
    for thing in things:
        if len(edge := thing.split(" ", _EDGE)) > _EDGE:
            opened.setdefault(thing[:-len(edge[-1]) - 1], []).append(len(thing))
            closed.setdefault(thing[len(thing.rsplit(" ", _EDGE)[0]) + 1:], []).append(len(thing))
    lasts, between = [pieces[-1] for pieces in read], Counter()     # a word -> the last pieces with a thing on either side of it
    for last in lasts:
        folded = last.casefold()
        first, end = folded.split(" ", _EDGE), folded.rsplit(" ", _EDGE)
        # what stands before a word begins as the piece does, and what stands behind it ends as it does: a text of 3,000
        # words most often shares neither with a shorter one
        before = {len(thing) for at in range(1, min(_EDGE, len(first)) + 1) if (thing := " ".join(first[:at])) in things}
        behind = {len(thing) for at in range(1, min(_EDGE, len(end)) + 1) if (thing := " ".join(end[-at:])) in things}
        if len(first) > _EDGE:
            before.update(opened.get(" ".join(first[:_EDGE]), ()))
            behind.update(closed.get(" ".join(end[-_EDGE:]), ()))
        if not before or not behind or min(before) + min(behind) + 3 > len(folded):
            continue
        words, ends = last.split(), list(accumulate(len(word) + 1 for word in folded.split()))      # where each word ends, the space behind it with it
        for at in [at for at, ended in enumerate(ends[1:-1], start=1) if len(folded) - ended in behind and ends[at - 1] - 1 in before]:
            between[words[at]] += folded[:ends[at - 1] - 1] in things and folded[ends[at]:] in things
    # the last pieces' places that hold such a word, in the order they are met
    inside = Counter(word for last in lasts for word in last.split()[1:-1] if between[word]) if any(between.values()) else {}
    joining = (word for word in sorted(inside, key=lambda word: -between[word]) if word.islower() or not any(map(str.isalnum, word)))
    return next((word for word in joining if between[word] > _JOINED * inside[word]), "")


def unsettled_mark(texts: Iterable[str]) -> str | None:
    """The mark that parts the cells of a column list_form reads no list of, where each part may still be a thing of its
    own: _CELLS_FEWEST different cells and _CELLS_SHARE of them hold two parts or more by it, short ones and nearly all
    with a letter. Two facts of one thing stand so too ("Elm, Ohio"): what the parts say decides, no count of them.
    Where no mark parts so many, the comma with the words and signs that join parts beside it, each after a space
    (", and &"): "Python, SQL and Excel", "Excel and Word" and "Python & R" list skills in three ways, and "which skill
    is the most common" was any of the four cells (made-up sheet of the review, 2026-12-26)."""
    different = list(dict.fromkeys(texts))[:_CELLS_READ]
    most, chosen = 0, None
    for mark in LIST_MARKS:
        if mark == HYPHEN or sum(mark in text for text in different) < max(_CELLS_FEWEST, _CELLS_SHARE * len(different)):
            continue
        several = [items for text in different if mark in text and len(items := split_items(text, mark)) > 1]
        pieces = [piece for items in several for piece in items]
        if len(several) > most and len(several) >= max(_CELLS_FEWEST, _CELLS_SHARE * len(different)) and median(map(len, pieces)) <= _PIECE_CHARS and sum(any(map(str.isalpha, piece)) for piece in pieces) >= _NAMED * len(pieces):
            most, chosen = len(several), mark
    return chosen or _joining(different)


def numbers_apart(texts: Iterable[str]) -> tuple[str, bool] | None:
    """(the mark, whether such a cell may be one number) of a column whose cells write whole numbers with a mark between
    them and do not show what they are: the rooms "101,102", the years "1965, 1966", a score "3,1", a price "12,50".
    _NUMBERS_FEWEST different cells and _NUMBERS_SHARE of them are written so and nearly every other is one whole number.
    None where the cells show one number each: thousands parted by the comma, the first group of some cell short of three
    digits, a group that begins with a zero or one no larger than the group before it ("12,500", "450,000", "871,157"), or
    decimals that begin with one ("4,05"); a slip or two ("17, 624" among sixty votes) shows nothing. Read as decimals the
    plates "12,5" and "20,11" were "How many plates does c have?" 20.11, and the rooms "101,102" one hundred and one thousand
    (made-up sheets, 2026-12-28). Lines of a cell are not read so: "50" over "20" are the figures of the two versions named
    on the lines of the cell beside it."""
    held = [text.strip() for text in texts]
    nearly = 1 - _NUMBERS_OTHERS
    for mark, written in _NUMBERS_BY.items():
        if len({text for text in held if mark in text}) < _NUMBERS_FEWEST:
            continue
        several: list[str] = []
        others = 0
        for text in held:
            if mark in text and written.fullmatch(text):
                several.append(text)
            elif not text.isdecimal():
                others += 1
                if others > _NUMBERS_OTHERS * len(held) or mark == "," and "," in text and any(map(str.isdecimal, text)):
                    break
        else:
            if len(set(several)) < _NUMBERS_FEWEST or len(several) < _NUMBERS_SHARE * len(held):
                continue
            bare = [text.split(",") for text in several if not any(map(str.isspace, text))]
            if mark != "," or len(bare) < nearly * len(several):
                return mark, False
            grouped = [pieces for pieces in bare if len(pieces[0]) <= 3 and all(len(group) == 3 for group in pieces[1:])]
            if len(grouped) >= nearly * len(bare):
                parted = any(len(pieces[0]) < 3 or any(piece[0] == "0" for piece in pieces) or any(int(one) >= int(other) for one, other in zip(pieces, pieces[1:])) for pieces in grouped)
                return None if parted else (mark, True)
            if sum(len(pieces) == 2 for pieces in bare) >= nearly * len(bare):
                return None if any(len(piece) > 1 and piece[0] == "0" for pieces in bare for piece in pieces) else (mark, True)
            return mark, False
    return None


def _joining(different: list[str]) -> str | None:
    """The comma and the words and signs that join the parts of a column's cells beside it, as unsettled_mark gives them;
    None where they part too few cells, or where no word ends a list by commas with two things that other cells list too
    ("Python, SQL and Excel" beside "Excel and Word", "SQL, Python, Tableau"): a word between two others is most often
    only a word, "Bank of Leeds" as "Best Actress in a Play". A sign beside such a word needs one such thing ("Python &
    R"). The same words in another cell list nothing: five cells that end "when the council gave it to the school" join no
    "when" and "school"."""
    if len(different) < _CELLS_FEWEST or sum("," in text for text in different) < 2:
        return None
    lasts = [(pieces, pieces[-1].split()) for text in different if (pieces := _parts(text, ","))]
    joins = Counter(word for _pieces, words in lasts for word in dict.fromkeys(words[1:-1]) if word.islower() or not any(map(str.isalnum, word)))
    chosen: list[str] = []
    # How many different cells hold each part as the words chosen so far join them, and the last parts each word stands in:
    # a word parts those alone. Each word was tried by parting every cell anew, and 2,000 reviews of a park hold 5,746
    # that may join: 317 of the 446 seconds their sheet took to load (DataBench 061_Disneyland, 2026-12-27).
    last = {pieces[-1].casefold(): pieces[-1] for pieces, _words in lasts}
    as_joined = {folded: [folded] for folded in last}
    held_by = Counter([*last, *({piece.casefold() for pieces, _words in lasts for piece in pieces[:-1]} - last.keys())])
    worded = {folded: piece.split() for folded, piece in last.items()}
    standing: dict[str, dict[str, list[int]]] = {word: {} for word in joins}      # ... and at which of their words
    joined: dict[str, list[tuple[bool, list[str]]]] = {word: [] for word in joins}      # the word -> the last part of each cell it stands between two others of, and whether commas part that cell too
    for folded, words in worded.items():
        for at, word in enumerate(words):
            if word in standing:
                standing[word].setdefault(folded, []).append(at)
    for pieces, words in lasts:
        for word in dict.fromkeys(words[1:-1]):
            if word in joined:
                joined[word].append((len(pieces) > 1, words))
    for word in sorted(joins, key=lambda word: (not any(map(str.isalnum, word)), -joins[word], word)):
        parts = {folded: [part.casefold() for part in dict.fromkeys(_apart(worded[folded], sorted([*places, *(at for other in chosen for at in standing[other].get(folded, ()))])))]
                 for folded, places in standing[word].items()}
        more = Counter(part for held in parts.values() for part in held)
        more.subtract(part for folded in parts for part in as_joined[folded])
        ends_lists, everywhere = bool(chosen) and not any(map(str.isalnum, word)), True
        for commas, words in joined[word]:
            held = sum(held_by[folded] + more[folded] > 1 for folded in map(str.casefold, _apart(words, [at for at, said in enumerate(words) if said == word])))     # how many of the cell's parts another holds
            ends_lists |= commas and held >= 2
            if not held:
                everywhere = False
                break
        if ends_lists and everywhere:
            chosen.append(word)
            as_joined.update(parts)
            held_by.update(more)
    parted = [items for text in different if len(items := split_items(text, ",", " ".join(chosen))) > 1] if chosen else []
    pieces = [piece for items in parted for piece in items]
    if len(parted) < max(_CELLS_FEWEST, _CELLS_SHARE * len(different)) or median(map(len, pieces)) > _PIECE_CHARS or sum(any(map(str.isalpha, piece)) for piece in pieces) < _NAMED * len(pieces):
        return None
    return " ".join((",", *chosen))


def _apart(words: list[str], places: list[int]) -> list[str]:
    """What stands before, between and behind the words at these places."""
    return [" ".join(words[begins:ends]) for begins, ends in zip([0, *(at + 1 for at in places)], [*places, len(words)]) if begins < ends]


def _lists_by(texts: list[str], mark: str) -> int:
    """How many of the different texts list several items by the mark; 0 where what stands between the marks is no item.
    A slash, a hyphen and the like part names and codes alone ("2008 / 2011" and "3-2" are two facts, "Centre-right" is
    one), a comma, a semicolon and a line figures too. Where every cell holds as many parts as the next, each may write
    one thing by its parts ("Smith, John", "EUR/USD"), and only what the parts say tells (unsettled_mark): none here, but
    by a semicolon or a line of the cell, which part no name or code ("Ann Lee; Bo Day", a crew of two on every ship)."""
    if sum(mark in text for text in texts) < _CELLS_FEWEST:
        return 0
    held = [_parts(text, mark) for text in texts]
    joint = _joint(held)
    whole = _whole(held, joint)
    read = [[item_name(piece)[0].casefold() for piece in _with_joint(pieces, joint, whole)] for pieces in held]
    several = [items for items in read if len(items) > 1]
    if len(several) < _CELLS_FEWEST or len(several) < _CELLS_SHARE * len(read):
        return 0
    if mark not in (";", LINE) and len(several) == len(read) and len(set(map(len, several))) == 1:
        return 0
    if mark not in (",", ";", LINE) and not all(any(map(str.isalpha, item)) for items in several for item in items):
        return 0
    if mark == HYPHEN and not all(text.isupper() and not any(map(str.isspace, text)) for text in texts if mark in text):
        return 0
    cells: dict[str, int] = {}
    places: dict[str, tuple[set[int], set[int]]] = {}
    for items in read:
        for item in dict.fromkeys(items):
            cells[item] = cells.get(item, 0) + 1
        for at, item in enumerate(items):
            first, last = places.setdefault(item, (set(), set()))
            first.add(at)
            last.add(len(items) - at)
    held = [item for items in several for item in items]
    if sum(cells[item] > 1 for item in held) < _COMES_BACK * len(held):
        return 0
    moving = {item for item, (first, last) in places.items() if len(first) > 1 and len(last) > 1}
    alone = {items[0] for items in read if len(items) == 1}
    trading = {item for item, (first, _last) in places.items() if 0 in first and max(first) > 0} | (alone & set(held))
    if len(moving) >= 2 and sum(item in moving for item in held) >= _MOVES * len(held) or len(trading) >= 3 and sum(item in trading for item in held) >= _ALONE * len(held):
        return len(several)
    return 0


__all__ = ["DECIMALS", "HYPHEN", "LINE", "LIST_MARKS", "ListForm", "NUMBERS", "QUOTES", "cell_items", "form_by", "item_name", "list_form", "list_items", "numbers_apart", "split_items", "unsettled_mark"]
