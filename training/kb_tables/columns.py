"""Training and held-out columns for the knowledgebase-table head, drawn from the knowledgebase's own words and from
Wikidata's labels in other languages. Every column is written the way the head reads a column, header then sample
cells ("<header>: a; b; c"), and labelled with its table.

* Each table (training.kb_tables.TABLES): COLUMNS_PER_TABLE columns of 4 to 12 of its words (canonical and alias
  surfaces, a seeded draw), half with no header ("Column A" and the like) and half headed by the table's own label.
* Countries and cities in 15 languages: columns of 4 to 12 Wikidata labels of one language, for the entities whose id
  hashes even (training); those whose id hashes odd make the held-out multilingual columns.
Words of entities in the held-out half never appear in a training column of countries or cities.

usage: python -I -X utf8 -m training.kb_tables.columns WORDS.jsonl.gz LABELS.jsonl OUT_DIR"""
from __future__ import annotations

import gzip
import hashlib
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

from training.kb_tables import TABLES

COLUMNS_PER_TABLE = 600
LABEL_COLUMNS = 40         # columns of one language's labels of one kind and half
# Tables added to the head after its first fit: their columns follow the label columns, so the promoted head's inputs
# (kb_table_head.json "inputs") are what this module writes. training.kb_tables.head draws its validation rows by
# position, and an added table's columns placed among the others would move them.
ADDED = ("element",)
QID = re.compile(r"^Q[0-9]+$")         # an entity Wikidata gives no label: its id is no name anyone writes


def held_out(qid) -> bool:
    return bool(qid) and int(hashlib.sha256(str(qid).encode()).hexdigest(), 16) % 2 == 1


def text(header: str, cells: list[str]) -> str:
    return f"{header}: " + "; ".join(cell[:40] for cell in cells)


def columns_of(pool, kind, count, draw, headers):
    pool = sorted(set(pool))
    made = []
    for n in range(count):
        width = min(len(pool), draw.randint(4, 12))
        if width < 3:
            break
        made.append({"table": kind, "text": text(headers[n % len(headers)], draw.sample(pool, width))})
    return made


def build(words_path: Path, labels_path: Path) -> tuple[list[dict], list[dict]]:
    surfaces = defaultdict(list)
    for word in map(json.loads, gzip.open(words_path, "rt", encoding="utf-8")):
        surface = (word["surface"] or "").strip()
        if word["type"] in TABLES and surface and not QID.match(surface):
            if word["type"] in ("city", "country") and held_out(word["qid"]):
                continue
            surfaces[word["type"]].append(surface)
    labels = defaultdict(list)
    opener = gzip.open if labels_path.suffix == ".gz" else open
    with opener(labels_path, "rt", encoding="utf-8") as source:
        for label in map(json.loads, source):
            kind = "city" if label["type"] == "city" else "country"
            labels[(kind, label["language"], held_out(label["qid"]))].append(label["label"])
    train, held = [], []
    neutral = [f"Column {letter}" for letter in "ABCDEFGH"]

    def table_columns(kind):
        draw = random.Random(f"kb:{kind}")
        return (columns_of(surfaces[kind], kind, COLUMNS_PER_TABLE // 2, draw, neutral)
                + columns_of(surfaces[kind], kind, COLUMNS_PER_TABLE // 2, draw, [kind]))

    for kind in TABLES:
        if kind not in ADDED:
            train += table_columns(kind)
    for (kind, language, odd), pool in sorted(labels.items()):
        draw = random.Random(f"wd:{kind}:{language}:{odd}")
        made = columns_of(pool, kind, LABEL_COLUMNS, draw, neutral)
        for column in made:
            column["language"] = language
        (held if odd else train).extend(made)
    for kind in ADDED:
        train += table_columns(kind)
    return train, held


def main(argv: list[str]) -> int:
    words_path, labels_path, out = Path(argv[0]), Path(argv[1]), Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    train, held = build(words_path, labels_path)
    for name, rows in (("kb_train_columns.jsonl", train), ("kb_heldout_multilingual.jsonl", held)):
        with (out / name).open("w", encoding="utf-8", newline="\n") as target:
            for row in rows:
                target.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(len(train), "training columns;", len(held), "held-out multilingual columns", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
