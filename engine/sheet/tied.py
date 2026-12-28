"""tied.py: the lines a table sets apart as totals on little arithmetic, and the lines each adds up. A figure of the line, or
a few small ones, is the sum of the lines beside it, and nothing else of the sheet says it is their total: no formula, no
style, no other figure. "Rent", 1,385 of a household's four bills, is as much as the other three together, and "Flowers" at 4,000
as much as the venue, the food and the music over it: both are lines of the list, and "which bill is the largest" was
answered Food (made-up lists, 2026-12-25). No count of the figures tells such a line from "Travel", 720 under the bus, the
taxi and the train. What it is called does, in any language, and the workbook's loading asks (engine/program/closed.py
tied_record); and it asks as well of a line the table holds as one of its list whose figures add up a few lines beside it
(line_facts.small_sums)."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import accumulate

import numpy as np

from engine.sheet.line_facts import places, sums_to, unit_of, widest_gap
from engine.sheet.model import Cell, Line, Table
from engine.sheet.names import (DATE, KEY, LABEL, PERIOD, RECORD, S_ARITHMETIC_TIE, S_FORMULA_CLOSES_BLOCK, S_FORMULA_COMPUTED, S_FORMULA_TOTAL, S_GROUP_TIE, S_KEY_STATED,
                                S_KEY_TIE, S_KIND_TIE, S_LEVEL_TIE, S_MAY_ADD_UP, S_PARTS_TIE, S_WRITTEN_TIE, SECTION_LABEL, V_BLANK, V_NUMBER, V_TEXT)
from engine.sheet.values import sum_in_order

BY_FIGURES = frozenset((S_ARITHMETIC_TIE, S_GROUP_TIE, S_KEY_TIE, S_KIND_TIE, S_PARTS_TIE))     # set apart by what the line adds up
SAID_SO = frozenset((S_FORMULA_TOTAL, S_FORMULA_COMPUTED, S_FORMULA_CLOSES_BLOCK, S_KEY_STATED, S_WRITTEN_TIE, S_LEVEL_TIE))     # ...or by what the sheet itself says of it
CERTAIN = 6.0       # figures that hold so many powers of ten between them are a sum by no accident: 5,952.2 and 6,107.4 beside their two
                    # parts are, 1,385 and 100,000, which says no more than 1, may be one
WHOLE_CERTAIN = 3.0     # and half as many where every other line of the list is what is added up, in two columns or more: that is one sum
                    # tried, not one of the many that lines beside one another make (_adds_all)
READ_MOST = 200     # the lines of a table weighed, those of the fewest figures first
RUN_MOST = 120      # the lines a line adds up are looked for within so many beside it, or are every other line
PROPORTION = 1e-3   # two shares of a total are one share within what rounding a price to the cent moves it


@dataclass(frozen=True)
class Tied:
    """A line set apart on little arithmetic, or ``listed``, held as one of the list on as little: the cells it is named by, the
    place of the column where its figure is the sum, the lines that add up to it in the sheet's order, whether they are all
    the table's others, and how much its sums say. A line that holds nothing but figures is named by its first one."""
    line: Line
    names: tuple[Cell, ...]
    position: int
    added: tuple[Line, ...]
    every: bool
    said: float
    listed: bool = False


def names_of_line(table: Table, line: Line) -> tuple[Cell, ...]:
    """The cells that say which line it is: its words and days, and a number only of a column that names lines ("2004")."""
    return tuple(cell for at, column in enumerate(table.columns) if column.col >= 0 and (cell := line.cells.get(at)) is not None and cell.kind != V_BLANK and str(cell.value).strip()
                 and (cell.kind != V_NUMBER or column.role in (KEY, LABEL, SECTION_LABEL, DATE, PERIOD)))


def first_figure(table: Table, line: Line) -> tuple[Cell, ...]:
    """The first figure of a line that holds figures alone: what "3 kg | 13.50 | 18.75" is known by."""
    cells = [cell for at, column in enumerate(table.columns) if column.col >= 0 and (cell := line.cells.get(at)) is not None and cell.kind != V_BLANK]
    return (cells[0],) if cells and all(cell.kind == V_NUMBER for cell in cells) else ()


