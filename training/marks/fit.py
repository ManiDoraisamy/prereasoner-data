"""Fit the mark formula (engine/program/mark.py) on the decisions the dev references keep, and score it out of fold
through the engine's own serving rule.

A question's record (regress/sets/dev_decisions/reference: fresh dev, messy, DataBench dev, the WikiTableQuestions
sample) keeps every list the choice was asked on (regress/run_dev_decisions.py decided_rows: the stock list, the late
list, the kinds list) with that list's decision: the facts the mark read of it, each by its name, exactly as serving
computed them (engine/program/mark.py mark_features), whether its pick is right, and how the pick stands beside the
other lists'. Each such decision is one row: the stock list's always, a later list's where its pick is another
program than the stock list's (the same answer twice is one row). Nothing is rebuilt here from recorded
calls: until 2026-12-25 the fit recomputed the features from the calls and the saved probabilities, which differed from
serving's on every question the group call weighs (46 on 2026-12-17) and could not tell which list had served.

The formula is an L2 logistic regression (C below) that holds one sense: no fact that says the reading or the choice is
surer of the answer lowers its mark, and none that says it is less sure raises it (SURER, UNSURER). The facts move
together, so a free fit gives some of them the other sign: the free refit of 2026-12-28 marked an answer whose filter was
read at 0.45 above one whose filter was firm. The bounds cost little on questions out of its folds: 143 wrong answers
with no warning of 2,286 for the free fit's 140, a log loss of 0.2756 for 0.2730. It is scored out of fold, ten folds by
workbook, so no answer is marked by a formula that saw its own workbook. What is served is then read through the engine's
own rules: an answer's kind under trial cuts (engine/program/closed.py marked_kind) and the list that serves
(engine/program/answer.py serving), so a later list's answer is weighed exactly where serving would give it, and then
the step the engine takes once the lists have decided (engine/program/answer.py mark_stood): the answer set against
what the sheet's other layouts answer and what its own lists chose instead, and marked by whether the sheet holds what
is asked. A record keeps how its answer stood there (regress/run_dev_decisions.py stood_row) and every count below is of
the answers as served. Until 2026-12-29 the fit stopped at the lists: of the 2,582 answers it was fitted on, 124 were
served at another level or from another list than it read, it counted 16 right answers retried at once where 35 were,
and the counts a promotion is held to were not of what a person is given. Under the formula that marked the records the
fit gives every answer its record's own mark, level and list, or it does not fit (unlike). Under another formula, what
stood beside an answer stands at the marks its record keeps: the other layouts' lists are not kept, an answer another
layout gave is read as it was served, and so is one whose mark its list did not give alone (another list's that gives
the same answer, what Yes says). The three
cuts hold the strictness of the formula in place: out of fold, the share of the answers it was itself fitted to give each
mark (held_counts, its provenance's marks_held), so a refit moves which answers carry each mark, not how many, and moving
how many stays the owner's choice. They are held of the lists' marks (listed), as they were when the counts in place were
taken: held of the answers as served, the same counts would loosen every list's cut by as many answers as the step after
the lists warns of. The marks the records carry are no such count: the formula in place was fitted on them,
and it warns of fewer answers it has seen than of new ones, so a refit that counted them would be the looser each time.
The first refit of the merged build did (2026-12-28: 230 warned or retried of 2,582 where the formula in place held 296),
and on the never-read questions it served 157 wrong answers with no warning for 145. Fewer answers are retried where the
count would reach one the formula holds likelier right than wrong (EVEN): a retry takes the answer's place unasked, so such
an answer is warned, and its retry is the person's to ask. The written formula is fitted on every row.

The engine's rules were written from dev, so its answers there are surer than on a sheet it has not seen: with the
formula fitted on dev alone, 3.8% of dev's answers served with no warning were wrong and 10.4% of those on questions of
the find sets, statistical reports most of all (2026-12-28). ``--find`` fits on a run of the find sets beside dev
(regress/run_public.py FIND: HiTab's find sample, DataBench training, WikiTableQuestions training; its records keep each
question's decisions as a dev record does). The sets a change is judged on (run_public.GATE) are read in totals and never
fitted on.

The report: the references' marks as they stand, the formula out of fold, and beside it the formula in place refitted
on the same rows and folds over its own features (the bar a candidate is promoted against: training/marks/promote.py);
each mark's answers and how many are right for every list that serves and every form (engine/program/language.py
form_of), so a level is seen to mean the same on each; the AUC of the stock list's decisions by the mass alone and by
the formula.

The rows do not depend on the formula that marked the references: a decision's facts, its pick and its grade are the
same under any cuts, and an answer keeps the decisions of the sheet as it lies whichever of its layouts serves, though
which others are read hangs on the marks (engine/program/answer.py Answer.decided). So the counts out of fold are of the
sheet's own readings, and a formula fitted on a replay's records is the formula of the references that replay keeps,
and ``fitted_on`` names them by set (regress/run_dev_decisions.py decisions_hash): a keep that adds unmarked answers
is refused until the formula in place was fitted on its records, so the mark is refitted in the change that adds the
answers and not after it.

A formula belongs to one Decisions model: another model spreads its probabilities otherwise (Decision 1's formula on
Decision 2's probabilities marked 252 of dev's answers very likely wrong where it marks 109 on its own). The candidate
names the model this checkout asks (engine/config.py DECISIONS_MODEL), whose recorded calls the references must hold
(the dev replay's parity holds them to it), and engine/program/mark.py loads a formula under no other model. Moving to
another model, its records are fitted before they are any reference (--reference: a replay's records made on that
model); their marks, given by the formula in place on the wrong scale, are no count to hold either, and as many answers
are retried at once and as many warned as the formula in place was fitted to hold.

usage: python -m training.marks.fit [--out training/marks/data/experiments/<id>/mark.json] [--reference RECORDS] [--find RUN]
       RECORDS: the references' folder (default) or a replay's results folder (regress/results/dev_decisions/<tag>)
       RUN: a run of regress/run_public.py that read each set of FIND by the engine system, its records in place or kept"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scipy.optimize import minimize
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold

from engine import config
from engine.program.answer import STOCK, Decided, mark_stood, serving
from engine.program.closed import ANSWERED, ERRED, AnswerChoice, marked_kind
from engine.program.mark import FEATURES, MARK, READING_SLOTS, MarkFormula
from regress.eval_sets import databench, fresh_dev, wtq_dev_sample
from regress.messy_cases import cases
from regress.run_dev_decisions import decisions_hash, pick_right
from regress.run_public import FIND, records as public_records
from training.marks.promote import strictness

DATA = Path(__file__).resolve().parent / "data"
REFERENCE = Path(__file__).resolve().parents[2] / "regress" / "sets" / "dev_decisions" / "reference"
SETS = ("freshdev", "messy", "databench", "wtq")
LEVELS = ("very_likely_wrong", "likely_wrong", "likely_correct", "very_likely_correct")
C = 0.05
FOLDS = 10
SURER = (*(f"{slot}_likeliest" for slot in READING_SLOTS), "choice_top", "mass")
UNSURER = ("choice_second", "choice_none", "choice_spread", "runner_up")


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
    carries (level, mark), the list that served it, its form and whether that answer is right, ``decisions``, each list
    asked in order, and ``stood``, how the answer stood once they had decided (stood_of). A record that keeps no
    decision was made before 2026-12-25: it is replayed before it is fitted on."""
    books, out = workbooks(), []
    for name in SETS:
        for row in records(reference, name):
            if not row or row.get("pick") is None:     # nothing listed, a miss, an error: no answer to mark
                continue
            if not row.get("decided"):
                raise SystemExit(f"{row['id']}: its record keeps no decision (made before 2026-12-25): replay the set "
                                 "(python -m regress.run_dev_decisions) and fit on that replay's records (--reference)")
            out.append({"id": row["id"], "set": name, "book": f"{name}:{books.get(row['id'], row['id'])}", "level": row["level"], "mark": row["mark"],
                        "list": row["list"], "form": form_served(row), "right": pick_right(row), "decisions": row["decided"], "stood": stood_of(row)})
    return out


