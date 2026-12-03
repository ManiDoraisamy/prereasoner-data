"""Dependency-free normalization shared by offline sync builders."""
from __future__ import annotations

import re


def normalize_surface(value: str | None) -> str:
    """Return the stable exact-match key stored in knowledgebase.words.norm."""
    value = (value or "").strip().lower()
    if value.startswith("the "):
        value = value[4:]
    key = re.sub(r"[^a-z0-9]+", "", value)
    # A name with no Latin letter or digit keeps its own letters: every such name had the empty key (through
    # 2026-12-03), under which none was found and any two counted as spelled the same.
    return key or "".join(ch for ch in value if ch.isalnum())
