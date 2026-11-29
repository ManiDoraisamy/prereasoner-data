"""Embed, by the trainer's own call, every text of the given files that the corpus cache does not hold.
usage (repository root): python embed_extra.py CORPUS_CACHE.npz OUT.npz FILE [FILE ...]   (.jsonl with "text", or a .json object of texts)"""
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402
import torch  # noqa: E402

from engine.artifact_provenance import semantic_encoder_fingerprint  # noqa: E402
from engine.config import BASE_MODEL_ID, BASE_MODEL_REVISION, DATA_DIR  # noqa: E402
from training.schema_org.train_property_head import _embeddings  # noqa: E402

held = set() if sys.argv[1] == "-" else set(str(value) for value in np.load(sys.argv[1], allow_pickle=False)["text_hashes"])
texts, seen = [], set()
for name in sys.argv[3:]:
    path = Path(name)
    found = (list(json.loads(path.read_text(encoding="utf-8")).values()) if path.suffix == ".json"
             else [json.loads(line)["text"] for line in path.open(encoding="utf-8") if line.strip()])
    for text in found:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest not in held and digest not in seen:
            seen.add(digest)
            texts.append(text)
fingerprint = semantic_encoder_fingerprint(DATA_DIR / "qwen_lora", BASE_MODEL_ID, BASE_MODEL_REVISION)
print("texts the corpus cache lacks:", len(texts), flush=True)
_embeddings([SimpleNamespace(text=text) for text in texts], cache_path=Path(sys.argv[2]),
            device=torch.device("cuda"), batch_size=128, encoder_artifact_sha256=fingerprint)
