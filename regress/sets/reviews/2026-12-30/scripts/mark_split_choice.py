"""mark_split_choice.py [FINDRUN [REFERENCE]]: is an answer's mark too sure where the choice call is split between
readings, and does a list whose own choice says none of its readings fits contest an answer fairly
(spider/results/RESULTS.md, the entry of 2026-12-30 on the mark where the choice is split).

Reads the dev references (regress/sets/dev_decisions/reference, or the folder REFERENCE: another commit's references,
taken out of git, so that an engine's answers are read whatever the checkout's references are of) and the decisions a
kept run of the find sets holds (regress/run_public.py FIND; x40mfind by default). No model is asked and no engine
runs; it prints counts and losses, and nothing of a question, a key or an answer.

  1. As served: the references' answers marked very likely correct, by the probability of the choice's likeliest
     reading and by the answer's mass (the readings that return it, summed).
  2. Out of fold: the formula's own facts refitted without each decision's workbook (training/marks/fit.py's regression
     and folds), every decision the fit reads banded by the likeliest reading, the answer's mass and the next answer's.
  3. The decisions the mark reads as contested (another list's choice gives another answer), by whether every other
     list asked holds none at 0.9 or over, so that only lists sure of none contest it; and what the formula fitted on
     every row gives them with the contest counted and left out.
  4. Three facts that would tell such a contest apart, each fitted beside the facts in place, at 10, 5 and 20 folds.
  5. The same three over ten deals of the workbooks to ten folds, each against the facts in place on the same deal: in
     how many the log loss is lower, its mean difference with a 95% interval over workbooks drawn again, and the wrong
     decisions among as many given with no warning as the facts in place give."""
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import regress.run_dev_decisions as replay
from engine.program.mark import EDGE, FEATURES, MarkFormula
from training.marks import fit

SURE_OF_NONE = 0.9
SPLIT = 0.8     # a choice whose likeliest reading is under this is split
TOP = "very_likely_correct"
DEALS = 10     # the ways the workbooks are dealt to the folds in table 5
DRAWS = 2000     # how often the workbooks are drawn again for an interval


def share(odds: float) -> float:
    return 1.0 / (1.0 + math.exp(-odds))


def odds(p: float) -> float:
    p = min(max(p, EDGE), 1.0 - EDGE)
    return math.log(p / (1.0 - p))


def as_served(reference: Path) -> None:
    """Table 1: the references' answers marked very likely correct, each by its serving list's decision."""
    counts = Counter()
    for name in replay.SETS:
        for row in fit.records(reference, name):
            if replay.unmeasured(row) or row.get("level") != TOP:
                continue
            decision = next((held for held in row.get("decided") or [] if held["list"] == row.get("list") and held.get("facts")), None)
            right = replay.pick_right(row)
            counts[("all", right)] += 1
            if decision is None:
                counts[("no decision of the serving list", right)] += 1
                continue
            counts[("likeliest reading under 0.8" if share(decision["facts"]["choice_top"]) < SPLIT else "likeliest reading 0.8 or over", right)] += 1
            counts[("the answer's mass under 0.8" if decision["mass"] < SPLIT else "the answer's mass 0.8 or over", right)] += 1
    print(f"1. As served: the answers marked very likely correct in the references of {', '.join(replay.SETS)}")
    for band in ("all", "likeliest reading under 0.8", "likeliest reading 0.8 or over", "the answer's mass under 0.8", "the answer's mass 0.8 or over",
                 "no decision of the serving list"):
        right, wrong = counts[(band, True)], counts[(band, False)]
        if right + wrong:
            print(f"   {band:34s} {right + wrong:5d} answers, {right:5d} right, {wrong} wrong")


def decisions(find: str, reference: Path) -> list[dict]:
    """Every answer the mark is fitted on with its lists' decisions: dev's four sets and the find run's."""
    asked = fit.questions(reference)
    for name, rows in fit.found(find).items():
        asked += [{"id": row["id"], "set": name, "book": f"{name}:{row['book']}", "right": bool(row["engine"]), "decisions": row["decided"]} for row in rows]
    return asked


