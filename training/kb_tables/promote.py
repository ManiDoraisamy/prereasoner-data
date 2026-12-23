"""Install the typed column head and the knowledgebase's word vectors into engine/data: the one writer of
engine/data/kb_table_head.{npz,json} and engine/data/kb_words/.

The candidate moves together: the typed column head (training.kb_tables.typed_head: typed_head.npz, typed_head.json,
installed as kb_table_head.npz and kb_table_head.json with each type's knowledgebase table, the one the fit's own
types name for it (typed_head.json's tables) where kb_words holds that table) and the vectors with their floors
(training.kb_tables.vectors assemble, then training.kb_tables.calibrate: kb_words/; a promotion of the head alone
reads them where they are installed, engine/data). Every type's weights, bias and threshold must be there, every type
the order names must be one of the head's, and every table with words must have a floor. weights_manifest.json pins
the files at the published revision of the weight repository, which must already hold them byte for byte
(``publish``: one commit of the changed files to the repository named in the manifest, with a token that may write it).

The vectors move alone, after the knowledgebase's words change, with ``installed`` for HEAD_DIR: the default bundle has
only vectors. If the manifest includes a typed head, every table it joins must still have words.

usage: python -m training.kb_tables.promote HEAD_DIR KB_WORDS_PARENT_DIR --revision COMMIT
       python -m training.kb_tables.promote HEAD_DIR KB_WORDS_PARENT_DIR --publish     (prints the new revision)
       python -m training.kb_tables.promote installed KB_WORDS_PARENT_DIR --publish | --revision COMMIT"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

from engine.artifact_provenance import json_artifact_bytes, load_weights_manifest, sha256_file, validate_weight_bundle
from engine.config import DATA_DIR as RUNTIME_DIR
from engine.type_order import LIKELY

FILES = ("kb_table_head.npz", "kb_words/vectors.npy", "kb_words/scale.npy", "kb_words/words.json")
COMMITTED = "kb_table_head.json"
FIT_WEIGHTS, FIT_META = "typed_head.npz", "typed_head.json"      # the fit's own names (training.kb_tables.typed_head)
_REVISION = re.compile(r"[0-9a-f]{40}")
INSTALLED = Path("installed")                                    # HEAD_DIR for a promotion of the vectors alone


def candidate(head_dir: Path, words_dir: Path) -> dict:
    """The head's installed meta: its types, thresholds, order (``hierarchy``: a type -> the types under it) and each
    type's knowledgebase table, with the fit's provenance."""
    fit = json.loads((head_dir / FIT_META).read_text(encoding="utf-8"))
    words = json.loads((words_dir / "kb_words" / "words.json").read_text(encoding="utf-8"))
    tables = {kind: table for kind, table in fit["tables"].items() if kind in fit["types"] and table in words["tables"]}
    return {"types": fit["types"], "thresholds": fit["thresholds"], "hierarchy": fit["hierarchy"], "tables": tables,
            "precision": fit["precision"], "backbone": fit["backbone"], "backbone_revision": fit["backbone_revision"],
            "head_tokens": fit["head_tokens"], "training_rows": fit["training_rows"],
            "validation_rows": fit["validation_rows"], "inputs": fit["inputs"],
            "weights_sha256": sha256_file(head_dir / FIT_WEIGHTS)}


def words_problems(words_dir: Path) -> list[str]:
    problems = []
    words = json.loads((words_dir / "kb_words" / "words.json").read_text(encoding="utf-8"))
    vectors = np.load(words_dir / "kb_words" / "vectors.npy", mmap_mode="r")
    scale = np.load(words_dir / "kb_words" / "scale.npy", mmap_mode="r")
    rows = len(words["surfaces"])
    if vectors.shape[0] != rows or scale.shape[0] != rows or len(words.get("canonicals", ())) != rows:
        problems.append("the vectors, scales, surfaces and canonical names do not hold the same rows")
    for table in words["tables"]:
        if table not in words.get("floors", {}):
            problems.append(f"{table!r} has no floor (training.kb_tables.calibrate)")
    types = set(words.get("types", {}))
    if "under" not in words:
        problems.append("the words hold no order between their types (training.kb_tables.vectors assemble: under)")
    elif not set(words["under"]) <= types or any(not set(lower) <= types for lower in words["under"].values()):
        problems.append("the order between the types names a type no column is named as")
    return problems


def gate(head_dir: Path, words_dir: Path) -> list[str]:
    if head_dir == INSTALLED:
        manifest = load_weights_manifest(RUNTIME_DIR)
        if manifest is None:
            return ["missing weights_manifest.json"]
        weights = "kb_table_head.npz" in manifest["files"]
        metadata = COMMITTED in manifest.get("committed_artifacts", {})
        if weights != metadata:
            return ["the manifest must declare both typed head files or neither"]
        if not weights:
            return words_problems(words_dir)
        if not (RUNTIME_DIR / COMMITTED).is_file():
            return [f"the installed head requires {COMMITTED}"]
        words = json.loads((words_dir / "kb_words" / "words.json").read_text(encoding="utf-8"))
        joined = json.loads((RUNTIME_DIR / COMMITTED).read_text(encoding="utf-8"))["tables"]
        gone = sorted({table for table in joined.values() if table not in words["tables"]})
        return words_problems(words_dir) + ([f"the installed head joins tables the vectors do not hold: {', '.join(gone)}"]
                                            if gone else [])
    problems = []
    meta = candidate(head_dir, words_dir)
    head = np.load(head_dir / FIT_WEIGHTS, allow_pickle=False)
    types = meta["types"]
    if head["weight"].shape[1] != len(types) or head["bias"].shape != (len(types),):
        problems.append("the head's weights do not hold its types")
    if "hidden_weight" in head.files:
        problems.append("the head has a hidden layer, which serving does not read")
    if set(meta["thresholds"]) != set(types):
        problems.append("a type has no threshold")
    low = sorted(t for t, at in meta["thresholds"].items() if at < LIKELY)
    if low:
        problems.append(f"a cut under {LIKELY} (engine/type_order.py, training/kb_tables/cuts.py): {', '.join(low)}")
    if not set(meta["hierarchy"]) <= set(types) or any(not set(under) <= set(types) for under in meta["hierarchy"].values()):
        problems.append("the order names a type the head does not have")
    return problems + words_problems(words_dir)


def _sources(head_dir: Path, words_dir: Path) -> dict[str, Path]:
    """The candidate's weight files by their name in engine/data: the vectors, and the head unless it stays installed."""
    head = {} if head_dir == INSTALLED else {"kb_table_head.npz": head_dir / FIT_WEIGHTS}
    return {**head, **{name: words_dir / name for name in FILES if name.startswith("kb_words/")}}


