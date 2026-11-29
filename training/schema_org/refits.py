"""Refit the property head alone, once per seed: the spread a comparison of two corpora is read against.

    python -m training.schema_org.refits --corpus CORPUS.jsonl --cache CACHE.npz [--cache ...] --out DIR \
        --seeds 17 18 19 20 21 [--without TAG ...]

Each seed writes DIR/seed_<n>/schema_property_head.pt and schema_property_model.json, with the fields
training.schema_org.evaluate reads. The fit and the calibration are the trainer's own
(train_property_head.fit_head, calibrate_properties) on embeddings already cached. No class is calibrated, and
nothing written here can be promoted: promote.py requires the trainer's manifest and signatures.

--without leaves out of the fit every instance derived under that tag ('mix=' for the slices mixed across runs,
'without=' for the ones with a column left out): the same corpus less one kind of slice, to tell what the kind adds.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from engine.artifact_provenance import canonical_json_sha256, sha256_file, write_json_artifact
from engine.schema_org import load_contract
from training.schema_org.evaluate import embeddings
from training.schema_org.instances import tags
from training.schema_org.train_property_head import calibrate_properties, fit_head, load_training_set


def main() -> None:
    import torch

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--cache", action="append", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seeds", type=int, nargs="+", required=True)
    parser.add_argument("--without", action="append", default=[])
    parser.add_argument("--epochs", type=int, default=160)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=2e-3)
    args = parser.parse_args()

    left_out = tuple(args.without)
    keep = (lambda item: not any(tag.startswith(left_out) for tag in tags(item.instance_id))) if left_out else None
    training_set = load_training_set(args.corpus, load_contract(), keep)
    instances, split_index = training_set["instances"], training_set["split_index"]
    vectors = embeddings([item.text for item in instances], [Path(value) for value in args.cache])
    corpus_sha256 = sha256_file(Path(args.corpus))
    print(f"{len(instances)} instances ({ {split: len(index) for split, index in split_index.items()} }), "
          f"{len(training_set['properties'])} properties with support, left out {list(left_out)}", flush=True)
    for seed in args.seeds:
        state, probabilities, fit = fit_head(
            vectors, training_set["labels"], split_index, training_set["properties"],
            seed=seed, epochs=args.epochs, batch_size=args.batch_size, lr=args.lr, device=torch.device("cpu"),
        )
        thresholds, metrics, qualified = calibrate_properties(
            probabilities, training_set["labels"], split_index, training_set["prop_index"],
            training_set["property_support"], training_set["property_groups"],
        )
        folder = Path(args.out) / f"seed_{seed}"
        folder.mkdir(parents=True, exist_ok=True)
        torch.save(state, folder / "schema_property_head.pt")
        meta = {
            "model_kind": "frozen-qwen-linear-named-property-head, refit for spread; not promotable",
            "corpus_sha256": corpus_sha256, "left_out": left_out, "instances": len(instances), "seed": seed,
            "trained_properties": training_set["properties"], "thresholds": thresholds,
            "qualified_properties": tuple(uri for uri in training_set["properties"] if uri in qualified),
            "property_metrics": metrics, "fit": fit,
            "weights_sha256": hashlib.sha256((folder / "schema_property_head.pt").read_bytes()).hexdigest(),
        }
        meta["artifact_sha256"] = canonical_json_sha256(meta)
        write_json_artifact(folder / "schema_property_model.json", meta)
        print(f"seed {seed}: weights {meta['weights_sha256'][:12]} qualified {len(qualified)} "
              f"epochs {fit['epochs_completed']} validation_bce {fit['best_validation_bce']:.6f}", flush=True)
    print(json.dumps({"out": Path(args.out).as_posix(), "seeds": args.seeds}))


if __name__ == "__main__":
    main()
