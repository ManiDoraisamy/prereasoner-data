"""Fit the key head on an experiment's features (training.keys.features) and score it out of sample.

The fitted half is every database of Spider and of BIRD that training.keys.features held_out leaves out, each candidate
labelled by training.keys.features truth (declared or judged real; a pair the judges left undecided teaches nothing and
is left out of the fit); the held-out halves are scored, each child column taking its most probable parent at the
threshold or more, against the true keys, a found key the judges left undecided counted apart. The threshold is chosen
on out-of-fold probabilities of the fitted half
(five folds by database), over every reading: the one at which found keys right less COST times those wrong is most.

The feature ``child_reference`` is fitted here first: a logistic reading of each candidate child column's header vector
(training.keys.features headers.npz), whether a column so headed is the child of a true key, one row a child column,
a column whose only keys the judges left undecided left out. A fitted database's rows take the reading fitted on the
other folds' databases, so no tree learns from a reading that saw its own database's keys; the held-out halves and the
written head take the reading fitted on the whole fitted half.

The trees are HistGradientBoostingClassifier's, written as engine/relations.py KeyHead reads them (head.json) with the
header reading's weights, the probabilities KeyHead computes checked against scikit-learn's.

``--serve P`` also writes the head with the threshold P it is to be served at beside the Decisions API (the head decides
a key alone at P or more; training/keys/measure.py measures the two together), scored alone at P; ``--seed`` sets the
fit's seed (its early stopping holds a seeded tenth of the fitted pairs out).

usage: python -m training.keys.fit EXPERIMENT [--cost 2] [--serve P ...] [--seed 0] [--drop FEATURE ...] [--name head]"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

import numpy as np

from engine.relations import FEATURES, KeyHead
from training.keys import READINGS
from training.keys.features import CORPORA, DATA, UNDECLARED, held_out, labels_identity, truth, verdicts

PARAMS = {"max_iter": 300, "learning_rate": 0.05, "max_leaf_nodes": 15, "min_samples_leaf": 20, "l2_regularization": 1.0,
          "random_state": 0}
FOLDS = 5
REFERENCE_C = 1.0          # the header reading's inverse penalty (scikit-learn LogisticRegression)
REFERENCE = FEATURES.index("child_reference")


def load(experiment: str):
    folder = DATA / experiment
    meta = json.loads((folder / "features.json").read_text(encoding="utf-8"))
    if tuple(meta["features"]) != FEATURES:
        raise SystemExit("the experiment's features are not engine/relations.py FEATURES: extract them again")
    return folder, meta["rows"], np.load(folder / "features.npz")["x"], np.load(folder / "headers.npz")["vectors"].astype(np.float32)


def header_reading(vectors: np.ndarray, rows: list[dict], y: np.ndarray, said: np.ndarray, mask: np.ndarray):
    """The logistic reading of a child header's vector fitted on the child columns of ``mask``'s rows: one row a child
    column of a database in a reading, a key's child or not; a column with no true key and a pair left undecided is
    left out."""
    from sklearn.linear_model import LogisticRegression
    first, refers, open_ = {}, {}, {}
    for i in np.nonzero(mask)[0]:
        row = rows[i]
        slot = (row["corpus"], row["mode"], row["db"], row["key"][0], row["key"][1])
        first.setdefault(slot, i)
        refers[slot] = refers.get(slot, False) or bool(y[i])
        open_[slot] = open_.get(slot, False) or not said[i]
    slots = [slot for slot in first if refers[slot] or not open_[slot]]
    return LogisticRegression(C=REFERENCE_C, max_iter=5000).fit(vectors[[first[slot] for slot in slots]],
                                                                np.array([refers[slot] for slot in slots]))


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
            elif corpus in UNDECLARED and (name, *k) not in judged:
                counts["unjudged"] += 1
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
    parser.add_argument("--serve", type=float, nargs="*", default=[])
    parser.add_argument("--seed", type=int, default=PARAMS["random_state"])
    args = parser.parse_args(argv)
    params = {**PARAMS, "random_state": args.seed}
    folder, rows, x, headers = load(args.experiment)
    x = x.copy()
    vectors = headers[[row["header"] for row in rows]]
    for name in args.drop:
        x[:, FEATURES.index(name)] = 0.0                  # a dropped feature reads one value everywhere
    labels, judged = truth(), verdicts()
    y = np.array([tuple(row["key"]) in labels[(row["corpus"], row["db"])] for row in rows])
    # what teaches: a pair the judges did not leave undecided; of a corpus that declares no key, a pair they read
    said = np.array([judged.get((row["db"], *row["key"])) in ("right", "wrong") if row["corpus"] in UNDECLARED
                     else judged.get((row["db"], *row["key"])) != "undecided" for row in rows])
    fitted = np.array([not held_out(row["db"]) for row in rows])
    fold_of = {name: i % FOLDS for i, name in enumerate(sorted({row["db"] for row, f in zip(rows, fitted) if f}))}
    fold = np.array([fold_of.get(row["db"], -1) for row in rows])
    for k in range(FOLDS):
        inside = fitted & (fold == k)
        x[inside, REFERENCE] = header_reading(vectors, rows, y, said, fitted & (fold != k)).predict_proba(vectors[inside])[:, 1]
    reading = header_reading(vectors, rows, y, said, fitted)
    x[~fitted, REFERENCE] = reading.predict_proba(vectors[~fitted])[:, 1]
    if "child_reference" in args.drop:
        x[:, REFERENCE] = 0.0
    model = HistGradientBoostingClassifier(**params).fit(x[fitted & said], y[fitted & said])
    print(f"fitted on {int((fitted & said).sum())} pairs ({int(y[fitted & said].sum())} keys), "
          f"{int((fitted & ~said).sum())} undecided or never read left out", flush=True)
    fit_rows = [row for row, f in zip(rows, fitted) if f]
    names = {corpus: sorted(db["db"] for db in databases(corpus)) for corpus in CORPORA}
    modes = {corpus: [mode for mode in READINGS if mode == "clean" or corpus not in UNDECLARED] for corpus in names}
    calibration = {corpus: [n for n in names[corpus] if not held_out(n)] for corpus in names}
    held = {corpus: [n for n in names[corpus] if held_out(n)] for corpus in names}
    folds = fold[fitted]
    xf, yf, teach = x[fitted], y[fitted], said[fitted]
    oof = np.zeros(len(fit_rows))
    for k in range(FOLDS):
        part = HistGradientBoostingClassifier(**params).fit(xf[(folds != k) & teach], yf[(folds != k) & teach])
        oof[folds == k] = part.predict_proba(xf[folds == k])[:, 1]
    np.savez_compressed(folder / f"{args.name}_oof.npz", rows=np.nonzero(fitted)[0], p=oof)     # training/keys/audit.py reads it
    identity = labels_identity()
    test_rows = [row for row, f in zip(rows, fitted) if not f]
    p_test = model.predict_proba(x[~fitted])[:, 1]
    grid = [round(float(t), 2) for t in np.arange(0.05, 0.99, 0.05)]
    oof_counts = {}
    for t in grid:
        found = detect(fit_rows, oof, t)
        oof_counts[t] = sum((score(found, corpus, mode, calibration[corpus], labels, judged)
                             for corpus in names for mode in modes[corpus]), Counter())
    print("held-out sweep (right/wrong):")
    for t in grid:
        found = detect(test_rows, p_test, t)
        cells = [f"{corpus} {mode} {k['right']}/{k['wrong']}" for corpus in names for mode in modes[corpus]
                 for k in (score(found, corpus, mode, held[corpus], labels, judged),)]
        print(f"  {t:.2f}  " + " | ".join(cells))
    chosen = [(max(grid, key=lambda t: (oof_counts[t]["right"] - cost * oof_counts[t]["wrong"], -t)), f"cost{cost:g}", {"cost": cost})
              for cost in args.cost]
    chosen += [(served, f"serve{served:g}", {"served_beside_the_decisions_api_at": served}) for served in args.serve]
    for threshold, label, how in chosen:
        found = detect(test_rows, p_test, threshold)
        at = min(grid, key=lambda t: abs(t - threshold))
        print(f"{label}: threshold {threshold:.2f} (out of fold at {at:.2f}: {oof_counts[at]['right']} right, "
              f"{oof_counts[at]['wrong']} wrong)")
        report = {}
        for corpus in names:
            for mode in modes[corpus]:
                k = score(found, corpus, mode, held[corpus], labels, judged)
                total = sum(len(labels[(corpus, n)]) for n in held[corpus])
                report[f"{corpus}:{mode}"] = {**dict(k), "of": total}
                print(f"  {corpus:6s} {mode:8s} right {k['right']:3d} wrong {k['wrong']:3d} undecided {k['undecided']:3d} "
                      f"never read {k['unjudged']:3d} missed {k['missed']:3d} of {total}", flush=True)
        head = {**export(model, threshold), "reference": {"weights": [float(w) for w in reading.coef_[0]],
                                                          "bias": float(reading.intercept_[0])}}
        path = folder / f"{args.name}_{label}.json"
        path.write_text(json.dumps({**head, "provenance": {"experiment": args.experiment, "name": args.name, "params": params, **how,
                                                            "dropped": args.drop, "labels": identity, "held_out": report}}),
                        encoding="utf-8")
        written = KeyHead(path)
        gap = float(np.max(np.abs(written.probability(x[~fitted][:2000]) - p_test[:2000])))
        read = float(np.max(np.abs(np.array([written.reference(vector) for vector in vectors[~fitted][:500]]) - x[~fitted, REFERENCE][:500])))
        if gap > 1e-6 or read > 1e-5:
            raise SystemExit(f"KeyHead's probabilities differ from scikit-learn's by {gap} (the trees) and {read} (the header reading)")


if __name__ == "__main__":
    main()
