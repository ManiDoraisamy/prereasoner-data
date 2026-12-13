"""The surface forms the knowledgebase's words are matched by: a name's normalized surface (``normalize_surface``, the
``norm`` column of knowledgebase."words"), whether two surfaces are one name (``same_name``), and the place names a
demonym can stand for (``demonym_stems``). engine/kb_columns.py matches a cell to its word by these and the word
vectors; no model is held here.
"""
from __future__ import annotations
import re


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
