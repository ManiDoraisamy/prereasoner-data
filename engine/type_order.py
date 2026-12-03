"""The order between the knowledgebase's user-defined types, as the typed column head reads it: which of the types
that fire on a column is the column's (engine/kb_columns.py KbColumns, and the head's fit and evaluation,
training/kb_tables/typed_head.py, typed_eval.py). No imports: the fit runs it on a leased GPU."""
from __future__ import annotations


def most_specific(fired: dict[str, float], under: dict[str, list[str]]) -> str | None:
    """Of the fired types (type -> sigmoid), the one no other fired type lies under (``under``: a type -> the types
    under it); the higher sigmoid, then the name, between unrelated ones. None when nothing fired: 'Herculano Borges;
    Hermann Helewegh' fires human and politician, and politician lies under human."""
    kept = [t for t in fired if not any(u in fired for u in under.get(t, ()))] or list(fired)
    return max(kept, key=lambda t: (fired[t], t)) if kept else None