NOTHING_STOOD = {"alone": None, "against": [], "instead": [], "missing": {}, "laid": "", "alike": False}


def stood_of(row: dict) -> dict:
    """How a record's answer stood once its lists had decided (regress/run_dev_decisions.py stood_row): its mark alone,
    the marks of the answers set against it, what the holding call said the sheet does not hold, the layout it was
    given in. An answer with no mark keeps none. A record that does not say was made before 2026-12-29, when an
    answer's level was read from its lists alone: it is replayed before it is fitted on."""
    if "stood" not in row:
        raise SystemExit(f"{row['id']}: its record keeps not how its answer stood once its lists had decided (made before 2026-12-29): "
                         "read the set again on this engine and fit on those records (--reference, --find)")
    return row["stood"] or NOTHING_STOOD


def form_served(row: dict) -> str | None:
    """The form of the answer a record served: its own where the record keeps it, else its list's decision's."""
    return row.get("form") or next((held["form"] for held in row["decided"] if held["list"] == row["list"]), None)


def found(run: str) -> dict[str, list[dict]]:
    """{find set: the records of ``run`` that hold an answer} (regress/run_public.py FIND): a file the clients refuse
    lists nothing and has no mark, and an error is asked again before the run is fitted on."""
    out = {}
    for name in FIND:
        held = list(public_records(run, name, "engine").values())
        if any(row.get("kind") == "error" for row in held):
            raise SystemExit(f"{run}/{name} holds errors: ask them again (python -m regress.run_public --run {run} --set {name} --redo-errors)")
        out[name] = [row for row in held if row.get("level") is not None]
        if not all(row.get("decided") for row in out[name]):
            raise SystemExit(f"{run}/{name} keeps no decisions of its answers: read it again on this engine")
    return out