class Rows:
    """The decisions of ``asked`` that hold facts, as the fit reads them: X over ``names``, right, fitted on, workbooks."""

    def __init__(self, asked: list[dict]):
        self.asked = asked
        self.keys = [(at, place) for at, question in enumerate(asked) for place, held in enumerate(question["decisions"]) if held["facts"] is not None]
        self.held = [asked[at]["decisions"][place] for at, place in self.keys]
        self.right = np.array([bool(decision["right"]) for decision in self.held])
        self.fitted_on = np.array([decision["list"] == fit.STOCK or decision["differs"] for decision in self.held])
        self.books = np.array([asked[at]["book"] for at, _place in self.keys])
        self.dev = np.array([asked[at]["set"] in fit.SETS for at, _place in self.keys])

    def matrix(self, names) -> np.ndarray:
        return np.array([[decision["facts"][name] for name in names] for decision in self.held])

    def out_of_fold(self, names, folds: int = fit.FOLDS) -> np.ndarray:
        """Each decision's mark by a formula over ``names`` fitted without its workbook."""
        X, marks = self.matrix(names), np.zeros(len(self.right))
        for fitted, scored in GroupKFold(n_splits=folds).split(X, self.right, self.books):
            fitted = fitted[self.fitted_on[fitted]]
            marks[scored] = fit.probabilities(X[scored], *fit.regression(X[fitted], self.right[fitted], names))
        return marks

    def dealt(self, names, deal: int, folds: int = fit.FOLDS) -> np.ndarray:
        """out_of_fold with the workbooks dealt to the folds by ``deal`` (GroupKFold deals them one way alone)."""
        books = np.array(sorted(set(self.books)))
        fold_of = dict(zip(books[np.random.default_rng(deal).permutation(len(books))], np.arange(len(books)) % folds))
        fold = np.array([fold_of[book] for book in self.books])
        X, marks = self.matrix(names), np.zeros(len(self.right))
        for held_out in range(folds):
            fitted, scored = np.flatnonzero((fold != held_out) & self.fitted_on), np.flatnonzero(fold == held_out)
            marks[scored] = fit.probabilities(X[scored], *fit.regression(X[fitted], self.right[fitted], names))
        return marks


def losses(right: np.ndarray, marks: np.ndarray) -> np.ndarray:
    marks = np.clip(marks, 1e-9, 1 - 1e-9)
    return -np.where(right, np.log(marks), np.log(1 - marks))


def log_loss(right: np.ndarray, marks: np.ndarray) -> float:
    return float(losses(right, marks).mean())


