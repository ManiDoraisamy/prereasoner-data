"""Create an immutable, allowlisted Cloud Build context from a clean Git HEAD."""
from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.artifact_provenance import (
    load_weights_manifest,
    validate_weight_bundle,
)

SOURCE_ALLOWLIST = (
    ".dockerignore",
    ".gcloudignore",
    "Dockerfile",
    "Dockerfile.orchestrator",
    "LICENSE",
    "THIRD_PARTY.md",
    "cloudbuild.yaml",
    "requirements.lock.txt",
    "requirements-bge-m3.lock.txt",
    "requirements-gpu.lock.txt",
    "engine",
    "db",
    "regress",
    "mcp_server",
    "orchestrator",
    "web/public/lib/upload-limits.js",      # the upload limits' one definition, read by engine/request_validation.py
)
SOURCE_SUITE_ALLOWLIST = (
    *SOURCE_ALLOWLIST,
    "tests",
    "training",
    "web",
    "sheets-addon",
    "package.json",
    "package-lock.json",
    "docs",
    ".github",
    "deploy/gcp/build_context.py",
    "deploy/gcp/release_gate.py",
    "deploy/gcp/run_hermetic_suite.sh",
    "deploy/dependency_locks.py",
    "deploy/dependency_locks.json",
    "deploy/gcp/requirements.lock.txt",
    "deploy/gcp/requirements.txt",
    "deploy/gcp/button.html",
    "deploy/gcp/deploy.sh",
    "deploy/gcp/README.md",
    "deploy/gcp/cloudshell-tutorial.md",
    "deploy/gcp/hosting_release.js",
    "infra/main.tf",
    "infra/orchestrator.tf",
    "infra/variables.tf",
    "infra/versions.tf",
    "infra/README.md",
    "spider/probe",
    "spider/README.md",
    "spider/results/RESULTS.md",
    "world_eval/run.py",
    "world_eval/cases.py",
    "README.md",
    "PRIVACY.md",
    ".gitignore",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "CITATION.cff",
    "docker-compose.yml",
    ".env.example",
    "cloudbuild.hermetic.ignore",
    "requirements-ci.txt",
    "requirements-ci.lock.txt",
    "requirements-ci-windows.lock.txt",
    "requirements.txt",
    "requirements-bge-m3.txt",
    "cloudbuild.hosting.yaml",
    "cloudbuild.orchestrator.yaml",
    "cloudbuild.sync.yaml",
    "Dockerfile.orchestrator",
    "Dockerfile.sync",
    "THIRD_PARTY.md",
    "CLAUDE.md",
    "DECISIONS.md",
    ".gitleaks.toml",
    ".python-version",
    "cloudbuild.hermetic.yaml",
    "cloudbuild.product.yaml",
    "deploy/gcp/run_product_suite.sh",
)
def chat_engine_sources() -> tuple[str, ...]:
    """The Dockerfile owns the lean engine dependency list for BOTH build paths."""
    dockerfile = (ROOT / "Dockerfile.orchestrator").read_text(encoding="utf-8")
    sources = []
    for line in dockerfile.replace("\\\n", " ").splitlines():
        words = shlex.split(line, comments=True)
        if words[:1] == ["COPY"] and words[-1:] == ["/app/engine/"]:
            for source in words[1:-1]:
                if not source.startswith("engine/") or not source.endswith(".py") or ".." in Path(source).parts:
                    raise RuntimeError("lean engine COPY requires explicit Python source files")
                sources.append(source)
    if not sources or len(sources) != len(set(sources)):
        raise RuntimeError("lean engine COPY must declare unique source files")
    return tuple(sources)


SOURCE_CHAT_ALLOWLIST = (
    ".dockerignore",
    ".gcloudignore",
    "Dockerfile.orchestrator",
    "LICENSE",
    "THIRD_PARTY.md",
    "cloudbuild.orchestrator.yaml",
    *chat_engine_sources(),
    "web/public/lib/upload-limits.js",      # the upload limits' one definition, read by engine/request_validation.py
    "mcp_server",
    "orchestrator",
    "tests",
)
SOURCE_SYNC_ALLOWLIST = (
    ".dockerignore",
    ".gcloudignore",
    "Dockerfile.sync",
    "LICENSE",
    "THIRD_PARTY.md",
    "cloudbuild.sync.yaml",
    "db",
    "engine/__init__.py",
    "engine/enrichment/__init__.py",
    "engine/enrichment/registry.py",
)
SOURCE_HOSTING_ALLOWLIST = (
    ".gcloudignore",
    "LICENSE",
    "THIRD_PARTY.md",
    "cloudbuild.hosting.yaml",
    "deploy/gcp/hosting_release.js",
    "web",
)
SUITE_TARGETS = frozenset(("engine", "release", "suite"))


