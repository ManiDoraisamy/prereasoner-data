"""The trainer's solved head with the ordinary tables weighing more in the loss: every known label of an ordinary
table counts WEIGHT times a publisher's (WEIGHT 'equal' = so that the two populations' training labels weigh the
same in all). Calibration is the trainer's, the ordinary-table floor included. A measurement: writes
OUT/schema_property_head.pt and schema_property_model.json as the scorers read them, nothing promotion accepts.

usage (the clean checkout as cwd): <.venv python> -X utf8 weighted_fit.py CORPUS.jsonl OUT_DIR WEIGHT CACHE.npz [CACHE.npz ...]"""
import hashlib
import os
import sys
from pathlib import Path

corpus, out, weight_arg = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3]
caches = [Path(value).resolve() for value in sys.argv[4:]]
sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402
import torch  # noqa: E402

from engine.artifact_provenance import canonical_json_sha256, write_json_artifact  # noqa: E402
from engine.schema_org import load_contract  # noqa: E402
from training.schema_org.evaluate import embeddings  # noqa: E402
from training.schema_org.train_property_head import calibrate_properties, fit_head, load_training_set  # noqa: E402

held = load_training_set(corpus, load_contract())
instances, properties, ordinary = held["instances"], held["properties"], held["ordinary"]
vectors = embeddings([item.text for item in instances], caches)
train = held["split_index"]["train"]
known = held["known"]
if weight_arg == "equal":
    theirs, ours = known[train][~ordinary[train]].sum(), known[train][ordinary[train]].sum()
    weight = float(theirs / ours)
else:
    weight = float(weight_arg)
weights = known.astype(np.float64)
weights[ordinary] *= weight
print(f"ordinary tables weigh {weight:.2f} each: {int(ordinary[train].sum())} of {len(train)} training instances", flush=True)
state, probabilities, fit = fit_head(vectors, held["labels"], held["split_index"], properties, device=torch.device("cuda" if torch.cuda.is_available() else "cpu"), weights=weights)
thresholds, metrics, qualified = calibrate_properties(
    probabilities, held["labels"], held["split_index"], held["prop_index"], held["property_support"], held["property_groups"],
    known, ordinary)
out.mkdir(parents=True, exist_ok=True)
torch.save(state, out / "schema_property_head.pt")
meta = {"corpus_sha256": hashlib.sha256(corpus.read_bytes()).hexdigest(), "seed": None, "ordinary_weight": weight,
        "trained_properties": properties, "thresholds": thresholds,
        "qualified_properties": tuple(uri for uri in properties if uri in qualified), "property_metrics": metrics,
        "fit": fit, "weights_sha256": hashlib.sha256((out / "schema_property_head.pt").read_bytes()).hexdigest()}
meta["artifact_sha256"] = canonical_json_sha256(meta)
write_json_artifact(out / "schema_property_model.json", meta)
print(f"penalty {fit['penalty']:.0e}: validation {fit['best_validation_bce']:.6f}; qualified {len(qualified)}; weights {meta['weights_sha256'][:12]}")
