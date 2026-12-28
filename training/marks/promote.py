"""Install a fitted mark formula (training.marks.fit's candidate, data/mark.json) into engine/data/mark.json, tracked in
git and pinned in engine/data/weights_manifest.json's committed_artifacts: the one writer of engine/data/mark.json.

The candidate must name the Decisions model this checkout asks (engine/config.py DECISIONS_MODEL: a formula is fitted on
one model's probabilities), name its facts among engine/program/mark.py FEATURES, each once with its weight, three cuts
ordered inside (0, 1), and the out-of-fold scores it was fitted with (its provenance); engine/program/mark.py MarkFormula
must load it; and out of fold it must mark no more wrong answers without a warning, send no more right answers to their
retry and warn no more right answers than the formula it replaces: that formula's own features refitted on the candidate's
very rows and folds (the fit records it: "promoted features refitted"), or, for a candidate that records none, the
replaced formula's own out-of-fold scores (its provenance), or, where none is promoted, the served marks of the
references it was fitted on. References replayed under a promoted formula hold its marks, which it was fitted on: held to
them, a refit is held to an in-sample score no out-of-fold score meets; and a formula's own scores are of the answers it
was fitted on, which a change that adds answers leaves behind. The candidate's cuts hold the share of answers each mark is
given under the formula it replaces (strictness): how many answers are warned of is the owner's to move, never a refit's.

Rollback: git checkout the previous engine/data/mark.json and weights_manifest.json together.

usage: python -m training.marks.promote CANDIDATE.json"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from engine import config
from engine.artifact_provenance import json_artifact_bytes, sha256_file, validate_weight_bundle
from engine.config import DATA_DIR as RUNTIME_DIR
from engine.program.mark import FEATURES, MarkFormula

NAME = "mark.json"


def bar(candidate: dict, promoted: dict | None = None) -> dict | None:
    """The out-of-fold marks ``candidate`` must not exceed to replace ``promoted``, the formula in place: that formula's own
    out of fold; with none promoted, the bar the candidate recorded when it was promoted (its provenance's "bar") or, for
    a first formula, the served marks of its references."""
    held = (candidate.get("provenance") or {}).get("held_out") or {}
    if promoted is not None:
        return held.get("promoted features refitted") or ((promoted.get("provenance") or {}).get("held_out") or {}).get("formula")
    return held.get("bar") or held.get("served")


def strictness(formula: dict) -> dict[str, float]:
    """The share of the answers ``formula`` was fitted on that its cuts give each mark, out of its folds (its provenance's
    marks_held)."""
    held = (formula.get("provenance") or {}).get("marks_held") or {}
    return {level: count / sum(held.values()) for level, count in held.items()}


def gate(candidate: dict, promoted: dict | None = None) -> list[str]:
    """What keeps ``candidate`` from replacing ``promoted``, the formula in place (None: no formula is promoted)."""
    problems = []
    if candidate.get("model") != config.DECISIONS_MODEL:
        problems.append(f"the candidate was fitted on the probabilities of {candidate.get('model') or 'no named model'}, "
                        f"and this engine asks {config.DECISIONS_MODEL}")
    names = tuple(candidate.get("features", ()))
    if not names or any(name not in FEATURES for name in names) or len(set(names)) != len(names):
        problems.append("the candidate's features are not among engine/program/mark.py FEATURES, each once")
    if len(candidate.get("weights") or ()) != len(names):
        problems.append("the candidate holds no weight for each feature")
    held = (candidate.get("provenance") or {}).get("held_out") or {}
    served, formula = held.get("served"), held.get("formula")
    before = bar(candidate, promoted)
    if not served or not formula:
        problems.append("the candidate records no out-of-fold scores beside the served marks")
    elif not before:
        problems.append("the promoted formula records no out-of-fold scores")
    else:
        against = ("the promoted formula's features refitted on its rows," if promoted and held.get("promoted features refitted") else
                   "the promoted formula's, out of fold," if promoted else "its bar's" if held.get("bar") else "the served marks'")
        for name in ("unwarned_wrong", "right_retried", "right_warned"):
            if formula[name] > before[name]:
                problems.append(f"out of fold the formula's {name} is {formula[name]}, {against} {before[name]}")
    if promoted is not None:
        now, was = strictness(candidate), strictness(promoted)
        # a share of the answers fitted on, each a whole count: two fits at one strictness differ by the rounding alone
        problems += [f"the candidate holds {now.get(level, 0.0):.1%} of its answers {level.replace('_', ' ')}, the formula in place {share:.1%}: "
                     "a refit moves which answers carry a mark, not how many" for level, share in was.items() if abs(now.get(level, 0.0) - share) > 0.002]
    return problems


def promote(path: Path) -> None:
    candidate = json.loads(path.read_text(encoding="utf-8"))
    in_place = RUNTIME_DIR / NAME
    promoted = json.loads(in_place.read_text(encoding="utf-8")) if in_place.exists() else None
    problems = gate(candidate, promoted)
    if problems:
        raise SystemExit("candidate rejected:\n  " + "\n  ".join(problems))
    candidate["provenance"]["held_out"]["bar"] = bar(candidate, promoted)
    (candidate["provenance"].get("in_sample") or {}).pop("answers", None)     # the candidate's file keeps each answer's level, the engine's none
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
