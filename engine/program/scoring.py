"""The one score of a program: bias + the sum, over the coordinates it fills, of weight(slot) x reading(coordinate), its contributions surfaced.

A Reading is data: coordinate name -> score. A coordinate no one scored reads 0. Today question words fill it (words.py); the encoders plug in by filling the same names. Weights are data too, one per slot, 1 until the chooser fits them, so nothing
here changes when they do. Moving a coordinate's score by d moves the score of every program that fills it by exactly d x its slot's weight.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from engine.program.language import Check, LineOrder, Program, Rank, coordinates
from engine.program.names import A_LIST, BREAKDOWN, CHECK_OPS, ENTITY_GROUP, ENTITY_LINE, KIND_SLOTS, RANK, ROLE_OF_SLOT, SHOW, SLOTS, SLOT_ANSWER_TYPE, SLOT_COMPARISON, SLOT_ENTITY, SLOT_FORM, SLOT_LISTING, VERSUS, coordinate, slot_of


@dataclass(frozen=True, slots=True)
class Reading:
    """A question read as scores on named coordinates."""
    scores: Mapping[str, float]
    question: str = ""     # as written: how often it states a number (semantics.times_stated)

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


def read_names(program: Program, reading: Reading, column_kind=None) -> tuple[str, ...]:
    """A program's coordinates as a reading scores them: each of them, a kind's (names.KIND_SLOTS, what the kinds call
    reads of the question) only where the reading holds it. The stock reading holds no kind, so a program both lists
    hold (a prose column measured by its words) has there the terms it had before the kinds call, in number and in
    name: the stock list keeps its order, and a stock answer the coordinates shown with it.

    Lines taken by their place ("the first venue", "list the page counts of the first five books") are a rank of lines or
    a show of them, whichever the reading holds the likelier: the order slot says which lines, not the form, and the
    search builds them so (_Search.table_frames). Scored as a rank alone, the first five books stood under a list of the
    books whose pages are at most 5. A whole ranking (Rank.every) likewise: a rank of all of its groups, or the figure of
    each group put in order; of its lines or peer columns, a rank or their list put in order. "Sort the suppliers by number
    of products, biggest first" reads as a breakdown, and the ranking stood on no list (2026-12-25).

    Two figures compared where the reading holds no way of comparing them ("did Oxford beat Cambridge") are one no
    likelier above, below or equal: which it is, is asked by itself (closed.yes_record). The reading call offers no
    equal, so its silence stood ten readings of whether two figures are equal at the head of the list, and no other
    (db_university, 2026-12-25)."""
    names = tuple(name for name in coordinates(program, column_kind) if slot_of(name) not in KIND_SLOTS or reading.score(name) > 0)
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


def score_program(program: Program, reading: Reading, catalog, weights: Weights = DEFAULT_WEIGHTS) -> ScoredProgram:
    """A program's score and its named contributions (read_names). catalog says a column's kind, which the program's answer type reads."""
    terms = tuple(Contribution(name, slot_of(name), reading.score(name), weights.of(slot_of(name))) for name in read_names(program, reading, catalog.column_kind))
    return ScoredProgram(program, weights.bias + sum(term.value for term in terms), terms, weights.bias)
