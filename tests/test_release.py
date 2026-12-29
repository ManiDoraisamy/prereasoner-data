"""Hermetic invariants for a clean public source checkout."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _engine_container_size() -> tuple[str, str]:
    """The engine service's CPU and memory limits in infra/main.tf for its default vector source (var.vectors
    gemini-embedding-2, Option 1, the image cloudbuild.yaml builds by default), as docker run limits: the build gates run
    the image at the size production serves it."""
    main = _text("infra/main.tf")
    service = main.split('resource "google_cloud_run_v2_service" "api"', 1)[1]
    limits = service.split("limits = ", 1)[1].split("}", 1)[0]      # "{...}", or merge({...}, the GPU's)
    assert re.search(r"cpu\s*=\s*local\.engine_size\.cpus\b", limits), limits
    assert re.search(r"memory\s*=\s*local\.engine_size\.memory\b", limits), limits
    assert re.search(r'(?s)variable "vectors".*?default\s*=\s*"gemini-embedding-2"', _text("infra/variables.tf"))
    assert "_ENGINE_LOCK: requirements.lock.txt" in _text("cloudbuild.yaml")
    cpu, memory = re.search(r'(?m)^\s*engine_size\s*=\s*var\.vectors == "bge-m3" \? local\.engine_sizes\[var\.gpu\] : '
                            r'\{\s*cpus\s*=\s*"(\d+)",\s*memory\s*=\s*"(\d+)Gi"\s*\}', main).groups()
    return f"--cpus={cpu}", f"--memory={memory}g"


def test_the_engine_runs_its_model_work_on_its_vcpus():
    """The engine's model threads are its vCPUs, stated once in infra/main.tf (local.engine_size) for its CPU limit and
    PREREASONER_THREADS: on Cloud Run the container's cgroup quota understates them (645200/100000 on 8 vCPU, where 8
    threads encode 689 tokens a second and 6 encode 556, 2026-12-12), and engine/compute.py cpu_threads reads the
    stated number first. Option 1 runs no model and serves on 4 vCPU; bge-m3 on the CPU on 8."""
    main = _text("infra/main.tf")
    service = main.split('resource "google_cloud_run_v2_service" "api"', 1)[1]
    assert re.search(r'name\s*=\s*"PREREASONER_THREADS"\s*\n\s*value\s*=\s*local\.engine_size\.cpus\b', service), \
        "the engine's model threads are not its stated vCPUs"
    assert _engine_container_size() == ("--cpus=4", "--memory=8g")
    assert re.search(r'(?m)^\s*""\s*=\s*\{\s*cpus\s*=\s*"8",\s*memory\s*=\s*"16Gi"\s*\}', main)


def _version(requirements: str, package: str) -> tuple[int, ...]:
    match = re.search(rf"(?m)^{re.escape(package)}==([0-9]+(?:\.[0-9]+)+)", requirements)
    assert match, f"{package} must have an exact release pin"
    return tuple(int(part) for part in match.group(1).split("."))


def _repository_files(*, include_untracked: bool = True) -> list[str]:
    """The repository's files, relative to ROOT. Ignored local outputs (experiment folders, caches) are not
    repository content, so a scan never reads them; new unignored files count before their first commit."""
    if (ROOT / ".git").exists():
        command = ["git", "ls-files", "--cached"] + (["--others", "--exclude-standard"] if include_untracked else [])
        return subprocess.check_output(command, cwd=ROOT, text=True, encoding="utf-8").splitlines()
    provenance = json.loads(_text("tests/build_provenance.json"))
    listed = provenance.get("source_files")
    assert isinstance(listed, list) and listed, "suite archive must attest its source inventory"
    return listed


def _repository_paths(*suffixes: str, under: tuple[str, ...] = ()) -> list[Path]:
    """Existing repository files with one of these suffixes, optionally only below the given top folders."""
    return [ROOT / path for path in _repository_files()
            if path.endswith(suffixes) and (not under or path.replace("\\", "/").split("/", 1)[0] in under)
            and (ROOT / path).is_file()]


def test_public_artifact_boundary():
    tracked = _repository_files(include_untracked=False)
    folded = [path.replace("\\", "/").lower() for path in tracked]
    assert not any("spider/results/" in path and "per_example" in path for path in folded)
    assert "training/world/build_wikipedia_schema.py" not in folded
    assert not any(path.endswith((".pt", ".tfstate", ".env")) for path in folded)
    import tomllib

    # Two narrow exemptions and no other, in the one global [allowlist] gitleaks 8.24 reads (it ignores
    # [[allowlists]], 2026-10-22): the public browser configuration, and a line mapping a file name to its digest, as
    # the weight manifest does (generic-api-key reads a tokenizer file's name as a credential).
    config = tomllib.loads(_text(".gitleaks.toml"))
    assert "allowlists" not in config
    allowlist = config["allowlist"]
    assert allowlist["paths"] == ["^web/public/lib/config\\.js$"]
    assert allowlist["regexTarget"] == "line" and len(allowlist["regexes"]) == 1
    digest_line = re.compile(allowlist["regexes"][0])
    assert digest_line.match('  "readers/stage1/tokenizer.json": "' + "0" * 64 + '",')
    assert digest_line.match('+    "readers/stage2_c/tokenizer_config.json": "' + "a" * 64 + '",\n')
    assert not digest_line.match('  "github_token": "ghp_' + "a" * 36 + '",')
    assert not digest_line.match('  "api_key": "' + "0" * 63 + 'g",')
    assert not digest_line.match('  "api_key": "' + "0" * 64 + '",')        # a credential's name is no file name

    workflow = _text(".github/workflows/ci.yml")
    assert "gitleaks/gitleaks-action@e0c47f4f8be36e29cdc102c57e68cb5cbf0e8d1e" in workflow
    assert "fetch-depth: 0" in workflow


def test_the_engine_loads_the_stock_reader_before_it_serves():
    # 2026-10-26 (f2d08f5): the own-data path's model loaded on an instance's first own-data question, 191 s on a fresh
    # Cloud Run instance, and the chat's engine call timed out at 180 s. The Decisions path's stock reader (bge-m3,
    # engine/program/stock.py) loads before the server serves, after the reasoner, never beside it: a bfloat16 build set
    # torch's default dtype for the whole process, and 3fa1b46's world encoder, built meanwhile, came out in bfloat16, so
    # every own-data question failed (2026-10-27).
    import threading

    import engine.server as server

    order = []
    loading = threading.Lock()

    def warm():
        assert loading.acquire(blocking=False), "the stock reader loaded while the reasoner was being built"
        loading.release()
        order.append("warmed")

    def stock():
        # 2026-11-25: an instance's first question spent about 8 s on each stock reading while the weights it had
        # mapped were read on first use; the reader is warmed before the server serves (StockReader.warm).
        return SimpleNamespace(source=SimpleNamespace(local=False), warm=warm)

    def world():
        with loading:
            order.append("world")
            return SimpleNamespace(qw=None)

    class Server:
        def __init__(self, *args):
            order.append("serve")

        def serve_forever(self):
            pass

    saved = server.MODEL, server.DIM_MODEL, server.ENRICHMENT
    try:
        with patch("engine.knowledge.KnowledgeReasoner", world), \
                patch("engine.enrichment.EnrichmentRuntime", lambda *args, **kwargs: None), \
                patch("engine.enrichment.SnapshotStore", lambda *args: None), \
                patch("engine.dimension.DimensionModel", lambda **kwargs: None), \
                patch.object(server, "_start_knowledge_warmup", lambda: None), \
                patch.object(server, "ThreadingHTTPServer", Server), \
                patch("engine.program.stock.stock_reader", stock):
            server.main()
    finally:
        server.MODEL, server.DIM_MODEL, server.ENRICHMENT = saved
    assert order == ["world", "warmed", "serve"], order


def test_vendored_xlsx_parser_has_the_reviewed_identity():
    path = ROOT / "web/public/vendor/xlsx-0.20.3.full.min.js"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == "cc015130aa8521e7f088f88898eba949ccdcbfb38df0bd129b44b7273c3a6f41"
    assert digest in _text("THIRD_PARTY.md")


def test_spider_evaluator_supports_module_invocation():
    result = subprocess.run(
        [sys.executable, "-m", "spider.probe.full_eval", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--config" in result.stdout
    source = _text("spider/probe/full_eval.py")
    assert "json.dump(" not in source
    assert source.count("_write_json_atomic(") >= 6


def test_spider_results_fingerprint_every_source_file_a_run_executes():
    """Spider results and resume checkpoints hashed a hand-kept list of engine files. It missed
    engine/relations.py and engine/numeric.py, so a change to either left the record and the checkpoint
    unchanged (2026-10-07). Every engine and harness module the evaluator loads is fingerprinted."""
    import engine.deterministic  # noqa: F401 - the evaluator imports these inside its functions
    import engine.tables  # noqa: F401
    from engine.artifact_provenance import fingerprint_paths
    from spider.probe import full_eval

    paths = full_eval._source_paths(ROOT)
    for name in ("engine/relations.py", "engine/numeric.py", "engine/sql_dates.py", "engine/program/answer.py",
                 "engine/deterministic/emitter/sql/__init__.py", "spider/probe/full_eval.py",
                 "spider/probe/evalutil.py", "spider/probe/spider_eval.py"):
        assert name in paths, name
    fingerprinted = {Path(path).resolve() for path in paths.values()}
    homes = (ROOT / "engine", ROOT / "spider" / "probe")
    loaded = {Path(module.__file__).resolve() for module in list(sys.modules.values())
              if getattr(module, "__file__", None) and str(module.__file__).endswith(".py")}
    loaded = {path for path in loaded if any(home in path.parents for home in homes)}
    assert len(loaded) >= 20 and loaded <= fingerprinted, (len(loaded), sorted(map(str, loaded - fingerprinted)))
    # An unchanged tree yields the same contract, so --resume still matches.
    assert fingerprint_paths(paths) == fingerprint_paths(full_eval._source_paths(ROOT))


def test_spider_results_fingerprint_the_databases_they_read_and_the_model_bundle():
    """A checkpoint stayed valid when a Spider database row changed, and the contract hashed two model files but not
    the rest of the model bundle (release review, revision 2, 2026-10-07). Moving byte-identical data elsewhere keeps
    the contract."""
    import shutil
    import sqlite3

    from engine.artifact_provenance import fingerprint_paths
    from spider.probe import full_eval

    with tempfile.TemporaryDirectory() as tmp:
        here = Path(tmp, "a")
        (here / "dbs").mkdir(parents=True)
        for name in ("dev.json", "tables.json"):
            (here / name).write_text("[]", encoding="utf-8")
        def run(path, *statements):
            connection = sqlite3.connect(path)
            try:
                for statement in statements:
                    connection.execute(statement)
                connection.commit()
            finally:
                connection.close()

        for db_id in ("shop", "zoo"):
            run(here / "dbs" / f"{db_id}.sqlite", "CREATE TABLE t (v)", "INSERT INTO t VALUES (1)")

        def fingerprint(root, db_ids=("shop",)):
            return fingerprint_paths(full_eval._input_paths(root, root / "dbs", db_ids))

        before = fingerprint(here)
        assert "dbs/shop.sqlite" in before and "dbs/zoo.sqlite" not in before
        assert {"dev", "tables", "dbs/shop.sqlite"} <= before.keys()
        moved = Path(tmp, "b")
        shutil.copytree(here, moved)
        assert fingerprint(moved) == before
        run(here / "dbs" / "shop.sqlite", "UPDATE t SET v = 2")
        assert fingerprint(here)["dbs/shop.sqlite"] != before["dbs/shop.sqlite"]
    # The whole bundle is hashed by its one validator; this suite runs without the weights, so it checks the
    # contract names that validator rather than calling it.
    assert '"weight_bundle": validate_weight_bundle(DATA_DIR)' in _text("spider/probe/full_eval.py")


def test_public_weight_bundle_is_manifested_and_documented():
    manifest = json.loads(_text("engine/data/weights_manifest.json"))
    assert manifest["repository"] == "prereasoner/prereasoner-weights"
    assert re.fullmatch(r"[0-9a-f]{40}", manifest["revision"])
    # The Qwen encoder, its LoRA adapter, readout and thresholds went with the world routes (2026-12-13). The bundle
    # names its vector source (its words' "vectors"), and the engine refuses another (engine/kb_columns.py): Gemini
    # Embedding 2's (Option 1, the default VECTORS) holds the knowledgebase's words read by Gemini, their floors and the scale
    # its similarities are read on, and no model of ours; bge-m3's (Option 2) adds the typed column head and the key
    # head, and pins stock bge-m3, which the Dockerfile bakes only for it.
    from engine import config
    source = config.VECTORS
    assert {"kb_words/vectors.npy", "kb_words/scale.npy", "kb_words/words.json"} <= set(manifest["files"]), manifest["files"]
    if source == "gemini-embedding-2":
        assert set(manifest["files"]) == {"kb_words/vectors.npy", "kb_words/scale.npy", "kb_words/words.json"}, manifest["files"]
        assert "base_models" not in manifest and not {"kb_table_head.json", "key_head.json"} & set(manifest["committed_artifacts"])
        assert "stock_scale.json" in manifest["committed_artifacts"]
    else:
        assert set(manifest["files"]) == {"kb_table_head.npz", "kb_words/vectors.npy", "kb_words/scale.npy",
                                          "kb_words/words.json"}, manifest["files"]
        assert "kb_table_head.json" in manifest["committed_artifacts"]
        pinned = manifest["base_models"]["bge-m3"]["files"]
        assert {"config.json", "pytorch_model.bin", "tokenizer.json"} <= set(pinned), pinned
        assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in pinned.values()), pinned
    # No SQL-writing model is part of the runtime bundle: the Decisions API answers closed questions over options the
    # engine built, and the decoder builds every program (CLAUDE.md, SQL planner rules).
    assert "sql_proposer/adapter_model.safetensors" not in manifest["files"]
    assert not {"xiyan_sql_proposer.json", "sql_arbiter.json"} & set(manifest["committed_artifacts"])
    # Datatypes are SQL's (2026-12-02): no Schema.org vocabulary, property head or class signatures is shipped.
    assert not [name for name in (*manifest["files"], *manifest["committed_artifacts"]) if name.startswith("schema_")]

    setup_docs = "\n".join(
        _text(path)
        for path in (
            "README.md",
            "docs/GETTING_STARTED.md",
            "docs/MODEL_CARD.md",
            "engine/data/README.md",
        )
    )
    assert "https://huggingface.co/prereasoner/prereasoner-weights" in setup_docs
    assert "default weight repository is private" not in setup_docs.lower()
    card = _text("docs/HUGGING_FACE_MODEL_CARD.md")
    assert "No Hugging Face account or token is required" in card
    assert "historical training run" in card


def test_optional_backbone_revision_is_pinned_in_the_image():
    from engine.named.backbone import BACKBONES

    dockerfile = _text("Dockerfile")
    assert 'BACKBONES["bge-m3"]' in dockerfile and '["base_models"]["bge-m3"]["files"]' in dockerfile
    assert re.fullmatch(r"[0-9a-f]{40}", BACKBONES["bge-m3"].revision)


def test_published_digests_reads_the_revisions_record():
    """published_digests reads the SHA-256 the Hub records for a file in Git LFS, hashes a file kept in git itself, and
    leaves out a file the revision does not hold, all at the revision it is asked about."""
    import httpx

    from engine import fetch_weights
    revision = "6" * 40
    seen = []

    def answer(request):
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            assert request.url.path == f"/api/models/prereasoner/prereasoner-weights/paths-info/{revision}"
            assert sorted(unquote(part.split("=", 1)[1]) for part in request.content.decode().split("&")) == [
                "a.npy", "b.json", "c.npy"]
            return httpx.Response(200, json=[
                {"type": "file", "path": "a.npy", "oid": "1" * 40, "lfs": {"oid": "a" * 64}},
                {"type": "file", "path": "b.json", "oid": "2" * 40}])
        assert request.url.path == f"/prereasoner/prereasoner-weights/resolve/{revision}/b.json"
        return httpx.Response(200, content=b'{"b": 1}')

    real = httpx.Client
    with patch.object(httpx, "Client", lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs)):
        held = fetch_weights.published_digests("prereasoner/prereasoner-weights", revision, ["c.npy", "b.json", "a.npy"])
    assert held == {"a.npy": "a" * 64, "b.json": hashlib.sha256(b'{"b": 1}').hexdigest()}, held
    assert [method for method, _ in seen] == ["POST", "GET"], seen


def test_fresh_weight_fetch_stages_committed_artifacts():
    from engine.artifact_provenance import sha256_file, validate_weight_bundle
    from engine.fetch_weights import _stage_committed_artifacts

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source"
        staging = root / "staging"
        source.mkdir()
        staging.mkdir()
        (source / "ontology.json").write_text('{"version": 30}', encoding="utf-8")
        (staging / "kb_table_head.npz").write_bytes(b"public-weight")
        manifest = {
            "version": 1,
            "files": {"kb_table_head.npz": sha256_file(staging / "kb_table_head.npz")},
            "committed_artifacts": {
                "ontology.json": {"sha256": sha256_file(source / "ontology.json")}
            },
        }

        _stage_committed_artifacts(source, staging, manifest)
        assert validate_weight_bundle(staging, manifest)

        escaping_manifest = {
            "version": 1,
            "files": {},
            "committed_artifacts": {
                "../outside.json": {"sha256": "0" * 64}
            },
        }
        try:
            _stage_committed_artifacts(source, staging, escaping_manifest)
        except ValueError as exc:
            assert "not relative and safe" in str(exc)
        else:
            raise AssertionError("committed artifact staging accepted a path escape")


def test_weight_fetch_paths_follow_manifest_and_reject_path_escape():
    from engine.artifact_provenance import validate_weight_bundle
    from engine.fetch_weights import _downloadable_files, _validate_fetch_source

    manifest = {
        "files": {
            "kb_table_head.npz": "a" * 64,
            "kb_words/words.json": "b" * 64,
            "kb_words/vectors.npy": "c" * 64,
        }
    }
    assert _downloadable_files(manifest) == (
        "kb_table_head.npz", "kb_words/vectors.npy", "kb_words/words.json",
    )
    for unsafe in (
        "../outside.bin", "nested/../../outside.bin", r"nested\outside.bin",
        "C:/outside.bin", "./model.bin", "nested//file.bin", "nested/", ".",
    ):
        try:
            _downloadable_files({"files": {unsafe: "a" * 64}})
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted unsafe artifact path: {unsafe!r}")

    source_manifest = {
        "repository": "example/weights",
        "revision": "a" * 40,
    }
    _validate_fetch_source(source_manifest, "example/weights", "a" * 40)
    for repo, revision in (
        ("other/weights", "a" * 40),
        ("example/weights", "main"),
        ("example/weights", "b" * 40),
        ("example/weights", None),
    ):
        try:
            _validate_fetch_source(source_manifest, repo, revision)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted non-manifest fetch source: {repo}@{revision}")

    with tempfile.TemporaryDirectory() as directory:
        try:
            validate_weight_bundle(directory, {"version": 1, "files": {"model.bin": "not-a-hash"}})
        except RuntimeError as exc:
            assert "invalid SHA-256" in str(exc)
        else:
            raise AssertionError("accepted a manifest with a malformed artifact digest")


def test_cached_weight_fetch_does_not_silently_ignore_source_override():
    from engine.artifact_provenance import sha256_file
    from engine.fetch_weights import main

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        model = root / "model.bin"
        model.write_bytes(b"already verified")
        manifest = {
            "version": 1,
            "repository": "example/weights",
            "revision": "a" * 40,
            "files": {"model.bin": sha256_file(model)},
        }
        with (
            patch("engine.fetch_weights._MANIFEST", manifest),
            patch("engine.fetch_weights.DATA_DIR", root),
            patch("sys.argv", ["fetch_weights", "--repo", "other/weights"]),
        ):
            assert main() == 2


def test_fetch_checks_the_local_bundle_before_import_and_stops_at_a_bad_download():
    from engine.artifact_provenance import sha256_file
    from engine.fetch_weights import main

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        small, large = root / "scale.npy", root / "vectors.npy"
        small.write_bytes(b"scale")
        large.write_bytes(b"vectors")
        manifest = {
            "version": 1, "repository": "example/weights", "revision": "a" * 40,
            "files": {p.name: sha256_file(p) for p in (small, large)},
        }
        (root / "weights_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        args = ["fetch_weights", "--repo", manifest["repository"], "--revision", manifest["revision"]]
        with (
            patch("engine.fetch_weights._MANIFEST", manifest),
            patch("engine.fetch_weights.DATA_DIR", root),
            patch("sys.argv", args),
            patch.dict(sys.modules, {"huggingface_hub": None}),
        ):
            assert main() == 0  # An existing verified bundle needs no download client.
            downloads = []

            def fetch(**kwargs):
                downloads.append(kwargs["filename"])
                return str(large)  # Simulate the remote returning different bytes for the first file.

            sys.modules["huggingface_hub"] = SimpleNamespace(hf_hub_download=fetch)
            args.append("--force")
            assert main() == 2
            assert downloads == ["scale.npy"]
            assert small.read_bytes() == b"scale" and large.read_bytes() == b"vectors"
            assert not list(root.glob(".weights-*"))


def test_supported_model_stack_is_security_baseline():
    # Option 1 (the default) serves without a model of its own: no torch, transformers, peft or spaCy. Option 2's
    # stack (requirements-bge-m3.txt) is the one training and the source sync share.
    default = _text("requirements.txt")
    for package in ("torch", "transformers", "tokenizers", "safetensors", "accelerate", "peft", "spacy"):
        assert not re.search(rf"(?m)^{package}\b", default), f"Option 1 installs {package}"
    assert "en_core_web" not in default and "en_core_web" not in _text("requirements-ci.txt")
    serving = _text("requirements-bge-m3.txt")
    assert "-r requirements.txt" in serving
    training = _text("training/requirements.txt")
    assert _version(serving, "torch") >= (2, 13, 0)
    assert _version(serving, "transformers") >= (5, 10, 4)
    for package in ("torch", "transformers", "tokenizers", "safetensors"):
        assert _version(training, package) == _version(serving, package), (
            f"training and serving disagree on {package}"
        )
    # The source sync loads no model since bge-small went (2026-12-13): it installs no torch.
    sync = _text("db/sync/requirements.txt")
    assert not re.search(r"^(torch|transformers|tokenizers)\b", sync, re.M), sync
    assert _text(".python-version").strip() == "3.11"
    model_sources = "\n".join(
        path.read_text(encoding="utf-8") for path in _repository_paths(".py", under=("engine", "training"))
    )
    assert "weights_only=False" not in model_sources
    assert "allow_pickle=True" not in model_sources
    # /api/dimension is the SQL datatype readout over engine/kb_columns.py: it loads no model of its own
    dimension = _text("engine/dimension.py")
    assert "from engine.kb_columns import" in dimension
    assert "AutoModel.from_pretrained" not in dimension and "load_encoder" not in dimension
    artifact_docs = _text("engine/data/README.md")
    all_docs = "\n".join(path.read_text(encoding="utf-8") for path in _repository_paths(".md"))
    assert "weights_only=False" not in all_docs
    assert "allow_pickle=False" in artifact_docs              # the bundle's arrays load without pickles


def test_privacy_is_a_published_route_not_a_request_dialog():
    privacy = _text("web/public/privacy.html")
    assert "Vertex AI" in privacy and "Gemini" in privacy and "Google Cloud" in privacy
    assert "Anthropic" not in privacy and "Anthropic" not in _text("PRIVACY.md")
    for page in ("index.html", "reason.html", "picker.html"):
        assert 'href="/privacy"' in _text(f"web/public/{page}")
    client = (_text("web/public/lib/workbook-reference.js")
              + _text("web/public/lib/workbook-conversations.js")
              + _text("web/public/lib/workbook.js"))
    assert "external_llm_consent" not in client
    assert not re.search(
        r"confirm\([^)]*(Gemini|Vertex|consent|local-only)", client, re.IGNORECASE
    )


def test_gemini_is_always_on_in_the_deployment():
    variables = _text("infra/variables.tf")
    main = _text("infra/main.tf")
    orchestrator_tf = _text("infra/orchestrator.tf")
    # No switch (owner, 2026-11-20): no variable, local or service environment turns Gemini off.
    assert "external_llm" not in (variables + main + orchestrator_tf).lower()
    assert "LLM_ENABLED" not in (main + orchestrator_tf)
    # The engine's Vertex AI grant and API are unconditional.
    vertex = main.split('resource "google_project_iam_member" "run_vertex_ai"', 1)[1].split("\n}", 1)[0]
    assert not re.search(r"^\s*count\s*=", vertex, re.MULTILINE) and 'role    = "roles/aiplatform.user"' in vertex
    apis = main.split("required_apis = [", 1)[1].split("]", 1)[0]
    for api in ("aiplatform.googleapis.com", "generativelanguage.googleapis.com", "apikeys.googleapis.com"):
        assert f'"{api}"' in apis
    # The engine, and only the engine, receives the Decisions API key from Secret Manager.
    assert 'resource "google_secret_manager_secret" "gemini_api_key"' in main
    assert 'secret_id = "${var.service_name}-gemini-api-key"' in main
    assert "secret_data = google_apikeys_key.gemini.key_string" in main
    assert 'service = "generativelanguage.googleapis.com"' in main.split('resource "google_apikeys_key" "gemini"', 1)[1]
    accessor = main.split('resource "google_secret_manager_secret_iam_member" "run_gemini_api_key"', 1)[1].split("\n}", 1)[0]
    assert "google_secret_manager_secret.gemini_api_key.id" in accessor
    assert "serviceAccount:${google_service_account.run.email}" in accessor
    engine = main.split('resource "google_cloud_run_v2_service" "api"', 1)[1].split('resource "', 1)[0]
    key_env = engine.split('name = "GOOGLE_API_KEY"', 1)[1].split("env {", 1)[0]
    assert "secret  = local.gemini_api_key_secret_id" in key_env and 'version = "latest"' in key_env
    assert "gemini_api_key_secret_id      = google_secret_manager_secret.gemini_api_key.secret_id" in main
    assert "google_secret_manager_secret_iam_member.run_gemini_api_key" in engine
    assert "GOOGLE_API_KEY" not in orchestrator_tf and "gemini_api_key" not in orchestrator_tf
    assert "anthropic" not in (variables + main + orchestrator_tf).lower()
    assert 'resource "google_secret_manager_secret" "dataset_attestation"' in main
    assert 'name = "DATASET_ATTESTATION_KEY"' in main
    assert 'name = "DATASET_ATTESTATION_KEY"' in orchestrator_tf
    assert "local.dataset_attestation_secret_id" in main
    assert "local.dataset_attestation_secret_id" in orchestrator_tf
    assert 'resource "google_secret_manager_secret_iam_member" "chat_dataset_attestation"' in orchestrator_tf
    assert "engine/dataset_attestation.py" in _text("Dockerfile.orchestrator")
    from deploy.gcp.build_context import SOURCE_CHAT_ALLOWLIST
    assert "engine/dataset_attestation.py" in SOURCE_CHAT_ALLOWLIST


def test_a_build_context_links_its_weights_when_it_can():
    """Each release build held another 6 GB on the disk, which only the upload reads (2026-10-31)."""
    import os
    import tempfile
    from pathlib import Path

    from deploy.gcp.build_context import place_weight
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "source.pt"
        source.write_bytes(b"weights")
        linked = Path(directory) / "linked.pt"
        place_weight(source, linked)
        assert linked.read_bytes() == b"weights" and os.path.samefile(source, linked)

        class OtherVolume:
            def __init__(self, path):
                self.path = path

            def stat(self):
                class Stat:
                    st_dev = source.stat().st_dev + 1
                return Stat()

        copied = Path(directory) / "copied.pt"

        class Destination(type(copied)):
            parent = OtherVolume(Path(directory))

        place_weight(source, Destination(copied))
        assert copied.read_bytes() == b"weights" and not os.path.samefile(source, copied)


def test_orchestrator_prompt_owns_generic_question_fidelity():
    prompt = _text("orchestrator/system_prompt.py")
    orchestrator = _text("orchestrator/orchestrator.py")
    live_test = _text("tests/test_orchestrator.py")
    release_guide = _text("docs/OPEN_SOURCE_RELEASE.md")

    flat = " ".join(prompt.split())                      # the rules' words, not their line wrapping
    assert "call the tool with their EXACT words" in flat
    assert "add NOTHING from earlier turns" in flat
    assert "Carry over EVERY qualifier from the conversation — currency, time period, top-N, filters" in flat
    assert "currency_conversion_target" not in orchestrator
    assert "REQUIRE_ORCHESTRATOR_TESTS" in live_test
    assert "REQUIRE_ORCHESTRATOR_TESTS" in release_guide


def test_wikidata_precreator_is_non_destructive():
    builder = _text("db/sync/build_wikipedia.py")
    assert "DROP TABLE" not in builder
    assert "DROP SCHEMA" not in builder
    assert "--force" not in builder and "--yes" not in builder


def test_local_documentation_links_resolve():
    missing = []
    # release-review/ keeps review reports as their authors wrote them, linking to the author's own checkout and
    # artifacts (C:/work/..., a temp folder): records of a review, not documents to navigate.
    ignored_parts = {".git", ".terraform", ".venv", "venv", "node_modules", "site-packages", "release-review"}
    for document in _repository_paths(".md"):
        if any(part.lower() in ignored_parts for part in document.relative_to(ROOT).parts):
            continue
        for raw in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document.read_text(encoding="utf-8")):
            target = raw.strip().strip("<>")
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0].split(' "', 1)[0]
            # release-review/ is no part of the release build context, so a link into it resolves here and fails
            # inside the engine build (3ef82c4's build, 2026-10-11): name the report as a path instead.
            into_reviews = "release-review" in {part.lower() for part in (document.parent / unquote(target)).resolve().parts}
            if target and (into_reviews or not (document.parent / unquote(target)).exists()):
                missing.append(f"{document.relative_to(ROOT)} -> {target}")
    assert not missing, "missing local documentation links:\n" + "\n".join(missing)


def test_public_test_imports_do_not_require_model_stack():
    script = r'''
import builtins

real_import = builtins.__import__
blocked = {"torch", "transformers", "peft", "spacy"}

def import_without_model_stack(name, *args, **kwargs):
    if name.split(".", 1)[0] in blocked:
        raise ModuleNotFoundError(f"blocked optional model dependency: {name}")
    return real_import(name, *args, **kwargs)

builtins.__import__ = import_without_model_stack
import engine.knowledge
import engine.server
from engine.knowledge_query import KnowledgeQuery
assert KnowledgeQuery and engine.server
'''
    subprocess.run([sys.executable, "-c", script], cwd=ROOT, check=True)


def test_documentation_has_one_status_entrypoint():
    root = _text("README.md")
    index = _text("docs/README.md")
    architecture = _text("docs/ARCHITECTURE.md")
    roadmap = _text("docs/KNOWLEDGE_ENRICHMENT_ROADMAP.md")
    marketing = _text("docs/MARKETING_WEBSITE_REVIEW.md")

    assert "docs/README.md" in root
    for state in ("Current", "Opt-in", "External", "Planned"):
        assert f"**{state}**" in index
    assert "current runtime architecture" in architecture
    assert "pending migration" in architecture
    assert "mixed implementation ledger and forward roadmap" in roadmap
    assert "read-only" in marketing and "does not authorize changes" in marketing


def test_runpod_cuda_floor_admits_newer_hosts_and_rejects_old_or_unavailable_versions():
    from training.tools import runpod_api
    with patch.object(runpod_api, "CUDA_VERSIONS", []), patch.object(runpod_api, "MIN_CUDA", "12.8"):
        assert runpod_api.cuda_constraints() == {"minCudaVersion": "12.8"}
    with patch.object(runpod_api, "CUDA_VERSIONS", ["13.2"]):
        assert runpod_api.cuda_constraints() == {"allowedCudaVersions": ["13.2"]}
    with patch.object(runpod_api, "CUDA_VERSIONS", []), patch.object(runpod_api, "MIN_CUDA", "invalid"):
        try:
            runpod_api.cuda_constraints()
        except ValueError:
            pass
        else:
            raise AssertionError("invalid CUDA floor must fail before allocation")


def test_runpod_training_is_an_owned_bounded_lease():
    from training.tools import runpod_api

    events = []
    create_bodies = []

    def fake_rest(method, path, body=None, timeout=90, key=None):
        events.append((method, path))
        if method == "POST":
            create_bodies.append(body)
            return 201, {"id": "pod-1"}
        if method == "GET":
            return 200, {"status": "RUNNING", "ssh": {"direct": {"host": "127.0.0.1", "port": 22, "username": "root"}}}
        return 204, None

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api, "STATE", Path(directory) / "active.json"), \
            patch.object(runpod_api, "rest", side_effect=fake_rest), \
            patch.object(runpod_api, "pubkey", return_value="ssh-ed25519 test"), \
            patch.object(runpod_api.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 60)):
        try:
            runpod_api.run_lease(1, ["python", "train.py"])
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError("training timeout was swallowed")
        assert events[-1] == ("DELETE", "/pods/pod-1")
        assert not runpod_api.STATE.exists()
        body = create_bodies[0]
        assert "terminateAfter" not in body
        assert body["image"] == runpod_api.IMAGE and "@sha256:" in body["image"]
        guard = body["cmd"][-1]
        assert "sleep 60; until curl" in guard and "do sleep 30; done" in guard
        assert 'https://api.runpod.io/v2/pods/$RUNPOD_POD_ID' in guard
        assert 'Authorization: Bearer $RUNPOD_API_KEY' in guard
        assert "--connect-timeout 10 --max-time 30" in guard
        assert "HF_TOKEN" not in body["env"]
        assert body["gpu"]["minCudaVersion"] == "12.8"
        assert body["ports"] == ["22/tcp"] and body["startSsh"] is True
        assert runpod_api.REST == "https://api.runpod.io/v2"

    assert not (ROOT / "training/data/pod_id.txt").exists()
    source = _text("training/tools/runpod_api.py")
    assert "finally:" in source and "--keep" in source and "max_minutes * 60" in source
    assert '"cmd"' in source and "until curl -fsS" in source
    assert '"terminateAfter"' not in source
    assert "@sha256:" in source
    for seconds in (0, -1, runpod_api.MAX_LEASE_MINUTES * 60 + 1, True):
        try:
            runpod_api.termination_guard(seconds)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid independent guard deadline accepted")


def test_runpod_long_lease_requires_whole_duration_budget_and_verifies_guard_replacement():
    import shlex
    import time
    from types import SimpleNamespace
    from training.tools import runpod_api

    for minutes, hourly, total in ((361, None, None), (361, 2, None), (361, 2, 10), (30, 2, -1)):
        with patch.object(runpod_api, "reconcile") as reconcile:
            try:
                runpod_api.run_lease(minutes, [], max_hourly_cost=hourly, max_total_cost=total)
            except ValueError:
                pass
            else:
                raise AssertionError("unbounded compute reservation accepted")
            reconcile.assert_not_called()
    active = {"pod_id": "owned", "token": "mine", "created_at": int(time.time()), "max_minutes": 60}
    with tempfile.TemporaryDirectory() as folder, \
            patch.object(runpod_api, "STATE", Path(folder) / "state.json"), \
            patch.object(runpod_api, "rest", return_value=(200, {"name": "prereasoner-train-mine", "cost": 1.79})):
        runpod_api.STATE.write_text(json.dumps(active))
        def arm(command, **kwargs):
            parts = shlex.split(command[-1]); script, params = parts[2], json.loads(parts[3])
            compile(script, "pod-local-guard", "exec")
            assert script.index("subprocess.Popen") < script.index("os.kill(old")
            assert "'/proc/1/environ'" in script and "provider_scoped_auth_verified" in script
            assert params["command"].startswith("sleep 198000; until curl")
            return SimpleNamespace(stdout=json.dumps({**{k: v for k, v in params.items() if k != "command"},
                                                       "provider_scoped_auth_verified": True, "guard_pid": 123}))
        with patch.object(runpod_api.subprocess, "run", side_effect=arm):
            deadline = runpod_api.renew_owned_deadline(["ssh", "owned"], active, 3300, 1.8, 99)
        saved = json.loads(runpod_api.STATE.read_text())
        assert saved["created_at"] + saved["max_minutes"] * 60 == deadline
        assert saved["renewal"]["guard_pid"] == 123 and saved["token"] == "mine"
        with patch.object(runpod_api, "rest", return_value=(200, {"name": "foreign", "cost": 1.79})), \
                patch.object(runpod_api.subprocess, "run") as run:
            try:
                runpod_api.renew_owned_deadline(["ssh", "owned"], active, 3300, 1.8, 99)
            except RuntimeError:
                pass
            else:
                raise AssertionError("foreign resource renewal accepted")
            run.assert_not_called()


def test_runpod_reconciliation_reads_every_v2_page_and_only_terminates_its_owner():
    from training.tools import runpod_api
    calls = []
    def request(method, path, body=None):
        calls.append((method, path))
        if path == "/pods":
            return 200, {"pods": [{"id": "foreign", "name": "prereasoner-train-other"}],
                         "pagination": {"hasNextPage": True, "nextCursor": "next/token"}}
        if path == "/pods?cursor=next%2Ftoken":
            return 200, {"pods": [{"id": "owned", "name": "prereasoner-train-mine"}],
                         "pagination": {"hasNextPage": False, "nextCursor": None}}
        assert (method, path) == ("DELETE", "/pods/owned")
        return 204, None
    with tempfile.TemporaryDirectory() as folder, \
            patch.object(runpod_api, "STATE", Path(folder) / "state.json"), \
            patch.object(runpod_api, "rest", side_effect=request):
        runpod_api.STATE.write_text(json.dumps({"pending_token": "mine"}))
        runpod_api.reconcile()
        assert not runpod_api.STATE.exists()
        assert ("DELETE", "/pods/foreign") not in calls
        assert calls[-1] == ("DELETE", "/pods/owned")


def test_runpod_capacity_retry_preserves_priority_but_never_retries_a_lost_creation():
    from training.tools import runpod_api
    with tempfile.TemporaryDirectory() as folder, \
            patch.object(runpod_api, "STATE", Path(folder) / "state.json"), \
            patch.object(runpod_api, "GPU_PRIORITY", ["first", "second"]), \
            patch.object(runpod_api, "pubkey", return_value="key"):
        requested = []
        def request(method, path, body):
            requested.append(body["gpu"]["id"])
            return (503, {"detail": "No available instances"}) if len(requested) == 1 else (201, {"id": "owned"})
        with patch.object(runpod_api, "rest", side_effect=request):
            assert runpod_api.create(1) == "owned" and requested == ["first", "second"]
        with patch.object(runpod_api, "rest", return_value=(-1, "response lost")) as request:
            try:
                runpod_api.create(1)
            except RuntimeError:
                pass
            else:
                raise AssertionError("a lost POST response must preserve reconciliation state")
            assert request.call_count == 1 and json.loads(runpod_api.STATE.read_text())["pending_token"]


def test_runpod_training_volume_and_cache_size_preserve_the_owned_lease():
    from training.tools import runpod_api

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api, "STATE", Path(directory) / "active.json"), \
            patch.object(runpod_api, "rest", return_value=(201, {"id": "owned"})) as rest, \
            patch.object(runpod_api, "pubkey", return_value="ssh-ed25519 test"):
        assert runpod_api.create(30, network_volume_id="volume", data_center_id="verified-dc",
                                 container_disk_gb=100) == "owned"
        body = rest.call_args.args[2]
        assert body["mounts"]["network"][0]["volumeId"] == "volume" and body["dataCenterIds"] == ["verified-dc"]
        assert body["mounts"]["network"][0]["path"] == "/workspace" and body["disk"] == 100
        assert "sleep 1800" in body["cmd"][-1]
        runpod_api.STATE.unlink()
        rest.reset_mock()
        for args in ({"network_volume_id": "volume"}, {"data_center_id": "dc"},
                     {"container_disk_gb": 0}, {"container_disk_gb": True}):
            try:
                runpod_api.create(30, **args)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid training placement/cache size admitted")
            assert not runpod_api.STATE.exists()
        rest.assert_not_called()


def test_runpod_cleanup_failure_does_not_hide_training_failure():
    from training.tools import runpod_api

    def fake_rest(method, path, body=None, timeout=90, key=None):
        if method == "POST":
            return 201, {"id": "pod-2"}
        if method == "GET":
            return 200, {"status": "RUNNING", "ssh": {"direct": {"host": "127.0.0.1", "port": 22, "username": "root"}}}
        return 503, "provider unavailable"

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api, "STATE", Path(directory) / "active.json"), \
            patch.object(runpod_api, "rest", side_effect=fake_rest), \
            patch.object(runpod_api, "pubkey", return_value="ssh-ed25519 test"), \
            patch.object(runpod_api.time, "sleep"), \
            patch.object(runpod_api.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 60)):
        try:
            runpod_api.run_lease(1, ["python", "train.py"])
        except subprocess.TimeoutExpired:
            pass
        else:
            raise AssertionError("cleanup failure masked or swallowed the training timeout")
        assert runpod_api.STATE.exists(), "unconfirmed termination must retain recovery state"


def test_runpod_price_cap_terminates_before_any_work():
    from training.tools import runpod_api

    with patch.object(runpod_api, "reconcile"), \
            patch.object(runpod_api, "create", return_value="pod-price"), \
            patch.object(runpod_api, "rest", return_value=(200, {"cost": 3.0})), \
            patch.object(runpod_api, "terminate") as terminate, \
            patch.object(runpod_api, "poll") as poll:
        try:
            runpod_api.run_lease(30, [], max_hourly_cost=2.0)
        except RuntimeError as exc:
            assert "price" in str(exc)
        else:
            raise AssertionError("a pod above the approved hourly cap was used")
        terminate.assert_called_once_with("pod-price")
        poll.assert_not_called()
    with patch.object(runpod_api, "create") as create:
        for price in (float("nan"), float("inf"), -1.0):
            try:
                runpod_api.run_lease(30, [], max_hourly_cost=price)
            except ValueError:
                pass
            else:
                raise AssertionError(f"invalid hourly cap accepted: {price}")
        create.assert_not_called()


def test_runpod_failed_command_downloads_before_termination():
    from training.tools import runpod_api

    events = []

    def run(command, **kwargs):
        if command[-1].startswith("find "):
            return subprocess.CompletedProcess(command, 0, stdout="result.log\t1\n")
        raise subprocess.CalledProcessError(1, "ssh")

    def transfer(command, remaining, attempts=3, size=0):
        Path(command[-1]).write_text("x")
        events.append("download")

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api, "reconcile"), \
            patch.object(runpod_api, "create", return_value="pod-recover"), \
            patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
            patch.object(runpod_api.subprocess, "run", side_effect=run), \
            patch.object(runpod_api, "_run_transfer", side_effect=transfer), \
            patch.object(runpod_api, "terminate",
                         side_effect=lambda *args: events.append("terminate")):
        try:
            runpod_api.run_lease(30, ["false"], downloads=(
                ("/root/result", str(Path(directory) / "result")),))
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("the failed remote command was swallowed")
    assert events == ["download", "terminate"], events


def test_runpod_command_that_runs_out_leaves_time_to_recover_its_artifacts():
    # 2026-11-13: two named-reader runs on slow cards trained to the lease's end; recovery then found the lease expired
    # and brought nothing back, not even the training log. The command now stops with a reserve of the lease left.
    from training.tools import runpod_api

    clock = [1000.0]
    events = []

    def run_detached(ssh, command, remaining):      # the poll loop: a minute at a time until its time is over
        while True:
            clock[0] += 60
            remaining()

    def run(command, **kwargs):
        if command[-1].startswith("find "):
            return subprocess.CompletedProcess(command, 0, stdout="train.log\t1\n")
        return subprocess.CompletedProcess(command, 0, stdout="")

    def transfer(command, remaining, attempts=3, size=0):
        remaining()
        Path(command[-1]).write_text("x")
        events.append("download")

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api.time, "monotonic", side_effect=lambda: clock[0]), \
            patch.object(runpod_api, "reconcile"), \
            patch.object(runpod_api, "create", return_value="pod-slow"), \
            patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
            patch.object(runpod_api, "_run_detached", side_effect=run_detached), \
            patch.object(runpod_api.subprocess, "run", side_effect=run), \
            patch.object(runpod_api, "_run_transfer", side_effect=transfer), \
            patch.object(runpod_api, "terminate", side_effect=lambda *args: events.append("terminate")):
        try:
            runpod_api.run_lease(30, ["train"], downloads=(("/workspace/out", str(Path(directory) / "out")),))
        except TimeoutError:
            pass
        else:
            raise AssertionError("a command past its time was not stopped")
    assert events == ["download", "terminate"], events
    assert clock[0] - 1000.0 <= 20 * 60, "the command ran into the reserve"


def test_runpod_resume_requires_ownership_and_never_creates_a_pod():
    import time

    from training.tools import runpod_api

    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory) / "state.json"
        state.write_text(json.dumps({"pod_id": "pod-owned", "token": "owned",
                                     "created_at": time.time(), "max_minutes": 30}),
                         encoding="utf-8")
        with patch.object(runpod_api, "STATE", state), \
                patch.object(runpod_api, "reconcile"), \
                patch.object(runpod_api, "create") as create, \
                patch.object(runpod_api, "rest",
                             return_value=(200, {"name": "prereasoner-train-owned"})), \
                patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
                patch.object(runpod_api, "terminate") as terminate:
            assert runpod_api.run_lease(30, [], resume=True) == "pod-owned"
            create.assert_not_called()
            terminate.assert_called_once_with("pod-owned")
        with patch.object(runpod_api, "STATE", state), \
                patch.object(runpod_api, "reconcile"), \
                patch.object(runpod_api, "rest", return_value=(200, {"name": "another-owner"})), \
                patch.object(runpod_api, "terminate") as terminate:
            try:
                runpod_api.run_lease(30, [], resume=True)
            except RuntimeError as exc:
                assert "ownership" in str(exc)
            else:
                raise AssertionError("resumed a pod this state file does not own")
            terminate.assert_not_called()


def test_runpod_downloads_match_the_pods_files_before_termination():
    # 2026-10-21: scp returned success with 223 MB of a stage-2 run's 668 MB small.pt, the lease terminated the pod,
    # and the weights were lost. Every downloaded file is now compared with the pod's size and re-fetched when it
    # differs; a file still short keeps the pod for another pull instead of deleting it.
    from training.tools import runpod_api

    def lease(remote_sizes, writes):
        events = []
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out"

            def transfer(command, remaining, attempts=3, size=0):
                written = writes.pop(0) if writes else 0
                Path(command[-1]).write_bytes(b"x" * written)
                events.append(("transfer", written))

            listing = "".join(f"{name}\t{size}\n" for name, size in remote_sizes.items())
            with patch.object(runpod_api, "reconcile"), \
                    patch.object(runpod_api, "create", return_value="pod-verify"), \
                    patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
                    patch.object(runpod_api.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], 0, stdout=listing)), \
                    patch.object(runpod_api, "_run_transfer", side_effect=transfer), \
                    patch.object(runpod_api, "terminate", side_effect=lambda *args: events.append("terminate")):
                try:
                    runpod_api.run_lease(30, [], downloads=(("/workspace/out", str(out)),))
                except runpod_api.IncompleteDownload as exc:
                    events.append(("incomplete", str(exc)))
        return events

    # A truncated file is fetched again, and the lease ends normally once it matches.
    events = lease({"stage2/small.pt": 10}, [4, 10])
    assert events == [("transfer", 4), ("transfer", 10), "terminate"], events
    # A file that stays short keeps the pod: three tries, no termination, the shortfall named.
    events = lease({"stage2/small.pt": 10}, [4, 4, 4, 4])
    assert [e for e in events if e == "terminate"] == [], events
    assert events[-1][0] == "incomplete" and "4 of 10 bytes" in events[-1][1], events
    # Contrast: a complete download is checked once and terminated as before.
    assert lease({"stage2/small.pt": 10}, [10]) == [("transfer", 10), "terminate"]


class _FakePod:
    """subprocess.run standing in for ssh and scp, with a folder as the pod's disk: `find`, `mkdir`, the gzip steps and
    scp behave as the real ones do, scp -r nesting inside a folder that exists. ``on_scp(source, target, timeout)``, when
    set, runs before each copy: it may raise, or write a short file and return True to say the copy happened. Every scp
    is kept in ``scps`` as (command, timeout)."""

    def __init__(self, disk):
        self.disk = Path(disk)
        self.scps = []
        self.on_scp = None
        self.gzip_works = True
        self.exit_status = "0"
        self.listing_fails = None

    def file(self, path, content=b"x"):
        target = self.disk / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def path(self, remote):
        return self.disk / remote.split(":", 1)[-1].lstrip("/")

    def run(self, command, **kwargs):
        from training.tools import runpod_api

        if command[0] == "scp":
            return self._scp(command, kwargs.get("timeout"))
        remote, stdout = command[-1], ""
        if remote.startswith("find "):
            if self.listing_fails:
                raise self.listing_fails
            root = self.path(shlex.split(remote)[1])
            stdout = "".join(f"{file.relative_to(root).as_posix()}\t{file.stat().st_size}\n"
                             for file in sorted(root.rglob("*")) if file.is_file())
        elif remote.startswith("mkdir "):
            for folder in shlex.split(remote)[3:]:
                self.path(folder).mkdir(parents=True, exist_ok=True)
        elif remote.startswith(f"cat {runpod_api.EXIT_FILE}"):
            stdout = self.exit_status
        elif " gzip -1 -c -- " in remote and self.gzip_works:
            for path in re.findall(r"gzip -1 -c -- (\S+) >", remote):
                packed = self.path(path)
                packed.with_name(packed.name + ".gz").write_bytes(gzip.compress(packed.read_bytes(), 1))
        return subprocess.CompletedProcess(command, 0, stdout=stdout)

    def _scp(self, command, timeout):
        self.scps.append((command, timeout))
        downloading = "@" in command[-2]
        source = self.path(command[-2]) if downloading else Path(command[-2])
        target = Path(command[-1]) if downloading else self.path(command[-1])
        if self.on_scp and self.on_scp(source, target, timeout):
            return subprocess.CompletedProcess(command, 0)
        if source.is_dir():
            if "-r" not in command:
                raise subprocess.CalledProcessError(1, command)
            shutil.copytree(source, target / source.name if target.exists() else target, dirs_exist_ok=True)
        else:
            shutil.copyfile(source, target)
        return subprocess.CompletedProcess(command, 0)


def _lease_on(pod, argv, minutes=120):
    """The ``lease`` command on ``pod``: (its exit code or what it raised, whether it terminated the pod)."""
    from training.tools import runpod_api

    with patch.object(runpod_api, "reconcile"), \
            patch.object(runpod_api, "create", return_value="pod-fake"), \
            patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
            patch.object(runpod_api, "credentials", return_value=("test-key", "")), \
            patch.object(runpod_api, "POLL_SECONDS", 0), \
            patch.object(runpod_api.time, "sleep"), \
            patch.object(runpod_api.subprocess, "run", side_effect=pod.run), \
            patch.object(runpod_api, "terminate") as terminate:
        try:
            code = runpod_api.main(["lease", "--max-minutes", str(minutes), *argv, "--", "true"])
        except BaseException as exc:  # noqa: BLE001 - what the old lease let through is the test's subject
            code = exc
    return code, terminate.called


def test_a_download_that_stops_after_the_command_succeeded_keeps_the_pod():
    # 2026-11-01: readers_v17b's small.pt and all four readers_v17a folds' outputs were on their pods when a download
    # hit scp's flat 15 minutes. TimeoutExpired is no IncompleteDownload, so the lease terminated the pods after hours of
    # paid training. Whatever stops a download once the command succeeded, the pod stays and the exit says so.
    from training.tools import runpod_api

    def stopped(failure, listing_fails=None):
        with tempfile.TemporaryDirectory() as directory:
            pod = _FakePod(Path(directory) / "pod")
            pod.file("/workspace/out/stage2/small.pt", b"weights")
            pod.listing_fails = listing_fails

            def stop(source, target, timeout):
                raise failure

            pod.on_scp = stop
            return _lease_on(pod, ["--download", "/workspace/out", str(Path(directory) / "out")])

    for failure in (subprocess.TimeoutExpired("scp", 900), subprocess.CalledProcessError(255, "scp"),
                    OSError("no space left"), RuntimeError("anything else"), KeyboardInterrupt()):
        code, terminated = stopped(failure)
        assert not terminated, f"{failure!r} terminated the pod holding the only copy"
        assert code == runpod_api.INCOMPLETE_EXIT, f"{failure!r} ended the lease with {code!r}"
    code, terminated = stopped(None, listing_fails=subprocess.TimeoutExpired("ssh", 120))
    assert not terminated and code == runpod_api.INCOMPLETE_EXIT, (code, terminated)

    # Contrast: a command that failed has no finished work to protect: its pod goes, after its files come back.
    with tempfile.TemporaryDirectory() as directory:
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/out/stage2.log", b"failed")
        pod.exit_status = "4"
        out = Path(directory) / "out"
        code, terminated = _lease_on(pod, ["--download", "/workspace/out", str(out)])
        assert terminated and isinstance(code, subprocess.CalledProcessError), (code, terminated)
        assert (out / "stage2.log").read_bytes() == b"failed"
    # Contrast: a whole download ends the lease as before, and a file of the same size from before this lease's command
    # is not taken for what the command made.
    with tempfile.TemporaryDirectory() as directory:
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/out/stage2/small.pt", b"weights")
        out = Path(directory) / "out"
        (out / "stage2").mkdir(parents=True)
        (out / "stage2" / "small.pt").write_bytes(b"earlier")
        assert _lease_on(pod, ["--download", "/workspace/out", str(out)]) == (0, True)
        assert (out / "stage2" / "small.pt").read_bytes() == b"weights"


def test_a_kept_pod_is_finished_by_a_resumed_lease_with_no_command():
    # What a kept pod is for, on any job: the same download again, bringing back only what is missing, then the pod's
    # termination.
    import time

    from training.tools import runpod_api

    with tempfile.TemporaryDirectory() as directory:
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/out/fold0/best.json", b"{}")
        pod.file("/workspace/out/fold0/calibration_outputs.jsonl", b"held out")
        out = Path(directory) / "out"
        (out / "fold0").mkdir(parents=True)
        (out / "fold0" / "best.json").write_bytes(b"{}")
        state = Path(directory) / "state.json"
        state.write_text(json.dumps({"pod_id": "pod-kept", "token": "kept", "created_at": time.time(), "max_minutes": 30}),
                         encoding="utf-8")
        with patch.object(runpod_api, "STATE", state), \
                patch.object(runpod_api, "rest", return_value=(200, {"name": "prereasoner-train-kept"})), \
                patch.object(runpod_api, "poll", return_value=("127.0.0.1", 22)), \
                patch.object(runpod_api.subprocess, "run", side_effect=pod.run), \
                patch.object(runpod_api, "terminate") as terminate:
            assert runpod_api.run_lease(30, [], downloads=(("/workspace/out", str(out)),), resume=True) == "pod-kept"
        terminate.assert_called_once_with("pod-kept")
        assert (out / "fold0" / "calibration_outputs.jsonl").read_bytes() == b"held out"
        assert [command[-2].rsplit("/", 1)[-1] for command, _ in pod.scps] == ["calibration_outputs.jsonl"]


def test_a_transfers_time_limit_follows_the_files_size():
    # A flat 15 minutes could never bring a 730 MB small.pt from a host moving about 80 KB/s (2026-11-01).
    from training.tools import runpod_api

    size = 64 * 1024 * 1024
    with tempfile.TemporaryDirectory() as directory:
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/out/best.json", b"{}")
        with open(pod.file("/workspace/out/weights.bin"), "r+b") as weights:
            weights.truncate(size)
        code, terminated = _lease_on(pod, ["--download", "/workspace/out", str(Path(directory) / "out")])
        assert (code, terminated) == (0, True), (code, terminated)
    limits = [timeout for _, timeout in pod.scps]
    assert max(limits) > 15 * 60, f"a {size:,}-byte file is still held to the flat 15 minutes: {limits}"
    assert max(limits) == size / runpod_api.TRANSFER_BYTES_PER_SECOND
    assert min(limits) == runpod_api.TRANSFER_FLOOR_SECONDS, "a small file keeps the floor"
    assert runpod_api._transfer_seconds(2 * size) == 2 * runpod_api._transfer_seconds(size)
    # The lease's own deadline still bounds it.
    with patch.object(runpod_api.subprocess, "run") as run:
        runpod_api._run_transfer(["scp", "source", "target"], lambda: 100.0, size=size)
    assert run.call_args.kwargs["timeout"] == 100.0

    # And a download leaves time to pull the files another way: a pod kept with its deadline at hand goes to its watchdog
    # with them, so a file that cannot arrive stops short of that.
    def stopped_with(minutes):
        with tempfile.TemporaryDirectory() as directory:
            pod = _FakePod(Path(directory) / "pod")
            with open(pod.file("/workspace/out/weights.bin"), "r+b") as weights:
                weights.truncate(512 * 1024 * 1024)

            def too_slow(source, target, timeout):
                raise subprocess.TimeoutExpired("scp", timeout)

            pod.on_scp = too_slow
            code, terminated = _lease_on(pod, ["--download", "/workspace/out", str(Path(directory) / "out")], minutes=minutes)
            assert (code, terminated) == (runpod_api.INCOMPLETE_EXIT, False), (code, terminated)
            return pod.scps[0][1]

    assert 89 * 60 < stopped_with(120) <= 90 * 60, "two hours left: all but the half hour a pull takes"
    assert 9 * 60 < stopped_with(20) <= 10 * 60, "little left: half of it"


def test_a_retried_download_lands_on_the_same_paths():
    # 2026-11-01: a timed-out `scp -r` had made out/, so its retry nested inside it: out/out and out.None/out beside a
    # shorter copy. Each file now goes to its own path, and a retry replaces what the failed try left.
    dropped = []

    def drop_once(source, target, timeout):
        if not dropped:
            dropped.append(source)
            partial = target / "stage2" / "best.json" if source.is_dir() else target
            partial.parent.mkdir(parents=True, exist_ok=True)
            partial.write_bytes(b"{")
            raise subprocess.TimeoutExpired("scp", 900)

    with tempfile.TemporaryDirectory() as directory:
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/out/stage2/best.json", b'{"epoch": 12}')
        pod.file("/workspace/out/stage2/small.pt", b"weights")
        pod.on_scp = drop_once
        out = Path(directory) / "out"
        code, terminated = _lease_on(pod, ["--download", "/workspace/out", str(out)])
        assert not (out / "out").exists(), "a retried download nested inside the folder its first try made"
        assert (code, terminated) == (0, True), (code, terminated)
        assert sorted(file.relative_to(out).as_posix() for file in out.rglob("*") if file.is_file()) == [
            "stage2/best.json", "stage2/small.pt"]
        assert (out / "stage2" / "best.json").read_bytes() == b'{"epoch": 12}'


def test_a_retried_or_resumed_upload_does_not_nest_either():
    # scp -r into a folder that exists nests the same way: a retried upload, or any upload on a resumed pod, left the
    # code at /workspace/engine/engine and the old code running.
    dropped = []

    def drop_once(source, target, timeout):
        if not dropped:
            dropped.append(source)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            raise subprocess.TimeoutExpired("scp", 900)

    with tempfile.TemporaryDirectory() as directory:
        code_dir = Path(directory) / "code" / "engine"
        (code_dir / "named").mkdir(parents=True)
        (code_dir / "__init__.py").write_text("")
        (code_dir / "named" / "reader.py").write_text("new")
        pod = _FakePod(Path(directory) / "pod")
        pod.file("/workspace/engine/named/reader.py", b"old")
        code, terminated = _lease_on(pod, ["--upload", str(code_dir), "/workspace/engine"])
        assert (code, terminated) == (0, True), (code, terminated)
        assert pod.path("/workspace/engine/named/reader.py").read_text() == "new", "the resumed pod kept the old code"
        assert not pod.path("/workspace/engine/engine").exists(), "the upload nested inside the folder that exists"
        # A failed try replaced by its retry.
        pod = _FakePod(Path(directory) / "retried")
        pod.on_scp = drop_once
        code, terminated = _lease_on(pod, ["--upload", str(code_dir), "/workspace/engine"])
        assert (code, terminated) == (0, True), (code, terminated)
        assert not pod.path("/workspace/engine/engine").exists(), "the retried upload nested"
        assert pod.path("/workspace/engine/named/reader.py").read_text() == "new"


def test_large_outputs_travel_compressed_and_come_back_whole():
    # Held-out outputs and checkpoints are gzipped on the pod, their originals kept there for a pull by hand, and
    # restored here. The folds lost on 2026-11-01 had 6,159 to 15,918 lines of a slow single stream.
    outputs = b'{"question": 1, "outputs": [0.25, 0.5]}\n' * 60000

    def lease(prepare=lambda pod: None):
        with tempfile.TemporaryDirectory() as directory:
            pod = _FakePod(Path(directory) / "pod")
            pod.file("/workspace/out/fold0/calibration_outputs.jsonl", outputs)
            pod.file("/workspace/out/fold0/best.json", b"{}")
            prepare(pod)
            out = Path(directory) / "out"
            code, terminated = _lease_on(pod, ["--download", "/workspace/out", str(out)])
            assert (code, terminated) == (0, True), (code, terminated)
            assert (out / "fold0" / "calibration_outputs.jsonl").read_bytes() == outputs
            assert (out / "fold0" / "best.json").read_bytes() == b"{}"
            assert sorted(file.name for file in (out / "fold0").iterdir()) == ["best.json", "calibration_outputs.jsonl"]
            assert pod.path("/workspace/out/fold0/calibration_outputs.jsonl").read_bytes() == outputs
            return [command[-2].rsplit("/", 1)[-1] for command, _ in pod.scps]

    assert lease() == ["best.json", "calibration_outputs.jsonl.gz"], "large outputs travel gzipped, small files as they are"

    # A gzip scp cut short (it has returned success with a third of a file) is fetched again, never restored short.
    def truncate_once(pod):
        cut = []

        def truncated(source, target, timeout):
            if source.name.endswith(".gz") and not cut:
                cut.append(source)
                target.write_bytes(source.read_bytes()[:100])
                return True

        pod.on_scp = truncated

    assert lease(truncate_once).count("calibration_outputs.jsonl.gz") == 2

    # A pod that cannot compress sends the file as it is.
    def no_gzip(pod):
        pod.gzip_works = False

    assert lease(no_gzip) == ["best.json", "calibration_outputs.jsonl"]


def test_a_dropped_connection_does_not_end_the_remote_command():
    # 2026-10-21/22: a community host dropped ssh mid-training, and four stage-2 runs died with their sessions. The
    # command now runs detached on the pod and the lease polls for its exit status through dropped connections. The
    # same host also restarted its containers, killing a run without an exit status: the poll says so ("lost") and
    # the lease ends instead of polling an idle pod until its deadline.
    from training.tools import runpod_api

    def lease(polls):
        calls = []

        def run(command, **kwargs):
            calls.append(command[-1])
            if command[-1].startswith(f"cat {runpod_api.EXIT_FILE}"):
                answer = polls.pop(0)
                if answer is None:
                    raise subprocess.CalledProcessError(255, command)
                return subprocess.CompletedProcess(command, 0, stdout=answer)
            return subprocess.CompletedProcess(command, 0, stdout="")

        with patch.object(runpod_api.subprocess, "run", side_effect=run), \
                patch.object(runpod_api, "POLL_SECONDS", 0), patch.object(runpod_api, "POLL_FAILURES", 3):
            try:
                runpod_api._run_detached(["ssh"], ["bash", "-lc", "train"], lambda: 100.0)
            except subprocess.CalledProcessError as exc:
                return "failed", exc.returncode
            except runpod_api.CommandLost:
                return "lost", None
        return "done", calls

    # Two dropped polls, a still-running poll, then the exit status: the command finished.
    outcome, calls = lease([None, None, "running\n", "0\n"])
    assert outcome == "done" and "nohup setsid" in calls[0] and runpod_api.PID_FILE in calls[0], calls
    assert calls[-1] == f"cat {runpod_api.OUTPUT_FILE}", calls
    # A failed training still fails the lease (its exit status), and so does a pod lost for POLL_FAILURES polls.
    assert lease(["running", "4"]) == ("failed", 4)
    assert lease([None, None, None]) == ("failed", 255)
    # A command gone without an exit status (a restarted container) ends the lease at once.
    assert lease(["running", "lost"]) == ("lost", None)
    assert lease([""]) == ("lost", None)


def test_a_unicode_training_log_is_decoded_as_utf8_without_losing_success():
    from contextlib import redirect_stdout
    import io
    from training.tools import runpod_api

    real_run = subprocess.run
    def run(command, **kwargs):
        if command[-1] == f"cat {runpod_api.OUTPUT_FILE}":
            assert kwargs.get("encoding") == "utf-8"
            return real_run([sys.executable, "-c", "import sys;sys.stdout.buffer.write(bytes.fromhex('e296810a'))"], **kwargs)
        if command[-1] == runpod_api.POLL:
            return subprocess.CompletedProcess(command, 0, stdout="0\n")
        return subprocess.CompletedProcess(command, 0, stdout="")
    output = io.StringIO()
    with patch.object(runpod_api.subprocess, "run", side_effect=run), \
            patch.object(runpod_api, "POLL_SECONDS", 0), redirect_stdout(output):
        runpod_api._run_detached(["ssh"], ["python", "train.py"], lambda: 100.0)
    assert output.getvalue() == "\u2581\n"


def test_a_lease_never_trains_again_after_its_download_broke():
    # 2026-10-22: a stage-2 run trained and its download broke; the lease went on to the next cloud and rented a
    # second pod to train it again, while the first pod held the weights. A broken download now ends the lease with
    # its pod kept, and an experiment whose out/ holds a finished run refuses a new lease.
    import argparse

    from training.readers import lease as readers_lease
    from training.tools import runpod_api

    def attempts(exit_code, finished=False):
        clouds = []

        def run(command, **kwargs):
            clouds.append(kwargs["env"]["RUNPOD_CLOUD"])
            return subprocess.CompletedProcess(command, exit_code)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(readers_lease, "EXPERIMENTS_DIR", Path(directory)), \
                patch.object(readers_lease, "stage_code"), \
                patch.object(readers_lease.subprocess, "run", side_effect=run):
            if finished:
                (Path(directory) / "x" / "out" / "stage2").mkdir(parents=True)
                (Path(directory) / "x" / "out" / "stage2" / "best.json").write_text("{}")
            args = argparse.Namespace(experiment="x", minutes=10, max_hourly_cost=1.0, gpus=None, image=None,
                                      cuda=None, dry_run=False, clouds="SECURE,COMMUNITY", resume=False)
            code = readers_lease.lease(args, "full", "true", [], ["NVIDIA A40"], code=())
        return code, clouds

    assert attempts(runpod_api.INCOMPLETE_EXIT) == (runpod_api.INCOMPLETE_EXIT, ["SECURE"])
    # Contrast: a failed attempt (no instance, no CUDA, a failed training) still tries the next cloud.
    assert attempts(1) == (1, ["SECURE", "COMMUNITY"])
    # A finished run is never leased again.
    assert attempts(0, finished=True) == (2, [])
    with patch.object(runpod_api, "run_lease", side_effect=runpod_api.IncompleteDownload("short")), \
            patch.object(runpod_api, "credentials", return_value=("test-key", None)):
        assert runpod_api.main(["lease", "--max-minutes", "5", "--", "true"]) == runpod_api.INCOMPLETE_EXIT


def test_a_lease_names_what_it_moves_aside():
    # 2026-11-01: an out/ an earlier lease left went to a folder literally named out.None: nothing had run before this
    # lease's first attempt, so there was no cloud to name.
    import argparse

    from training.readers import lease as readers_lease

    with tempfile.TemporaryDirectory() as directory:
        experiment = Path(directory) / "x"
        (experiment / "out").mkdir(parents=True)
        (experiment / "out" / "earlier.log").write_text("earlier")

        def run(command, **kwargs):
            (experiment / "out").mkdir()
            (experiment / "out" / "attempt.log").write_text(kwargs["env"]["RUNPOD_CLOUD"])
            return subprocess.CompletedProcess(command, 1)

        with patch.object(readers_lease, "EXPERIMENTS_DIR", Path(directory)), \
                patch.object(readers_lease, "stage_code"), \
                patch.object(readers_lease.subprocess, "run", side_effect=run):
            args = argparse.Namespace(experiment="x", minutes=10, max_hourly_cost=1.0, gpus=None, image=None,
                                      cuda=None, dry_run=False, clouds="SECURE,COMMUNITY", resume=False)
            assert readers_lease.lease(args, "full", "true", [], ["NVIDIA A40"], code=()) == 1
        assert not (experiment / "out.None").exists(), "out/ was moved aside to a folder named out.None"
        assert (experiment / "out.earlier" / "earlier.log").read_text() == "earlier"
        assert (experiment / "out.SECURE" / "attempt.log").read_text() == "SECURE"
        assert (experiment / "out" / "attempt.log").read_text() == "COMMUNITY"


def test_runpod_transfers_are_inside_the_owned_lease():
    from training.tools import runpod_api

    events = []

    def fake_rest(method, path, body=None, timeout=90, key=None):
        if method == "POST":
            return 201, {"id": "pod-3"}
        if method == "GET":
            return 200, {"status": "RUNNING", "ssh": {"direct": {"host": "127.0.0.1", "port": 22, "username": "root"}}}
        events.append((method, path))
        return 204, None

    def fake_run(command, **kwargs):
        if command[0] == "scp" and "@" in command[-2]:
            Path(command[-1]).write_text("{}", encoding="utf-8")
        stdout = ("0" if command[-1].startswith(f"cat {runpod_api.EXIT_FILE}")
                  else "result.json\t2\n" if command[-1].startswith("find ") else "")
        return subprocess.CompletedProcess(command, 0, stdout=stdout)

    with tempfile.TemporaryDirectory() as directory, \
            patch.object(runpod_api, "STATE", Path(directory) / "active.json"), \
            patch.object(runpod_api, "rest", side_effect=fake_rest), \
            patch.object(runpod_api, "pubkey", return_value="ssh-ed25519 test"), \
            patch.object(runpod_api, "POLL_SECONDS", 0), \
            patch.object(runpod_api.subprocess, "run", side_effect=fake_run) as run:
        source = Path(directory) / "input.jsonl"
        source.write_text("{}\n", encoding="utf-8")
        runpod_api.run_lease(
            1,
            ["python", "-m", "training.kb_tables.typed_head"],
            uploads=((str(source), "/workspace/input.jsonl"),),
            downloads=(("/workspace/output", str(Path(directory) / "output")),),
        )
        assert run.call_count == 7
        assert run.call_args_list[0].args[0][-1] == "mkdir -p -- /workspace"
        assert "input.jsonl" in run.call_args_list[1].args[0][-2]
        # The command runs detached from the session, and its exit status and output are read back.
        assert "training.kb_tables.typed_head" in run.call_args_list[2].args[0][-1]
        assert "nohup setsid" in run.call_args_list[2].args[0][-1]
        assert run.call_args_list[3].args[0][-1].startswith(f"cat {runpod_api.EXIT_FILE}")
        assert run.call_args_list[4].args[0][-1] == f"cat {runpod_api.OUTPUT_FILE}"
        # The pod's files and sizes, then each one onto its own path, before termination (_download).
        assert run.call_args_list[5].args[0][-1].startswith("find /workspace/output -type f")
        assert "/workspace/output/result.json" in run.call_args_list[6].args[0][-2]
        assert events[-1] == ("DELETE", "/pods/pod-3")
        assert not runpod_api.STATE.exists()
        try:
            runpod_api._remote_path("/workspace/../root/.ssh")
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe remote transfer path was accepted")


def test_runpod_retries_only_idempotent_transfers():
    from training.tools import runpod_api

    transient = subprocess.CalledProcessError(255, ["scp"])
    with patch.object(
        runpod_api.subprocess, "run",
        side_effect=[transient, subprocess.CompletedProcess(["scp"], 0)],
    ) as run, patch.object(runpod_api.time, "sleep"):
        runpod_api._run_transfer(["scp", "source", "target"], lambda: 60)
        assert run.call_count == 2

    source = _text("training/tools/runpod_api.py")
    assert source.count("_run_transfer(") >= 3
    assert "subprocess.run([*ssh" in source


def test_cloud_build_context_is_git_archive_plus_manifested_weights():
    from deploy.gcp.build_context import (
        SOURCE_ALLOWLIST,
        SOURCE_CHAT_ALLOWLIST,
        SOURCE_HOSTING_ALLOWLIST,
        SOURCE_SUITE_ALLOWLIST,
        SOURCE_SYNC_ALLOWLIST,
        SUITE_TARGETS,
        chat_engine_sources,
        target_allowlist,
    )

    source = _text("deploy/gcp/build_context.py")
    assert '"archive", "--format=tar"' in source
    assert "validate_weight_bundle" in source
    assert 'for relative in manifest["files"]' in source
    assert {"engine", "db", "regress", "mcp_server", "orchestrator"} <= set(SOURCE_ALLOWLIST)
    assert "requirements.lock.txt" in SOURCE_ALLOWLIST
    assert not {"training", "tests", "spider", "world_eval", "infra"} & set(SOURCE_ALLOWLIST)
    assert {"tests", "training", "web", "docs", ".github"} <= set(SOURCE_SUITE_ALLOWLIST)
    assert "spider" not in SOURCE_SUITE_ALLOWLIST
    assert {
        "deploy/gcp/run_product_suite.sh",
        "deploy/gcp/run_hermetic_suite.sh",
        "tests",
        "web",
    } <= set(target_allowlist("engine"))
    assert target_allowlist("engine") == SOURCE_SUITE_ALLOWLIST
    assert {"engine", "release", "suite"} <= SUITE_TARGETS
    assert target_allowlist("chat") == SOURCE_CHAT_ALLOWLIST
    try:
        target_allowlist("unknown")
    except ValueError as exc:
        assert "unknown build target" in str(exc)
    else:
        raise AssertionError("unknown build target was accepted")
    assert {
        "Dockerfile.orchestrator",
        "cloudbuild.orchestrator.yaml",
        "engine/analysis.py",
        "mcp_server",
        "orchestrator",
        "tests",
    } <= set(SOURCE_CHAT_ALLOWLIST)
    assert {
        "cloudbuild.hosting.yaml",
        "web",
    } <= set(SOURCE_HOSTING_ALLOWLIST)
    assert not {"engine", "training", "tests", "spider", "world_eval", "infra"} & set(
        SOURCE_HOSTING_ALLOWLIST
    )
    chat_dockerfile = _text("Dockerfile.orchestrator")
    assert "engine/analysis.py" in chat_dockerfile
    assert set(chat_engine_sources()) == {
        name for name in SOURCE_CHAT_ALLOWLIST if name.startswith("engine/")
    }
    # Extending the image dependency list must automatically extend the upload.
    with patch.object(Path, "read_text", return_value=chat_dockerfile +
                      "\nCOPY engine/future_dependency.py /app/engine/\n"):
        assert "engine/future_dependency.py" in chat_engine_sources()
    assert not {"training", "spider", "world_eval", "infra", "db"} & set(
        SOURCE_CHAT_ALLOWLIST
    )
    assert {"Dockerfile.sync", "cloudbuild.sync.yaml", "db"} <= set(SOURCE_SYNC_ALLOWLIST)
    assert not {"engine", "training", "tests", "spider", "world_eval"} & set(
        SOURCE_SYNC_ALLOWLIST
    )
    assert {
        "engine/__init__.py",
        "engine/enrichment/__init__.py",
        "engine/enrichment/registry.py",
    } <= set(SOURCE_SYNC_ALLOWLIST)
    sync_dockerfile = _text("Dockerfile.sync")
    assert "COPY engine/enrichment/registry.py" in sync_dockerfile
    assert "COPY engine/ /app/engine/" not in sync_dockerfile
    assert '"release": SOURCE_SUITE_ALLOWLIST' in source
    assert 'target in {"engine", "release"}' in source
    assert '"release", "suite", "chat"' in source
    assert 'if target in SUITE_TARGETS' in source
    assert 'output / "tests" / "build_provenance.json"' in source
    assert 'if target in SUITE_TARGETS:' in source
    assert '"build_target": target' in source
    hosting = _text("cloudbuild.hosting.yaml")
    assert "firebase deploy" in hosting
    assert "--only=hosting" in hosting
    # The Cloud Build step runs the release script; the script owns writing config.js.
    assert "node deploy/gcp/hosting_release.js" in hosting
    assert 'writeFileSync("web/public/lib/config.js"' in _text("deploy/gcp/hosting_release.js")
    assert "web/firebase.release.json" in hosting
    cloudbuild_ignores = _text(".gcloudignore").splitlines()
    assert "web/" not in cloudbuild_ignores
    # Release provenance attests the full public source archive, including GitHub workflows.
    # Excluding .github at upload time made the Cloud Build snapshot incomplete.
    assert ".github" not in cloudbuild_ignores
    # These trees are part of the same attested suite archive; ordinary engine build contexts
    # omit them before upload, so they do not need global gcloudignore exclusions.
    assert not {"docs/", "infra/", "training/", "spider/"} & set(cloudbuild_ignores)
    workflow = _text(".github/workflows/ci.yml")
    assert "--target chat --output /tmp/prereasoner-chat-build" in workflow
    assert "prereasoner-chat:ci /tmp/prereasoner-chat-build" in workflow
    assert "prereasoner-engine:ci -c \"import engine.server" in workflow
    assert "prereasoner-sync:ci -c \"from db.sync.community_bootstrap" in workflow
    for ignore in (".venv*/", "service-account*.json", "*.tfstate"):
        assert ignore in _text(".gcloudignore")


def test_engine_release_build_runs_the_real_server_until_health_ready():
    cloudbuild = _text("cloudbuild.yaml")
    offline = cloudbuild.split("  - id: regress-offline", 1)[1].split(
        "  - id: runtime-server-smoke", 1
    )[0]
    smoke = cloudbuild.split("  - id: runtime-server-smoke", 1)[1].split(
        "  # Exercise the full live-product suite", 1
    )[0]
    cpus, memory = _engine_container_size()
    assert (cpus, memory) == ("--cpus=4", "--memory=8g")
    assert cpus in offline and memory in offline
    assert "offline_case_latency_ms" in _text("regress/run_regression.py")
    assert "offline_process_peak_rss_mb" in _text("regress/run_regression.py")
    assert "waitFor: ['regress-offline']" in smoke
    assert f'docker run -d {cpus} {memory} --name "$$name" --network cloudbuild' in smoke
    # Gemini Embedding 2 on Vertex AI: the build's credentials reach a container only on the cloudbuild network.
    assert "- cloudbuild\n" in offline and "GOOGLE_CLOUD_PROJECT=${PROJECT_ID}" in offline
    assert "$$name" in smoke and "docker exec" in smoke
    assert "/api/healthz" in smoke
    assert "runtime_startup_seconds" in smoke
    assert "docker rm -f" in smoke
    assert "gcloud run" not in smoke and "terraform" not in smoke
    deploy = _text("deploy/gcp/deploy.sh")
    assert "build_context.py --target release" in deploy
    assert '--ignore-file="$BUILD_CONTEXT/cloudbuild.hermetic.ignore"' in deploy
    assert "--timeout=10800s" in deploy


def test_engine_release_runs_full_live_product_gate_before_image_publication():
    cloudbuild = _text("cloudbuild.yaml")
    product = cloudbuild.split("  - id: live-product-suite", 1)[1].split(
        "images:", 1
    )[0]
    assert "waitFor: ['runtime-server-smoke']" in product
    assert "deploy/gcp/run_product_suite.sh" in product
    assert "_RUN_PRODUCT_SUITES: \"1\"" in cloudbuild
    assert "_PGVECTOR_IMAGE: pgvector/pgvector:pg16@sha256:" in cloudbuild
    assert "machineType: E2_HIGHCPU_32" in cloudbuild
    assert "timeout: 10800s" in cloudbuild
    assert "gcloud sql" not in product and "cloud-sql-proxy" not in product
    # Cloud Build publishes declared images only after every step succeeds.
    assert cloudbuild.index("- id: live-product-suite") < cloudbuild.index("images:")


def test_hermetic_suite_build_runs_full_tests_in_the_pinned_cpu_image():
    cloudbuild = _text("cloudbuild.hermetic.yaml")
    suite_runner = _text("deploy/gcp/run_hermetic_suite.sh")
    assert "engine@sha256:d45af36701221f603d5b2cdefacb3aac91014ef9fd10fc20f22b3f48db005aaa" in cloudbuild
    assert "docker run --rm {} {}".format(*_engine_container_size()) in cloudbuild
    assert "--volume /workspace:/workspace:ro" in cloudbuild
    assert "cp -a /workspace/. /app/" in suite_runner
    assert "requirements-ci.lock.txt" in suite_runner and "--require-hashes" in suite_runner
    assert "--workdir /app" in cloudbuild
    assert "/opt/node:/opt/venv/bin" in cloudbuild
    assert "--env RUN_ENGINE_TESTS=0" in cloudbuild
    assert "--env RUN_ORCHESTRATOR_TESTS=0" in cloudbuild
    assert "node:22-bookworm-slim" in cloudbuild
    assert "node:22-bookworm-slim@sha256:43ac6c60b8f89723f746e8a92ce91abd5017e627ce1ddfe4238355d3a30b772c" in cloudbuild
    assert 'command -v node' in cloudbuild and "/opt/node:ro" in cloudbuild
    assert "chmod 0555 /node/node" in cloudbuild
    assert "-m tests.run_all" in suite_runner
    assert "gcloud run" not in cloudbuild and "terraform apply" not in cloudbuild
    assert "--ignore-file=cloudbuild.hermetic.ignore" in _text("deploy/gcp/README.md")
    assert "git archive intentionally has no history" in suite_runner
    from deploy.gcp.build_context import SOURCE_SUITE_ALLOWLIST

    assert "requirements-ci.lock.txt" in SOURCE_SUITE_ALLOWLIST
    assert "requirements-ci-windows.lock.txt" in SOURCE_SUITE_ALLOWLIST
    assert "spider/probe" in SOURCE_SUITE_ALLOWLIST
    assert "deploy/gcp/requirements.lock.txt" in SOURCE_SUITE_ALLOWLIST
    assert "deploy/gcp/requirements.txt" in SOURCE_SUITE_ALLOWLIST
    assert "deploy/dependency_locks.py" in SOURCE_SUITE_ALLOWLIST
    assert "deploy/dependency_locks.json" in SOURCE_SUITE_ALLOWLIST
    assert "infra/README.md" in SOURCE_SUITE_ALLOWLIST
    assert "CODE_OF_CONDUCT.md" in SOURCE_SUITE_ALLOWLIST
    assert "spider/results/RESULTS.md" in SOURCE_SUITE_ALLOWLIST
    assert ".gcloudignore" in SOURCE_SUITE_ALLOWLIST
    assert "cloudbuild.hermetic.ignore" in SOURCE_SUITE_ALLOWLIST
    assert 'INSTALL_CI_REQUIREMENTS:-1' in suite_runner


def test_disposable_postgres_is_ready_only_after_its_init_restart():
    # Build 23678efd (2026-10-26): pg_isready passed on the entrypoint's socket-only init server, which
    # then stopped, and the next psql failed with "No such file or directory" after every suite passed.
    runner = _text("deploy/gcp/run_product_suite.sh")
    probes = [line for line in runner.splitlines() if "pg_isready" in line]
    assert probes and all("-h 127.0.0.1" in line for line in probes)


def test_live_product_gate_uses_disposable_postgres_and_pinned_public_seed():
    cloudbuild = _text("cloudbuild.product.yaml")
    runner = _text("deploy/gcp/run_product_suite.sh")
    assert "pgvector/pgvector:pg16@sha256:eac621400b7b7ff52493883e41e930e3d104695fea5b68cc0c42370cf7880067" in cloudbuild
    assert "engine@sha256:d45af36701221f603d5b2cdefacb3aac91014ef9fd10fc20f22b3f48db005aaa" in cloudbuild
    assert "2c39e749e2ae87654cca80881cdec4de924e131b1f8199179f6c7ceef2d8840a" in runner
    assert "docker network create" in runner and "docker volume create" in runner
    assert "docker rm -f" in runner and "docker volume rm" in runner and "docker network rm" in runner
    assert "--role serving" in runner and "KB_PG_USER=serving" in runner
    assert "RUN_ENGINE_TESTS=1" in runner and "RUN_ORCHESTRATOR_TESTS=0" in runner
    assert "LIVE_ENGINE_ONLY=1" in runner
    assert "INSTALL_CI_REQUIREMENTS=0" in runner
    assert "RUN_WORLD_REGRESSION=1" in runner
    assert "LIVE_ENGINE_ONLY=1" in runner
    # A fixed AUTH_TEST_SUB makes live_schema treat that ID as caller-owned and
    # skip the production-shaped conversation/ownership rows. Live suites must
    # allocate registered, disposable conversation IDs instead.
    live_suite_runner = runner.split(
        "# Exercise the production HTTP entrypoint under CPU-only Cloud Run resource limits", 1
    )[0]
    assert "AUTH_TEST_SUB=localdev" not in live_suite_runner
    assert "LIVE_REGRESSION_TIMEOUT_SECONDS=600" in runner
    assert "db.sync.sources.ecb.sync" in runner
    assert "db.sync.build_exchange_rate" in runner
    assert "TEST_SUITE_TIMEOUT_SECONDS=3600" in runner
    assert "E2_HIGHCPU_32" in _text("cloudbuild.product.yaml")
    assert '_RUN_PRODUCT_SUITES: "1"' in _text("cloudbuild.product.yaml")
    assert 'RUN_PRODUCT_SUITES=\'${_RUN_PRODUCT_SUITES}\'' in _text("cloudbuild.product.yaml")
    assert "suite_status=0" in runner
    assert 'docker start -a "$suite_name" || suite_status=$?' in runner
    assert 'with_credentials "$suite_name"' in runner and 'with_credentials "$server_name"' in runner
    assert "export GOOGLE_CLOUD_PROJECT='${PROJECT_ID}'" in _text("cloudbuild.yaml")
    assert 'exit "$suite_status"' in runner
    assert "docker update --memory=2g --memory-swap=2g" in runner
    assert " ".join(_engine_container_size()) in runner and "/api/reason" in runner
    assert 'float(rows[0][0]) != 270.0' in runner and "docker stats --no-stream" in runner
    assert 'cpu_api_reason_world_join_ms=' in runner
    assert 'cpu_api_reason_world_join_load=' in runner
    assert 'for workers in (2, 4, 8)' in runner
    assert 'rounds = 1 if workers == 8 else 3' in runner
    assert 'limits each verified principal to 30 requests/minute' in runner
    assert 'live_product_suites=skipped by explicit CPU-smoke-only invocation' in runner
    assert "gcloud sql" not in runner and "cloud-sql-proxy" not in runner
    assert "RUN_WORLD_REGRESSION" in _text("deploy/gcp/run_hermetic_suite.sh")
    assert "--require-world" in _text("deploy/gcp/run_hermetic_suite.sh")
    assert "--skip-world-subtests" in _text("deploy/gcp/run_hermetic_suite.sh")
    assert "world regression exceeded" in _text("deploy/gcp/run_hermetic_suite.sh")
    assert "TIMEOUT  {mod}" in _text("tests/run_all.py")
    assert "LIVE_ENGINE_ONLY" in _text("tests/run_all.py")
    assert "include_engine_suites=not args.skip_world_subtests" in _text("regress/run_regression.py")
    from deploy.gcp.build_context import SOURCE_SUITE_ALLOWLIST

    assert "cloudbuild.product.yaml" in SOURCE_SUITE_ALLOWLIST
    assert "deploy/gcp/run_product_suite.sh" in SOURCE_SUITE_ALLOWLIST


def test_live_database_tests_allocate_production_shaped_schemas():
    from regress.live_schema import live_schema

    with patch("os.environ", {}), patch(
        "regress.live_schema.atexit.register"
    ) as register, patch("regress.live_schema._register_lease") as register_lease:
        first = live_schema()
        second = live_schema()
    assert re.fullmatch(r"c_[0-9a-f]{32}", first.name)
    assert re.fullmatch(r"c_[0-9a-f]{32}", second.name)
    assert first.name != second.name and first.managed and second.managed
    assert register.call_count == 2
    assert register_lease.call_args_list == [call(first), call(second)]

    with patch("os.environ", {"AUTH_TEST_SUB": "explicit_test_schema"}), patch(
        "regress.live_schema._register_lease"
    ) as register_lease:
        explicit = live_schema()
    assert explicit.name == "explicit_test_schema" and not explicit.managed
    register_lease.assert_not_called()


def test_world_regression_reports_empty_result_instead_of_raising():
    from regress.world_cases import _scalar

    assert _scalar({"result": None, "clarify": True}) is None
    assert _scalar({"result": {"rows": [[270]]}}) == 270


def test_release_installs_only_hash_locked_dependencies():
    locks = (
        "requirements.lock.txt",
        "requirements-gpu.lock.txt",
        "requirements-ci.lock.txt",
        "requirements-ci-windows.lock.txt",
        "orchestrator/requirements.lock.txt",
        "db/sync/requirements-core.lock.txt",
        "db/sync/requirements.lock.txt",
        "deploy/gcp/requirements.lock.txt",
        "training/requirements.lock.txt",
    )
    for relative in locks:
        lock = _text(relative)
        assert "--hash=sha256:" in lock, f"release dependency lock has no hashes: {relative}"
    assert "--require-hashes -r /tmp/requirements.lock.txt" in _text("Dockerfile")
    assert "requirements-build" not in _text("Dockerfile"), "no source build: llama.cpp is gone"
    assert "--require-hashes -r orchestrator/requirements.lock.txt" in _text(
        "Dockerfile.orchestrator"
    )
    assert "--require-hashes -r orchestrator/requirements.lock.txt" in _text(
        "cloudbuild.orchestrator.yaml"
    )
    assert "--require-hashes -r /tmp/requirements-core.lock.txt" in _text("Dockerfile.sync")
    assert "--require-hashes -r requirements-ci.lock.txt" in _text(".github/workflows/ci.yml")
    assert "--require-hashes -r deploy/gcp/requirements.lock.txt" in _text(
        "deploy/gcp/deploy.sh"
    )
    assert "if [[ ! -x" in _text("deploy/gcp/deploy.sh")
    assert _text("deploy/gcp/deploy.sh").count("--require-hashes -r deploy/gcp/requirements.lock.txt") == 1
    from deploy.dependency_locks import check

    check()


def _pins(relative):
    return dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==(\S+)", _text(relative), re.M))


def test_the_gpu_lock_is_the_cpu_lock_with_torch_s_cuda_build():
    # One serving stack: Option 2's GPU image may differ from its CPU image only by torch's CUDA build and the
    # libraries that build brings, never by another version of anything they share; and Option 1's lock is Option 2's
    # without the model stack.
    cpu, gpu = _pins("requirements-bge-m3.lock.txt"), _pins("requirements-gpu.lock.txt")
    default = _pins("requirements.lock.txt")
    assert "torch" not in default and {name: version for name, version in cpu.items() if name in default} == default
    assert cpu["torch"].endswith("+cpu") and gpu["torch"] == cpu["torch"].replace("+cpu", "+cu130")
    assert {name: version for name, version in gpu.items() if name in cpu and name != "torch"} == {
        name: version for name, version in cpu.items() if name != "torch"}
    extra = set(gpu) - set(cpu)
    assert extra and all(name.startswith(("nvidia-", "cuda-")) or name == "triton" for name in extra), extra
    assert "--extra-index-url https://download.pytorch.org/whl/cu130" in _text("requirements-gpu.lock.txt")
    dockerfile = _text("Dockerfile")
    assert "ARG ENGINE_LOCK=requirements.lock.txt" in dockerfile
    assert "requirements.lock.txt|requirements-bge-m3.lock.txt|requirements-gpu.lock.txt" in dockerfile
    assert "--build-arg ENGINE_LOCK=${_ENGINE_LOCK}" in _text("cloudbuild.yaml")
    assert "_ENGINE_LOCK: requirements.lock.txt" in _text("cloudbuild.yaml")
    main = _text("infra/main.tf")
    assert 'value = var.gpu != "" ? "cuda" : "cpu"' in main and 'accelerator = node_selector.value' in main
    # Cloud Run offers no L4 in the US (2026-12-12): the GPU it does offer the project is an RTX Pro 6000, whose instance
    # is at least 20 vCPU and 80Gi; its model threads are those vCPUs.
    assert 'contains(["", "nvidia-l4", "nvidia-rtx-pro-6000"], var.gpu)' in _text("infra/variables.tf")
    assert re.search(r'"nvidia-rtx-pro-6000"\s*=\s*\{\s*cpus\s*=\s*"20",\s*memory\s*=\s*"80Gi"\s*\}', main)
    assert "gpu_zonal_redundancy_disabled = var.gpu != \"\" ? true : null" in main
    # The project holds one L4 (2026-10-27): a GPU service runs no more instances than its quota, and the warm
    # minimum is held to that.
    assert 'engine_max_instances = var.gpu != "" ? var.gpu_instances : 4' in main
    assert "min_instance_count = min(var.min_instances, local.engine_max_instances)" in main


def test_the_chat_keeps_one_warm_instance_where_the_engine_keeps_any():
    """The chat service scaled to zero, so the first question after a quiet spell waited about 30 s for its starts
    (2026-12-29). It keeps one warm instance where the engine keeps any, and none in the Community install, whose
    min_instances is 0. The minimum is the service's: a revision's own stays with every tagged revision and is 0."""
    chat = _text("infra/orchestrator.tf").split('resource "google_cloud_run_v2_service" "chat"', 1)[1]
    service, template = chat.split("\n  template {", 1)
    assert "min_instance_count = var.min_instances > 0 ? 1 : 0" in service, "the chat service keeps no warm instance"
    assert re.search(r"scaling \{\s*min_instance_count = 0\s", template), "a chat revision keeps a warm instance of its own"
    assert '"-var=min_instances=0"' in _text("deploy/gcp/deploy.sh")


def test_the_gpu_image_carries_the_c_compiler_triton_builds_with():
    """Triton, which torch's CUDA build brings, compiles a helper for its CUDA driver with a C compiler the first time
    a kernel runs, and torch sends the schema encoder's rotary-position product to a Triton kernel on CUDA: on a private
    RTX Pro 6000 copy built from the slim image every question failed "Failed to find C compiler" (2026-12-12). The
    runtime stage installs one when it is built from the GPU lock, and only then."""
    runtime = _text("Dockerfile").split("# ---------- runtime ----------", 1)[1]
    install = runtime.split("apt-get install", 1)[1].split("rm -rf /var/lib/apt/lists", 1)[0]
    assert "ARG ENGINE_LOCK=requirements.lock.txt" in runtime.split("apt-get install", 1)[0], \
        "the runtime stage does not see which lock it is built from"
    assert re.search(r'if \[ "\$\{ENGINE_LOCK\}" = requirements-gpu\.lock\.txt \]; then echo gcc libc6-dev; fi', install), \
        "the GPU image installs no C compiler"


def test_a_gpu_deployment_without_a_gpu_refuses_to_serve():
    import torch

    import engine.config as config

    saved = config.DEVICE
    try:
        config.DEVICE = "cpu"
        assert config.serving_device() == torch.device("cpu")
        config.DEVICE = "gpu"
        try:
            config.serving_device()
        except ValueError:
            pass
        else:
            raise AssertionError("an unknown DEVICE was accepted")
        if not torch.cuda.is_available():
            config.DEVICE = "cuda"
            try:
                config.serving_device()
            except RuntimeError:
                pass
            else:
                raise AssertionError("DEVICE=cuda served without a GPU")
    finally:
        config.DEVICE = saved


def test_world_evaluation_records_release_provenance():
    source = _text("world_eval/run.py")
    for field in (
        "source_commit",
        "worktree_dirty",
        "weights_revision",
        "weights_manifest_sha256",
        "release_id",
        "last_refreshed_at",
    ):
        assert f'"{field}"' in source
    assert "validate_weight_bundle" in source
    assert "knowledgebase.schedule" in source


def test_gpu_training_preserves_the_runner_cuda_torch():
    from training.tools.install_dependencies import _without_torch

    lock = _text("training/requirements.lock.txt")
    gpu_lock = _without_torch(lock)
    assert "torch==" in lock
    assert "torch==" not in gpu_lock
    runner = _text("training/kb_tables/job.sh")
    assert "python -m training.tools.install_dependencies gpu" in runner
    assert "pip install" not in runner


def test_cpu_suite_timeouts_are_bounded_and_overridable():
    from tests.run_all import suite_timeout_seconds

    # Clearing and restoring the real process environment on Windows drops empty
    # values such as GIT_CONFIG_VALUE_0. Later git ls-files calls then fail.
    with patch("os.environ", {}):
        assert suite_timeout_seconds("tests.test_sql_ast") == 900
        assert suite_timeout_seconds("tests.test_datasets") == 7200
        assert suite_timeout_seconds("tests.test_world") == 7200
    with patch("os.environ", {"TEST_SUITE_TIMEOUT_SECONDS": "42"}):
        assert suite_timeout_seconds("tests.test_datasets") == 42
    with patch("os.environ", {"TEST_SUITE_TIMEOUT_SECONDS": "0"}):
        try:
            suite_timeout_seconds("tests.test_datasets")
        except ValueError:
            pass
        else:
            raise AssertionError("unbounded timeout accepted")


def _service_timeout(path: str, service: str) -> int:
    """The request timeout, in seconds, of the Cloud Run service ``service`` in terraform file ``path``."""
    block = _text(path).split(f'resource "google_cloud_run_v2_service" "{service}"', 1)[1]
    return int(re.search(r'(?m)^\s*timeout\s*=\s*"(\d+)s"', block)[1])


def test_each_service_holds_an_engine_reply_and_a_chat_turn():
    """The engine's longest reply fits its service's request timeout, and a chat turn, which waits for that reply and
    the model's rounds around it, fits the chat service's (tests/test_orchestrator_unit.py checks the waits themselves)."""
    from engine import request_deadline
    from orchestrator import server
    assert request_deadline.REPLY_SECONDS <= _service_timeout("infra/main.tf", "api")
    assert server.CHAT_TIMEOUT_SECONDS <= _service_timeout("infra/orchestrator.tf", "chat")


TESTS = [
    test_each_service_holds_an_engine_reply_and_a_chat_turn,
    test_cpu_suite_timeouts_are_bounded_and_overridable,
    test_public_artifact_boundary,
    test_the_engine_loads_the_stock_reader_before_it_serves,
    test_vendored_xlsx_parser_has_the_reviewed_identity,
    test_spider_evaluator_supports_module_invocation,
    test_spider_results_fingerprint_every_source_file_a_run_executes,
    test_spider_results_fingerprint_the_databases_they_read_and_the_model_bundle,
    test_public_weight_bundle_is_manifested_and_documented,
    test_optional_backbone_revision_is_pinned_in_the_image,
    test_published_digests_reads_the_revisions_record,
    test_fresh_weight_fetch_stages_committed_artifacts,
    test_weight_fetch_paths_follow_manifest_and_reject_path_escape,
    test_cached_weight_fetch_does_not_silently_ignore_source_override,
    test_fetch_checks_the_local_bundle_before_import_and_stops_at_a_bad_download,
    test_supported_model_stack_is_security_baseline,
    test_privacy_is_a_published_route_not_a_request_dialog,
    test_gemini_is_always_on_in_the_deployment,
    test_orchestrator_prompt_owns_generic_question_fidelity,
    test_wikidata_precreator_is_non_destructive,
    test_local_documentation_links_resolve,
    test_public_test_imports_do_not_require_model_stack,
    test_documentation_has_one_status_entrypoint,
    test_runpod_cuda_floor_admits_newer_hosts_and_rejects_old_or_unavailable_versions,
    test_runpod_training_is_an_owned_bounded_lease,
    test_runpod_long_lease_requires_whole_duration_budget_and_verifies_guard_replacement,
    test_runpod_reconciliation_reads_every_v2_page_and_only_terminates_its_owner,
    test_runpod_capacity_retry_preserves_priority_but_never_retries_a_lost_creation,
    test_runpod_training_volume_and_cache_size_preserve_the_owned_lease,
    test_runpod_cleanup_failure_does_not_hide_training_failure,
    test_runpod_transfers_are_inside_the_owned_lease,
    test_runpod_price_cap_terminates_before_any_work,
    test_runpod_failed_command_downloads_before_termination,
    test_runpod_command_that_runs_out_leaves_time_to_recover_its_artifacts,
    test_runpod_downloads_match_the_pods_files_before_termination,
    test_a_download_that_stops_after_the_command_succeeded_keeps_the_pod,
    test_a_kept_pod_is_finished_by_a_resumed_lease_with_no_command,
    test_a_transfers_time_limit_follows_the_files_size,
    test_a_retried_download_lands_on_the_same_paths,
    test_a_retried_or_resumed_upload_does_not_nest_either,
    test_large_outputs_travel_compressed_and_come_back_whole,
    test_a_lease_never_trains_again_after_its_download_broke,
    test_a_lease_names_what_it_moves_aside,
    test_a_dropped_connection_does_not_end_the_remote_command,
    test_a_unicode_training_log_is_decoded_as_utf8_without_losing_success,
    test_runpod_resume_requires_ownership_and_never_creates_a_pod,
    test_runpod_retries_only_idempotent_transfers,
    test_a_unicode_training_log_is_decoded_as_utf8_without_losing_success,
    test_runpod_capacity_retry_preserves_priority_but_never_retries_a_lost_creation,
    test_runpod_cuda_floor_admits_newer_hosts_and_rejects_old_or_unavailable_versions,
    test_runpod_long_lease_requires_whole_duration_budget_and_verifies_guard_replacement,
    test_runpod_reconciliation_reads_every_v2_page_and_only_terminates_its_owner,
    test_runpod_training_volume_and_cache_size_preserve_the_owned_lease,
    test_cloud_build_context_is_git_archive_plus_manifested_weights,
    test_engine_release_build_runs_the_real_server_until_health_ready,
    test_engine_release_runs_full_live_product_gate_before_image_publication,
    test_the_engine_runs_its_model_work_on_its_vcpus,
    test_hermetic_suite_build_runs_full_tests_in_the_pinned_cpu_image,
    test_disposable_postgres_is_ready_only_after_its_init_restart,
    test_live_product_gate_uses_disposable_postgres_and_pinned_public_seed,
    test_live_database_tests_allocate_production_shaped_schemas,
    test_world_regression_reports_empty_result_instead_of_raising,
    test_release_installs_only_hash_locked_dependencies,
    test_the_gpu_lock_is_the_cpu_lock_with_torch_s_cuda_build,
    test_the_chat_keeps_one_warm_instance_where_the_engine_keeps_any,
    test_the_gpu_image_carries_the_c_compiler_triton_builds_with,
    test_a_gpu_deployment_without_a_gpu_refuses_to_serve,
    test_world_evaluation_records_release_provenance,
    test_gpu_training_preserves_the_runner_cuda_torch,
    test_a_build_context_links_its_weights_when_it_can,
]


# CI's hermetic job installs no model stack; the engine image does.
NEEDS_TORCH = {test_a_gpu_deployment_without_a_gpu_refuses_to_serve, test_optional_backbone_revision_is_pinned_in_the_image}


def main():
    import importlib.util

    failed, skipped = [], 0
    for test in TESTS:
        if test in NEEDS_TORCH and importlib.util.find_spec("torch") is None:
            skipped += 1
            print(f"  SKIP {test.__name__}: needs torch (bge-m3's stack, which only Option 2's image installs)")
            continue
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nrelease: {len(TESTS) - len(failed) - skipped} passed, {len(failed)} failed, {skipped} skipped")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
