"""The one score of a program: bias + the sum, over the coordinates it fills, of weight(slot) x reading(coordinate), its contributions surfaced.

A Reading is data: coordinate name -> score. A coordinate no one scored reads 0. Today question words fill it (words.py); the encoders plug in by filling the same names. Weights are data too, one per slot, 1 until the chooser fits them, so nothing
here changes when they do. Moving a coordinate's score by d moves the score of every program that fills it by exactly d x its slot's weight.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Mapping

from engine.program.language import SECTION, Agg, Breakdown, Calc, Check, Col, CompareColumns, CompareFigure, CompareOwn, Condition, Either, FigureBetween, LineOrder, Measure, OneOf, Program, Rank, RowArithmetic, Show, Size, Stated, among_name, condition_coordinates, coordinates, measure_coordinates, order_name
from engine.program.language import LineAmount, amount_name, amount_parts, calculation_coordinates, change_sides, held_by, holds_an_average, measure_columns, peers_name, taken_together, total_coordinates, which_is_above, whole_coordinates
from engine.program.names import SLOT_AMONG, SLOT_CELLS, SLOT_CONTAINS, SLOT_LEFTOVER, SLOT_LIMITED, SLOT_LINE, SLOT_MARKED, SLOT_SECTION, SLOT_TABLE, SLOT_VALUE
from engine.program.names import AGG, AVG, A_LIST, A_NUMBER, A_PERCENT, BREAKDOWN, CALC, CELL_AGGREGATES, CHECK_OPS, ENTITY_GROUP, ENTITY_LINE, GT, KIND_SLOTS, MINUS, NUMBER_AGGREGATES, RANK, RATIO, ROLE_OF_SLOT, SHOW, SLOTS, SLOT_AGGREGATE, SLOT_ANSWER_TYPE, SLOT_COMPARISON, SLOT_ENTITY, SLOT_FILTER, SLOT_FORM, SLOT_LISTING, SLOT_CALC_LEFT, SLOT_LINE_AMOUNT, SLOT_PEERS, SLOT_PRODUCT, SLOT_ROW_OP, SLOT_SHARED, SLOT_WORKED, SUM, VERSUS, coordinate, slot_of

if TYPE_CHECKING:
    from engine.program.catalog import CatalogTable


@dataclass(frozen=True, slots=True)
class Reading:
    """A question read as scores on named coordinates."""
    scores: Mapping[str, float]
    question: str = ""     # as asked
    digits: str | None = None     # the question with its numbers in plain digits (words.WrittenNumbers); None: as asked
    named: dict[Condition, tuple[str, ...]] = field(default_factory=dict, init=False, repr=False, compare=False)     # the coordinates it has read a condition by (condition_names), each worked out once

    @property
    def plain(self) -> str:
        """The question as every reader of its digits reads it: how often it states a number (semantics.times_stated)."""
        return self.question if self.digits is None else self.digits

    def score(self, name: str) -> float:
        return float(self.scores.get(name, 0.0))


@dataclass(frozen=True, slots=True)
class Weights:
    """One weight per slot, and a bias."""
    by_slot: Mapping[str, float] = field(default_factory=lambda: {slot: 1.0 for slot in SLOTS})
    bias: float = 0.0

    def of(self, slot: str) -> float:
        return float(self.by_slot.get(slot, 0.0))


DEFAULT_WEIGHTS = Weights()


@dataclass(frozen=True, slots=True)
class Contribution:
    """One named term of a program's score."""
    coordinate: str
    slot: str
    score: float
    weight: float

    @property
    def value(self) -> float:
        return self.weight * self.score

    def record(self) -> dict:
        record = {"coordinate": self.coordinate, "slot": self.slot, "score": round(self.score, 6), "weight": self.weight, "contribution": round(self.value, 8)}
        if self.slot in ROLE_OF_SLOT:
            record["word_role"] = ROLE_OF_SLOT[self.slot]
        return record


@dataclass(frozen=True, slots=True)
class ScoredProgram:
    """A program with the score and the named contributions that make it."""
    program: Program
    score: float
    contributions: tuple[Contribution, ...]
    bias: float = 0.0


