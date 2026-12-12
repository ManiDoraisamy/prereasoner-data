"""The RETRIEVAL embedder for entity resolution (separate from the interpretable unit encoder).

Why a different model: a generative LM's mean-pooled hidden states are an anisotropic space that is NOT a
metric space for entity-linking (measured: "USA" is nearer to "Australia" than to "United States").
bge-small-en-v1.5 is contrastively trained for retrieval, so cosine distance is meaningful: "US"/"USA"/"UK"/
"Deutschland"/"Holland"/"Bombay" all land on the right canonical entity, and prepositions ("in") /
non-entities ("Indiana") stay below threshold. This embedder backs:
  - the world `words` vector index (one row per canonical entity)
  - CSV cell-value resolution + spaCy-parsed prompt-word resolution (engine.entities)

bge-small sentence embedding = the [CLS] token of last_hidden_state, L2-normalized (per the model card), so
cosine similarity == dot product. 384-dim. CPU-fine (33M params).
"""
from __future__ import annotations
import re
import threading
import numpy as np

from engine.model_revisions import BGE_MODEL_ID as _MODEL_ID, BGE_REVISION as _MODEL_REVISION


def normalize_surface(s):
    """Match key for EXACT alias lookup: lowercase, drop a leading 'the', squish to alphanumerics.
    'the U.S.A.'->'usa', 'the United States'->'unitedstates', 'U. S.'->'us', 'New York'->'newyork'. Only the
    SURFACE form is normalized for matching — the stored canonical PK is untouched (this is NOT lowercasing a
    join key into a non-PK; it's how a query form finds its surface row, which then yields the real PK)."""
    s = (s or "").strip().lower()
    if s.startswith("the "):
        s = s[4:]
    key = re.sub(r"[^a-z0-9]+", "", s)
    # A name with no Latin letter or digit keeps its own letters: every such name had the empty key (through
    # 2026-12-03), under which none was found and any two counted as spelled the same.
    return key or "".join(ch for ch in s if ch.isalnum())


def same_name(a, b):
    """Whether two written forms are one name: one key (``normalize_surface``), and a key at all (a form of
    punctuation alone has none, and is no name)."""
    key = normalize_surface(a)
    return bool(key) and key == normalize_surface(b)


def demonym_stems(name):
    """The place names a demonym can stand for: its name minus '-n' or '-an' ('European' -> 'Europe',
    'North American' -> 'North America'). Every stem is only a candidate: a caller keeps it only when it is
    itself a world name of the kind the caller reads."""
    return [name[:-len(end)] for end in ("n", "an") if name.lower().endswith(end)]


class Embedder:
    """Lazy singleton around bge-small. `.encode(texts) -> (n, 384) float32`, L2-normalized rows. Built once whatever
    threads ask first (a question beside a workbook's background preparation, or the warm-up: two model builds at once
    touch process-wide torch state), and its tokenizer takes one call at a time, as engine/named/backbone.py's does."""
    _inst = None
    _building = threading.Lock()
    _tokenizing = threading.Lock()

    def __init__(self):
        import torch
        from transformers import AutoTokenizer, AutoModel
        self._torch = torch
        self.tok = AutoTokenizer.from_pretrained(_MODEL_ID, revision=_MODEL_REVISION)
        from engine.config import serving_device
        self.mdl = AutoModel.from_pretrained(
            _MODEL_ID, revision=_MODEL_REVISION, low_cpu_mem_usage=True
        ).eval().to(serving_device())
        self.dim = self.mdl.config.hidden_size          # 384

    @classmethod
    def get(cls):
        if cls._inst is None:
            with cls._building:
                if cls._inst is None:
                    cls._inst = cls()
        return cls._inst

    def encode(self, texts, batch=64):
        from engine.compute import worker
        torch = self._torch
        if isinstance(texts, str):
            texts = [texts]
        if not texts:
            return np.zeros((0, self.dim), np.float32)
        out = []
        with torch.no_grad():
            for i in range(0, len(texts), batch):
                chunk = [("" if t is None else str(t)) for t in texts[i:i + batch]]
                with self._tokenizing:
                    enc = self.tok(chunk, padding=True, truncation=True, max_length=32, return_tensors="pt")
                enc = enc.to(self.mdl.device)

                def run(enc=enc):
                    with torch.no_grad():
                        cls = self.mdl(**enc).last_hidden_state[:, 0]          # [CLS]
                        return torch.nn.functional.normalize(cls, p=2, dim=1).cpu().numpy().astype(np.float32)
                out.append(worker().run(run))         # on the process's model worker (engine/compute.py)
        return np.vstack(out)


def pgvector_literal(vec):
    """psycopg2 has no pgvector adapter here -> format as a '[v1,v2,...]' text literal for ::vector casts."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"
