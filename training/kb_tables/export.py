"""The export of knowledgebase."words" the head's columns and the word vectors are built from: one JSON line a row
(id, surface, canonical, type, qid, norm), in the order of id, gzipped. ``norm`` is the row's stored key, which the
serving lookup reads the word's rows by (engine/kb_columns.py ``norms``): a row's stored key need not be what today's
normalizer makes of its surface ('Charite' is stored as 'charit'). A read of the knowledgebase the engine is
configured for (engine/config.py KB_PG_*), as one COPY; it writes nothing there.

The export is audited before it is written (``audit``), and none is written while a word fails: the vectors and their
floors are built from it, and what it holds wrongly they serve.

Beside the words it writes the knowledgebase's own order between its types (``order_path``: OUT.order.json, {"under":
{a type's label: the labels of the types under it}}), read off knowledgebase."types" in the same read (``type_order``):
the word vectors carry it to serving (training/kb_tables/vectors.py assemble, kb_words/words.json ``under``), where a
column the Decisions API names a type may join a table of a type under it (engine/kb_columns.py ``KbColumns.listed``).

usage: python -X utf8 -m training.kb_tables.export OUT.jsonl.gz"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import tempfile
from collections import defaultdict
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


def order_path(words_path: Path) -> Path:
    """The type order written beside a words export: words.jsonl.gz -> words.order.json."""
    return words_path.with_name(words_path.name.split(".")[0] + ".order.json")


def type_order(types: list[tuple[str, str, str | None]]) -> dict[str, list[str]]:
    """{a type's label: the labels of the types under it}, by the knowledgebase's own tree of types (``types``: each
    row of knowledgebase."types" as (qid, label, parent's qid)): U lies under T when T stands on U's chain of parents.
    U.S. state lies under administrative territorial entity; city, under urban settlement, does not. A type with
    nothing under it is left out, and a chain that returns to itself ends there."""
    label = {qid: name for qid, name, _parent in types if name}
    parent = {qid: up for qid, _name, up in types}
    under = defaultdict(set)
    for qid, name in label.items():
        seen, at = {qid}, parent.get(qid)
        while at in label and at not in seen:
            seen.add(at)
            if label[at] != name:
                under[label[at]].add(name)
            at = parent.get(at)
    return {name: sorted(lower) for name, lower in sorted(under.items())}


def main(argv: list[str]) -> int:
    from engine.pg import _pg
    out = Path(argv[0])
    connection = _pg()
    try:
        connection.set_session(readonly=True)
        cursor = connection.cursor()
        cursor.execute('SELECT qid, label, parent_qid FROM knowledgebase."types" ORDER BY qid')
        order = type_order([(qid, label, parent) for qid, label, parent in cursor.fetchall()])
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
    order_path(out).write_text(json.dumps({"under": order}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(words)} words written to {out}; {len(order)} types with types under them to {order_path(out)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
