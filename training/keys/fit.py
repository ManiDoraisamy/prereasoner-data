"""Fit the key head on an experiment's features (training.keys.features) and score it out of sample.

The fitted half is every database of Spider and of BIRD that training.keys.features held_out leaves out; the held-out
halves are scored, each child column taking its most probable parent at the threshold or more, against the true keys
(Spider's: declared and judged real, a found key the judges left undecided counted apart; BIRD's: declared, so a real
key BIRD does not declare counts as wrong). The threshold is chosen on out-of-fold probabilities of the fitted half
(five folds by database), over every reading: the one at which found keys right less COST times those wrong is most.

The trees are HistGradientBoostingClassifier's, written as engine/relations.py KeyHead reads them (head.json), with the
probabilities KeyHead computes checked against scikit-learn's.

usage: python -m training.keys.fit EXPERIMENT [--cost 2] [--drop FEATURE ...] [--name head]"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

import numpy as np

from engine.relations import FEATURES, KeyHead
from training.keys import READINGS
from training.keys.features import DATA, held_out, truth, verdicts

PARAMS = {"max_iter": 300, "learning_rate": 0.05, "max_leaf_nodes": 15, "min_samples_leaf": 20, "l2_regularization": 1.0,
          "random_state": 0}
FOLDS = 5


def load(experiment: str):
    folder = DATA / experiment
    meta = json.loads((folder / "features.json").read_text(encoding="utf-8"))
    if tuple(meta["features"]) != FEATURES:
        raise SystemExit("the experiment's features are not engine/relations.py FEATURES: extract them again")
    return folder, meta["rows"], np.load(folder / "features.npz")["x"]


def detect(rows, probabilities, threshold) -> dict:
    """{(corpus, mode, db): the keys found}: each child column's most probable parent at ``threshold`` or more."""
    best = {}
    for row, p in zip(rows, probabilities):
        child = (row["corpus"], row["mode"], row["db"], row["key"][0], row["key"][1])
        if p >= threshold and (child not in best or (p, row["key"]) > (best[child][0], best[child][1])):
            best[child] = (p, row["key"])
    found = defaultdict(set)
    for (corpus, mode, db, _t, _c), (_p, k) in best.items():
        found[(corpus, mode, db)].add(tuple(k))
    return found


def score(found, corpus, mode, names, labels, judged) -> Counter:
    counts = Counter()
    for name in names:
        got, expected = found.get((corpus, mode, name), set()), labels[(corpus, name)]
        for k in got:
            if k in expected:
                counts["right"] += 1
            elif judged.get((name, *k)) == "undecided":
                counts["undecided"] += 1
            else:
                counts["wrong"] += 1
        counts["missed"] += len(expected - got)
    return counts


def export(model, threshold: float) -> dict:
    trees = []
    for (predictor,) in model._predictors:
        nodes = predictor.nodes
        leaf = nodes["is_leaf"].astype(bool)
        trees.append({"feature": [int(v) for v in np.where(leaf, -1, nodes["feature_idx"])],
                      "threshold": [float(v) for v in nodes["num_threshold"]],
                      "left": [int(v) for v in np.where(leaf, -1, nodes["left"])],
                      "right": [int(v) for v in np.where(leaf, -1, nodes["right"])],
                      "value": [float(v) for v in nodes["value"]],
                      "missing_left": [int(v) for v in nodes["missing_go_to_left"]]})
    return {"features": list(FEATURES), "baseline": float(np.ravel(model._baseline_prediction)[0]), "threshold": threshold,
            "trees": trees}


def main(argv: list[str] | None = None) -> None:
    from sklearn.ensemble import HistGradientBoostingClassifier

    from training.keys.features import databases

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment")
    parser.add_argument("--cost", type=float, nargs="+", default=[2.0])
    parser.add_argument("--drop", nargs="*", default=[])
    parser.add_argument("--name", default="head")
    args = parser.parse_args(argv)
    folder, rows, x = load(args.experiment)
    x = x.copy()
    for name in args.drop:
        x[:, FEATURES.index(name)] = 0.0                  # a dropped feature reads one value everywhere
    labels, judged = truth(), verdicts()
    y = np.array([row["label"] for row in rows])
    fitted = np.array([not held_out(row["db"]) for row in rows])
    model = HistGradientBoostingClassifier(**PARAMS).fit(x[fitted], y[fitted])
    fit_rows = [row for row, f in zip(rows, fitted) if f]
    names = {corpus: sorted(db["db"] for db in databases(corpus)) for corpus in ("spider", "bird")}
    calibration = {corpus: [n for n in names[corpus] if not held_out(n)] for corpus in names}
    held = {corpus: [n for n in names[corpus] if held_out(n)] for corpus in names}
    fold_of = {name: i % FOLDS for i, name in enumerate(sorted(calibration["spider"] + calibration["bird"]))}
    folds = np.array([fold_of[row["db"]] for row in fit_rows])
    xf, yf = x[fitted], y[fitted]
    oof = np.zeros(len(fit_rows))
    for k in range(FOLDS):
        part = HistGradientBoostingClassifier(**PARAMS).fit(xf[folds != k], yf[folds != k])
        oof[folds == k] = part.predict_proba(xf[folds == k])[:, 1]
    test_rows = [row for row, f in zip(rows, fitted) if not f]
    p_test = model.predict_proba(x[~fitted])[:, 1]
    grid = [round(float(t), 2) for t in np.arange(0.05, 0.99, 0.05)]
    oof_counts = {}
    for t in grid:
        found = detect(fit_rows, oof, t)
        oof_counts[t] = sum((score(found, corpus, mode, calibration[corpus], labels, judged)
                             for corpus in names for mode in READINGS), Counter())
    print("held-out sweep (right/wrong):")
    for t in grid:
        found = detect(test_rows, p_test, t)
        cells = [f"{corpus} {mode} {k['right']}/{k['wrong']}" for corpus in names for mode in READINGS
                 for k in (score(found, corpus, mode, held[corpus], labels, judged),)]
        print(f"  {t:.2f}  " + " | ".join(cells))
    for cost in args.cost:
        threshold = max(grid, key=lambda t: (oof_counts[t]["right"] - cost * oof_counts[t]["wrong"], -t))
        found = detect(test_rows, p_test, threshold)
        print(f"cost {cost:g}: threshold {threshold:.2f} (out of fold {oof_counts[threshold]['right']} right, "
              f"{oof_counts[threshold]['wrong']} wrong)")
        report = {}
        for corpus in names:
            for mode in READINGS:
                k = score(found, corpus, mode, held[corpus], labels, judged)
                total = sum(len(labels[(corpus, n)]) for n in held[corpus])
                report[f"{corpus}:{mode}"] = {**dict(k), "of": total}
                print(f"  {corpus:6s} {mode:8s} right {k['right']:3d} wrong {k['wrong']:3d} undecided {k['undecided']:3d} "
                      f"missed {k['missed']:3d} of {total}", flush=True)
        head = export(model, threshold)
        path = folder / f"{args.name}_cost{cost:g}.json"
        path.write_text(json.dumps({**head, "provenance": {"experiment": args.experiment, "params": PARAMS, "cost": cost,
                                                            "dropped": args.drop, "held_out": report}}), encoding="utf-8")
        check = KeyHead(path).probability(x[~fitted][:2000])
        gap = float(np.max(np.abs(check - p_test[:2000])))
        if gap > 1e-6:
            raise SystemExit(f"KeyHead's probabilities differ from scikit-learn's by {gap}")


if __name__ == "__main__":
    main()
