# syntax=docker/dockerfile:1
# Prereasoner serving engine.
#
#   docker build -t prereasoner-engine .
#   docker run -p 8080:8080 -e KB_PG_HOST=... -e KB_PG_PASSWORD=... prereasoner-engine
#
# Two-stage build: the builder stage installs the (large, CPU-only) Python stack into a
# self-contained venv; the runtime stage copies just the venv + the engine package. This
# drops pip's wheel/build leftovers and keeps a single apt layer out of the final image.
#
# Model weights (engine/data/encoder.pt, encoder_meta.pt, primitives.npz,
# anchor_assignment.npz and qwen_lora/) are GITIGNORED: present in a
# full working copy, absent in a fresh clone/CI. `COPY engine/` succeeds either way, so the *build* never
# fails on missing weights — instead the entrypoint checks for them at container START
# and exits with a clear, actionable message. See engine/data/README.md.

# ---------- builder: resolve + install the full serving stack ----------
FROM python:3.11-slim@sha256:da047cb8f9d1d98e5c070f5300ba9f7274e33b8fc0e5be5ed88740aed1b95ba9 AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# requirements.lock.txt pins the complete CPU stack and hashes every distribution. requirements.txt
# remains the human-maintained input used to regenerate it. The lock installs the CPU torch wheel and
# installs spaCy's en_core_web_md straight from the release wheel (no post-install
# `spacy download` step needed — but keep the assertion below so a future requirements
# edit that drops the model wheel fails the build, not the first request).
# ENGINE_LOCK=requirements-gpu.lock.txt builds the hosted edition's image: the same input and the same
# versions, with torch's CUDA build and the CUDA libraries it brings (tests/test_release.py holds the two
# locks equal otherwise). That image also runs on a CPU (DEVICE=cpu, the default).
ARG ENGINE_LOCK=requirements.lock.txt
COPY ${ENGINE_LOCK} /tmp/requirements.lock.txt
RUN case "${ENGINE_LOCK}" in requirements.lock.txt|requirements-gpu.lock.txt) ;; \
      *) echo "ENGINE_LOCK must be requirements.lock.txt or requirements-gpu.lock.txt" >&2; exit 1 ;; esac \
 && pip install --require-hashes -r /tmp/requirements.lock.txt \
 && python -c "import spacy; spacy.load('en_core_web_md')"

# Pre-bake the Hugging Face models the engine loads at startup (the Qwen base, used as the
# encoder without its decoder) and at first embedding (bge-small). Cloud Run
# containers must NOT download models at boot — the startup probe times out and HF rate limits
# unauthenticated pulls.
ENV HF_HOME=/opt/hf
COPY engine/model_revisions.py /tmp/prereasoner_model_revisions.py
# Both pinned base models and the manifested Prereasoner bundle are public. Builds therefore need no
# maintainer secret and are reproducible by a third-party Cloud Build project. Hugging Face may apply
# lower anonymous rate limits, so cloudbuild.yaml keeps a generous timeout.
RUN PYTHONPATH=/tmp python - <<'PY'
from transformers import AutoModel, AutoTokenizer
from prereasoner_model_revisions import (
    BGE_MODEL_ID, BGE_REVISION, QWEN_MODEL_ID, QWEN_REVISION,
)
AutoModel.from_pretrained(QWEN_MODEL_ID, revision=QWEN_REVISION)
AutoTokenizer.from_pretrained(QWEN_MODEL_ID, revision=QWEN_REVISION)
AutoModel.from_pretrained(BGE_MODEL_ID, revision=BGE_REVISION)
AutoTokenizer.from_pretrained(BGE_MODEL_ID, revision=BGE_REVISION)
PY

# Stock bge-m3 (~2.3 GB), the Decisions path's stock reading of every own-data question (engine/program/stock.py),
# loaded once at startup. Its hub id and revision are engine/named/backbone.py's; exactly the files
# weights_manifest.json pins under base_models are baked in, and each must match its SHA-256 there.
COPY engine/named/backbone.py /tmp/prereasoner_backbone.py
COPY engine/data/weights_manifest.json /tmp/prereasoner_weights_manifest.json
RUN PYTHONPATH=/tmp python - <<'PY'
import hashlib
import json

from huggingface_hub import hf_hub_download
from prereasoner_backbone import BACKBONES