def found_questions(sets: dict[str, list[dict]]) -> list[dict]:
    """The find sets' answers as ``questions`` gives dev's."""
    return [{"id": row["id"], "set": name, "book": f"{name}:{row['book']}", "level": row["level"], "mark": row["confidence"], "list": row["list"],
             "form": form_served(row), "right": bool(row["engine"]), "decisions": row["decided"], "stood": stood_of(row)} for name, rows in sets.items() for row in rows]


def held_counts(formula: dict, answers: int) -> Counter:
    """How many of ``answers`` are to carry each mark, by its place in LEVELS, at the strictness of ``formula``, the one in
    place (training/marks/promote.py strictness)."""
    shares = strictness(formula)
    if not shares:
        raise SystemExit("the formula in place records no count of each mark it was fitted to hold (its provenance's marks_held)")
    return Counter({at: round(shares.get(level, 0.0) * answers) for at, level in enumerate(LEVELS)})


def features_of(decision: dict, names=FEATURES) -> list[float]:
    """A decision's facts in the order of ``names``."""
    try:
        return [decision["facts"][name] for name in names]
    except KeyError as missing:
        raise SystemExit(f"a record's decision holds no fact {missing}: its records were made under other features than "
                         "engine/program/mark.py FEATURES; replay them on this engine first") from None


def listed(asked: list[dict], marks: dict, cuts) -> list[tuple]:
    """The list that serves each question under ``marks`` ({(question, decision): probability}) and ``cuts`` (erred,
    flag, sure): (its place among the question's decisions, its mark, its kind), each decision's kind by
    closed.marked_kind and the list by answer.serving, the engine's own rules. A list that picked nothing has no mark
    and decides nothing."""
    out = []
    for at, question in enumerate(asked):
        decided = []
        for place, held in enumerate(question["decisions"]):
            mark = marks.get((at, place))
            kind = ERRED if mark is None else marked_kind(cuts, mark, held["alike"])
            decided.append(Decided(held["list"], AnswerChoice(kind, None if mark is None else 0, None, None, 0.0, mark=mark),
                                   (), (), (), (), None, held["differs"], held["unstated"], tuple(held["over"])))
        chosen = serving(decided)
        out.append((chosen, decided[chosen].choice.mark, decided[chosen].choice.kind))
    return out


def level_of(kind: str, mark: float | None, cuts) -> int:
    """The place in LEVELS of an answer of ``kind`` at ``mark``."""
    return 0 if kind == ERRED else 1 if kind != ANSWERED else 3 if mark >= cuts.sure else 2


def served(asked: list[dict], marks: dict, cuts) -> list[tuple]:
    """What each question is served under ``marks`` and ``cuts``: (its mark's place in LEVELS, whether the answer is
    right, the list that serves, its form, its mark). The list by the lists' own rule (listed), then the step the engine
    takes once they have decided, from how the record's answer stood (stood_of) and by the engine's own rule
    (answer.mark_stood). An answer another layout of the sheet gave is the one its record served, at the mark it had
    there; so is the mark of an answer whose list did not give it alone; and where another list serves than the
    record's, what the record's lists chose instead is not known of it and counts for nothing."""
    out = []
    for question, (chosen, mark, kind) in zip(asked, listed(asked, marks, cuts)):
        held, stood = question["decisions"][chosen], question["stood"]
        right, name, form, alike, instead = bool(held["right"]), held["list"], held["form"], held["alike"], stood["instead"]
        if stood["laid"]:
            right, name, form, alike, mark = question["right"], question["list"], question["form"], stood["alike"], stood["alone"]
        elif name != question["list"]:
            instead = ()
        elif stood["alone"] != held.get("mark"):
            mark = stood["alone"]
        if mark is not None:
            mark = mark_stood(cuts, mark, alike, stood["against"], instead, stood["missing"])
            kind = marked_kind(cuts, mark, alike)
        out.append((level_of(kind, mark, cuts), right, name, form, mark))
    return out


