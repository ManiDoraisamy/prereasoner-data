"""Each table's cell floor (engine/kb_columns.py ``KbColumns.nearest``): the lowest cosine at which what meaning adds
is right PRECISION of the time. A cell whose nearest word is its own name (spelled the same once normalized,
engine/embeddings.py normalize_surface) reaches that word at any floor, as an exact lookup would; the floor decides
the rest, on two kinds of cell, as many of each:

* a name the knowledgebase holds another way: one surface of an entity with two or more, searched among the table's
  words without that surface, so only the entity's other names (its altLabels, its names in other languages) can
  match it rightly; and, for cities and countries, their Wikidata labels in 15 languages (the labels file of the archive group kb-tables),
  searched among every word;
* a misspelt name the knowledgebase holds: one edit of an entity's surface (``misspelt``), searched among every word;
* a name the knowledgebase lacks: one surface of an entity, searched among the table's words without any of that
  entity's surfaces, where every match to another name is wrong.

A cell's vector is the row its surface has in the vectors (serving encodes a cell the same way, engine/program/
stock.py); a label's is encoded by the configured source (engine/config.py VECTORS). Entities are drawn by a hash of their qid (QUERIES of a kind
a table at most). A table no floor holds to PRECISION takes NO_FLOOR: its cells reach only words spelled as their own
names. Writes the floors, their counts and the curves into kb_words/words.json (``floors``, ``calibration``).

usage: python -X utf8 -m training.kb_tables.calibrate WORDS.jsonl.gz LABELS.jsonl KB_WORDS_DIR"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from engine.embeddings import same_name

PRECISION = 0.95
QUERIES = 400
FLOORS = [round(0.70 + 0.01 * k, 2) for k in range(31)]
BLOCK = 32_768
DEFAULT_FLOOR = 0.90       # a table too small to calibrate (fewer than MIN_ENTITIES entities), on bge-m3's scale: read on
                           # the source's own through its stock scale's inverse (engine/program/stock.py ``unscaled``)
NO_FLOOR = 1.01            # no floor keeps PRECISION: a cell reaches only a word spelled as its own name
MIN_ENTITIES = 20


def _draw(qids, count, salt):
    return sorted(qids, key=lambda q: hashlib.sha256(f"{salt}:{q}".encode()).hexdigest())[:count]


def misspelt(name: str, salt: str) -> str | None:
    """One edit of ``name`` at a seeded place (a letter dropped, doubled, swapped with the next, or replaced by the
    next letter of its alphabet), or None for a name of fewer than five letters."""
    if sum(ch.isalpha() for ch in name) < 5:
        return None
    digest = int(hashlib.sha256(f"{salt}:{name}".encode()).hexdigest(), 16)
    letters = [i for i, ch in enumerate(name) if ch.isalpha()]
    at = letters[digest % len(letters)]
    kind = (digest // len(letters)) % 4
    if kind == 0:
        return name[:at] + name[at + 1:]
    if kind == 1:
        return name[:at] + name[at] + name[at:]
    if kind == 2 and at + 1 < len(name):
        return name[:at] + name[at + 1] + name[at] + name[at + 2:]
    return name[:at] + chr(ord(name[at]) + 1) + name[at + 1:]


def _nearest(queries: np.ndarray, q: np.ndarray, scale: np.ndarray, excluded: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Each query's nearest row and its cosine, each query's ``excluded`` rows left out."""
    best = np.full(len(queries), -2.0, dtype=np.float32)
    where = np.zeros(len(queries), dtype=np.int64)
    for start in range(0, len(q), BLOCK):
        sims = (queries @ q[start:start + BLOCK].astype(np.float32).T) * scale[start:start + BLOCK]
        for i, rows in enumerate(excluded):
            inside = rows[(rows >= start) & (rows < start + BLOCK)] - start
            sims[i, inside] = -2.0
        top = sims.argmax(axis=1)
        value = sims[np.arange(len(queries)), top]
        better = value > best
        best[better], where[better] = value[better], top[better] + start
    return where, best


