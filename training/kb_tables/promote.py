"""Install the knowledgebase-table head and the knowledgebase's word vectors into engine/data: the one writer of
engine/data/kb_table_head.{npz,json} and engine/data/kb_words/.

The candidate moves together: the head (training.kb_tables.head: kb_table_head.npz, kb_table_head.json) and the
vectors with their floors (training.kb_tables.vectors assemble, then training.kb_tables.calibrate: kb_words/). Every
class the head names but none must have words, and every table with words must have a floor. weights_manifest.json
pins the files at the published revision of the weight repository, which must already hold them byte for byte
(``publish``: one commit of the four files to the repository named in the manifest, with a token that may write it).

usage: python -m training.kb_tables.promote HEAD_DIR KB_WORDS_PARENT_DIR --revision COMMIT
       python -m training.kb_tables.promote HEAD_DIR KB_WORDS_PARENT_DIR --publish     (prints the new revision)"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

from engine.artifact_provenance import json_artifact_bytes, sha256_file, validate_weight_bundle
from engine.config import DATA_DIR as RUNTIME_DIR

FILES = ("kb_table_head.npz", "kb_words/vectors.npy", "kb_words/scale.npy", "kb_words/words.json")
COMMITTED = "kb_table_head.json"
_REVISION = re.compile(r"[0-9a-f]{40}")


def gate(head_dir: Path, words_dir: Path) -> list[str]:
    problems = []
    meta = json.loads((head_dir / "kb_table_head.json").read_text(encoding="utf-8"))
    head = np.load(head_dir / "kb_table_head.npz", allow_pickle=False)
    classes = meta["classes"]
    if head["weight"].shape[1] != len(classes) or head["bias"].shape != (len(classes),):
        problems.append("the head's weights do not hold its classes")
    if set(meta["thresholds"]) != set(classes):
        problems.append("a class has no threshold")
    words = json.loads((words_dir / "kb_words" / "words.json").read_text(encoding="utf-8"))
    vectors = np.load(words_dir / "kb_words" / "vectors.npy", mmap_mode="r")
    scale = np.load(words_dir / "kb_words" / "scale.npy", mmap_mode="r")
    rows = len(words["surfaces"])
    if vectors.shape[0] != rows or scale.shape[0] != rows or len(words.get("canonicals", ())) != rows:
        problems.append("the vectors, scales, surfaces and canonical names do not hold the same rows")
    for name in classes:
        if name != "none" and name not in words["tables"]:
            problems.append(f"the head names {name!r}, which has no words")
    for table in words["tables"]:
        if table not in words.get("floors", {}):
            problems.append(f"{table!r} has no floor (training.kb_tables.calibrate)")
    return problems


def publish(head_dir: Path, words_dir: Path) -> str:
    """One commit of the four downloaded files to the manifest's repository; its revision."""
    from huggingface_hub import CommitOperationAdd, HfApi
    manifest = json.loads((RUNTIME_DIR / "weights_manifest.json").read_text(encoding="utf-8"))
    sources = {"kb_table_head.npz": head_dir / "kb_table_head.npz",
               **{name: words_dir / name for name in FILES if name.startswith("kb_words/")}}
    commit = HfApi(token=os.environ.get("HF_TOKEN")).create_commit(
        repo_id=manifest["repository"], repo_type="model",
        operations=[CommitOperationAdd(path_in_repo=name, path_or_fileobj=str(path)) for name, path in sources.items()],
        commit_message="knowledgebase-table head and the knowledgebase's word vectors (training/kb_tables)")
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
    sources = {"kb_table_head.npz": head_dir / "kb_table_head.npz",
               **{name: words_dir / name for name in FILES if name.startswith("kb_words/")}}
    digests = {name: sha256_file(path) for name, path in sources.items()}
    _verify_published(manifest["repository"], revision, digests)
    for name, path in sources.items():
        _install(path, RUNTIME_DIR / name)
    head_meta = json_artifact_bytes(json.loads((head_dir / COMMITTED).read_text(encoding="utf-8")), indent=2)
    (RUNTIME_DIR / COMMITTED).write_bytes(head_meta)
    manifest["files"].update(digests)
    manifest["committed_artifacts"][COMMITTED] = {
        "note": "tracked in git; the knowledgebase-table head's classes, thresholds and provenance (training/kb_tables)",
        "sha256": sha256_file(RUNTIME_DIR / COMMITTED)}
    manifest["revision"] = revision
    manifest_path.write_bytes(json_artifact_bytes(manifest, indent=2))
    validate_weight_bundle(RUNTIME_DIR, manifest)
    print(f"promoted the knowledgebase-table head {digests['kb_table_head.npz'][:12]} and the word vectors "
          f"{digests['kb_words/vectors.npy'][:12]} at {revision}", flush=True)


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
