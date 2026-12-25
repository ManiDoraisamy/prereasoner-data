"""Fit the mark formula (engine/program/mark.py) on the decisions the dev references keep, and score it out of fold
through the engine's own serving rule.

A question's record (regress/sets/dev_decisions/reference: fresh dev, messy, DataBench dev, the WikiTableQuestions
sample) keeps every list the choice was asked on (regress/run_dev_decisions.py decided_rows: the stock list, the late
list, the kinds list) with that list's decision: the facts the mark read of it, each by its name, exactly as serving
computed them (engine/program/mark.py mark_features), whether its pick is right, and how the pick stands beside the
lists before it. Each such decision is one row: the stock list's always, a later list's where its pick is another
program than the stock list's (the only later decisions that are ever served). Nothing is rebuilt here from recorded
calls: until 2026-12-25 the fit recomputed the features from the calls and the saved probabilities, which differed from
serving's on every question the group call weighs (46 on 2026-12-17) and could not tell which list had served.

The formula is scikit-learn's L2 logistic regression (C below), scored out of fold, ten folds by workbook, so no answer
is marked by a formula that saw its own workbook. What is served is then read through the engine's own rules: an
answer's kind under trial cuts (engine/program/closed.py marked_kind) and the list that serves
(engine/program/answer.py serving), so a later list's answer is weighed exactly where serving would give it. The three
cuts hold the references' count of each mark (as many very likely wrong, likely wrong and very likely correct answers
as the references carry), so the formula moves which answers carry each mark, not how many: no more answers are sent
to their retry. The written formula is fitted on every row.

The report: the references' marks as they stand, the formula out of fold, and beside it the formula in place refitted
on the same rows and folds over its own features (the bar a candidate is promoted against: training/marks/promote.py);
each mark's answers and how many are right for every list that serves and every form (engine/program/language.py
form_of), so a level is seen to mean the same on each; the AUC of the stock list's decisions by the mass alone and by
the formula.

The rows do not depend on the formula that marked the references: a decision's facts, its pick and its grade are the
same under any cuts. So a formula fitted on a replay's records is the formula of the references that replay keeps,
and ``fitted_on`` names them by set (regress/run_dev_decisions.py decisions_hash): a keep that adds unmarked answers
is refused until the formula in place was fitted on its records, so the mark is refitted in the change that adds the
answers and not after it.

Every fact is a log odds but the one yes or no of the lists (engine/program/mark.py ``overrules``), which is fitted
at SCALE of its unit: the penalty that shrinks sixty facts toward nothing would else leave a fact that holds on some
forty decisions unsaid. At 3, 5 and 10 the later lists' marks come out alike (2026-12-25); the weight is written in the
fact's own unit.

A formula belongs to one Decisions model: another model spreads its probabilities otherwise (Decision 1's formula on
Decision 2's probabilities marked 252 of dev's answers very likely wrong where it marks 109 on its own). The candidate
names the model this checkout asks (engine/config.py DECISIONS_MODEL), whose recorded calls the references must hold
(the dev replay's parity holds them to it), and engine/program/mark.py loads a formula under no other model. Moving to
another model, its records are fitted before they are any reference (--reference: a replay's records made on that
model), and their marks, given by the formula in place on the wrong scale, are no count to hold: the cuts hold the count
of each mark of the references in place (--hold), so as many answers are retried at once and as many warned as before
the move.

usage: python -m training.marks.fit [--out training/marks/data/experiments/<id>/mark.json] [--reference RECORDS --hold REFERENCES]
       RECORDS: the references' folder (default) or a replay's results folder (regress/results/dev_decisions/<tag>)"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold

from engine import config
from engine.program.answer import STOCK, Decided, serving
from engine.program.closed import ANSWERED, ERRED, AnswerChoice, marked_kind
from engine.program.mark import FEATURES, MARK, MarkFormula
from regress.eval_sets import databench, fresh_dev, wtq_dev_sample
from regress.messy_cases import cases
from regress.run_dev_decisions import decisions_hash, pick_right

DATA = Path(__file__).resolve().parent / "data"
REFERENCE = Path(__file__).resolve().parents[2] / "regress" / "sets" / "dev_decisions" / "reference"
SETS = ("freshdev", "messy", "databench", "wtq")
LEVELS = ("very_likely_wrong", "likely_wrong", "likely_correct", "very_likely_correct")
C = 0.05
FOLDS = 10
SCALE = {"overrules": 5.0}     # the unit a yes-or-no fact is fitted at, beside the log odds


def workbooks() -> dict[str, str]:
    """Each reference id's workbook: the folds keep a workbook's questions together."""
    out = {item.id: item.book for item in (*fresh_dev(), *databench("dev"), *wtq_dev_sample())}
    out.update({f"messy{at}": case.workbook for at, case in enumerate(cases())})
    return out


def records(reference: Path, name: str) -> list[dict]:
    """A set's records in ``reference``: the references' archive, or a replay's plain file."""
    packed, plain = reference / f"{name}.jsonl.gz", reference / f"{name}.jsonl"
    if packed.exists():
        with gzip.open(packed, "rt", encoding="utf-8") as source:
            return [json.loads(line) for line in source if line.strip()]
    return [json.loads(line) for line in plain.read_text(encoding="utf-8").splitlines() if line.strip()]


