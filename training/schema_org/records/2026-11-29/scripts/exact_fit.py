"""The property head fitted with no seed: the trainer's own loss (binary cross-entropy, a property's positives weighted
by its negatives over positives, capped at 30) with an L2 penalty on the weights, solved by full-batch L-BFGS from
zero, the penalty's strength the one of a fixed grid with the lowest validation loss. The trainer reaches its head by
shuffled minibatches stopped at the epoch of lowest validation loss; five seeds of one corpus then qualify 56 to 62
properties. Calibration is the trainer's (calibrate_properties).

Writes OUT/exact/schema_property_head.pt and schema_property_model.json, as training.schema_org.refits writes a seed's.
usage (repository root): python -X utf8 training/schema_org/records/2026-11-29/scripts/exact_fit.py CORPUS.jsonl OUT_DIR CACHE.npz [CACHE.npz ...]"""
import hashlib
import os
import sys
from pathlib import Path

corpus, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
caches = [Path(value).resolve() for value in sys.argv[3:]]
sys.path.insert(0, os.getcwd())       # run from the repository root

import numpy as np  # noqa: E402
import torch  # noqa: E402

from engine.artifact_provenance import canonical_json_sha256, sha256_file, write_json_artifact  # noqa: E402
from engine.schema_org import load_contract  # noqa: E402
from training.schema_org.evaluate import embeddings  # noqa: E402
from training.schema_org.train_property_head import calibrate_properties, load_training_set  # noqa: E402

GRID = (1e-3, 3e-4, 1e-4, 3e-5, 1e-5, 3e-6, 1e-6, 3e-7, 1e-7)      # strongest first: each solve starts from the last

training_set = load_training_set(corpus, load_contract())
instances, split_index, labels = training_set["instances"], training_set["split_index"], training_set["labels"]
vectors = embeddings([item.text for item in instances], caches)
x = torch.from_numpy(vectors).double()
y = torch.from_numpy(labels).double()
train, validation = (torch.from_numpy(split_index[name]) for name in ("train", "validation"))
x_train, y_train, x_held, y_held = x[train], y[train], x[validation], y[validation]
positives = y_train.sum(0)
pos_weight = ((len(train) - positives) / positives.clamp(min=1)).clamp(max=30)
loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight)
properties = training_set["properties"]
weight = torch.zeros(len(properties), x.shape[1], dtype=torch.float64, requires_grad=True)
bias = torch.zeros(len(properties), dtype=torch.float64, requires_grad=True)


def solve(penalty: float):
    """The minimum of the penalised loss, from where the stronger penalty's solve ended."""
    solver = torch.optim.LBFGS([weight, bias], max_iter=400, tolerance_grad=1e-8, tolerance_change=1e-11,
                               history_size=20, line_search_fn="strong_wolfe")
    calls = [0]

    def closure():
        calls[0] += 1
        solver.zero_grad()
        loss = loss_fn(x_train @ weight.T + bias, y_train) + penalty * (weight ** 2).sum()
        loss.backward()
        return loss

    solver.step(closure)
    with torch.no_grad():
        return (float(loss_fn(x_train @ weight.T + bias, y_train)), float(loss_fn(x_held @ weight.T + bias, y_held)), calls[0])


best, rising = None, 0
for penalty in GRID:
    fitted, held, calls = solve(penalty)
    print(f"penalty {penalty:.0e}: train {fitted:.6f} validation {held:.6f} in {calls} evaluations", flush=True)
    if best is None or held < best[0] - 1e-9:
        best, rising = (held, penalty, weight.detach().clone(), bias.detach().clone()), 0
    else:
        rising += 1
        if rising == 2:        # validation loss has risen twice down the path: weaker penalties only fit train closer
            break
held, penalty, weight, bias = best
with torch.no_grad():
    probabilities = torch.sigmoid(x @ weight.T + bias).float().numpy()
thresholds, metrics, qualified = calibrate_properties(
    probabilities, labels, split_index, training_set["prop_index"], training_set["property_support"], training_set["property_groups"])
folder = out / "exact"
folder.mkdir(parents=True, exist_ok=True)
torch.save({"weight": weight.float(), "bias": bias.float()}, folder / "schema_property_head.pt")
meta = {"model_kind": "frozen-qwen-linear-named-property-head, solved exactly for a measurement; not promotable",
        "corpus_sha256": sha256_file(corpus), "instances": len(instances), "seed": None, "penalty": penalty, "grid": GRID,
        "trained_properties": properties, "thresholds": thresholds,
        "qualified_properties": tuple(uri for uri in properties if uri in qualified), "property_metrics": metrics,
        "fit": {"best_validation_bce": held},
        "weights_sha256": hashlib.sha256(np.ascontiguousarray(weight.float().numpy()).tobytes() + bias.float().numpy().tobytes()).hexdigest()}
meta["artifact_sha256"] = canonical_json_sha256(meta)
write_json_artifact(folder / "schema_property_model.json", meta)
print(f"chosen penalty {penalty:.0e}: validation {held:.6f}; qualified {len(qualified)}; weights {meta['weights_sha256'][:12]}")