def _figures(table: Table, line: Line) -> dict[int, float]:
    """Its nonzero figures by their column's place, those of columns that name lines and of columns read out of others aside."""
    return {at: cell.value for at, column in enumerate(table.columns)
            if column.col >= 0 and column.role not in (KEY, LABEL, SECTION_LABEL, DATE, PERIOD) and (cell := line.cells.get(at)) is not None and cell.kind == V_NUMBER and cell.value}


def _added_up(figures: dict[int, float], run: Iterable[Line], alone: bool) -> tuple[list[int], int]:
    """The columns whose figure is the sum of the first of ``run``'s lines, and of how many of them, where the most are;
    of two lines or more that hold a figure there, unless one may be the whole of it (``alone``)."""
    total: dict[int, list[float]] = {at: [] for at in figures}
    sums, counts, written = dict.fromkeys(figures, 0.0), dict.fromkeys(figures, 0), {at: places(value) for at, value in figures.items()}
    best: tuple[list[int], int] = ([], 0)
    for length, line in enumerate(run, 1):
        for at in figures:
            cell = line.cells.get(at)
            if cell is not None and cell.kind == V_NUMBER and cell.value:
                sums[at] += cell.value
                counts[at] += 1
                written[at] = max(written[at], places(cell.value))
                total[at].append(cell.value)
        hits = [at for at, value in figures.items() if counts[at] >= (1 if alone else 2) and abs(sums[at] - value) <= 1e-6 * abs(value) + counts[at] * unit_of(written[at])
                and sums_to(sum_in_order(total[at]), value, counts[at], unit_of(written[at]))]
        if len(hits) > len(best[0]):
            best = hits, length
    return best


class _Running:
    """The running sums of a table's records, a column's read once for all the lines weighed against them: of 200 lines
    against 16,000 records, the sums added up again for each were half the loading (2026-12-27)."""

    def __init__(self, records: list[Line]) -> None:
        self.records = records
        self.columns: dict[int, tuple[list[int], list[float], np.ndarray, np.ndarray, np.ndarray]] = {}

    def column(self, at: int) -> tuple[list[int], list[float], np.ndarray, np.ndarray, np.ndarray]:
        """Of the records that hold a figure in the column: how many lines the list has down to each, the sums down to it
        as sum_in_order adds them, and as added to a float; and how many figures and the most decimal places so far."""
        if at not in self.columns:
            held = [(length, cell.value) for length, line in enumerate(self.records, 1) if (cell := line.cells.get(at)) is not None and cell.kind == V_NUMBER and cell.value]
            values = [value for _length, value in held]
            self.columns[at] = ([length for length, _value in held], list(accumulate(values, initial=0))[1:], np.array(list(accumulate(values, initial=0.0))[1:], dtype=float),
                                np.arange(1, len(held) + 1), np.array(list(accumulate(map(places, values), max)), dtype=int))
        return self.columns[at]

    def all_within(self, hits: list[int], length: int) -> bool:
        """Whether the first ``length`` records are all of those that hold a figure in the columns ``hits``: a line of
        words under the list ("Created: 2025-03-27") adds nothing up and is none of what a total leaves out."""
        return bool(hits) and all(self.column(at)[0][-1] <= length for at in hits)

    def added_up(self, figures: dict[int, float], alone: bool) -> tuple[list[int], int]:
        """What _added_up reads of the records as one run."""
        hit: dict[int, set[int]] = {}
        for at, value in figures.items():
            _lengths, exact, sums, counts, written = self.column(at)
            most = np.maximum(written, places(value))
            unit = np.array([unit_of(size) for size in range(int(most.max(initial=0)) + 1)])[most]
            gap = np.abs(sums - value)
            by = (counts >= (1 if alone else 2)) & (gap <= 1e-6 * abs(value) + counts * unit) & (gap <= 1e-6 * abs(value) + widest_gap(value, len(counts)) + 1e-9)
            hit[at] = {i for i in np.flatnonzero(by).tolist() if sums_to(exact[i], value, i + 1, float(unit[i]))}
        best: tuple[list[int], int] = ([], 0)
        for length in sorted({self.columns[at][0][i] for at, found in hit.items() for i in found}):
            hits = [at for at in figures if bisect_right(self.columns[at][0], length) - 1 in hit[at]]
            if len(hits) > len(best[0]):
                best = hits, length
        return best


