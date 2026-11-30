"""Install a fitted key head (training.keys.fit's candidate, data/<experiment>/head_<target>.json) into
engine/data/key_head.json, tracked in git and pinned in engine/data/weights_manifest.json's committed_artifacts: the
one writer of engine/data/key_head.json.

The candidate must hold engine/relations.py FEATURES in their order, a threshold inside (0, 1), its trees, and the
held-out scores it was fitted with (its provenance); engine/relations.py KeyHead must load it.

Rollback: git checkout the previous engine/data/key_head.json and weights_manifest.json together.

usage: python -m training.keys.promote CANDIDATE.json"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from engine.artifact_provenance import json_artifact_bytes, sha256_file, validate_weight_bundle
from engine.config import DATA_DIR as RUNTIME_DIR
from engine.relations import FEATURES, KeyHead

NAME = "key_head.json"


def gate(candidate: dict) -> list[str]:
    problems = []
    if tuple(candidate.get("features", ())) != FEATURES:
        problems.append("the candidate's features are not engine/relations.py FEATURES")
    if not 0.0 < float(candidate.get("threshold", -1)) < 1.0:
        problems.append("the threshold is not inside (0, 1)")
    if not candidate.get("trees"):
        problems.append("the candidate holds no trees")
    if not (candidate.get("provenance") or {}).get("held_out"):
        problems.append("the candidate records no held-out scores")
    return problems


def promote(path: Path) -> None:
    candidate = json.loads(path.read_text(encoding="utf-8"))
    problems = gate(candidate)
    if problems:
        raise SystemExit("candidate rejected:\n  " + "\n  ".join(problems))
    body = json_artifact_bytes(candidate)
    with tempfile.TemporaryDirectory() as folder:
        trial = Path(folder) / NAME
        trial.write_bytes(body)
        KeyHead(trial)
    (RUNTIME_DIR / NAME).write_bytes(body)
    manifest_path = RUNTIME_DIR / "weights_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["committed_artifacts"][NAME] = {
        "note": "tracked in git; the key head's trees, threshold and provenance (engine/relations.py, training/keys)",
        "sha256": sha256_file(RUNTIME_DIR / NAME)}
    manifest_path.write_bytes(json_artifact_bytes(manifest, indent=2))
    validate_weight_bundle(RUNTIME_DIR, manifest)
    print(f"promoted the key head {manifest['committed_artifacts'][NAME]['sha256'][:12]} from {path}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("candidate", type=Path)
    promote(parser.parse_args(argv).candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
