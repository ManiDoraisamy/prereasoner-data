"""mark_fit_outside_dev.py --dev REPLAY [--tables] [--drop]: can the mark formula's facts rank answers from OUTSIDE dev
better when the formula is fitted on such answers?

The DataBench find set's marked answers (databench_find_marks.jsonl.gz: the run of commit a3815cf7 replayed from its
recorded calls, each mark with the 57 facts it read, marks_with_facts.py) beside dev's decisions as a dev replay
keeps them (--dev: the folder of a replay's records, regress/results/dev_decisions/TAG; the entry of 2026-12-26 used
this branch's replay at df1267b6). On the find set's answers:

  in place      the formula in place (fitted on dev)
  dev           the same facts refitted on the replay's dev decisions (training/marks/fit.py's regression)
  dev + find    fitted on dev and the find answers of the other workbooks (ten folds by workbook)
  find          fitted on the find answers of the other workbooks alone
  recalibrated  the formula in place, its log-odds rescaled on the find answers of the other workbooks (two numbers)

each with its AUC (a right answer's mark above a wrong one's), its log loss, and what the cuts in place would serve by
the mark's number alone. --tables grades by the tables (databench_find_keys.json: an answer whose key is not the
table's, or that is one of a tie's, is right); --drop leaves the questions that read two ways out besides.

A diagnosis, read once: it fits nothing into engine/data and promotes nothing (training/marks/promote.py is the one
writer of the formula)."""
import argparse
import gzip
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from engine.program.mark import FEATURES, MARK, MarkFormula
from training.marks import fit

REVIEW = Path(__file__).resolve().parent.parent


def regression(features, right):
    return LogisticRegression(C=fit.C, max_iter=10000).fit(features, right)


def logit(p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return np.log(p / (1 - p))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", type=Path, required=True, help="the folder of a dev replay's records, each keeping its decisions")
    parser.add_argument("--tables", action="store_true", help="grade by the tables: a wrong key's answer and a tie's are right")
    parser.add_argument("--drop", action="store_true", help="with --tables: leave the questions that read two ways out")
    args = parser.parse_args()
    formula = MarkFormula.load(MARK)
    _oof, X_dev, y_dev, fitted_on, _keys = fit.out_of_fold(fit.questions(args.dev), FEATURES)
    X_dev, y_dev = X_dev[fitted_on], y_dev[fitted_on]

    found = [json.loads(line) for line in gzip.decompress((REVIEW / "databench_find_marks.jsonl.gz").read_bytes()).decode("utf-8").splitlines()]
    if args.tables:
        classes = {answer["id"]: answer["class"] for answer in json.loads((REVIEW / "databench_find_keys.json").read_text(encoding="utf-8"))["answers"]}
        found = [row | {"right": row["right"] or classes.get(row["id"]) in ("key", "tie")} for row in found
                 if not (args.drop and classes.get(row["id"]) == "two readings")]
    X = np.array([[row["facts"][name] for name in FEATURES] for row in found])
    y = np.array([row["right"] for row in found])
    books = np.array([row["book"] for row in found])
    in_place = np.array([row["mark"] for row in found])
    again = np.array([formula.probability(row["facts"]) for row in found])
    print(f"{len(found)} marked answers of the find set on {len(set(books))} workbooks, {int(y.sum())} right, {int((~y).sum())} wrong; the formula in place gives "
          f"each recorded mark back within {float(np.abs(again - in_place).max()):.1e}; dev decisions fitted on: {len(y_dev)}")

    scores = {"in place": in_place, "dev": regression(X_dev, y_dev).predict_proba(X)[:, 1]}
    both, alone, scaled = np.zeros(len(y)), np.zeros(len(y)), np.zeros(len(y))
    for train, test in GroupKFold(n_splits=10).split(X, y, books):
        both[test] = regression(np.vstack([X_dev, X[train]]), np.concatenate([y_dev, y[train]])).predict_proba(X[test])[:, 1]
        alone[test] = regression(X[train], y[train]).predict_proba(X[test])[:, 1]
        scaled[test] = LogisticRegression(C=1e6, max_iter=10000).fit(logit(in_place[train]).reshape(-1, 1), y[train]).predict_proba(logit(in_place[test]).reshape(-1, 1))[:, 1]
    scores.update({"dev + find": both, "find": alone, "recalibrated": scaled})

    print(f"{'fitted on':14} {'AUC':>6} {'log loss':>9} | {'no warning':>10} {'wrong':>6} {'share':>6} | {'very likely correct':>19} {'wrong':>6} | {'right, warned or retried':>24}")
    for name, p in scores.items():
        open_, sure = p >= formula.flag, p >= formula.sure
        print(f"{name:14} {roc_auc_score(y, p):>6.3f} {log_loss(y, np.clip(p, 1e-9, 1 - 1e-9)):>9.3f} | {int(open_.sum()):>10} {int((open_ & ~y).sum()):>6} "
              f"{(open_ & ~y).sum() / max(1, open_.sum()):>6.1%} | {int(sure.sum()):>19} {int((sure & ~y).sum()):>6} | {int((~open_ & y).sum()):>24}")
    print(f"{'1 - none_p':14} {roc_auc_score(y, np.array([1.0 - float(row['none_p']) for row in found])):>6.3f}")

    rng = np.random.default_rng(0)
    gains = {name: [] for name in ("dev + find", "find")}
    for _ in range(4000):
        pick = rng.integers(0, len(y), len(y))
        if y[pick].all() or not y[pick].any():
            continue
        base = roc_auc_score(y[pick], in_place[pick])
        for name in gains:
            gains[name].append(roc_auc_score(y[pick], scores[name][pick]) - base)
    for name, held in gains.items():
        held = np.sort(held)
        print(f"AUC of '{name}' less the formula in place, answers resampled: median {np.median(held):+.3f}, 95% from {held[int(0.025 * len(held))]:+.3f} to {held[int(0.975 * len(held))]:+.3f}")

    print(f"where 'likely correct' begins, on these answers under the formula in place (the cut in place: {formula.flag:.3f}):")
    print(f"{'cut':>6} {'no warning':>10} {'wrong':>6} {'share':>6} {'right, warned or retried':>24}")
    for cut in (formula.flag, 0.75, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, formula.sure):
        open_ = in_place >= cut
        print(f"{cut:>6.3f} {int(open_.sum()):>10} {int((open_ & ~y).sum()):>6} {(open_ & ~y).sum() / max(1, open_.sum()):>6.1%} {int((~open_ & y).sum()):>24}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
