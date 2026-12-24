"""The engine's prior candidate order: a linear score over named evidence among a question's verified candidates, its
contributions shown. No text is read here, only the evidence below by name.

logit = bias + sum over features of weight x evidence. The candidates are ordered by rounded logit, then by the
decoder's order (score_candidates); the Decisions API chooses among them (engine/program/closed.py choice_record).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping, Sequence

from engine.named.reader import NamedReading
from engine.program.catalog import Catalog
from engine.program.language import form_of, tables_of
from engine.program.names import (EV_ADDS_TWICE, EV_BARE_ZERO, EV_EMPTY, EV_FAILED, EV_FILTER_DID_NOTHING, EV_FRACTION_FOR_COUNT, EV_MANY_ROWS, EV_PRINTED_TIE, EV_REPEATED_LINES, EV_ROW_COUNT_FOR_AMOUNT, EV_ROW_DUMP, EV_SHAPE_AGREES, EV_TOO_LARGE_FOR_SHARE, EV_TYPE_AGREES, EV_WRONG_KIND, SLOT_CONDITIONS, SLOT_CONTAINS, SLOT_FILTER, SLOT_FORM, SLOT_LINE, SLOT_SECTION, SLOT_VALUE, slot_of)
from engine.program.scoring import read_names

if TYPE_CHECKING:
    from engine.program.verifier import Verified

_FLAGS = {EV_TYPE_AGREES: "type_agrees", EV_SHAPE_AGREES: "shape_agrees", EV_PRINTED_TIE: "printed_tie", EV_BARE_ZERO: "bare_zero", EV_EMPTY: "empty", EV_FAILED: "failed", EV_ROW_DUMP: "row_dump", EV_MANY_ROWS: "many_rows", EV_WRONG_KIND: "wrong_kind", EV_ROW_COUNT_FOR_AMOUNT: "row_count_for_amount", EV_FRACTION_FOR_COUNT: "fraction_for_count", EV_TOO_LARGE_FOR_SHARE: "too_large_for_share", EV_FILTER_DID_NOTHING: "filter_did_nothing", EV_REPEATED_LINES: "repeated_lines", EV_ADDS_TWICE: "adds_twice"}
FEATURES = ("shown_columns", "reach_gap", "parts_asked", "parts_unasked", *_FLAGS.values(), "form_prior", "decoder_score", "rank_inverse", "score_margin", "conditions")


@dataclass(frozen=True, slots=True)
class FeatureTerm:
    """One named term of a candidate's logit."""
    feature: str
    weight: float
    evidence: float

    @property
    def value(self) -> float:
        return self.weight * self.evidence


@dataclass(frozen=True)
class Chooser:
    """Weights by feature and a bias."""
    weights: Mapping[str, float]
    bias: float = 0.0

    def logit(self, features: Mapping[str, float]) -> tuple[float, tuple[FeatureTerm, ...]]:
        terms = tuple(FeatureTerm(name, float(self.weights.get(name, 0.0)), float(features.get(name, 0.0))) for name in FEATURES)
        return self.bias + sum(term.value for term in terms), tuple(term for term in terms if term.value)


# The signs the evidence should have, small: the engine's one candidate order.
PRIOR = Chooser({"parts_asked": 1.0, "parts_unasked": -1.0, "type_agrees": 1.0, "shape_agrees": 1.0, "printed_tie": 1.0, "bare_zero": -1.0, "empty": -3.0, "failed": -5.0, "adds_twice": -1.0, "wrong_kind": -2.0, "row_dump": -1.0, "many_rows": -1.0, "form_prior": 0.5, "decoder_score": 0.1, "rank_inverse": 0.5}, -1.0)


def features_of(verified: Verified, named: NamedReading, catalog: Catalog, *, rank: int, best_score: float) -> dict[str, float]:
    """The named evidence of one candidate, rounded so a comparison never turns on a float's last bits. Its parts are
    its coordinates as the reading scores them (scoring.read_names): a kind's coordinate the reading does not hold is
    no part of it, asked or unasked, so a candidate both lists hold stands in the stock list where it stood before the
    kinds call (a prose column's words slid two places down fresh dev's stock lists under a part the stock reading
    could never ask, 2026-12-23)."""
    program = verified.scored.program
    names = read_names(program, named.reading, catalog.column_kind)
    parts = [name for name in names if not name.startswith(f"{SLOT_FORM}:") and slot_of(name) != SLOT_CONDITIONS]
    asked = [name for name in parts if named.reading.score(name) > 0]
    features = {
        "shown_columns": float(max(len(getattr(program, "shown", ())) - 1, 0)),
        "reach_gap": max((named.reach.values()), default=0.0) - min((named.reach.get(table, 0.0) for table in tables_of(program)), default=0.0),
        "parts_asked": len(asked) / max(1, len(parts)),
        "parts_unasked": (len(parts) - len(asked)) / max(1, len(parts)),
        "form_prior": named.form_prior(form_of(program)),
        "decoder_score": verified.scored.score,
        "rank_inverse": 1.0 / (1.0 + rank),
        "score_margin": verified.scored.score - best_score,
        "conditions": float(len([name for name in names if slot_of(name) in (SLOT_FILTER, SLOT_VALUE, SLOT_CONTAINS, SLOT_LINE, SLOT_SECTION)])),
    }
    for item in verified.evidence:
        name = _FLAGS.get(item.name)
        if name is not None and item.holds:
            features[name] = 1.0
    return {name: round(float(value), 4) for name, value in features.items()}


@dataclass(frozen=True, slots=True)
class Candidate:
    """A verified program with its features and logit."""
    verified: Verified
    features: Mapping[str, float]
    logit: float
    terms: tuple[FeatureTerm, ...]
    rank: int

    @property
    def rows(self) -> tuple[tuple, ...]:
        return self.verified.result.rows if self.verified.result is not None else ()


def score_candidates(verified: Sequence[Verified], named: NamedReading, catalog: Catalog, chooser: Chooser) -> list[Candidate]:
    """Every candidate scored, best first: rounded logit, then the pool's order. Stable: no tie depends on anything but those two."""
    best = verified[0].scored.score if verified else 0.0
    out = []
    for rank, item in enumerate(verified):
        features = features_of(item, named, catalog, rank=rank, best_score=best)
        logit, kept = chooser.logit(features)
        out.append(Candidate(item, features, round(logit, 4), kept, rank))
    out.sort(key=lambda candidate: (-candidate.logit, candidate.rank))
    return out


__all__ = ["Candidate", "Chooser", "FEATURES", "FeatureTerm", "PRIOR", "features_of", "score_candidates"]
