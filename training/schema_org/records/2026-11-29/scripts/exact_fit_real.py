"""A measurement, not a candidate: what ordinary sheets in the corpus would do to the head. The equal-draw corpus
plus the real-workbook texts of half the development workbooks, each labelled only where it is known: 1 where both
blind judges call a fired property right, 0 where both call it wrong and for every specific property none of 20
fits fired there, and nothing (left out of the loss and of calibration) for a pair the judges set aside and for the
properties every entity has. The other half of the workbooks is held out and scored on the same judgements.

The labels are two models' agreed verdicts that no person has reviewed; nothing fitted here may be promoted.

Fit as exact_fit.py (no seed). usage (repository root): python -X utf8 training/schema_org/records/2026-11-29/scripts/exact_fit_real.py CORPUS.jsonl REAL_TEXTS.jsonl PAIRS.jsonl OUT_DIR CACHE.npz [...]"""
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

corpus, real_path, pairs_path, out = (Path(value).resolve() for value in sys.argv[1:5])
caches = [Path(value).resolve() for value in sys.argv[5:]]
sys.path.insert(0, os.getcwd())       # run from the repository root

import numpy as np  # noqa: E402
import torch  # noqa: E402

from engine.artifact_provenance import canonical_json_sha256, sha256_file, write_json_artifact  # noqa: E402
from engine.schema_org import load_contract  # noqa: E402
from regress.eval_sets import schema_column_verdicts  # noqa: E402
from training.schema_org.evaluate import embeddings  # noqa: E402
from training.schema_org.real_sheets import pair_id  # noqa: E402
from training.schema_org.source_adapters import generic_evidence  # noqa: E402
from training.schema_org.train_property_head import (  # noqa: E402
    MIN_PROPERTY_PRECISION,
    MIN_PROPERTY_RECALL,
    _metrics,
    _precision_threshold,
    load_training_set,
)

GRID = (1e-3, 3e-4, 1e-4, 3e-5, 1e-5, 3e-6, 1e-6)
contract = load_contract()
generic = generic_evidence(contract)
training_set = load_training_set(corpus, contract)
instances, split_index, properties = training_set["instances"], training_set["split_index"], training_set["properties"]
column = {uri: index for index, uri in enumerate(properties)}

# The real texts: half the workbooks teach, half are held out; a tenth of the teaching ones calibrate.
bucket = lambda *parts: int(hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:8], 16) % 100  # noqa: E731
real = [json.loads(line) for line in real_path.open(encoding="utf-8")]
verdicts = schema_column_verdicts()
fired = {(row["text"], f"https://schema.org/{row['property']}") for row in map(json.loads, pairs_path.open(encoding="utf-8"))}
taught = [row for row in real if bucket("teach", row["set"], row["book"]) < 50]
held_books = sorted({(row["set"], row["book"]) for row in real if bucket("teach", row["set"], row["book"]) >= 50})
known = np.zeros((len(taught), len(properties)), dtype=np.float32)       # 1 where the label is known
truth = np.zeros((len(taught), len(properties)), dtype=np.float32)
counts = Counter()
for at, row in enumerate(taught):
    for uri, index in column.items():
        if uri in generic:
            continue
        if (row["text"], uri) in fired:
            said = verdicts.get(pair_id(row["text"], uri), "set aside")
            if said == "set aside":
                continue
            known[at, index], truth[at, index] = 1.0, float(said == "right")
            counts[said] += 1
        else:
            known[at, index] = 1.0
real_split = np.array(["validation" if bucket("calibrate", row["set"], row["book"]) < 10 else "train" for row in taught])
print(f"{len(taught)} real texts teach ({int((real_split == 'validation').sum())} of them calibrate), {len(held_books)} workbooks held out; "
      f"judged labels among them: {dict(counts)}", flush=True)

x = torch.from_numpy(np.concatenate([embeddings([item.text for item in instances], caches),
                                     embeddings([row["text"] for row in taught], caches)])).double()
y = torch.from_numpy(np.concatenate([training_set["labels"], truth])).double()
mask = torch.from_numpy(np.concatenate([np.ones_like(training_set["labels"]), known])).double()
base = len(instances)
train = torch.from_numpy(np.concatenate([split_index["train"], base + np.flatnonzero(real_split == "train")]))
validation = torch.from_numpy(np.concatenate([split_index["validation"], base + np.flatnonzero(real_split == "validation")]))
positives = (y[train] * mask[train]).sum(0)
pos_weight = ((mask[train].sum(0) - positives) / positives.clamp(min=1)).clamp(max=30)
elementwise = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight, reduction="none")
weight = torch.zeros(len(properties), x.shape[1], dtype=torch.float64, requires_grad=True)
bias = torch.zeros(len(properties), dtype=torch.float64, requires_grad=True)


def loss_on(rows):
    return (elementwise(x[rows] @ weight.T + bias, y[rows]) * mask[rows]).sum() / mask[rows].sum()


def solve(penalty: float):
    solver = torch.optim.LBFGS([weight, bias], max_iter=400, tolerance_grad=1e-8, tolerance_change=1e-11,
                               history_size=20, line_search_fn="strong_wolfe")

    def closure():
        solver.zero_grad()
        loss = loss_on(train) + penalty * (weight ** 2).sum()
        loss.backward()
        return loss

    solver.step(closure)
    with torch.no_grad():
        return float(loss_on(train)), float(loss_on(validation))


best, rising = None, 0
for penalty in GRID:
    fitted, held = solve(penalty)
    print(f"penalty {penalty:.0e}: train {fitted:.6f} validation {held:.6f}", flush=True)
    if best is None or held < best[0] - 1e-9:
        best, rising = (held, penalty, weight.detach().clone(), bias.detach().clone()), 0
    else:
        rising += 1
        if rising == 2:
            break
held, penalty, weight, bias = best
with torch.no_grad():
    probabilities = torch.sigmoid(x @ weight.T + bias).float().numpy()
labels, seen = y.numpy(), mask.numpy().astype(bool)
thresholds, qualified = {}, []
for uri, index in column.items():
    rows = validation.numpy()[seen[validation.numpy(), index]]
    threshold, feasible = _precision_threshold(probabilities[rows, index], labels[rows, index], MIN_PROPERTY_PRECISION)
    scored = _metrics(probabilities[rows, index], labels[rows, index], threshold)
    thresholds[uri] = threshold
    if feasible and scored["precision"] >= MIN_PROPERTY_PRECISION and scored["recall"] >= MIN_PROPERTY_RECALL:
        qualified.append(uri)
folder = out / "exact"
folder.mkdir(parents=True, exist_ok=True)
torch.save({"weight": weight.float(), "bias": bias.float()}, folder / "schema_property_head.pt")
meta = {"model_kind": "a measurement with unreviewed labels; not promotable", "corpus_sha256": sha256_file(corpus),
        "real_texts_taught": len(taught), "held_out_workbooks": [list(book) for book in held_books], "seed": None, "penalty": penalty,
        "trained_properties": properties, "thresholds": thresholds, "qualified_properties": tuple(qualified),
        "weights_sha256": hashlib.sha256(np.ascontiguousarray(weight.float().numpy()).tobytes() + bias.float().numpy().tobytes()).hexdigest()}
meta["artifact_sha256"] = canonical_json_sha256(meta)
write_json_artifact(folder / "schema_property_model.json", meta)
print(f"chosen penalty {penalty:.0e}: validation {held:.6f}; qualified {len(qualified)}; weights {meta['weights_sha256'][:12]}")