def calibrate(words_path: Path, labels_path: Path, folder: Path) -> dict:
    meta = json.loads((folder / "words.json").read_text(encoding="utf-8"))
    q_all = np.load(folder / "vectors.npy", mmap_mode="r")
    scale_all = np.load(folder / "scale.npy")
    qids = defaultdict(lambda: defaultdict(set))          # type -> surface -> {qid}
    for word in map(json.loads, gzip.open(words_path, "rt", encoding="utf-8")):
        if word["surface"] and word["qid"]:
            qids[word["type"]][word["surface"]].add(word["qid"])
    labels = defaultdict(list)                            # type -> [(label, qid)]
    with open(labels_path, encoding="utf-8") as source:
        for label in map(json.loads, source):
            labels["city" if label["type"] == "city" else "country"].append((label["label"], label["qid"]))
    from engine.program.stock import stock_reader
    default = round(float(stock_reader().source.unscaled(DEFAULT_FLOOR)), 4)
    floors, report = {}, {}
    for table, (start, end) in sorted(meta["tables"].items()):
        surfaces = meta["surfaces"][start:end]
        q, scale = q_all[start:end], scale_all[start:end]
        names = defaultdict(list)                         # qid -> rows of its surfaces
        for i, surface in enumerate(surfaces):
            for qid in qids[table].get(surface, ()):
                names[qid].append(i)
        if len(names) < MIN_ENTITIES:
            floors[table] = default
            report[table] = {"entities": len(names), "floor": default, "note": "too few entities to calibrate"}
            continue
        present, absent = [], []                          # (query vector, excluded rows, the entity or None)
        for qid in _draw([k for k, rows in names.items() if len(rows) >= 2], QUERIES, f"present:{table}"):
            rows = sorted(names[qid])
            row = rows[int(hashlib.sha256(qid.encode()).hexdigest(), 16) % len(rows)]
            present.append((row, np.array([row]), qid))
        for qid in _draw(list(names), QUERIES, f"absent:{table}"):
            rows = sorted(names[qid])
            row = rows[int(hashlib.sha256(qid.encode()).hexdigest(), 16) % len(rows)]
            absent.append((row, np.array(rows), None))
        found = {}
        for kind, items in (("present", present), ("absent", absent)):
            if not items:
                continue
            vectors = np.stack([q[row].astype(np.float32) * scale[row] for row, _rows, _qid in items])
            where, best = _nearest(vectors, q, scale, [rows for _row, rows, _qid in items])
            found[kind] = [(qid is not None and qid in qids[table].get(surfaces[int(w)], ()), float(b),
                            same_name(surfaces[row], surfaces[int(w)]))
                           for (row, _x, qid), w, b in zip(items, where, best)]
        if table in labels:
            from engine.program.stock import stock_reader
            chosen = _draw(sorted({(label, qid) for label, qid in labels[table] if qid in names}), 2 * QUERIES,
                           f"labels:{table}")
            vectors = stock_reader().encode([label for label, _qid in chosen])
            where, best = _nearest(vectors, q, scale, [np.zeros(0, dtype=np.int64)] * len(chosen))
            found["labels"] = [(qid in qids[table].get(surfaces[int(w)], ()), float(b),
                                same_name(label, surfaces[int(w)]))
                               for (label, qid), w, b in zip(chosen, where, best)]
        typos = [(misspelt(surfaces[sorted(names[qid])[0]], qid), qid)
                 for qid in _draw(list(names), QUERIES, f"typo:{table}")]
        typos = [(text, qid) for text, qid in typos if text]
        if typos:
            from engine.program.stock import stock_reader
            vectors = stock_reader().encode([text for text, _qid in typos])
            where, best = _nearest(vectors, q, scale, [np.zeros(0, dtype=np.int64)] * len(typos))
            found["typos"] = [(qid in qids[table].get(surfaces[int(w)], ()), float(b),
                               same_name(text, surfaces[int(w)]))
                              for (text, qid), w, b in zip(typos, where, best)]
        held = [item for kind in ("present", "labels", "typos") for item in found.get(kind, ())]
        lacked = found.get("absent", [])
        # What meaning adds: a match whose word is not the cell's own name (normalize_surface) once its own name is
        # gone; a cell whose nearest word is its own name reaches it at any floor (KbColumns.nearest).
        added_held = [(right, sim) for right, sim, same in held if not same]
        added_lacked = [sim for right, sim, same in lacked if not same]
        weight = len(held) / len(lacked) if lacked else 0.0            # as many lacked names as held ones
        curve = []
        for floor in FLOORS:
            right = sum(1 for ok, sim in added_held if ok and sim >= floor)
            wrong_held = sum(1 for ok, sim in added_held if not ok and sim >= floor)
            wrong_lacked = sum(1 for sim in added_lacked if sim >= floor)
            matched = right + wrong_held + weight * wrong_lacked
            curve.append({"floor": floor, "right": right, "wrong_held": wrong_held, "wrong_lacked": wrong_lacked,
                          "held": len(held), "added_held": len(added_held), "lacked": len(lacked),
                          "precision": round(right / matched, 4) if matched else None,
                          "recall": round(right / len(added_held), 4) if added_held else None})
        ok = [point for point in curve if point["precision"] is not None and point["precision"] >= PRECISION]
        floor = ok[0]["floor"] if ok else NO_FLOOR
        floors[table] = floor
        report[table] = {"entities": len(names), "floor": floor, "curve": curve}
        point = next((p for p in curve if p["floor"] == floor), None)
        print(f"{table}: floor {floor} " + (f"precision {point['precision']} recall {point['recall']} "
              f"({point['right']} right of {point['added_held']} held names not spelled as a word; "
              f"{point['wrong_lacked']} of {point['lacked']} lacked names matched another)"
              if point else "no floor keeps the precision"), flush=True)
    meta["floors"], meta["calibration"] = floors, {"precision": PRECISION, "queries": QUERIES, "tables": report}
    (folder / "words.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return floors


def main(argv: list[str]) -> int:
    from regress.eval_sets import use_vector_source
    use_vector_source(4)            # the labels' and typos' vectors from the configured source, Gemini's kept by text
    calibrate(Path(argv[0]), Path(argv[1]), Path(argv[2]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