def questions(reference: Path = REFERENCE) -> list[dict]:
    """Every answered question of ``reference`` with the decisions its record keeps: its id, set, workbook, the mark it
    carries (level), the list that served it and whether that answer is right, and ``decisions``, each list asked in
    order. A record that keeps no decision was made before 2026-12-25: it is replayed before it is fitted on."""
    books, out = workbooks(), []
    for name in SETS:
        for row in records(reference, name):
            if not row or row.get("pick") is None:     # nothing listed, a miss, an error: no answer to mark
                continue
            if not row.get("decided"):
                raise SystemExit(f"{row['id']}: its record keeps no decision (made before 2026-12-25): replay the set "
                                 "(python -m regress.run_dev_decisions) and fit on that replay's records (--reference)")
            out.append({"id": row["id"], "set": name, "book": f"{name}:{books.get(row['id'], row['id'])}", "level": row["level"],
                        "list": row["list"], "right": pick_right(row), "decisions": row["decided"]})
    return out


def served_counts(reference: Path) -> Counter:
    """How many answers of ``reference``'s records carry each mark, by its place in LEVELS (a question that listed
    nothing has no mark to count)."""
    return Counter(LEVELS.index(row["level"]) for name in SETS for row in records(reference, name) if row and row.get("pick") is not None)


def features_of(decision: dict, names=FEATURES) -> list[float]:
    """A decision's facts in the order of ``names``, each at the unit it is fitted at (SCALE)."""
    try:
        return [decision["facts"][name] * SCALE.get(name, 1.0) for name in names]
    except KeyError as missing:
        raise SystemExit(f"a record's decision holds no fact {missing}: its records were made under other features than "
                         "engine/program/mark.py FEATURES; replay them on this engine first") from None


def served(asked: list[dict], marks: dict, cuts) -> list[tuple]:
    """What each question is served under ``marks`` ({(question, decision): probability}) and ``cuts`` (erred, flag,
    sure): (its mark's place in LEVELS, whether the answer is right, the list that serves, its form), each decision's
    kind by closed.marked_kind and the list by answer.serving, the engine's own rules. A list that picked nothing has
    no mark and decides nothing."""
    out = []
    for at, question in enumerate(asked):
        decided = []
        for place, held in enumerate(question["decisions"]):
            mark = marks.get((at, place))
            kind = ERRED if mark is None else marked_kind(cuts, mark, held["alike"])
            decided.append(Decided(held["list"], AnswerChoice(kind, None if mark is None else 0, None, None, 0.0, mark=mark),
                                   (), (), (), (), None, held["differs"], held["fresh"], held["another"]))
        chosen = serving(decided)
        mark, kind, held = decided[chosen].choice.mark, decided[chosen].choice.kind, question["decisions"][chosen]
        level = 0 if kind == ERRED else 1 if kind != ANSWERED else 3 if mark >= cuts.sure else 2
        out.append((level, bool(held["right"]), held["list"], held["form"]))
    return out