def compares(reading: Reading) -> bool:
    """Whether the reading holds a way of comparing: above, below, equal or one of their fellows, above zero."""
    return any(reading.score(coordinate(SLOT_COMPARISON, op)) > 0 for op in CHECK_OPS)


_HOW_MADE = frozenset((SLOT_ROW_OP, SLOT_CALC_LEFT, SLOT_PEERS, SLOT_PRODUCT, SLOT_LINE_AMOUNT))     # what says how a figure is worked out of a line's columns, whatever a program does with it


def condition_names(condition: Condition, reading: Reading) -> tuple[str, ...]:
    """A condition's coordinates as a reading scores it: its parts (condition_coordinates), or the whole the cells call
    (whole_coordinates), the among call or the shared call (among_name) reads it by, where the reading holds the whole and scores it above
    the parts together. They are read from the same words, so the one that reads them better counts and never two:
    "storms that killed someone" names a column and no comparison, and the reading's no to a comparison is no evidence
    against "deaths above zero"; nor is its no to each age evidence against the ages of "teenagers". How two cells of a
    line stand is read beside their columns: with the columns' own terms left out of the whole, "who scored more in
    science than in maths" gave the two ways round one score, by the words of the comparison alone. How far apart two
    figures are is the one less the other without its sign, so what a reading reads of either order it reads of that too:
    "changed by no more than 3 points either way" named June less March, and how far apart the two are stood eleven
    points under it and off the list (made-up sheets, 2026-12-27). A figure of two columns or more the formula call reads
    (closed.worked_scores) has all that the call reads of it, that it is the one less the other and which is the one, as
    a figure a program measures has: the question says "profit" once, whatever a program does with it. Without, the
    total, the average, the highest and the lowest of the profits under 30 million stood above how many there are, each
    held six ways, and no count was left on the list ("利益が3000万円未満の支店はいくつありますか", made-up sheets, 2026-12-27).

    A search names the same few hundred conditions in thousands of programs, so the reading keeps what it named (Reading.named)."""
    held = reading.named.get(condition)
    if held is None:
        held = reading.named[condition] = _condition_names(condition, reading)
    return held


def _condition_names(condition: Condition, reading: Reading) -> tuple[str, ...]:
    best = condition_coordinates(condition, lambda side: condition_names(side, reading))
    figure = condition.measure if isinstance(condition, (CompareFigure, CompareOwn)) and not isinstance(condition.measure, Col) else None
    if figure is not None:
        read = [name for name in measure_names(figure, reading) if reading.score(name) > 0]
        if any(slot_of(name) in (SLOT_WORKED, SLOT_LINE_AMOUNT) for name in read):
            best = tuple(dict.fromkeys((*best, *(name for name in read if slot_of(name) in _HOW_MADE))))
    if isinstance(figure, Size) and isinstance(less := figure.measure, RowArithmetic) and less.op == MINUS:
        signed = [condition_names(replace(condition, measure=one), reading) for one in (less, replace(less, left=less.right, right=less.left))]
        best = max((best, *(tuple(dict.fromkeys((*names, *best))) for names in signed)), key=lambda names: sum(map(reading.score, names)))
    if isinstance(condition, FigureBetween) and (condition.first.op, condition.first.number) == (GT, 0) and (above := which_is_above(condition)) is not None:     # above nothing: that the one is above the other at all
        best = (*best, *(name for name in whole_coordinates(above) if reading.score(name) > 0))
    alone, whole = [(name,) for name in (among_name(condition), among_name(condition, SLOT_SHARED)) if name is not None], whole_coordinates(condition)
    pair = (condition.column, condition.other) if isinstance(condition, CompareColumns) else measure_columns(condition.measure) if isinstance(condition, CompareFigure) else ()
    columns = tuple(coordinate(SLOT_FILTER, column.name) for column in dict.fromkeys(pair)) if whole else ()
    for name, held in ((whole[:1], (*whole, *columns)), (whole[:1], whole), *((name, name) for name in alone)):
        if name and reading.score(name[0]) > 0 and sum(map(reading.score, held)) > sum(map(reading.score, best)):
            best = held
    average = coordinate(SLOT_AGGREGATE, AVG)
    return tuple(dict.fromkeys((*best, average))) if figure is not None and holds_an_average(figure) and reading.score(average) > 0 else best     # "whose average is below their goal": the average the question says is the line's own