def unlike(asked: list[dict], cuts) -> list[str]:
    """The questions whose record is not what ``served`` gives under the marks its own decisions keep and ``cuts``, those
    of the formula that marked them: another mark, another level or another list. None, where the fit reads the step
    after the lists as the engine took it; any, and the engine marks an answer by something the fit does not read, so
    what it counts is not what is served."""
    marks = {(at, place): held["mark"] for at, question in enumerate(asked) for place, held in enumerate(question["decisions"]) if held.get("mark") is not None}
    return [question["id"] for question, answer in zip(asked, served(asked, marks, cuts))
            if (LEVELS[answer[0]], answer[2], answer[4]) != (question["level"], question["list"], question["mark"])]


def cuts_holding(asked: list[dict], marks: dict, counts: Counter) -> SimpleNamespace:
    """The cuts under which as many answers have each mark of their serving list as ``counts`` gives (by the mark's place
    in LEVELS). ``flag`` first: the answers warned of or retried grow as it rises, each trial read through the lists'
    rule (listed), since the cut decides which list serves; then ``erred`` among the answers not answered at that flag,
    at most EVEN, and ``sure`` among those answered."""
    values = sorted(set(marks.values()))
    trials = [(a + b) / 2 for a, b in zip(values, values[1:])]
    want = counts[0] + counts[1]

    def unanswered(flag: float) -> int:
        return sum(kind != ANSWERED for _chosen, _mark, kind in listed(asked, marks, SimpleNamespace(erred=0.0, flag=flag, sure=2.0)))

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
    # each serving list's mark, and whether it is answered at this flag
    given = [(mark, kind == ANSWERED) for _chosen, mark, kind in listed(asked, marks, SimpleNamespace(erred=0.0, flag=flag, sure=2.0)) if mark is not None]
    held_back = sorted(mark for mark, answered in given if not answered)
    answered = sorted(mark for mark, answered in given if answered)
    # every answer held back is retried where the count asks as many (the cut is the flag itself), none where it asks none
    erred = (held_back[counts[0] - 1] + held_back[counts[0]]) / 2 if 0 < counts[0] < len(held_back) else flag if counts[0] > 0 else EDGE_CUT
    top = len(answered) - counts[3]
    sure = (answered[top - 1] + answered[top]) / 2 if 0 < top < len(answered) else flag if counts[3] > 0 else 1.0 - EDGE_CUT
    return SimpleNamespace(erred=min(erred, flag, EVEN), flag=flag, sure=max(sure, flag))