def cuts_holding(asked: list[dict], marks: dict, counts: Counter) -> SimpleNamespace:
    """The cuts under which as many answers are served with each mark as ``counts`` gives (by the mark's place in
    LEVELS). ``flag`` first: the answers served warned or retried grow as it rises, each trial read through the serving
    rule, since the cut decides which list serves; then ``erred`` among the answers not answered at that flag, and
    ``sure`` among those answered."""
    values = sorted(set(marks.values()))
    trials = [(a + b) / 2 for a, b in zip(values, values[1:])]
    want = counts[0] + counts[1]

    def unanswered(flag: float) -> int:
        return sum(level <= 1 for level, *_rest in served(asked, marks, SimpleNamespace(erred=0.0, flag=flag, sure=2.0)))

    low, high, best = 0, len(trials) - 1, None
    while low <= high:
        middle = (low + high) // 2
        found = unanswered(trials[middle])
        if best is None or abs(found - want) < abs(best[1] - want):
            best = (trials[middle], found)
        if found < want:
            low = middle + 1
        else:
            high = middle - 1
    flag = best[0]
    at_flag = SimpleNamespace(erred=0.0, flag=flag, sure=2.0)
    given: list[tuple[float, bool]] = []     # each served answer's mark, and whether it is answered at this flag
    for at, question in enumerate(asked):
        decided = [Decided(held["list"], AnswerChoice(ERRED if (at, place) not in marks else marked_kind(at_flag, marks[(at, place)], held["alike"]),
                                                      0 if (at, place) in marks else None, None, None, 0.0, mark=marks.get((at, place))),
                           (), (), (), (), None, held["differs"], held["fresh"], held["another"]) for place, held in enumerate(question["decisions"])]
        choice = decided[serving(decided)].choice
        if choice.mark is not None:
            given.append((choice.mark, choice.kind == ANSWERED))
    held_back = sorted(mark for mark, answered in given if not answered)
    answered = sorted(mark for mark, answered in given if answered)
    # every answer held back is retried where the count asks as many (the cut is the flag itself), none where it asks none
    erred = (held_back[counts[0] - 1] + held_back[counts[0]]) / 2 if 0 < counts[0] < len(held_back) else flag if counts[0] > 0 else EDGE_CUT
    top = len(answered) - counts[3]
    sure = (answered[top - 1] + answered[top]) / 2 if 0 < top < len(answered) else flag if counts[3] > 0 else 1.0 - EDGE_CUT
    return SimpleNamespace(erred=min(erred, flag), flag=flag, sure=max(sure, flag))


EDGE_CUT = 1e-9     # a cut no answer falls under, or over, where a mark is to be given to none


def tally(name: str, answers: list[tuple]) -> dict:
    """A way of marking as counts: the answers retried at once and the right ones among them, the wrong ones served
    with no warning, the right ones warned, the wrong ones served very likely correct."""
    level = np.array([answer[0] for answer in answers])
    right = np.array([answer[1] for answer in answers])
    out = {"retried": int((level == 0).sum()), "right_retried": int(((level == 0) & right).sum()),
           "unwarned_wrong": int(((level >= 2) & ~right).sum()), "right_warned": int(((level <= 1) & right).sum()),
           "wrong_very_likely_correct": int(((level == 3) & ~right).sum())}
    print(f"{name}: {out}")
    return out


def by(answers: list[tuple], at: int) -> dict:
    """{a list or a form (the field at ``at``): {mark: [right, answers]}} of ``answers``: what each mark means there."""
    out: dict = {}
    for answer in answers:
        cell = out.setdefault(str(answer[at]), {level: [0, 0] for level in LEVELS})[LEVELS[answer[0]]]
        cell[0] += int(answer[1])
        cell[1] += 1
    return dict(sorted(out.items(), key=lambda held: -sum(cell[1] for cell in held[1].values())))


def show(title: str, table: dict) -> None:
    print(f"  {title}")
    for name, cells in table.items():
        wrong = sum(cells[level][1] - cells[level][0] for level in LEVELS[2:])
        given = sum(cells[level][1] for level in LEVELS[2:])
        print(f"    {name:12s} " + "  ".join(f"{level.replace('_', ' ')} {cells[level][0]} of {cells[level][1]}" for level in LEVELS)
              + f"  |  unwarned wrong {wrong} of {given}")