def measure_names(measure: Measure, reading: Reading, orders: bool = False, totals: bool = False) -> list[str]:
    """A measure's coordinates as a reading scores it: its own (measure_coordinates), or those the reading names what the
    program does with it by, where it scores them the higher. Of a measure that orders the lines a program takes from an
    end (``orders``), the column whose dates do (order_name): "the 5 newest logs" measures nothing, and its no to every
    column is no evidence against the logs' dates ordering them. Of one figure over another of several lines together
    (``totals``), a calculation of two totals (total_coordinates): "what percentage of clicks turned into signups for
    each channel" is read as that, where "the margin of each region" is read as a figure of a line. As of a condition,
    never both. A column's figures that are one column's over another's (RowArithmetic.held) are named by that column or by
    the two, and what a question means by the average of them over several lines is that rate as well as the average of the
    lines' own, so an average the reading names counts for both: without it "what gas mileage does the Civic get" had the
    average of four fill-ups alone, 32.2 for 33.2 (2026-12-28).

    What a line comes to by the amount call (language.LineAmount) has, beside its own name, what the other calls read of
    its parts (amount_parts), and none of their no: the lines call reads "how much money did we lose in total on the
    products priced below cost" as the cost less the price, four names for the amount's one, so units times the price less
    the cost stood seventeen points under the plain difference, and off the list (made-up sheets, 2026-12-27)."""
    own = measure_coordinates(measure)
    if isinstance(measure, LineAmount) and reading.score(amount_name(measure)) > 0:
        own = [*own, *(name for name in amount_parts(measure) if reading.score(name) > 0)]
    ways = [own]
    if orders and (whole := order_name(measure)) is not None and reading.score(whole) > 0:
        ways.append([whole])
    if totals and held_by(measure) is not None:
        ways.append(measure_names(replace(measure, held=None), reading, totals=True))
        average = coordinate(SLOT_AGGREGATE, AVG)
        return list(dict.fromkeys((*max(ways, key=lambda names: sum(map(reading.score, names))), *((average,) if reading.score(average) > 0 else ()))))
    if totals:
        ways.append(total_coordinates(measure))
    return max(ways, key=lambda names: sum(map(reading.score, names)))


def figure_names(measure: Measure, function: str, reading: Reading) -> tuple[str, ...]:
    """What a reading names one figure of the kept lines by, its measure and its lines aside: that it is one, and what it is
    of them; or, where the worked calls name the measure whole and the reading asks for a calculation, that calculation,
    where one of the measure's own steps is it (language.calculation_coordinates) and that scores the higher. "How much more
    profit per unit do we make on the lamp in 2024 than in 2023" asks for one figure of the lamp's line, the one year's
    price less its cost less the other's. It was read as a difference (6.3) and as no one figure and no total (-10.1), and
    the figure the formula call named at 0.99 stood on no list (made-up sheets, 2026-12-27). It is what the lines' figures
    come to (language.taken_together), or an average, a lowest or a highest of them the reading holds: no other of them is
    what the calculation asks, and the search offers no other so (_Search.calculated_options)."""
    held = (coordinate(SLOT_FORM, AGG), *(() if function == RATIO else (coordinate(SLOT_AGGREGATE, function),)))
    one_of_them = function in CELL_AGGREGATES and reading.score(coordinate(SLOT_AGGREGATE, function)) > 0
    if reading.score(coordinate(SLOT_FORM, CALC)) <= 0 or not (one_of_them or function == taken_together(measure)) or not any(slot_of(name) in (SLOT_WORKED, SLOT_LINE_AMOUNT) and reading.score(name) > 0 for name in measure_coordinates(measure)):
        return held
    of_them = tuple(name for name in held[1:] if function != SUM or reading.score(name) > 0)     # no reading asks for the total of a calculation
    ways = ((*way, *of_them) for way in calculation_coordinates(measure) if all(slot_of(name) not in KIND_SLOTS or reading.score(name) > 0 for name in way))
    return max((held, *ways), key=lambda names: sum(map(reading.score, names)))


