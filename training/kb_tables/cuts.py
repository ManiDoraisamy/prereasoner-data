"""The score each type of the typed column head fires at (training/kb_tables/typed_head.py chooses them on its
validation columns with ``choose``; training/kb_tables/promote.py refuses a head whose cuts break the floor).

A cut is the lowest score, one half at least (engine/type_order.py LIKELY), at which a precision of the validation columns at or over it are the type's,
with FIRES_LEAST of them right. Without the floor the lowest such score lay wherever the last validation column of the
type happened to score, however near zero: bank's was 7.75e-28 on the first audited set, under the least value
serving's clipped sigmoid can give (CLIP), so bank fired on every column as served, while the scores kept in half
precision hid it from the gates; the head in production had cuts at 3.7e-25, 1e-19 and 5.7e-13 (2026-12-03). A sigmoid
under one half says the column is more likely not the type: it never fires, and serving reads any cut so
(engine/type_order.py fires_at)."""
from __future__ import annotations

import numpy as np

from engine.type_order import LIKELY

FIRES_LEAST = 10           # right validation columns a type's cut must hold
PRECISIONS = (0.95, 0.9, 0.85, 0.8)     # the precisions a type's cut may keep, the highest first (``choose``)
CLIP = 60.0                # serving clips a logit to this before its sigmoid (engine/kb_columns.py KbColumns.scores)
NEVER = 1.01               # the cut of a type that never fires


def cut(scores: np.ndarray, labels: np.ndarray, weights: np.ndarray, target: float) -> float:
    """The lowest score, LIKELY at least, at which ``target`` of the columns at or over it, each by its weight, are the
    type's, with FIRES_LEAST of them right; NEVER when none is: a type its validation shows too few columns of never
    fires (a cut read on three columns of polling organizations was 0.003, and it fired on every column of brands)."""
    if not len(scores):
        return NEVER
    order = np.argsort(-scores, kind="stable")
    right_weight = np.cumsum((labels * weights)[order])
    precision = right_weight / np.cumsum(weights[order])
    right = np.cumsum(labels[order])
    ok = np.nonzero((precision >= target) & (right >= FIRES_LEAST) & (scores[order] >= LIKELY))[0]
    return float(scores[order[ok.max()]]) if len(ok) else NEVER


def choose(scores: np.ndarray, labels: np.ndarray, known: np.ndarray, real: np.ndarray, types: list[str],
           below: dict[str, list[str]], joined: set[str], real_weight: float) -> tuple[dict[str, float], dict[str, float], float]:
    """Every type's cut and the precision it keeps, chosen on the validation columns (``scores``, ``labels`` and
    ``known`` a row a column and a column a type; ``real`` the real columns): (cuts, precisions, the net they reach).

    Each type has one cut for each precision of PRECISIONS (``cut``, a real column weighing ``real_weight`` drawn ones).
    Every type starts at the first; then each type that joins a table (``joined``) in turn takes the precision under
    which the real columns' picks are right most often less wrong, the others held, until none moves. A real column's
    pick is the most specific fired type among those that join a table, as serving reads it (engine/type_order.py); it
    is right when it is one of the column's types that none of its other types lies under, wrong when the column is
    labelled not of it, and neither when it is unsaid or lies over one of the column's types. One precision for every
    type, with a pick over the column's own type counted right, left athlete's cut at 1.0000: a column of athletes read
    as human cost nothing, and the real gate counts it wrong (2026-12-03)."""
    from engine.type_order import most_specific
    index = {t: k for k, t in enumerate(types)}
    tried = {p: np.array([cut(scores[known[:, k], k], labels[known[:, k], k].astype(float),
                              np.where(real[known[:, k]], real_weight, 1.0), p) for k in range(len(types))]) for p in PRECISIONS}
    rows = np.nonzero(real)[0] if real.any() else np.arange(len(scores))
    own = []                                             # each row's types none of its other types lies under
    for i in rows:
        held = {t for t in types if known[i, index[t]] and labels[i, index[t]]}
        own.append({t for t in held if not any(u in held for u in below.get(t, ()))})
    columns = [index[t] for t in types if t in joined]

    def net(at: np.ndarray) -> float:
        total = 0.0
        for n, i in enumerate(rows):
            fired = {types[k]: float(scores[i, k]) for k in columns if scores[i, k] >= at[k]}
            picked = most_specific(fired, below)
            if picked is None:
                continue
            k = index[picked]
            total += 1.0 if picked in own[n] else -1.0 if known[i, k] and not labels[i, k] else 0.0
        return total

    kept = {t: PRECISIONS[0] for t in types}
    at = tried[PRECISIONS[0]].copy()
    best = net(at)
    for _round in range(len(PRECISIONS) * 2):
        moved = False
        for t in types:
            if t not in joined:
                continue
            k = index[t]
            for p in PRECISIONS:
                if p == kept[t]:
                    continue
                trial = at.copy()
                trial[k] = tried[p][k]
                reached = net(trial)
                if reached > best + 1e-9:                # a tie keeps the precision held: the first is the highest
                    best, at, kept[t], moved = reached, trial, p, True
        if not moved:
            break
    return {t: float(at[index[t]]) for t in types}, kept, best
