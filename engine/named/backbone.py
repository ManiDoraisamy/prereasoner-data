"""The stock text encoder of the Decisions path: bge-m3 (568M parameters, an XLM-R large retrained for retrieval in many
languages), its base weights at a pinned revision (engine/program/stock.py; the typed column head and word
vectors read the same model, engine/kb_columns.py).

A text's vector is the mean of its tokens' last hidden states, float32 always. Distinct texts are read once, in an order
fixed by the texts themselves, so a batch never depends on what else a sheet holds or on the sheet's order.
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
        """(the distinct texts in reading order, their vectors). Sorted by length then text, so the batches are the same whatever order or sheet they came from."""
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        device = next(self.encoder.parameters()).device
        parts = []
        for start in range(0, len(distinct), batch):
            with self._tokenizing:
                encoded = self.tokenizer(distinct[start:start + batch], padding=True, truncation=True, max_length=max_tokens, return_tensors="pt")
            ids, mask = encoded["input_ids"].to(device), encoded["attention_mask"].to(device)
            hidden = self.forward_tokens(ids, mask)
            weight = mask.unsqueeze(-1).float()
            parts.append((hidden * weight).sum(1) / weight.sum(1).clamp(min=1.0))
        return distinct, (torch.cat(parts) if parts else torch.zeros((0, self.dim), device=device))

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


__all__ = ["BACKBONES", "BackboneSpec", "TextBackbone", "WORD", "load_backbone", "question_words", "source_of"]
