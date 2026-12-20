"""The one score of a program: bias + the sum, over the coordinates it fills, of weight(slot) x reading(coordinate), its contributions surfaced.

A Reading is data: coordinate name -> score. A coordinate no one scored reads 0. Today question words fill it (words.py); the encoders plug in by filling the same names. Weights are data too, one per slot, 1 until the chooser fits them, so nothing
here changes when they do. Moving a coordinate's score by d moves the score of every program that fills it by exactly d x its slot's weight.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from engine.program.language import Program, coordinates
from engine.program.names import ROLE_OF_SLOT, SLOTS, slot_of


@dataclass(frozen=True, slots=True)
class QuestionIntent:
    """Independent, majority-supported bindings. Preserve uncertainty instead of filling absent roles.
    Slots are singular except for the members of a jointly selected population. A
    joint probability is evidence for one set and is never multiplied by its cardinality."""
    bindings: tuple[tuple[str, float], ...] = ()
    excluded: tuple[str, ...] = ()

    @classmethod
    def from_fields(cls, options, fields):
        from engine.named.names import NONE
        required, excluded = [], []
        for slot, mapping in sorted(options.items()):
            votes = fields.get(slot, {})
            if votes.get(NONE, 0) > .5:
                excluded.append(slot)
                continue
            for key, name in sorted(mapping.items()):
                if not isinstance(name, str) or slot_of(name) != slot or key == NONE:
                    continue
                probability = votes.get(key, 0)
                if probability > .5:
                    rival = max((value for other, value in votes.items() if other != key), default=0.0)
                    required.append((name, min(1.0, probability - rival)))
                    break
        return cls(tuple(required), tuple(excluded))

    def members(self, slot):
        return tuple(name for name, _ in self.bindings if slot_of(name) == slot)

    def role(self, slot):
        names = self.members(slot)
        return names[0].partition(":")[2] if len(names) == 1 else None

    def bind(self, slot, names, margin):
        """Refine a slot from an existing, more specific closed question."""
        if not names or margin <= 0 or any(slot_of(name) != slot for name in names):
            return self
        other = tuple(item for item in self.bindings if slot_of(item[0]) != slot)
        return QuestionIntent(other + tuple((name, min(1., margin)) for name in sorted(set(names))),
                              tuple(key for key in self.excluded if key != slot))

    def record(self):
        return {"required": dict(self.bindings), "excluded": list(self.excluded)}


@dataclass(frozen=True, slots=True)
class Reading:
    """A question read as scores on named coordinates."""
    scores: Mapping[str, float]
    no_comparison: bool = False  # the reading explicitly rejects a comparison, as distinct from an unasked field

    intent: QuestionIntent = field(default_factory=QuestionIntent)
    # Facts used by physical binding. An interval is expressed in source order,
    # and a threshold in base units, before applying a particular header's scale.
    windows: tuple[tuple[str, tuple[int, ...]], ...] = ()
    base_threshold: float | None = None
    aliases: frozenset[tuple[str, str]] = frozenset()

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


def score_program(program: Program, reading: Reading, catalog, weights: Weights = DEFAULT_WEIGHTS, *,
                  evidence: tuple[str, ...] | None = None) -> ScoredProgram:
    """A program's score and its named contributions. A bound interval reads one comparison and boundary,
    not one independent named-value judgment per label generated by that boundary."""
    names = evidence if evidence is not None else coordinates(program, catalog.column_kind)
    terms = tuple(Contribution(name, slot_of(name), reading.score(name), weights.of(slot_of(name))) for name in names)
    return ScoredProgram(program, weights.bias + sum(term.value for term in terms), terms, weights.bias)