def target_allowlist(target: str) -> tuple[str, ...]:
    """Return the immutable upload inventory required by a build target.

    The engine Cloud Build also invokes the live product suite, which overlays this
    source tree into the image. Keep its inputs in the build workspace while the
    Dockerfile still copies only its declared runtime files into the image.
    """
    allowlists = {
        "engine": SOURCE_SUITE_ALLOWLIST,
        "release": SOURCE_SUITE_ALLOWLIST,
        "suite": SOURCE_SUITE_ALLOWLIST,
        "chat": SOURCE_CHAT_ALLOWLIST,
        "sync": SOURCE_SYNC_ALLOWLIST,
        "hosting": SOURCE_HOSTING_ALLOWLIST,
    }
    try:
        return allowlists[target]
    except KeyError as exc:
        raise ValueError(f"unknown build target: {target}") from exc

def _git(*args: str) -> str:
    return subprocess.check_output(("git", "-C", str(ROOT), *args), text=True).strip()


def require_clean_head() -> str:
    dirty = _git("status", "--porcelain", "--untracked-files=all")
    if dirty:
        paths = ", ".join(line[3:] for line in dirty.splitlines()[:8])
        raise RuntimeError(f"release builds require a clean worktree; changed paths: {paths}")
    return _git("rev-parse", "HEAD")


def place_weight(source: Path, destination: Path) -> None:
    """A weight in a build context, which is only read: a hard link on the same volume, since a copy holds about 6 GB
    more on the disk for each build (2026-10-31), else a copy."""
    if source.stat().st_dev == destination.parent.stat().st_dev:
        destination.hardlink_to(source)
    else:
        shutil.copyfile(source, destination)


def create_context(output: Path, target: str = "engine") -> tuple[str, str]:
    commit = require_clean_head()
    allowlist = target_allowlist(target)
    if output.exists() and any(output.iterdir()):
        raise RuntimeError(f"build context must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    archive = subprocess.check_output((
        "git", "-C", str(ROOT), "archive", "--format=tar", commit,
        "--", *allowlist,
    ))
    source_files = []
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as bundle:
        for member in bundle.getmembers():
            if not (member.isfile() or member.isdir()):
                raise RuntimeError(f"unsupported archive member: {member.name}")
            destination = (output / member.name).resolve()
            if output.resolve() not in destination.parents and destination != output.resolve():
                raise RuntimeError(f"unsafe archive member: {member.name}")
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            source_files.append(member.name)
            source = bundle.extractfile(member)
            if source is None:
                raise RuntimeError(f"archive file has no content: {member.name}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source, destination.open("wb") as handle:
                shutil.copyfileobj(source, handle)
            destination.chmod(member.mode & 0o777)

    if target in {"engine", "release"}:
        data = ROOT / "engine" / "data"
        manifest = load_weights_manifest(data)
        if manifest is None:
            raise RuntimeError("engine/data/weights_manifest.json is required")
        fingerprint = validate_weight_bundle(data, manifest)
        for relative in manifest["files"]:
            source = data / relative
            destination = output / "engine" / "data" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            place_weight(source, destination)
        validate_weight_bundle(output / "engine" / "data", manifest)
        provenance = output / "engine" / "data" / "build_provenance.json"
    elif target == "sync":
        fingerprint = "source-only"
        provenance = output / "db" / "sync" / "build_provenance.json"
    elif target == "hosting":
        fingerprint = "source-only"
        provenance = output / "web" / "build_provenance.json"
    elif target == "suite":
        fingerprint = "source-only"
        provenance = output / "tests" / "build_provenance.json"
    else:
        fingerprint = "source-only"
        provenance = output / "orchestrator" / "build_provenance.json"
    provenance_record = {
        "build_target": target,
        "source_commit": commit,
        "weights_manifest_sha256": fingerprint,
    }
    if target in SUITE_TARGETS:
        provenance_record["source_files"] = sorted(source_files)
    provenance.write_text(json.dumps(provenance_record, sort_keys=True, indent=2) + "\n", encoding="ascii")
    if target == 'hosting':
        (output / 'web' / 'public' / 'release.json').write_text(
            json.dumps(provenance_record, sort_keys=True) + '\n', encoding='ascii')
    if target in SUITE_TARGETS:
        # The live/hermetic runner overlays the release source and builds its temporary Git
        # snapshot from this attested inventory. Keep it alongside the model-bundle provenance.
        suite_provenance = output / "tests" / "build_provenance.json"
        suite_provenance.parent.mkdir(parents=True, exist_ok=True)
        suite_provenance.write_text(
            json.dumps(provenance_record, sort_keys=True, indent=2) + "\n", encoding="ascii",
        )
    return commit, fingerprint


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--target", choices=("engine", "release", "suite", "chat", "sync", "hosting"),
        default="engine",
    )
    args = parser.parse_args()
    commit, fingerprint = create_context(args.output, args.target)
    print(f"build context ready: target={args.target} commit={commit} weights={fingerprint}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