def later_lists(name: str, marks: np.ndarray, right: np.ndarray, later: np.ndarray) -> dict:
    """How the marks of the later lists' decisions (those of another program than the stock pick: the ones ever
    served) stand beside what those decisions are: their number, their mean mark and the share right, the same of
    those marked 0.7 and over, and their log loss. A mark means on a later list what it means on the stock list where
    the mean mark is the share right."""
    high = later & (marks >= 0.7)
    clipped = np.clip(marks, 1e-6, 1 - 1e-6)
    loss = -(right * np.log(clipped) + (~right) * np.log(1 - clipped))
    out = {"decisions": int(later.sum()), "mean_mark": round(float(marks[later].mean()), 4), "right": round(float(right[later].mean()), 4),
           "marked_0.7_and_over": {"decisions": int(high.sum()), "mean_mark": round(float(marks[high].mean()), 4) if high.any() else None,
                                   "right": round(float(right[high].mean()), 4) if high.any() else None},
           "log_loss": round(float(loss[later].mean()), 4)}
    print(f"later lists, {name}: {out}")
    return out


def flags(asked: list[dict], marks: dict, cuts) -> list[dict]:
    """What the answers served unmarked come to at other cuts of "likely correct" than the one that holds the
    references' counts, out of fold: for each trial cut, the answers given unmarked, the wrong ones among them and the
    right ones warned. The cut is the owner's to move; the fit holds the counts."""
    out = []
    for flag in (cuts.flag, 0.8, 0.85, 0.9, 0.95):
        given = served(asked, marks, SimpleNamespace(erred=min(cuts.erred, flag), flag=flag, sure=max(cuts.sure, flag)))
        level = np.array([answer[0] for answer in given])
        right = np.array([answer[1] for answer in given])
        out.append({"flag": round(float(flag), 4), "unmarked": int((level >= 2).sum()), "unwarned_wrong": int(((level >= 2) & ~right).sum()),
                    "right_warned": int(((level <= 1) & right).sum())})
        print(f"  likely correct from {flag:.3f}: {out[-1]}")
    return out