def _in_proportion(figures: dict[int, float], hits: list[int], added: Iterable[Line]) -> bool:
    """Whether each of two lines or more added up is one share of the total in every column where it is their sum: two
    kilos cost twice one kilo's price in every zone, so that three kilos' price is their sum in each is one tie, not one
    a zone. A line equal to the one line beside it in every column ties on each."""
    parts = 0
    for line in added:
        shares = [cell.value / figures[at] if (cell := line.cells.get(at)) is not None and cell.kind == V_NUMBER else 0.0 for at in hits]
        if max(shares) - min(shares) > PROPORTION:
            return False
        parts += any(shares)
    return parts > 1


def _says(figures: Iterable[float]) -> float:
    """The powers of ten that figures hold between them, one said twice once and the zeros a figure ends in aside."""
    said = 0.0
    for figure in {abs(figure) for figure in figures}:
        digits = round(figure / (unit_of(places(figure)) or 1.0))
        while digits and digits % 10 == 0:
            digits //= 10
        said += math.log10(max(digits, 1))
    return said


def _adds_all(line: Line, figures: dict[int, float], hits: list[int], added: tuple[Line, ...]) -> bool:
    """Whether a line is the total of every other line of its list (``added``, all of them) whatever it is called: it stands
    at an end of them, and its figures of two columns or more are their sums, in no one proportion and saying
    WHOLE_CERTAIN between them. "Dana", 12 deals of 3,035 over the 3, 4 and 5 of Ann, Bob and Cy, leads the team, and
    "Kim" is the unit the other two are of: by their names they were two more of the list, and the deals came to 24 and
    6,070 (the review of 2026-12-28). "Rent", as much as the other bills together, is so in one column. "U.S." under
    the states whose capacity and generation it adds up was asked of by the one figure in which five states' small
    shares come to its own, and was one more state (fresh dev FD-0394)."""
    return (len(hits) > 1 < len(added) and (added[0].row > line.row or added[-1].row < line.row) and _says(figures[at] for at in hits) >= WHOLE_CERTAIN
            and not _in_proportion(figures, hits, added))


def _over_the_whole_list(found: Iterable[Tied], records: list[Line]) -> tuple[Tied, ...]:
    """The lines that between them add up the whole list, each a block of its own, where their sums together say CERTAIN
    or more: they are its totals by no accident, whatever they are called. Two managers' lines, each over their own
    people, were told by their names to be two more of the list, and 6,070 was the total of 3,035 (the review of
    2026-12-26). One line that adds up every other says no more than its own figures do (_adds_all), and is asked about
    where they say little."""
    blocks = [one for one in found if not one.every and all(line.role == RECORD for line in one.added)]
    held = Counter(id(line) for one in blocks for line in one.added)
    if len(blocks) < 2 or sum(one.said for one in blocks) < CERTAIN or max(held.values()) > 1:
        return ()
    summed = {one.position for one in blocks}      # a line that holds no figure there is no part of what is summed (_Running.all_within)
    whole = all(id(line) in held for line in records if any((cell := line.cells.get(at)) is not None and cell.kind == V_NUMBER and cell.value for at in summed))
    return tuple(blocks) if whole else ()


