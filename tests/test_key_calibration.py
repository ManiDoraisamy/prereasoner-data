"""The key head's thresholds set on a third split (training/keys/measure.py --calibrate): each fitted database is read
through the head of its own fold (training/keys/fit.py fold_heads: fitted without that fold's databases), the
held-out half is never read, and the pair of thresholds chosen is the one the detector as served scores best at."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np


def _constant_head(path: Path, probability: float) -> None:
    """A key head that gives every candidate ``probability``: one leaf, and a header reading that reads nothing."""
    from engine.relations import FEATURES
    logit = float(np.log(probability / (1.0 - probability)))
    path.write_text(json.dumps({"features": list(FEATURES), "baseline": logit, "threshold": 1.0,
                                "trees": [{"feature": [-1], "threshold": [0.0], "left": [-1], "right": [-1], "value": [0.0],
                                           "missing_left": [0]}],
                                "reference": {"weights": [0.0] * 1024, "bias": 0.0}}), encoding="utf-8")


def _encoder(texts):
    """Unit vectors seeded by each text, the same text the same vector: no model."""
    rows = []
    for text in texts:
        seed = int(hashlib.sha256(str(text).encode()).hexdigest()[:8], 16)
        vector = np.random.default_rng(seed).standard_normal(1024)
        rows.append(vector / np.linalg.norm(vector))
    return np.array(rows, dtype=np.float32).reshape(len(rows), 1024)


def _database(name: str) -> dict:
    customers = {"name": "customers", "columns": ["id", "name"], "rows": [[i, f"Customer {i}"] for i in range(1, 21)]}
    orders = {"name": "orders", "columns": ["order_id", "customer_id", "amount"],
              "rows": [[100 + i, 1 + i % 20, 10 * i] for i in range(40)]}
    return {"db": name, "tables": [customers, orders], "keys": [["orders", "customer_id", "customers", "id"]]}


def test_calibration_reads_each_fitted_database_through_its_own_folds_head_and_never_the_held_out_half():
    import engine.prepared as prepared
    import engine.relations as relations
    import training.keys.measure as measure
    from training.keys.fit import FOLDS, fold_of
    from training.keys.features import key

    corpus = {"alpha": _database("alpha"), "bravo": _database("bravo"), "zulu": _database("zulu")}
    held = {"zulu"}
    # fold_of deals the fitted databases in name order: alpha fold 0, bravo fold 1
    assert fold_of([{"db": "alpha"}, {"db": "bravo"}, {"db": "zulu"}], [True, True, False]) == {"alpha": 0, "bravo": 1}
    labels = {("spider", name): {key("orders", "customer_id", "customers", "id")} for name in corpus}
    saved = (measure.CORPORA, measure.MEASURED, measure.held_out, measure.databases, prepared.WORD_ENCODER, relations._HEAD,
             relations.ASK_FLOOR)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "features.json").write_text(json.dumps({"rows": [{"db": name} for name in sorted(corpus)]}), encoding="utf-8")
        for k in range(FOLDS):
            _constant_head(folder / f"head_fold{k}.json", 0.9 if k == 0 else 0.3)
        try:
            measure.CORPORA, measure.MEASURED = {"spider": ""}, ("clean",)
            measure.held_out = lambda name: name in held
            measure.databases = lambda _corpus: [corpus[name] for name in sorted(corpus)]
            prepared.WORD_ENCODER = _encoder
            result = measure.calibrate(folder, "head", (0.5, 0.95), (1.01,), labels, {}, Counter())
        finally:
            (measure.CORPORA, measure.MEASURED, measure.held_out, measure.databases, prepared.WORD_ENCODER, relations._HEAD,
             relations.ASK_FLOOR) = saved
    grid = {(g["threshold"], g["ask_floor"]): g for g in result["grid"]}
    # at 0.5 alpha's fold head (0.9) finds its key and bravo's (0.3) none; the held-out zulu is not read (one key missed,
    # not two: zulu's key is no miss of the calibration)
    assert grid[(0.5, 1.01)]["report"]["spider:clean"] == {"right": 1, "missed": 1}, grid[(0.5, 1.01)]
    assert grid[(0.95, 1.01)]["report"]["spider:clean"] == {"missed": 2}, grid[(0.95, 1.01)]
    assert result["chosen"] == {"threshold": 0.5, "ask_floor": 1.01}, result["chosen"]


TESTS = [
    test_calibration_reads_each_fitted_database_through_its_own_folds_head_and_never_the_held_out_half,
]

if __name__ == "__main__":
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"  ok    {test.__name__}")
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_key_calibration: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