def out_of_fold(asked: list[dict], names) -> tuple[dict, np.ndarray, np.ndarray, np.ndarray, list]:
    """({(question, decision): the probability a formula over ``names`` gives it, fitted without its workbook}, and the
    rows it was scored on: X, right, fitted on (the stock list's decision, a later list's of another program), keys)."""
    keys = [(at, place) for at, question in enumerate(asked) for place, held in enumerate(question["decisions"]) if held["facts"] is not None]
    held = [asked[at]["decisions"][place] for at, place in keys]
    X = np.array([features_of(decision, names) for decision in held])
    y = np.array([bool(decision["right"]) for decision in held])
    fitted_on = np.array([decision["list"] == STOCK or decision["differs"] for decision in held])
    groups = np.array([asked[at]["book"] for at, _place in keys])
    oof = np.zeros(len(y))
    for fitted, scored in GroupKFold(n_splits=FOLDS).split(X, y, groups):
        fitted = fitted[fitted_on[fitted]]
        oof[scored] = LogisticRegression(C=C, max_iter=10000).fit(X[fitted], y[fitted]).predict_proba(X[scored])[:, 1]
    return {key: float(p) for key, p in zip(keys, oof)}, X, y, fitted_on, keys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DATA / "mark.json")
    parser.add_argument("--reference", type=Path, default=REFERENCE, help="the records fitted on (default the committed references)")
    parser.add_argument("--hold", type=Path, help="the references whose count of each mark the cuts hold (default the records fitted on): "
                        "for records made on another Decisions model than the references in place")
    args = parser.parse_args()
    asked = questions(args.reference)
    counts = served_counts(args.hold or args.reference)
    marks, X, y, fitted_on, keys = out_of_fold(asked, FEATURES)
    cuts = cuts_holding(asked, marks, counts)
    print(f"{len(asked)} answers, {sum(question['right'] for question in asked)} right; {len(y)} decisions, {int(fitted_on.sum())} fitted on; "
          f"cuts {cuts.erred:.6f} {cuts.flag:.6f} {cuts.sure:.6f}")
    as_served = [(LEVELS.index(question["level"]), question["right"], question["list"],
                  next((held["form"] for held in question["decisions"] if held["list"] == question["list"]), None)) for question in asked]
    formula = served(asked, marks, cuts)
    held = {"served": tally("the references' marks", as_served), "formula": tally("formula, out of fold", formula),
            "lists": by(formula, 2), "forms": by(formula, 3), "served_lists": by(as_served, 2)}
    show("the references' marks, by the list that served", held["served_lists"])
    show("formula, out of fold, by the list that serves", held["lists"])
    show("formula, out of fold, by form", held["forms"])
    promoted = json.loads(MARK.read_text(encoding="utf-8")) if MARK.exists() else None
    if promoted is not None and all(name in asked[0]["decisions"][0]["facts"] for name in promoted["features"]):
        # the bar: the formula in place, refitted on these very rows and folds over its own features
        theirs, *_rest = out_of_fold(asked, tuple(promoted["features"]))
        refit = served(asked, theirs, cuts_holding(asked, theirs, counts))
        held["promoted features refitted"] = tally("the promoted formula's features refitted, out of fold", refit)
        show("the promoted formula's features refitted, by the list that serves", by(refit, 2))
    stock = np.array([asked[at]["decisions"][place]["list"] == STOCK for at, place in keys])
    mass = X[:, FEATURES.index("mass")]
    oof = np.array([marks[key] for key in keys])
    held["later lists"] = later_lists("formula", oof, y, fitted_on & ~stock)
    if "promoted features refitted" in held:
        held["later lists, promoted features refitted"] = later_lists("the promoted formula's features refitted", np.array([theirs[key] for key in keys]), y, fitted_on & ~stock)
    held["flag"] = flags(asked, marks, cuts)
    held["auc"] = {"mass": round(float(roc_auc_score(y[stock], mass[stock])), 4), "formula": round(float(roc_auc_score(y[stock], oof[stock])), 4)}
    held["sets"] = {}
    for name in SETS:
        at = stock & np.array([asked[question]["set"] == name for question, _place in keys])
        held["sets"][name] = {"answers": int(at.sum()), "auc_mass": round(float(roc_auc_score(y[at], mass[at])), 4),
                              "auc_formula": round(float(roc_auc_score(y[at], oof[at])), 4)}
    print(json.dumps(held["auc"]), json.dumps(held["sets"]))
    final = LogisticRegression(C=C, max_iter=10000).fit(X[fitted_on], y[fitted_on])
    candidate = {"model": config.DECISIONS_MODEL, "features": list(FEATURES),
                 "weights": [round(float(w) * SCALE.get(name, 1.0), 8) for w, name in zip(final.coef_[0], FEATURES)],     # in each fact's own unit
                 "bias": round(float(final.intercept_[0]), 8),
                 "cuts": {"erred": round(cuts.erred, 8), "flag": round(cuts.flag, 8), "sure": round(cuts.sure, 8)},
                 "provenance": {"fit": "training/marks/fit.py", "C": C, "folds": FOLDS, "answers": len(asked), "decisions": len(y),
                                "fitted_decisions": int(fitted_on.sum()), "right": sum(question["right"] for question in asked), "sets": list(SETS),
                                "fitted_on": {name: decisions_hash(records(args.reference, name)) for name in SETS},
                                "marks_held": {level: counts[at] for at, level in enumerate(LEVELS)}, "held_out": held}}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(candidate, indent=1) + "\n", encoding="utf-8", newline="\n")
    loaded = MarkFormula.load(args.out)
    check = np.array([loaded.probability({name: value / SCALE.get(name, 1.0) for name, value in zip(FEATURES, row)}) for row in X])
    assert np.allclose(check, final.predict_proba(X)[:, 1], atol=1e-6), "engine/program/mark.py reads the formula otherwise than scikit-learn"
    # what the written formula serves on the very rows it was fitted on (in sample: what a replay of these records
    # under it shows, each answer through the serving rule; the out-of-fold scores above are the ones to judge it by)
    written = served(asked, {key: float(p) for key, p in zip(keys, check)}, loaded)
    candidate["provenance"]["in_sample"] = {"formula": tally("the written formula on its own rows (in sample)", written), "lists": by(written, 2)}
    show("the written formula on its own rows, by the list that serves", candidate["provenance"]["in_sample"]["lists"])
    candidate["provenance"]["in_sample"]["answers"] = [[question["id"], LEVELS[answer[0]], answer[2]] for question, answer in zip(asked, written)]
    args.out.write_text(json.dumps(candidate, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()
