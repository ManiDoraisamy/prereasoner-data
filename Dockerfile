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
# The vector source (engine/config.py VECTORS) chooses the lock:
#   Option 1, gemini-embedding-2 (the default): requirements.lock.txt. The engine runs no model of its own: no torch,
#     no Hugging Face model in the image.
#   Option 2, bge-m3: requirements-bge-m3.lock.txt (CPU) or requirements-gpu.lock.txt (torch's CUDA build), with stock
#     bge-m3 baked in below.
#
# The manifest-pinned bundle files (engine/data/weights_manifest.json "files") are GITIGNORED: present in a
# full working copy, absent in a fresh clone/CI. `COPY engine/` succeeds either way, so the *build* never
# fails on missing weights — instead the entrypoint checks for them at container START
# and exits with a clear, actionable message. See engine/data/README.md.

# ---------- builder: resolve + install the full serving stack ----------
FROM python:3.11-slim@sha256:da047cb8f9d1d98e5c070f5300ba9f7274e33b8fc0e5be5ed88740aed1b95ba9 AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Each lock pins its complete stack and hashes every distribution; requirements.txt and requirements-bge-m3.txt
# remain the human-maintained inputs used to regenerate them. requirements-gpu.lock.txt is requirements-bge-m3.txt
# with torch's CUDA build and the CUDA libraries it brings (tests/test_release.py holds it equal to the CPU bge-m3 lock
# otherwise); that image also runs on a CPU (DEVICE=cpu, the default).
ARG ENGINE_LOCK=requirements.lock.txt
COPY ${ENGINE_LOCK} /tmp/requirements.lock.txt
RUN case "${ENGINE_LOCK}" in requirements.lock.txt|requirements-bge-m3.lock.txt|requirements-gpu.lock.txt) ;; \
      *) echo "ENGINE_LOCK must be requirements.lock.txt, requirements-bge-m3.lock.txt or requirements-gpu.lock.txt" >&2; exit 1 ;; esac \
 && pip install --require-hashes -r /tmp/requirements.lock.txt

# Option 2's stock bge-m3 (~2.3 GB), the Decisions path's stock reading of every own-data question
# (engine/program/stock.py BackboneVectors), loaded once at startup. Cloud Run containers must NOT download models at
# boot — the startup probe times out and HF rate limits unauthenticated pulls. Its hub id and revision are
# engine/named/backbone.py's; exactly the files weights_manifest.json pins under base_models are baked in, and each
# must match its SHA-256 there. The model is public, so builds need no maintainer secret. Option 1's image bakes none
# (an empty cache).
ENV HF_HOME=/opt/hf
COPY engine/named/backbone.py /tmp/prereasoner_backbone.py
COPY engine/data/weights_manifest.json /tmp/prereasoner_weights_manifest.json
RUN mkdir -p /opt/hf && PYTHONPATH=/tmp python - <<'PY'
import hashlib
import json
import os
import sys

if os.environ["ENGINE_LOCK"] == "requirements.lock.txt":
    sys.exit(0)                                     # Option 1: no torch, and no model of its own to bake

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
# driver with it the first time one of its kernels runs. Without one every question failed "Failed to find C
# compiler" (a private RTX Pro 6000 copy, 2026-12-12). The CPU images run no Triton and get none.
ARG ENGINE_LOCK=requirements.lock.txt
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client \
      $(if [ "${ENGINE_LOCK}" = requirements-gpu.lock.txt ]; then echo gcc libc6-dev; fi) \
 && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/hf /opt/hf
COPY LICENSE THIRD_PARTY.md /licenses/

# engine/ includes engine/data/* when the weights exist locally; in a fresh clone only
# the small committed artifacts (the mark's and the scale's JSON, the heads' for bge-m3's bundle, word_*.json) come along.
COPY engine/ /app/engine/
# The upload limits' one definition, which engine/request_validation.py reads; the page and the add-ons load it too.
COPY web/public/lib/upload-limits.js /app/web/public/lib/upload-limits.js

# regress/ = the pre-deploy regression gate (regress.run_regression). Shipped in the image so cloudbuild
# can run the OFFLINE tier against the real weights right after build (no Postgres needed) — see cloudbuild.yaml.
COPY regress/ /app/regress/

# db/sync = the scheduled knowledgebase refresh (ecb-rates-refresh Cloud Run job runs
# `python -m db.sync.sources.ecb.sync && python -m db.sync.build_exchange_rate` on THIS image, so
# rates data and serving code always come from one artifact). 449K; psycopg2 and `requests` are serving
# dependencies.
COPY db/ /app/db/

# Startup gate: verify the gitignored bundle files weights_manifest.json pins are actually in the image (or in a
# mounted PREREASONER_DATA_DIR) BEFORE handing off to the server, so a weights-less image
# fails fast with instructions instead of a FileNotFoundError stack trace.
COPY <<'EOF' /app/entrypoint.sh
#!/bin/sh
set -e
DATA_DIR="${PREREASONER_DATA_DIR:-/app/engine/data}"
# The retention job uses PostgreSQL and optional Firebase Admin only; it must not load or
# require the multi-GB model bundle.
if [ "$1" = "python" ] && [ "$2" = "-m" ] && [ "$3" = "engine.retention_cleanup" ]; then
    exec "$@"
fi
missing=$(python - "$DATA_DIR" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
with open("/app/engine/data/weights_manifest.json", encoding="utf-8") as source:
    files = json.load(source)["files"]
print(" ".join(name for name in sorted(files) if not (root / name).is_file()))
PY
)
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
