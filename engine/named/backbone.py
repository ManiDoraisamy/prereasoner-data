"""The stock text encoder of the Decisions path: bge-m3 (568M parameters, an XLM-R large retrained for retrieval in many
languages), its base weights at a pinned revision (engine/program/stock.py; the typed column head and word
vectors read the same model, engine/kb_columns.py).

A text's vector is the mean of its tokens' last hidden states, float32 always, and depends on the text alone: each
text is padded to its length's bucket (a power of two from MIN_BUCKET tokens up to the call's limit), so its vector is
the same whatever else is read beside it. Padded to the longest text of its batch, a text got other float noise (about
4e-6 on bge-m3), and a run's order moved the closed questions' bodies (3 of 1,433 dev answers with no change made,
2026-12-06). A batch's row count changes no vector (bge-m3 at 16, 32 and 128 tokens, 1 to 64 rows, 2026-12-11) and its
cost is linear in its rows, so a batch holds only the texts it reads.
Only local files: nothing here downloads.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import torch
from torch import nn

WORD = re.compile(r"[^\W_]+")     # a word of any script, as engine/program/index.words_of reads the sheet
MIN_BUCKET = 8                    # the shortest padded length a text is read at


def bucket_of(tokens: int, max_tokens: int) -> int:
    """The padded length a text of ``tokens`` tokens is read at: the smallest power of two from MIN_BUCKET that holds
    it, at most ``max_tokens``."""
    length = MIN_BUCKET
    while length < tokens:
        length *= 2
    return min(length, max_tokens)


def question_words(question: str) -> list[str]:
    """A question's words, whose one- to three-word phrases the stock reading encodes (engine/program/stock.py)."""
    return WORD.findall(question.casefold())


@dataclass(frozen=True, slots=True)
class BackboneSpec:
    name: str
    hub: str
    dim: int
    layers: int
    parameters: int
    table_parameters: int
    revision: str


# parameters with the pooler (566,705,152 without it), from the pinned config
BACKBONES = {"bge-m3": BackboneSpec("bge-m3", "BAAI/bge-m3", 1024, 24, 567_754_752, 256_002_048, "5617a9f61b028005a4858fdac845db406aefb181")}
def source_of(spec: BackboneSpec) -> tuple[str, bool]:
    """Where a backbone loads from, and whether only local files will do. NAMED_BACKBONE_DIR/<name> first: a copy of the
    pinned revision's weights beside its own config and tokenizer files (a pod's, or a machine's: bge-m3's hub revision
    holds only pytorch_model.bin, which transformers will not load under torch < 2.6, so a copy holds it as
    safetensors); with none, the hub at the pinned revision, read from the local cache unless NAMED_BACKBONE_ONLINE is
    set (the image bakes that cache: Dockerfile)."""
    root = os.environ.get("NAMED_BACKBONE_DIR")
    if root and (Path(root) / spec.name).exists():
        return str(Path(root) / spec.name), True
    return spec.hub, not os.environ.get("NAMED_BACKBONE_ONLINE")


class TextBackbone(nn.Module):
    """A transformers encoder and its tokenizer behind encode_texts. Load one at a time: a model build touches process-wide torch state."""

    def __init__(self, encoder: nn.Module, tokenizer, *, name: str = ""):
        super().__init__()
        self.encoder = encoder
        self.tokenizer = tokenizer
        self.name = name
        self.dim = int(encoder.config.hidden_size)
        # A fast tokenizer keeps its truncation and padding as state and rewrites it when a call asks for another
        # (encode_texts pads at one length, text_tokens counts at another), so two threads in it at once fail
        # "Already borrowed" or read a text at the other call's length. A workbook's preparation in the background
        # beside its first question did: the question answered that it could not plan (the release build of
        # a4b1a8da, 2026-12-03). One call at a time, as engine/encoder.py holds its own tokenizer; the forward pass
        # runs outside the lock.
        self._tokenizing = threading.Lock()

    def forward_tokens(self, ids: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        return self.encoder(input_ids=ids, attention_mask=mask).last_hidden_state.float()

    def encode_texts(self, texts: list[str], *, max_tokens: int = 32, batch: int = 32) -> tuple[list[str], torch.Tensor]:
        """(the distinct texts sorted by length then text, their vectors), each vector computed in a batch of at most
        ``batch`` texts of its bucket, at the bucket's length (module docstring), so it is the same whatever is read
        beside it."""
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        device = next(self.encoder.parameters()).device
        out = torch.zeros((len(distinct), self.dim), device=device)
        if not distinct:
            return distinct, out
        with self._tokenizing:
            ids = self.tokenizer(distinct, truncation=True, max_length=max_tokens)["input_ids"]
        pad = getattr(self.tokenizer, "pad_token_id", None) or 0
        buckets: dict[int, list[int]] = {}
        for at, row in enumerate(ids):
            buckets.setdefault(bucket_of(len(row), max_tokens), []).append(at)
        for length in sorted(buckets):
            rows = buckets[length]
            for start in range(0, len(rows), batch):
                taken = rows[start:start + batch]
                tokens = torch.full((len(taken), length), pad, dtype=torch.long)
                mask = torch.zeros((len(taken), length), dtype=torch.long)
                for line, at in enumerate(taken):
                    tokens[line, :len(ids[at])] = torch.tensor(ids[at], dtype=torch.long)
                    mask[line, :len(ids[at])] = 1
                tokens, mask = tokens.to(device), mask.to(device)
                hidden = self.forward_tokens(tokens, mask)
                weight = mask.unsqueeze(-1).float()
                pooled = (hidden * weight).sum(1) / weight.sum(1).clamp(min=1.0)
                out[torch.tensor(taken, device=device)] = pooled
        return distinct, out

    def text_tokens(self, texts: list[str], *, max_tokens: int = 32) -> list[int]:
        """Each text's tokens as encode_texts reads it: special tokens included, truncated at max_tokens."""
        if not texts:
            return []
        with self._tokenizing:
            encoded = self.tokenizer([text or " " for text in texts], truncation=True, max_length=max_tokens)
        return [len(ids) for ids in encoded["input_ids"]]


def load_backbone(name: str) -> TextBackbone:
    """A named backbone from local files, float32."""
    from transformers import AutoModel, AutoTokenizer
    spec = BACKBONES[name]
    source, local_only = source_of(spec)
    revision = spec.revision if source == spec.hub else None          # a copy on disk is its own revision
    tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=local_only, revision=revision)  # nosec B615: pinned above
    encoder = AutoModel.from_pretrained(source, local_files_only=local_only, add_pooling_layer=False, revision=revision).float()  # nosec B615: pinned above
    encoder.eval()
    return TextBackbone(encoder, tokenizer, name=name)


__all__ = ["BACKBONES", "MIN_BUCKET", "BackboneSpec", "TextBackbone", "WORD", "bucket_of", "load_backbone", "question_words", "source_of"]
