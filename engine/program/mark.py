"""An answer's mark: one fitted logistic formula over the engine's own facts, read at once and from the engine alone.

The facts are the Decisions API's probabilities the path already holds when it chooses: the reading call's, per slot
(how firmly it read the measure, the filter, the value, the form ...: the likeliest option's probability and none's),
and the choice call's (its likeliest reading, the next one, none, how spread it is, the chosen answer's mass, summed
over the readings returning it, and the next answer's), and one fact of the lists: that a later list's pick overrules the
stock list's pick (``overrules``: a pick of the late or the kinds list, engine/program/answer.py, that gives another
answer than the stock list's pick, or where the stock list picked none). A later list is asked after the stock list
and served where the stock choice did not decide, so its pick is a second look at the question; one that disagrees
with the first is right less often than its own probabilities say: on dev's 1,342 answers (2026-12-25) the 22 such picks
the choice decided were right 14 times where their marks said 20, and those that give the stock pick's answer 46 of 49;
with the fact read, out of fold, the later lists' marks say what their answers do (their decisions at 0.7 and over:
0.933 against 91.4% right, where 0.936 against 83.6% without it). On Gemini Decision 2's probabilities the mass alone ranks right
above wrong answers with an AUC of 0.927 on the dev sets' 1,338 answers; the formula, out of fold by workbook, 0.932 (on
Decision 1's, the mark's model until 2026-12-13, 0.858 and 0.894 on 1,341). No other model is asked about the answer,
and nothing waits for one (owner, 2026-11-27).

The formula and its three cuts live in engine/data/mark.json, fitted by training/marks/fit.py on the decisions the dev
references keep (each list asked, with the facts read here: a fit reads what serving read and rebuilds none of it) and
installed only by training/marks/promote.py. It names the facts it reads, among FEATURES: one fitted before a fact was
read here names it not and reads it not; one naming a fact this engine does not compute is refused. It names the Decisions model whose probabilities it was
fitted on (``model``): another model spreads its own otherwise (Decision 1's formula marked 252 of Decision 2's dev
answers very likely wrong where it marks 109 on its own), so MarkFormula.load refuses a formula under any other model
than the engine asks (engine/config.py DECISIONS_MODEL), and the server loads it before its models (engine/server.py):
an instance whose formula and model differ never serves. Each feature is a log odds clipped to EDGE, with a
flag for a slot the reading did not ask; the choice's spread is its entropy in nats. The cuts split the fitted
probability into the four marks: below ``erred`` very likely wrong (owed its retry at once), below ``flag`` likely
wrong, below ``sure`` likely correct, else very likely correct."""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from engine import config
from engine.named.names import NONE

MARK = config.DATA_DIR / "mark.json"
EDGE = 1e-6
# The reading call's slots whose likeliest option and none the formula reads (engine/program/closed.py READ_FIELDS).
READING_SLOTS = ("form", "aggregate", "answer_type", "direction", "table", "measure", "key", "shown", "filter", "value",
                 "line", "section", "quantifier", "comparison", "blank", "calc_op", "entity")
CHOICE_FACTS = ("choice_top", "choice_second", "choice_none", "choice_spread", "mass", "runner_up")
LIST_FACTS = ("overrules",)     # 1 where a later list's pick gives another answer than the stock list's pick, else 0
FEATURES = tuple(name for slot in READING_SLOTS for name in (f"{slot}_likeliest", f"{slot}_none", f"{slot}_unasked")) + CHOICE_FACTS + LIST_FACTS


def _odds(p: float) -> float:
    p = min(max(float(p), EDGE), 1.0 - EDGE)
    return math.log(p / (1.0 - p))


def mark_features(reading: Mapping[str, Mapping[str, float]] | None, choice: Mapping[str, float] | None, mass: float,
                  runner_up: float = 0.0, overrules: bool = False) -> dict[str, float]:
    """FEATURES of one answer: ``reading`` the reading call's fields (slot -> option -> probability), ``choice`` the
    choice call's probabilities over the listed readings and none, ``mass`` the chosen answer's summed probability,
    ``runner_up`` the next answer's (0 when no other answer was listed) and ``overrules``, that it is a later list's
    pick giving another answer than the stock list's pick."""
    out: dict[str, float] = {}
    reading = reading or {}
    for slot in READING_SLOTS:
        p = reading.get(slot)
        if p:
            out[f"{slot}_likeliest"] = _odds(max(p.values()))
            out[f"{slot}_none"] = _odds(p.get(NONE, 0.0))
            out[f"{slot}_unasked"] = 0.0
        else:
            out[f"{slot}_likeliest"] = out[f"{slot}_none"] = 0.0
            out[f"{slot}_unasked"] = 1.0
    values = sorted((choice or {}).values(), reverse=True)
    out["choice_top"] = _odds(values[0] if values else 0.0)
    out["choice_second"] = _odds(values[1] if len(values) > 1 else 0.0)
    out["choice_none"] = _odds((choice or {}).get(NONE, 0.0))
    out["choice_spread"] = -sum(v * math.log(v) for v in values if v > 0)
    out["mass"] = _odds(mass)
    out["runner_up"] = _odds(runner_up)
    out["overrules"] = 1.0 if overrules else 0.0
    return out


@dataclass(frozen=True)
class MarkFormula:
    """The fitted formula (engine/data/mark.json): a weight per fact it reads (``features``, among FEATURES), a bias,
    and the three cuts on its probability."""
    weights: tuple[float, ...]
    bias: float
    erred: float
    flag: float
    sure: float
    features: tuple[str, ...] = FEATURES

    @classmethod
    def load(cls, path: Path = MARK) -> "MarkFormula":
        held = json.loads(path.read_text(encoding="utf-8"))
        names = tuple(held["features"])
        unknown = [name for name in names if name not in FEATURES]
        if unknown or len(set(names)) != len(names) or len(held["weights"]) != len(names):
            raise ValueError(f"{path.name} was fitted on facts engine/program/mark.py FEATURES does not hold, or holds no "
                             f"weight for each of its own: {', '.join(unknown) or 'its weights and its facts differ in number'}")
        if held.get("model") != config.DECISIONS_MODEL:
            raise ValueError(f"{path.name} was fitted on the probabilities of {held.get('model') or 'no named model'}, "
                             f"and this engine asks {config.DECISIONS_MODEL}")
        cuts = held["cuts"]
        formula = cls(tuple(float(w) for w in held["weights"]), float(held["bias"]), float(cuts["erred"]), float(cuts["flag"]), float(cuts["sure"]), names)
        if not 0.0 < formula.erred <= formula.flag <= formula.sure < 1.0:
            raise ValueError(f"{path.name}'s cuts are not ordered inside (0, 1)")
        return formula

    def probability(self, features: Mapping[str, float]) -> float:
        z = self.bias + sum(w * features[name] for w, name in zip(self.weights, self.features))
        return 1.0 / (1.0 + math.exp(-z)) if z > -700 else 0.0


_FORMULA: MarkFormula | None = None
_LOCK = threading.Lock()


def mark_formula() -> MarkFormula:
    """The process's one mark formula, loaded on first use."""
    global _FORMULA
    with _LOCK:
        if _FORMULA is None:
            _FORMULA = MarkFormula.load()
        return _FORMULA


__all__ = ["FEATURES", "MARK", "MarkFormula", "READING_SLOTS", "mark_features", "mark_formula"]
