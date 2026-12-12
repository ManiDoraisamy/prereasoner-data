"""Install a fitted mark formula (training.marks.fit's candidate, data/mark.json) into engine/data/mark.json, tracked in
git and pinned in engine/data/weights_manifest.json's committed_artifacts: the one writer of engine/data/mark.json.

The candidate must hold engine/program/mark.py FEATURES in their order, a weight for each, three cuts ordered inside
(0, 1), and the out-of-fold scores it was fitted with (its provenance); engine/program/mark.py MarkFormula must load it;
and out of fold it must mark no more wrong answers without a warning, send no more right answers to their retry and warn
no more right answers than the served marks of the references it was fitted on.

Rollback: git checkout the previous engine/data/mark.json and weights_manifest.json together.

usage: python -m training.marks.promote CANDIDATE.json"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from engine.artifact_provenance import json_artifact_bytes, sha256_file, validate_weight_bundle
from engine.config import DATA_DIR as RUNTIME_DIR
from engine.program.mark import FEATURES, MarkFormula

NAME = "mark.json"


def gate(candidate: dict) -> list[str]:
    problems = []
    if tuple(candidate.get("features", ())) != FEATURES:
        problems.append("the candidate's features are not engine/program/mark.py FEATURES")
    if len(candidate.get("weights") or ()) != len(FEATURES):
        problems.append("the candidate holds no weight for each feature")
    held = (candidate.get("provenance") or {}).get("held_out") or {}
    served, formula = held.get("served"), held.get("formula")
    if not served or not formula:
        problems.append("the candidate records no out-of-fold scores beside the served marks")
    else:
        for name in ("unwarned_wrong", "right_retried", "right_warned"):
            if formula[name] > served[name]:
                problems.append(f"out of fold the formula's {name} is {formula[name]}, the served marks' {served[name]}")
    return problems


def promote(path: Path) -> None:
    candidate = json.loads(path.read_text(encoding="utf-8"))
    problems = gate(candidate)
    if problems:
        raise SystemExit("candidate rejected:\n  " + "\n  ".join(problems))
    body = json_artifact_bytes(candidate, indent=1)
    with tempfile.TemporaryDirectory() as folder:
        trial = Path(folder) / NAME
        trial.write_bytes(body)
        MarkFormula.load(trial)
    (RUNTIME_DIR / NAME).write_bytes(body)
    manifest_path = RUNTIME_DIR / "weights_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["committed_artifacts"][NAME] = {
        "note": "tracked in git; the mark formula's weights, cuts and provenance (engine/program/mark.py, training/marks)",
        "sha256": sha256_file(RUNTIME_DIR / NAME)}
    manifest_path.write_bytes(json_artifact_bytes(manifest, indent=2))
    validate_weight_bundle(RUNTIME_DIR, manifest)
    print(f"promoted the mark formula {manifest['committed_artifacts'][NAME]['sha256'][:12]} from {path}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("candidate", type=Path)
    promote(parser.parse_args(argv).candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