def tied_lines(table: Table) -> list[Tied]:
    """The lines of ``table`` set apart whose figures that are sums say less than CERTAIN between them, the least said first,
    those aside that add up the whole list, alone (_adds_all) or with others (_over_the_whole_list); then the lines of its list that add up a few
    beside them (S_MAY_ADD_UP). Of two runs that add up as much of a line it is the total of the one on the side where most
    of the table's other such lines have theirs, or over it: "Team A" of 11 stands under Ann and Bob, not over Cy and Dee,
    who come to 11 as well, as "Team B" stands under them (made-up lists, 2026-12-26). A line of figures alone has no name
    that says what it is, and is one of them only where all of them stand in proportion to the lines they add up: a price
    list by weight lost its line of 3 kg as the total of 1 kg and 2 kg (2026-12-27)."""
    held = [(line, names_of_line(table, line)) for line in table.printed if BY_FIGURES.intersection(line.signals) and not SAID_SO.intersection(line.signals)]
    held += [(line, names_of_line(table, line)) for line in table.lines if S_MAY_ADD_UP in line.signals]
    held = [(line, names) for line, names in held if names or first_figure(table, line)]
    if not held:
        return []
    lines = sorted((*table.lines, *table.printed), key=lambda line: line.row)
    place = {id(line): at for at, line in enumerate(lines)}
    records = [line for line in lines if line.role == RECORD]
    running = _Running(records)
    at_records = [at for at, line in enumerate(lines) if line.role == RECORD]
    at_others = [at for at, line in enumerate(lines) if line.role != RECORD]
    holding: dict[int, dict[object, list[Line]]] = {}      # the records by what a column holds
    marks = [(at, str(cell.value)) for line, _names in held if S_KEY_TIE in line.signals for at, cell in line.cells.items() if cell.kind == V_TEXT]
    tried = []
    for line, names in sorted(held, key=lambda one: (len(set(_figures(table, one[0]).values())), one[0].row))[:READ_MOST]:
        if S_KEY_TIE in line.signals and any(cell.kind == V_TEXT and marks.count((at, str(cell.value))) > 1 for at, cell in line.cells.items()):
            continue     # what it holds stands for the others on another line too
        figures, at, listed = _figures(table, line), place[id(line)], line.role == RECORD
        alone = bool({S_PARTS_TIE, S_KIND_TIE, S_KEY_TIE}.intersection(line.signals))
        near = bisect_left(at_records, at)      # the first record under it

        def adds(run: list[Line], figures: dict[int, float] = figures, alone: bool = alone) -> tuple[list[int], tuple[Line, ...]]:
            hits, length = _added_up(figures, run, alone)
            return hits, tuple(run[:length])

        sides = [(lines[at + 1:at + 1 + RUN_MOST], lines[max(0, at - RUN_MOST):at][::-1])]      # the lines under it, and over it
        if listed:      # a line of the list adds up those right beside it
            tried.append((line, names, listed, figures, [], [tuple(map(adds, side)) for side in sides], []))
            continue
        under, over_it = bisect_right(at_others, at), bisect_left(at_others, at)
        sides += [(records[near:near + RUN_MOST], records[max(0, near - RUN_MOST):near][::-1]),
                  ([lines[one] for one in at_others[under:under + RUN_MOST]], [lines[one] for one in at_others[max(0, over_it - RUN_MOST):over_it]][::-1])]
        groups = []
        for of, own in line.cells.items() if S_GROUP_TIE in line.signals else ():
            if own.kind == V_TEXT:
                if of not in holding:
                    for one in records:
                        if (cell := one.cells.get(of)) is not None:
                            holding.setdefault(of, {}).setdefault(cell.value, []).append(one)
                groups.append(holding.get(of, {}).get(own.value, []))
        hits, length = running.added_up(figures, alone)
        first = hits, tuple(records[:length])      # the whole list; or all of it down to the line, where that is more than RUN_MOST
        tried.append((line, names, listed, figures, [first] if running.all_within(hits, length) else [], [tuple(map(adds, side)) for side in sides],
                      [*map(adds, groups), *([first] if len(first[1]) == near else [])]))
    over = sum((len(above[0]) > len(below[0])) - (len(below[0]) > len(above[0])) for *_line, sides, _groups in tried for below, above in sides[:1])
    out = []
    for line, names, listed, figures, whole, sides, groups in tried:
        if whole and _adds_all(line, figures, *whole[0]):
            continue
        beside = [one for below, above in sides for one in ((above, below) if over >= 0 else (below, above))]
        hits, added = max((*whole, *beside, *groups), key=lambda one: len(one[0]))      # the first of the most
        one_tie = len(hits) > 1 and _in_proportion(figures, hits, added)
        if not names:
            names = first_figure(table, line)
            if not one_tie or len(hits) < len(figures) or any(first_figure(table, one)[:1] == () or first_figure(table, one)[0].col != names[0].col for one in added):
                continue     # a total whose name is left out: the first cells of the lines over it are blank on it
        said = max(_says([figures[at]]) for at in hits) if one_tie else _says(figures[at] for at in hits)
        if hits:
            shown = max(hits, key=lambda at: (abs(figures[at]), -at))
            every = bool(whole) and added is whole[0][1] or len(added) == len(records) and all(one.role == RECORD for one in added)
            out.append(Tied(line, names, shown, tuple(sorted(added, key=lambda one: one.row)), every, said, listed))
    all_of_it = _over_the_whole_list([one for one in out if not one.listed], records)
    return sorted((one for one in out if one.listed or one.said < CERTAIN and one not in all_of_it), key=lambda one: (one.listed, one.said, one.line.row))


__all__ = ["Tied", "first_figure", "names_of_line", "tied_lines"]
