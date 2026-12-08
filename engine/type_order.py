"""The order between the knowledgebase's user-defined types, as the typed column head reads it: which of the types
that fire on a column is the column's, and the score a type fires at (engine/kb_columns.py KbColumns, and the head's
fit and evaluation, training/kb_tables/typed_head.py, cuts.py, typed_eval.py). No imports: the fit runs it on a leased
GPU."""
from __future__ import annotations

LIKELY = 0.5               # more likely than not: the least sigmoid any type fires at, and the one the head leans to a type at


def fires_at(cut: float) -> float:
    """The sigmoid a type fires at: its fitted cut, LIKELY at least. A sigmoid under one half says the column is more
    likely not the type. The head in production was fitted with cuts down to 3.7e-25 (element's 4.1e-13, car model's
    5.7e-13): such a type fired on every column, and a column whose cells a table's words happen to spell joined it, the
    demo's customer tier (Bronze, Gold, Silver) the chemical elements, scored 5e-6 (2026-12-08)."""
    return max(float(cut), LIKELY)


def most_specific(fired: dict[str, float], under: dict[str, list[str]]) -> str | None:
    """Of the fired types (type -> sigmoid), the one no other fired type lies under (``under``: a type -> the types
    under it); the higher sigmoid, then the name, between unrelated ones. None when nothing fired: 'Herculano Borges;
    Hermann Helewegh' fires human and politician, and politician lies under human."""
    kept = [t for t in fired if not any(u in fired for u in under.get(t, ()))] or list(fired)
    return max(kept, key=lambda t: (fired[t], t)) if kept else None