EDGE_CUT = 1e-9     # a cut no answer falls under, or over, where a mark is to be given to none
EVEN = 0.5     # an answer at least this likely right is never sent to its retry, whatever count is held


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
    """What the answers served unmarked come to at other cuts of "likely correct" than the one that holds the counts of
    the formula in place, out of fold: for each trial cut, the answers given unmarked, the wrong ones among them and the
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


def regression(X: np.ndarray, y: np.ndarray, names) -> tuple[np.ndarray, float]:
    """(weights, bias) of the L2 logistic regression of ``y`` on ``X``, whose columns are ``names``: half the weights'
    squares and C times the rows' log losses at their least, the bias free, each weight of SURER at least 0 and each of
    UNSURER at most 0."""
    def objective(held: np.ndarray) -> tuple[float, np.ndarray]:
        weights, z = held[:-1], X @ held[:-1] + held[-1]
        off = 1.0 / (1.0 + np.exp(-np.clip(z, -500, 500))) - y     # each row's probability less what it is
        return (0.5 * weights @ weights + C * np.logaddexp(0.0, np.where(y, -z, z)).sum(),
                np.append(weights + C * (X.T @ off), C * off.sum()))

    bounds = [(0.0 if name in SURER else None, 0.0 if name in UNSURER else None) for name in names]
    found = minimize(objective, np.zeros(X.shape[1] + 1), jac=True, method="L-BFGS-B", bounds=[*bounds, (None, None)],
                     options={"maxiter": 10000, "maxfun": 100000, "ftol": 1e-13, "gtol": 1e-8})
    return found.x[:-1], float(found.x[-1])


def probabilities(X: np.ndarray, weights: np.ndarray, bias: float) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(X @ weights + bias, -500, 500)))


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
        oof[scored] = probabilities(X[scored], *regression(X[fitted], y[fitted], names))
    return {key: float(p) for key, p in zip(keys, oof)}, X, y, fitted_on, keys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DATA / "mark.json")
    parser.add_argument("--reference", type=Path, default=REFERENCE, help="the records fitted on (default the committed references)")
    parser.add_argument("--find", metavar="RUN", help="a run of the find sets (regress/run_public.py FIND) fitted on beside the records")
    args = parser.parse_args()
    promoted = json.loads(MARK.read_text(encoding="utf-8"))     # the formula in place: what a refit holds, and is held to
    beside = found(args.find) if args.find else {}
    asked = [*questions(args.reference), *found_questions(beside)]
    other = unlike(asked, SimpleNamespace(**promoted["cuts"]))
    if other:
        raise SystemExit(f"{len(other)} answers' records are not what the engine's rule gives from what they keep ({', '.join(other[:8])}): they were marked "
                         "under another formula than the one in place, or the engine marks an answer by something the fit does not read "
                         "(engine/program/answer.py mark_stood): what it counted would not be what is served")
    counts = held_counts(promoted, len(asked))
    marks, X, y, fitted_on, keys = out_of_fold(asked, FEATURES)
    cuts = cuts_holding(asked, marks, counts)
    print(f"{len(asked)} answers, {sum(question['right'] for question in asked)} right; {len(y)} decisions, {int(fitted_on.sum())} fitted on; "
          f"cuts {cuts.erred:.6f} {cuts.flag:.6f} {cuts.sure:.6f}")
    as_served = [(LEVELS.index(question["level"]), question["right"], question["list"], question["form"]) for question in asked]
    formula = served(asked, marks, cuts)
    # the same formula with each answer at its serving list's mark, as every fit read it until 2026-12-29: what the
    # step after the lists moves
    alone = [(level_of(kind, mark, cuts), bool(question["decisions"][chosen]["right"])) for question, (chosen, mark, kind) in zip(asked, listed(asked, marks, cuts))]
    held = {"served": tally("the references' marks", as_served), "formula": tally("formula, out of fold", formula),
            "lists alone": tally("formula, out of fold, each answer at its list's mark", alone),
            "lists": by(formula, 2), "forms": by(formula, 3), "served_lists": by(as_served, 2)}
    show("the references' marks, by the list that served", held["served_lists"])
    show("formula, out of fold, by the list that serves", held["lists"])
    show("formula, out of fold, by form", held["forms"])
    if all(name in asked[0]["decisions"][0]["facts"] for name in promoted["features"]):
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
    for name in (*SETS, *beside):
        at = stock & np.array([asked[question]["set"] == name for question, _place in keys])
        held["sets"][name] = {"answers": int(at.sum()), "auc_mass": round(float(roc_auc_score(y[at], mass[at])), 4),
                              "auc_formula": round(float(roc_auc_score(y[at], oof[at])), 4)}
    print(json.dumps(held["auc"]), json.dumps(held["sets"]))
    weights, bias = regression(X[fitted_on], y[fitted_on], FEATURES)
    candidate = {"model": config.DECISIONS_MODEL, "features": list(FEATURES),
                 "weights": [round(float(w), 8) for w in weights],
                 "bias": round(bias, 8),
                 "cuts": {"erred": round(cuts.erred, 8), "flag": round(cuts.flag, 8), "sure": round(cuts.sure, 8)},
                 "provenance": {"fit": "training/marks/fit.py", "C": C, "folds": FOLDS, "answers": len(asked), "decisions": len(y),
                                "fitted_decisions": int(fitted_on.sum()), "right": sum(question["right"] for question in asked), "sets": [*SETS, *beside],
                                "fitted_on": {**{name: decisions_hash(records(args.reference, name)) for name in SETS},
                                              **{name: decisions_hash(rows) for name, rows in beside.items()}},
                                "find": args.find,
                                "marks_held": {level: counts[at] for at, level in enumerate(LEVELS)}, "held_out": held}}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(candidate, indent=1) + "\n", encoding="utf-8", newline="\n")
    loaded = MarkFormula.load(args.out)
    check = np.array([loaded.probability(dict(zip(FEATURES, row))) for row in X])
    assert np.allclose(check, probabilities(X, weights, bias), atol=1e-6), "engine/program/mark.py reads the formula otherwise than its fit"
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
