"""A question's reading as the program path carries it: the decoder's Reading (coordinate -> score), the closed heads'
probabilities, and how far the reading reaches each table (engine/program/decoder.py table_reach).

The stock reading makes one (engine/program/stock.py), the Decisions API's answers are fused into it
(engine/program/closed.py fused_reading), and the candidate order reads it (chooser.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from engine.program.names import SLOT_ANSWER_TYPE, SLOT_FORM, coarse_type
from engine.program.scoring import Reading


@dataclass(slots=True)
class QuestionRead:
    """A question and its closed heads: head -> class -> probability."""
    question: str
    closed: dict[str, dict[str, float]]


@dataclass(slots=True)
class NamedReading:
    """The decoder's Reading and the question's closed heads."""
    read: QuestionRead
    reading: Reading
    reach: dict[str, float] = field(default_factory=dict)

    @property
    def expected(self) -> str:
        """The answer type a program can state, which the head's classes add up to."""
        totals: dict[str, float] = {}
        for name, p in self.read.closed[SLOT_ANSWER_TYPE].items():
            totals[coarse_type(name)] = totals.get(coarse_type(name), 0.0) + p
        return max(sorted(totals), key=lambda name: totals[name])

    def form_prior(self, form: str) -> float:
        return float(np.log(max(self.read.closed[SLOT_FORM].get(form, 0.0), 1e-6)))


__all__ = ["NamedReading", "QuestionRead"]