def one_figure_of_lines(program: Program) -> bool:
    """Whether a program is one figure of a measure of the lines it keeps, none of them kept by a choice: a calculation
    named of its measure (figure_names) is of each line, where "the lamp and the chair" are two sides of another."""
    return (isinstance(program, Agg) and program.function in (*NUMBER_AGGREGATES, RATIO) and program.measure is not None and not program.cells and program.taken is None and program.also is None
            and not any(isinstance(condition, (OneOf, Either)) for condition in program.where))


def read_names(program: Program, reading: Reading, column_kind=None) -> tuple[str, ...]:
    """A program's coordinates as a reading scores them: each of them, its conditions' as condition_names reads them and
    its measure's as measure_names does, a kind's (names.KIND_SLOTS, what the kinds call reads of the question) only
    where the reading holds it. The stock reading holds no kind, so a program both lists hold (a prose column measured
    by its words) has there the terms it had before the kinds call, in number and in name: the stock list keeps its
    order, and a stock answer the coordinates shown with it.

    Lines taken by their place ("the first venue", "list the page counts of the first five books") are a rank of lines or
    a show of them, whichever the reading holds the likelier: the order slot says which lines, not the form, and the
    search builds them so (_Search.table_frames). Scored as a rank alone, the first five books stood under a list of the
    books whose pages are at most 5. A whole ranking (Rank.every) likewise: a rank of all of its groups, or the figure of
    each group put in order; of its lines or peer columns, a rank or their list put in order. "Sort the suppliers by number
    of products, biggest first" reads as a breakdown, and the ranking stood on no list (2026-12-25).

    Two figures compared where the reading holds no way of comparing them ("did Oxford beat Cambridge") are one no
    likelier above, below or equal: which it is, is asked by itself (closed.yes_record). The reading call offers no
    equal, so its silence stood ten readings of whether two figures are equal at the head of the list, and no other
    (db_university, 2026-12-25).

    One figure over another of several lines together answers with a number or a percentage, whichever the reading holds
    the likelier: "cost per signup by channel" and "what percentage of clicks turned into signups for each channel" are
    the same figure of two columns.

    One figure of the kept lines that is itself the calculation the question asks is named by it (figure_names). Told in a
    unit or rounded it is the same figure: "by how many million did Dhaka grow between 2010 and 2020" was judged without
    that name once told in millions, and the differences of two cities' growths stood before it (made-up cities, 2026-12-28)."""
    names = coordinates(program, column_kind, lambda condition: condition_names(condition, reading),
                        lambda measure, orders=False, totals=False: measure_names(measure, reading, orders, totals))
    names = tuple(name for name in names if slot_of(name) not in KIND_SLOTS or reading.score(name) > 0)
    figure = program.figure if isinstance(program, Stated) else program
    if one_figure_of_lines(figure):
        named = (coordinate(SLOT_FORM, AGG), coordinate(SLOT_AGGREGATE, figure.function))
        names = tuple(dict.fromkeys((*figure_names(figure.measure, figure.function, reading), *(name for name in names if name not in named))))
    if isinstance(figure, (Agg, Breakdown)) and figure.function == RATIO or isinstance(program, Rank) and program.function == RATIO and program.figure:
        number, percent = coordinate(SLOT_ANSWER_TYPE, A_NUMBER), coordinate(SLOT_ANSWER_TYPE, A_PERCENT)
        if reading.score(percent) > reading.score(number):
            names = tuple(percent if name == number else name for name in names)
    if isinstance(program, Check) and program.quantifier == VERSUS and program.right is not None and not compares(reading):
        way = coordinate(SLOT_COMPARISON, program.op) if program.op is not None else None
        names = tuple(name for name in names if name != way)
    if isinstance(program, Rank) and program.every:
        rank_of = (coordinate(SLOT_FORM, RANK), coordinate(SLOT_ENTITY, program.entity))
        in_order = (coordinate(SLOT_FORM, BREAKDOWN if program.entity == ENTITY_GROUP else SHOW), *(name for name in names if name not in rank_of))
        return max(names, in_order, key=lambda read: sum(reading.score(name) for name in read))
    if not (isinstance(program, Rank) and isinstance(program.measure, LineOrder)):
        return names
    several = (coordinate(SLOT_LISTING, "yes"), coordinate(SLOT_ANSWER_TYPE, A_LIST)) if program.count > 1 else ()
    ranked = (coordinate(SLOT_FORM, RANK), coordinate(SLOT_ENTITY, ENTITY_LINE))
    shown = (coordinate(SLOT_FORM, SHOW), *several, *(name for name in names if name not in ranked and not (several and slot_of(name) == SLOT_ANSWER_TYPE)))
    return max(names, shown, key=lambda read: sum(reading.score(name) for name in read))


