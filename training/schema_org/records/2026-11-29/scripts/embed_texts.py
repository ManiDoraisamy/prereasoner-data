"""Embed a list of texts with the trainer's own embedding call and write the trainer's cache format.
usage (repository root, on the pod): python embed_texts.py TEXTS.json CACHE.npz"""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.getcwd())

import torch  # noqa: E402

from engine.artifact_provenance import semantic_encoder_fingerprint  # noqa: E402
from engine.config import BASE_MODEL_ID, BASE_MODEL_REVISION, DATA_DIR  # noqa: E402
from training.schema_org.train_property_head import _embeddings  # noqa: E402

texts = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
fingerprint = semantic_encoder_fingerprint(DATA_DIR / "qwen_lora", BASE_MODEL_ID, BASE_MODEL_REVISION)
print("encoder", fingerprint, "| texts", len(texts), "| device", torch.cuda.get_device_name(0), flush=True)
_embeddings([SimpleNamespace(text=text) for text in texts], cache_path=Path(sys.argv[2]),
            device=torch.device("cuda"), batch_size=128, encoder_artifact_sha256=fingerprint)