def drawn_again(difference: np.ndarray, books: np.ndarray) -> tuple[float, float]:
    """The 95% interval of a mean difference per decision, the decisions' workbooks drawn again with replacement."""
    names, at = np.unique(books, return_inverse=True)
    sums, sizes = np.bincount(at, weights=difference), np.bincount(at)
    picks = np.random.default_rng(0).integers(0, len(names), size=(DRAWS, len(names)))
    means = sums[picks].sum(axis=1) / sizes[picks].sum(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def banded(rows: Rows, marks: np.ndarray, formula: MarkFormula) -> None:
    """Table 2: the out-of-fold marks by how the choice was split."""
    top = np.array([share(decision["facts"]["choice_top"]) for decision in rows.held])
    mass = np.array([decision["mass"] for decision in rows.held])
    runner = np.array([share(decision["facts"]["runner_up"]) for decision in rows.held])

    def table(title: str, value: np.ndarray, edges, where: np.ndarray) -> None:
        print(f"   {title}: decisions, right, mean mark | given with no warning (mark at or over {formula.flag:.3f}): n, right, mean mark | "
              f"very likely correct (at or over {formula.sure:.3f}): n, right")
        for low, high in edges:
            at = where & (value >= low) & (value < high)
            if not at.any():
                continue
            flag, sure = at & (marks >= formula.flag), at & (marks >= formula.sure)
            print(f"      [{low:.2f}, {min(high, 1.0):.2f}{']' if high > 1 else ')'} {int(at.sum()):5d}, {rows.right[at].mean():.3f}, {marks[at].mean():.3f} | "
                  f"{int(flag.sum()):5d}, {int(rows.right[flag].sum()):5d} ({rows.right[flag].mean() if flag.any() else float('nan'):.3f}), "
                  f"{marks[flag].mean() if flag.any() else float('nan'):.3f} | {int(sure.sum()):4d}, {int(rows.right[sure].sum()):4d}")

    print(f"\n2. Out of fold by workbook ({fit.FOLDS} folds), the facts in place: {int(rows.fitted_on.sum())} decisions fitted on, log loss {log_loss(rows.right[rows.fitted_on], marks[rows.fitted_on]):.4f}")
    for label, where in (("every set", rows.fitted_on), ("dev's four sets", rows.fitted_on & rows.dev), ("the find sets", rows.fitted_on & ~rows.dev)):
        print(f"  {label}")
        table("by the choice's likeliest reading", top, ((0.0, 0.4), (0.4, 0.6), (0.6, SPLIT), (SPLIT, 0.9), (0.9, 1.01)), where)
        table("by the answer's own mass", mass, ((0.0, 0.5), (0.5, 0.65), (0.65, SPLIT), (SPLIT, 0.9), (0.9, 0.95), (0.95, 0.99), (0.99, 1.01)), where)
        table("by the next answer's mass", runner, ((0.0, 0.02), (0.02, 0.05), (0.05, 0.1), (0.1, 0.2), (0.2, 0.35), (0.35, 1.01)), where)
    split, firm = rows.fitted_on & (marks >= formula.sure) & (top < SPLIT), rows.fitted_on & (marks >= formula.sure) & (top >= SPLIT)
    rival = rows.fitted_on & (marks >= formula.flag) & (runner >= 0.2)
    print(f"  very likely correct on a likeliest reading under {SPLIT}: {int(split.sum())}, {int(rows.right[split].sum())} right; on one at {SPLIT} or over: {int(firm.sum())}, "
          f"{int(rows.right[firm].sum())} right")
    print(f"  given with no warning where the next answer holds 0.2 or over: {int(rival.sum())}, {int(rows.right[rival].sum())} right, mean mark {marks[rival].mean():.3f}")


def others_none(rows: Rows) -> list[list[float]]:
    """For each decision, the probability each OTHER list's choice gives to none of its readings."""
    return [[share(other["facts"]["choice_none"]) for where, other in enumerate(rows.asked[at]["decisions"]) if where != place and other["facts"] is not None]
            for at, place in rows.keys]


def contested(rows: Rows, marks: np.ndarray, formula: MarkFormula) -> None:
    """Table 3: the contested decisions by who contests them, and the same formula with the contest left out."""
    X = rows.matrix(FEATURES)
    weights, bias = fit.regression(X[rows.fitted_on], rows.right[rows.fitted_on], FEATURES)
    free = X.copy()
    free[:, FEATURES.index("contested")] = 0.0
    counted, uncounted = fit.probabilities(X, weights, bias), fit.probabilities(free, weights, bias)     # in sample, both
    bands = defaultdict(list)
    for index, (decision, nones) in enumerate(zip(rows.held, others_none(rows))):
        if not rows.fitted_on[index]:
            continue
        if not decision["facts"]["contested"]:
            bands["not contested"].append(index)
        elif nones and all(none >= SURE_OF_NONE for none in nones):
            bands[f"contested, every other list holds none at {SURE_OF_NONE} or over"].append(index)
        elif any(none >= SURE_OF_NONE for none in nones):
            bands[f"contested, one other list holds none at {SURE_OF_NONE} or over and one does not"].append(index)
        else:
            bands["contested, no other list holds none that high"].append(index)
    print(f"\n3. Contested decisions (weight of the fact, fitted on every row: {weights[FEATURES.index('contested')]:.3f})")
    for label in sorted(bands):
        at = np.array(bands[label])
        given, lifted = at[marks[at] >= formula.flag], at[uncounted[at] >= formula.flag]
        line = (f"   {label:74s} {len(at):5d} decisions, {int(rows.right[at].sum()):4d} right ({rows.right[at].mean():.3f}), mean mark out of fold {marks[at].mean():.3f}; "
                f"given with no warning {len(given)}, {int((~rows.right[given]).sum())} wrong")
        if label != "not contested":
            held = at[counted[at] >= formula.flag]
            line += (f" | the formula fitted on every row: mean mark {counted[at].mean():.3f}, given with no warning {len(held)}, {int((~rows.right[held]).sum())} wrong;"
                     f" with the contest left out {uncounted[at].mean():.3f}, {len(lifted)}, {int((~rows.right[lifted]).sum())} wrong")
        print(line)


def with_candidates(rows: Rows) -> dict:
    """Three facts that would tell a contest by a list sure of none apart, written beside each decision's own and held
    to lower a mark (fit.UNSURER); the facts each formula of tables 4 and 5 reads, by its label."""
    for decision, nones in zip(rows.held, others_none(rows)):
        surest, facts = max(nones, default=None), decision["facts"]
        facts["beside_none"] = odds(surest) if surest is not None else 0.0     # the surest none among the other lists asked
        facts["beside_unasked"] = 0.0 if surest is not None else 1.0
        facts["contested_none"] = float(bool(facts["contested"]) and surest is not None and surest >= 0.5)     # contested, and another list holds none likeliest
        facts["contested_by_none"] = odds(surest) if facts["contested"] and surest is not None else odds(0.0)     # the same as a log odds
    fit.UNSURER = (*fit.UNSURER, "beside_none", "contested_none", "contested_by_none")
    return {"the facts in place": FEATURES, "+ contested_none (0 or 1)": (*FEATURES, "contested_none"),
            "+ contested_by_none (log odds)": (*FEATURES, "contested_by_none"), "+ beside_none (log odds, every list)": (*FEATURES, "beside_none", "beside_unasked")}


def candidates(rows: Rows, variants: dict) -> None:
    """Table 4: each formula's log loss out of fold, and the weights it gives the facts it adds."""
    print("\n4. Facts that would tell a contest by a list sure of none apart: log loss out of fold on the decisions fitted on")
    print(f"   {'':38s}" + "".join(f"{folds:>3d} folds  " for folds in (10, 5, 20)) + "weights fitted on every row")
    for label, names in variants.items():
        at_folds = [log_loss(rows.right[rows.fitted_on], rows.out_of_fold(names, folds)[rows.fitted_on]) for folds in (10, 5, 20)]
        X = rows.matrix(names)
        weights, _bias = fit.regression(X[rows.fitted_on], rows.right[rows.fitted_on], names)
        added = {name: round(float(weight), 4) for name, weight in zip(names, weights) if name not in FEATURES or name == "contested"}
        print(f"   {label:38s}" + "".join(f"{loss:.4f}     " for loss in at_folds) + str(added))


def dealt_again(rows: Rows, variants: dict, formula: MarkFormula) -> None:
    """Table 5: each added fact against the facts in place on the same deal of the workbooks to the folds, DEALS deals.
    A difference under nothing is a lower log loss. The last columns hold the cut apart: as many decisions as the facts
    in place give with no warning, taken surest first by the other formula, and how many of them are wrong."""
    on = rows.fitted_on
    place = [rows.dealt(FEATURES, deal) for deal in range(DEALS)]
    held = [log_loss(rows.right[on], marks[on]) for marks in place]
    print(f"\n5. The same facts over {DEALS} deals of the workbooks to {fit.FOLDS} folds (the facts in place: log loss {min(held):.4f} to {max(held):.4f})")
    print("   log loss lower in, mean difference (95%, workbooks drawn again) | on dev's four sets | on the find sets | wrong among as many given with no warning, three deals")
    for label, names in list(variants.items())[1:]:
        beside = [rows.dealt(names, deal) for deal in range(DEALS)]
        each = [losses(rows.right, new) - losses(rows.right, old) for new, old in zip(beside, place)]
        mean = np.mean(each, axis=0)     # each decision's difference, over the deals
        lower = sum(float(difference[on].mean()) < 0 for difference in each)
        parts = []
        for where in (on, on & rows.dev, on & ~rows.dev):
            low, high = drawn_again(mean[where], rows.books[where])
            parts.append(f"{mean[where].mean():+.5f} ({low:+.5f} to {high:+.5f})")
        cut = []
        for deal in range(3):
            given = on & (place[deal] >= formula.flag)
            surest = np.argsort(-np.where(on, beside[deal], -1.0), kind="stable")[:int(given.sum())]
            cut.append(f"{int(given.sum())}: {int((~rows.right[given]).sum())} -> {int((~rows.right[surest]).sum())}")
        print(f"   {label:38s}{lower:2d} of {DEALS}, " + " | ".join(parts) + " | " + "; ".join(cut))


def main() -> None:
    find = sys.argv[1] if len(sys.argv) > 1 else "x40mfind"
    reference = Path(sys.argv[2]) if len(sys.argv) > 2 else replay.REFERENCE
    formula = MarkFormula.load()
    kept = json.loads((reference / "kept.json").read_text(encoding="utf-8"))
    print(f"The references read were kept on the engine {', '.join(sorted({held['engine_hash'][:12] for held in kept.values()}))}\n")
    as_served(reference)
    rows = Rows(decisions(find, reference))
    print(f"\n{len(rows.asked)} answers of dev's four sets and the find run {find}: {len(rows.keys)} decisions, {int(rows.fitted_on.sum())} fitted on")
    marks = rows.out_of_fold(FEATURES)
    banded(rows, marks, formula)
    contested(rows, marks, formula)
    variants = with_candidates(rows)
    candidates(rows, variants)
    dealt_again(rows, variants, formula)


if __name__ == "__main__":
    main()
