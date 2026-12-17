"""Fit the mark formula (engine/program/mark.py) on the dev references' answers and score it out of fold.

Each answer of the dev replay's committed references (regress/sets/dev_decisions/reference: fresh dev, messy,
DataBench dev, the WikiTableQuestions sample) is one row: its features (engine/program/mark.py mark_features, the very
function serving calls) from its recorded calls (regress/eval_sets.py CallStore by the reference's body hashes: the
reading call's fields and the choice's probabilities), labelled by whether the answer served is right: the first
listing of the answer the choice gives the most mass, as engine/program/closed.py choose_answer serves it, and that
listing's grade. A question that listed nothing has no answer to mark and is left out.

The formula is scikit-learn's L2 logistic regression (C below). It is scored out of fold, ten folds by workbook, so no
answer is marked by a formula that saw its own workbook; the three cuts are set on those out-of-fold probabilities to
hold the references' served count of each mark (as many very likely wrong, likely wrong and very likely correct answers
as the choice's mass gave them), so the formula moves which answers carry each mark, not how many. The written formula
is fitted on every row. The report: each set's AUC for the mass alone and the formula, and for each mark the answers
moved, right ones sent to retry, wrong ones served with no warning and right ones warned.

A formula belongs to one Decisions model: another model spreads its probabilities otherwise (Decision 1's formula on
Decision 2's probabilities marked 252 of dev's answers very likely wrong where it marks 109 on its own). The candidate
names the model this checkout asks (engine/config.py DECISIONS_MODEL), whose recorded calls the references must hold (the
dev replay's parity holds them to it), and engine/program/mark.py loads a formula under no other model. Moving to another
model, its records are fitted before they are any reference (--reference: a replay's records made on that model), and
their marks, given by the formula in place on the wrong scale, are no count to hold: the cuts hold the count of each mark
of the references in place (--hold), so as many answers are retried at once and as many warned as before the move.

usage: python -m training.marks.fit [--out training/marks/data/mark.json] [--reference RECORDS --hold REFERENCES]"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold

from engine import config
from engine.program.mark import FEATURES, MarkFormula, mark_features
from regress.eval_sets import CallStore, databench, fresh_dev, wtq_dev_sample
from regress.run_dev_decisions import pick_right
from regress.messy_cases import cases

DATA = Path(__file__).resolve().parent / "data"
REFERENCE = Path(__file__).resolve().parents[2] / "regress" / "sets" / "dev_decisions" / "reference"
SETS = ("freshdev", "messy", "databench", "wtq")
LEVELS = ("very_likely_wrong", "likely_wrong", "likely_correct", "very_likely_correct")
C = 0.05
FOLDS = 10


def workbooks() -> dict[str, str]:
    """Each reference id's workbook: the folds keep a workbook's questions together."""
    out = {item.id: item.book for item in (*fresh_dev(), *databench("dev"), *wtq_dev_sample())}
    out.update({f"messy{at}": case.workbook for at, case in enumerate(cases())})
    return out


def served(row: dict) -> tuple[float, float, bool] | None:
    """(the served answer's mass, the next answer's, whether the served one is right), or None with no answer. The
    served answer is the engine's own pick, which the replay saves (regress/run_dev_decisions.py pick_right), never
    rebuilt here. Its masses are summed from the saved probabilities, the choice's own, before closed.choose_answer
    weighs each candidate by the reading it rests on: on a question with a group call serving's masses are the weighted
    ones, which the record does not hold (46 dev questions carry a weight below 1 on 2026-12-17)."""
    if row.get("pick") is None:
        return None
    p, answers = row.get("choose_p") or {}, row.get("listed_answer") or []
    mass: dict[str, float] = {}
    for key in sorted(key for key in p if key != "none"):
        mass[answers[int(key[1:])]] = mass.get(answers[int(key[1:])], 0.0) + p[key]
    mine = answers[row["pick"]]
    return mass.get(mine, 0.0), max((value for answer, value in mass.items() if answer != mine), default=0.0), pick_right(row)


def reading_fields(store: CallStore, row: dict) -> dict:
    """The reading call's fields among the question's recorded calls: the one call that asks the form slot (every
    reading asks it; the table slot only on a workbook of several tables)."""
    found = [answers for digest in row.get("calls") or () if isinstance(answers := (store.get(digest) or {}).get("answers"), dict) and "form" in answers]
    if len(found) != 1:
        raise ValueError(f"{row['id']}: {len(found)} recorded calls ask the form slot")
    return {slot: answer["probabilities"] for slot, answer in found[0].items()}


def served_counts(reference: Path) -> Counter:
    """How many answers of ``reference``'s records carry each mark, by its place in LEVELS."""
    counts: Counter = Counter()
    for name in SETS:
        with gzip.open(reference / f"{name}.jsonl.gz", "rt", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                if row and served(row) is not None:
                    counts[LEVELS.index(row["level"])] += 1
    return counts


def rows(reference: Path = REFERENCE) -> list[dict]:
    store, books, out = CallStore(), workbooks(), []
    for name in SETS:
        with gzip.open(reference / f"{name}.jsonl.gz", "rt", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                answer = served(row)
                if answer is None:
                    continue
                mass, runner_up, right = answer
                features = mark_features(reading_fields(store, row), row.get("choose_p"), mass, runner_up)
                out.append({"id": row["id"], "set": name, "book": f"{name}:{books.get(row['id'], row['id'])}", "level": row["level"],
                            "mass": mass, "right": right, "x": [features[f] for f in FEATURES]})
    return out


def marks(p: np.ndarray, cuts: tuple[float, float, float]) -> np.ndarray:
    return np.searchsorted(np.asarray(cuts), p, side="right")


def cuts_holding(p: np.ndarray, counts: Counter) -> tuple[float, float, float]:
    """The cuts on p that give the first mark counts[0] answers, the first two counts[0] + counts[1], the top counts[3]."""
    order = np.sort(p)
    below = lambda k: float((order[k - 1] + order[k]) / 2) if 0 < k < len(order) else float(order[0] if k <= 0 else order[-1])
    erred = below(counts[0])
    flag = below(counts[0] + counts[1])
    sure = below(len(order) - counts[3])
    return erred, flag, sure


def report(name: str, level: np.ndarray, right: np.ndarray) -> dict:
    wrong = ~right
    out = {"retried": int((level == 0).sum()), "right_retried": int(((level == 0) & right).sum()),
           "unwarned_wrong": int(((level >= 2) & wrong).sum()), "right_warned": int(((level <= 1) & right).sum()),
           "wrong_very_likely_correct": int(((level == 3) & wrong).sum())}
    print(f"{name}: {out}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DATA / "mark.json")
    parser.add_argument("--reference", type=Path, default=REFERENCE, help="the records fitted on (default the committed references)")
    parser.add_argument("--hold", type=Path, help="the references whose count of each mark the cuts hold (default the records fitted on): "
                        "for records made on another Decisions model than the references in place")
    args = parser.parse_args()
    data = rows(args.reference)
    X = np.array([row["x"] for row in data])
    y = np.array([row["right"] for row in data])
    groups = np.array([row["book"] for row in data])
    mass = np.array([row["mass"] for row in data])
    served_level = np.array([LEVELS.index(row["level"]) for row in data])
    oof = np.zeros(len(y))
    for fitted, scored in GroupKFold(n_splits=FOLDS).split(X, y, groups):
        oof[scored] = LogisticRegression(C=C, max_iter=10000).fit(X[fitted], y[fitted]).predict_proba(X[scored])[:, 1]
    counts = served_counts(args.hold or args.reference)
    cuts = cuts_holding(oof, counts)
    print(f"{len(y)} answers, {int(y.sum())} right; cuts {cuts}")
    held = {"served": report("served marks", served_level, y), "formula": report("formula, out of fold", marks(oof, cuts), y),
            "auc": {"mass": round(float(roc_auc_score(y, mass)), 4), "formula": round(float(roc_auc_score(y, oof)), 4)}, "sets": {}}
    for name in SETS:
        at = np.array([row["set"] == name for row in data])
        held["sets"][name] = {"answers": int(at.sum()), "auc_mass": round(float(roc_auc_score(y[at], mass[at])), 4),
                              "auc_formula": round(float(roc_auc_score(y[at], oof[at])), 4)}
    print(json.dumps(held["auc"]), json.dumps(held["sets"]))
    final = LogisticRegression(C=C, max_iter=10000).fit(X, y)
    candidate = {"model": config.DECISIONS_MODEL, "features": list(FEATURES), "weights": [round(float(w), 8) for w in final.coef_[0]],
                 "bias": round(float(final.intercept_[0]), 8),
                 "cuts": {"erred": round(cuts[0], 8), "flag": round(cuts[1], 8), "sure": round(cuts[2], 8)},
                 "provenance": {"fit": "training/marks/fit.py", "C": C, "folds": FOLDS, "answers": len(y), "right": int(y.sum()),
                                "sets": list(SETS), "marks_held": {level: counts[at] for at, level in enumerate(LEVELS)}, "held_out": held}}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(candidate, indent=1) + "\n", encoding="utf-8")
    formula = MarkFormula.load(args.out)
    check = np.array([formula.probability(dict(zip(FEATURES, row))) for row in X])
    assert np.allclose(check, final.predict_proba(X)[:, 1], atol=1e-6), "engine/program/mark.py reads the formula otherwise than scikit-learn"
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()