spec = BACKBONES["bge-m3"]
with open("/tmp/prereasoner_weights_manifest.json", encoding="utf-8") as source:
    pinned = json.load(source)["base_models"]["bge-m3"]["files"]
for name, expected in sorted(pinned.items()):
    path = hf_hub_download(spec.hub, name, revision=spec.revision)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise SystemExit(f"bge-m3 {name}: sha256 {digest.hexdigest()} is not the manifest's {expected}")
PY

# ---------- runtime ----------
FROM python:3.11-slim@sha256:da047cb8f9d1d98e5c070f5300ba9f7274e33b8fc0e5be5ed88740aed1b95ba9

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    # Baked-in HF cache (builder stage); never touch the network for models at runtime.
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

WORKDIR /app

# The one-time Community Edition seed import runs pg_restore inside this same immutable
# image.  Keeping the client here avoids a second database-tool image or a live Wikidata
# bootstrap during installation; the serving process never invokes pg_restore.
# The GPU image also carries a C compiler: Triton, which torch's CUDA build brings, compiles a helper for its CUDA
# driver with it the first time one of its kernels runs, and torch sends the schema encoder's rotary-position product
# (engine/encoder.py, Qwen2) to a Triton kernel on CUDA. Without one every question failed "Failed to find C
# compiler" (a private RTX Pro 6000 copy, 2026-12-12). The CPU image runs no Triton and gets none.
ARG ENGINE_LOCK=requirements.lock.txt
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client \
      $(if [ "${ENGINE_LOCK}" = requirements-gpu.lock.txt ]; then echo gcc libc6-dev; fi) \
 && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/hf /opt/hf
COPY LICENSE THIRD_PARTY.md /licenses/

# engine/ includes engine/data/* when the weights exist locally; in a fresh clone only
# the small committed artifacts (alloc.json, taxonomy.csv, thresholds, word_*.json) come along.
COPY engine/ /app/engine/

# regress/ = the pre-deploy regression gate (regress.run_regression). Shipped in the image so cloudbuild
# can run the OFFLINE tier against the real weights right after build (no Postgres needed) — see cloudbuild.yaml.
COPY regress/ /app/regress/

# db/sync = the scheduled knowledgebase refresh (ecb-rates-refresh Cloud Run job runs
# `python -m db.sync.sources.ecb.sync && python -m db.sync.build_exchange_rate` on THIS image, so
# rates data and serving code always come from one artifact). 449K; psycopg2 is already a serving
# dependency and `requests` arrives with transformers.
COPY db/ /app/db/

# Startup gate: verify the gitignored model artifacts are actually in the image (or in a
# mounted PREREASONER_DATA_DIR) BEFORE handing off to the server, so a weights-less image
# fails fast with instructions instead of a torch FileNotFoundError stack trace.
COPY <<'EOF' /app/entrypoint.sh
#!/bin/sh
set -e
DATA_DIR="${PREREASONER_DATA_DIR:-/app/engine/data}"
# The retention job uses PostgreSQL and optional Firebase Admin only; it must not load or
# require the multi-GB model bundle.
if [ "$1" = "python" ] && [ "$2" = "-m" ] && [ "$3" = "engine.retention_cleanup" ]; then
    exec "$@"
fi
missing=""
for f in encoder.pt encoder_meta.pt anchor_assignment.npz primitives.npz qwen_lora; do
    [ -e "$DATA_DIR/$f" ] || missing="$missing $f"
done
if [ -n "$missing" ]; then
    echo "FATAL: Prereasoner model artifacts are missing from $DATA_DIR:" >&2
    echo "   $missing" >&2
    echo "" >&2
    echo "These files are gitignored (large binaries) and were not present when the image" >&2
    echo "was built. To fix, either:" >&2
    echo "  1. Place the artifacts in engine/data/ and rebuild the image" >&2
    echo "     (see engine/data/README.md for the full artifact list), or" >&2
    echo "  2. Mount a directory containing them and set PREREASONER_DATA_DIR, e.g." >&2
    echo "     docker run -v /path/to/data:/data -e PREREASONER_DATA_DIR=/data ..." >&2
    exit 1
fi
exec "$@"
EOF
RUN chmod +x /app/entrypoint.sh

EXPOSE 8080

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "-m", "engine.server"]
