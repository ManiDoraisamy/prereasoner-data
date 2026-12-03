"""The export of knowledgebase."words" the head's columns and the word vectors are built from: one JSON line a row
(id, surface, canonical, type, qid, norm), in the order of id, gzipped. ``norm`` is the row's stored key, which the
serving lookup reads the word's rows by (engine/kb_columns.py ``norms``): a row's stored key need not be what today's
normalizer makes of its surface ('Charite' is stored as 'charit'). A read of the knowledgebase the engine is
configured for (engine/config.py KB_PG_*), as one COPY; it writes nothing there.

The export is audited before it is written (``audit``), and none is written while a word fails: the vectors and their
floors are built from it, and what it holds wrongly they serve.

usage: python -X utf8 -m training.kb_tables.export OUT.jsonl.gz"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import tempfile
from pathlib import Path


def audit(words: list[dict]) -> list[str]:
    """What is wrong with the words, each kind once with its count and an example; empty when nothing is. Each was
    found in production on 2026-12-03: 25,676 cities were named by their own item id (the sync stored the id the
    label service binds for an item without an English label), nearly every hospital's word was stored twice, 180
    city words were copies with no country, and every name in no Latin script had the empty key."""
    from engine.embeddings import normalize_surface
    kinds: dict[str, list] = {}
    seen = set()
    for word in words:
        surface, qid = word["surface"], word["qid"]
        where = (word["type"], surface, qid)
        if not surface:
            kinds.setdefault("a word has no surface", []).append(where)
            continue
        if qid and qid in (surface, word["canonical"]):
            kinds.setdefault("a word, or the name it stands for, is its own item's id", []).append(where)
        if qid and where in seen:
            kinds.setdefault("a word is stored twice for one item", []).append(where)
        seen.add(where)
        if not word["norm"] and normalize_surface(surface):
            kinds.setdefault("a word has no key though its surface has one", []).append(where)
    return [f"{kind}: {len(found)} (e.g. {found[0]})" for kind, found in sorted(kinds.items())]


def main(argv: list[str]) -> int:
    from engine.pg import _pg
    out = Path(argv[0])
    connection = _pg()
    try:
        connection.set_session(readonly=True)
        with tempfile.TemporaryFile(mode="w+b") as raw:
            connection.cursor().copy_expert(
                'COPY (SELECT id, surface, canonical, type, qid, norm FROM knowledgebase."words" ORDER BY id) '
                "TO STDOUT WITH (FORMAT csv)", raw)
            raw.seek(0)
            words = [{"id": int(word_id), "surface": surface or None, "canonical": canonical or None, "type": kind,
                      "qid": qid or None, "norm": norm or None}
                     for word_id, surface, canonical, kind, qid, norm in csv.reader(io.TextIOWrapper(raw, encoding="utf-8"))]
    finally:
        connection.close()
    problems = audit(words)
    if problems:
        raise SystemExit("the words fail their audit, nothing written:\n  " + "\n  ".join(problems))
    with gzip.open(out, "wt", encoding="utf-8", newline="\n") as target:
        for word in words:
            target.write(json.dumps(word, ensure_ascii=False) + "\n")
    print(f"{len(words)} words written to {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