_COLUMN_NAMED = re.compile(r"(?<![\w.])([a-z]\d+)\.(-?\d+)(?![\w.])")     # a column in a coordinate: "filter:t0.4", "comparison:>=@t0.4", "key:t0.-1"
_CELL_NAMED = (SLOT_VALUE, SLOT_CONTAINS, SLOT_MARKED, SLOT_AMONG, SLOT_LEFTOVER)     # the slots a cell's text, or part of one, follows the column in: "value:t0.3=ana"


def as_merged(name: str, table: CatalogTable, members: Mapping[str, Mapping[int, int]] | None = None) -> str | None:
    """A coordinate of one of the tables ``table`` merges (CatalogTable.members), of its lines or of one or several of its
    columns, as it reads of the merged ones; None of any other coordinate, and of a column the merged table lacks (one a
    link added to that table alone). ``members``: those of them whose coordinates are read so, all where not said; or, the
    other way about, {the merged table: {a column's position there: its position in ``table``}}, for a coordinate of the
    merged lines as it reads of one tab's."""
    members = table.members if members is None else members
    slot, _, rest = name.partition(":")
    owner, said, text = rest.partition("=")
    if owner in members:
        if slot in (SLOT_PEERS, SLOT_LIMITED):
            held = [members[owner].get(int(position)) for position in text.split(",")]
            return None if None in held else coordinate(slot, table.id, peers_name(tuple(held)))
        if slot in (SLOT_WORKED, SLOT_CELLS):     # its columns by position, its operators as they are (language.worked_name), how two figures of a line stand too (CompareFigure.stands)
            held = [members[owner].get(int(token)) if token.isdigit() else token for token in text.split(" ")]
            return None if None in held else coordinate(slot, table.id, " ".join(map(str, held)))
        return coordinate(slot, table.id, *([text] if said else [])) if slot in (SLOT_TABLE, SLOT_LINE, SLOT_SECTION) else None
    head, said, text = name.partition("=") if slot in (*_CELL_NAMED, SLOT_CALC_LEFT) else (name, "", "")
    columns = {one: {SECTION: SECTION, **members[one[0]]}.get(int(one[1])) for one in _COLUMN_NAMED.findall(head) if one[0] in members}
    if not columns or None in columns.values():
        return None
    return _COLUMN_NAMED.sub(lambda found: Col(table.id, columns[found.groups()]).name if found.groups() in columns else found[0], head) + said + text


def _of_two_tables(program: Program) -> tuple[str, ...]:
    """The two tables a figure or a cell of which a program sets against the other's; none of any other program."""
    figure = program.figure if isinstance(program, Stated) else program
    sides = change_sides(figure) or ((figure.left, figure.right) if isinstance(figure, (Calc, Check)) else ())
    held = tuple(dict.fromkeys(side.table for side in sides if isinstance(side, (Agg, Show))))
    return held if len(held) == 2 else ()


def score_program(program: Program, reading: Reading, catalog, weights: Weights = DEFAULT_WEIGHTS) -> ScoredProgram:
    """A program's score and its named contributions (read_names). catalog says a column's kind, which the program's answer type reads.

    A figure of one tab set against the same of the tab alike is named of the two, or of the one table that merges them,
    whichever the reading holds the likelier: a question that names neither tab is read of the merged one, whose lines
    are theirs ("what was our profit?" of the tabs Sales and Costs; _Search.tabs_apart)."""
    names = read_names(program, reading, catalog.column_kind)
    merged = catalog.merging(held) if (held := _of_two_tables(program)) else None
    if merged is not None:
        names = max(names, tuple(dict.fromkeys(as_merged(name, merged) or name for name in names)), key=lambda read: sum(reading.score(name) for name in read))
    terms = tuple(Contribution(name, slot_of(name), reading.score(name), weights.of(slot_of(name))) for name in names)
    return ScoredProgram(program, weights.bias + sum(term.value for term in terms), terms, weights.bias)