def publish(head_dir: Path, words_dir: Path) -> str:
    """One commit to the manifest's repository of the files that differ from those its revision holds (a commit on
    top of that revision, so the new one holds every file); its revision. What the revision holds is read from the
    repository by engine.fetch_weights.published_digests. Comparing against the manifest alone could skip an
    upload when the desired hashes have been recorded before the corresponding files were published."""
    from huggingface_hub import CommitOperationAdd, HfApi

    from engine.fetch_weights import published_digests
    manifest = json.loads((RUNTIME_DIR / "weights_manifest.json").read_text(encoding="utf-8"))
    candidate = _sources(head_dir, words_dir)
    held = published_digests(manifest["repository"], manifest["revision"], candidate)
    sources = {name: path for name, path in candidate.items() if sha256_file(path) != held.get(name)}
    if not sources:                              # the revision already holds every file
        return manifest["revision"]
    commit = HfApi(token=os.environ.get("HF_TOKEN")).create_commit(
        repo_id=manifest["repository"], repo_type="model", parent_commit=manifest["revision"],
        operations=[CommitOperationAdd(path_in_repo=name, path_or_fileobj=str(path)) for name, path in sources.items()],
        commit_message=("the knowledgebase's word vectors (training/kb_tables)" if head_dir == INSTALLED else
                        "typed column head and the knowledgebase's word vectors (training/kb_tables)"))
    return commit.oid


def _verify_published(repository: str, revision: str, expected: dict[str, str]) -> None:
    from huggingface_hub import hf_hub_download
    for name, digest in expected.items():
        if sha256_file(Path(hf_hub_download(repo_id=repository, filename=name, revision=revision))) != digest:
            raise SystemExit(f"{name} at {revision} is not the candidate's")


def _install(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=f".{destination.name}.", dir=destination.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def promote(head_dir: Path, words_dir: Path, revision: str) -> None:
    problems = gate(head_dir, words_dir)
    if problems:
        raise SystemExit("candidate rejected:\n  " + "\n  ".join(problems))
    if not _REVISION.fullmatch(revision):
        raise SystemExit("the revision must be a full 40-character commit")
    manifest_path = RUNTIME_DIR / "weights_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sources = _sources(head_dir, words_dir)
    digests = {name: sha256_file(path) for name, path in sources.items()}
    _verify_published(manifest["repository"], revision, digests)
    for name, path in sources.items():
        if path.resolve() != (RUNTIME_DIR / name).resolve():
            _install(path, RUNTIME_DIR / name)
    if head_dir != INSTALLED:
        (RUNTIME_DIR / COMMITTED).write_bytes(json_artifact_bytes(candidate(head_dir, words_dir), indent=2))
        manifest["committed_artifacts"][COMMITTED] = {
            "note": "tracked in git; the typed column head's types, thresholds, order, tables and provenance (training/kb_tables)",
            "sha256": sha256_file(RUNTIME_DIR / COMMITTED)}
    manifest["files"].update(digests)
    manifest["revision"] = revision
    manifest_path.write_bytes(json_artifact_bytes(manifest, indent=2))
    validate_weight_bundle(RUNTIME_DIR, manifest)
    print(f"promoted {', '.join(sources)} at {revision}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("head_dir", type=Path)
    parser.add_argument("words_dir", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--revision")
    action.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    if args.publish:
        problems = gate(args.head_dir, args.words_dir)
        if problems:
            raise SystemExit("candidate rejected:\n  " + "\n  ".join(problems))
        print(publish(args.head_dir, args.words_dir), flush=True)
        return 0
    promote(args.head_dir, args.words_dir, args.revision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
