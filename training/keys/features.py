"""Every candidate key of Spider's and BIRD's training databases with its features and its label (training/keys).

Each database (data/inputs/spider_train.json.gz, bird_train.json.gz: each table's first 2,000 rows, cells as SQLite
gives them, with the keys the database declares) is read in each reading of training.keys READINGS:
  clean     as the database has it;
  values    each text value of a declared child key column written another way (its case, a separator, spaces);
  headers   as ``values``, and each declared child key column's header replaced by a neutral one ("Column C");
  few       (training/keys/measure.py only) as the database has it, each table cut to its first FEW_ROWS rows.
The tables go through engine/tables.py normalize_tables and engine/relations.py key_pairs as a served request's do, so
the features are the served ones. The bge-m3 vectors of the names and text cells key_pairs reads come from the
experiment's store (vectors.npz with vectors.json, float16 unit rows; engine/prepared.py WORD_ENCODER), encoded by the
stock reader (engine/program/stock.py) for texts it does not hold yet.

A key is true when the database declares it or both judges call it real (data/inputs/judge/: the undeclared pairs
that look like keys, of both corpora and both halves, each read by two judges beside its database's tables); ``verdicts``
holds the judges' agreed verdict of each judged pair ("right", "wrong" or "undecided"). The fit reads its labels from
``truth`` and leaves an undecided pair out (training/keys/fit.py). Until 2026-12-03 only the pairs a detector found on
Spider's held-out half were judged, so the fitted half taught real keys as none: hr_1's departments.location_id ->
locations.location_id, car_retails' orderdetails.ordernumber -> orders.ordernumber.

The feature ``child_reference`` is left empty here: it is the head's own reading of the child header's vector
(engine/relations.py KeyHead.reference), which the fit learns. Each candidate's header vector is kept instead
(headers.npz, the row's ``header`` its place in it), for training/keys/fit.py to fit that reading on.

usage: python -m training.keys.features EXPERIMENT          (writes data/EXPERIMENT/features.npz, features.json and
                                                             headers.npz)"""
from __future__ import annotations

import argparse
import decimal
import gzip
import hashlib
import json
import random
import sys
import time
from pathlib import Path

import numpy as np

import engine.prepared as prepared
from engine.relations import FEATURES, key_pairs
from engine.tables import normalize_tables
from training.keys import FEW_ROWS, READINGS

DATA = Path(__file__).resolve().parent / "data"
INPUTS = DATA / "inputs"
CORPORA = {"spider": "spider_train.json.gz", "bird": "bird_train.json.gz", "sheets": "sheets_train.json.gz"}
# workbooks no fit reads: a head is scored on their judged pairs (training/keys/sheets.py --test)
TESTS = {"freshdev": "freshdev_sheets.json.gz"}
# A workbook declares no key. Of these corpora a pair is a key or none only where two judges read it: one nobody read
# teaches nothing and is counted apart, and they are read as they are alone (the other readings rewrite declared keys).
UNDECLARED = frozenset({"sheets", "freshdev"})


def held_out(name: str) -> bool:
    """A database of the held-out half: the parity of its name's sha256."""
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % 2 == 1


def messy(value, draw):
    if not isinstance(value, str) or not value.strip():
        return value
    pick = draw.randrange(4)
    if pick == 0:
        return value.upper() if value != value.upper() else value.lower()
    if pick == 1:
        return value.replace("-", "") if "-" in value else (value[:1] + "-" + value[1:] if len(value) > 1 else value)
    if pick == 2:
        return " " + value + " "
    return value.title() if value != value.title() else value.lower()


def reading(db: dict, mode: str) -> list[dict]:
    """The database's tables in ``mode``, each with its original column names (``original``)."""
    children = {(child_table, child_column) for child_table, child_column, _t, _c in db["keys"]}
    draw = random.Random(db["db"])
    tables = []
    for table in db["tables"]:
        header = list(table["columns"])
        rows = [list(row) for row in table["rows"][:FEW_ROWS if mode == "few" else None]]
        if mode in ("values", "headers"):
            for i, column in enumerate(table["columns"]):
                if (table["name"], column) in children:
                    for row in rows:
                        row[i] = messy(row[i], draw)
                    if mode == "headers":
                        header[i] = f"Column {chr(65 + i % 26)}"
        tables.append({"name": table["name"], "columns": header, "original": table["columns"], "rows": rows})
    return tables


def databases(corpus: str) -> list[dict]:
    """A corpus' databases as its file holds them; a workbook's number cells read back as the server holds them
    (training/keys/sheets.py writes a Decimal as {"$decimal": "1.50"})."""
    def read(held: dict):
        return decimal.Decimal(held["$decimal"]) if len(held) == 1 and "$decimal" in held else held
    with gzip.open(INPUTS / {**CORPORA, **TESTS}[corpus], "rt", encoding="utf-8") as source:
        return json.load(source, object_hook=read)


def key(child_table, child_column, parent_table, parent_column) -> tuple[str, str, str, str]:
    return child_table.lower(), child_column.lower(), parent_table.lower(), parent_column.lower()


def verdicts() -> dict:
    """{(database, *key): the two judges' agreed verdict, or "undecided"} of Spider's judged undeclared pairs."""
    items, said = {}, {"a": {}, "b": {}}
    for path in sorted((INPUTS / "judge").glob("chunk_*.jsonl")):
        for line in path.open(encoding="utf-8"):
            if line.strip():
                row = json.loads(line)
                items[row["pair"]] = row
    for judge in "ab":
        for path in sorted((INPUTS / "judge").glob(f"judge_{judge}_*.json")):
            said[judge].update(json.loads(path.read_text(encoding="utf-8")))
    out = {}
    for pair, row in items.items():
        a, b = (said["a"].get(pair) or {}).get("verdict"), (said["b"].get(pair) or {}).get("verdict")
        out[(row["database"], *key(row["child_table"], row["child_column"], row["parent_table"], row["parent_column"]))] = (
            a if a == b and a in ("right", "wrong") else "undecided")
    return out


def truth() -> dict:
    """{(corpus, database): its true keys}: the declared ones and the judged-real ones (no two databases share a name),
    of the fitted corpora and the test workbooks."""
    judged = verdicts()
    out, seen = {}, set()
    for corpus in (*CORPORA, *TESTS):
        for db in databases(corpus):
            if db["db"] in seen:
                raise ValueError(f"two databases are named {db['db']}: a judged pair names its database alone")
            seen.add(db["db"])
            out[(corpus, db["db"])] = ({key(*declared) for declared in db["keys"]}
                                       | {k[1:] for k, v in judged.items() if v == "right" and k[0] == db["db"]})
    return out


def labels_identity() -> str:
    """The sha256 of the labels a head is fitted on and scored against: every true key and every pair the judges left
    undecided. A fitted head records it (training/keys/fit.py), and the audit that passed must name the same one
    (training/keys/audit.py, promote.py)."""
    held = {"true": sorted([corpus, name, *k] for (corpus, name), keys in truth().items() for k in keys),
            "undecided": sorted([*item] for item, verdict in verdicts().items() if verdict == "undecided")}
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()


class Store:
    """bge-m3 unit vectors by text, held in the experiment's vectors.npz (float16) and vectors.json (the texts)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.vectors: dict[str, np.ndarray] = {}
        if (folder / "vectors.json").exists():
            texts = json.loads((folder / "vectors.json").read_text(encoding="utf-8"))
            matrix = np.load(folder / "vectors.npz")["vectors"]
            self.vectors = dict(zip(texts, matrix))
        self.added = 0

    def __call__(self, texts: list[str]) -> np.ndarray:
        missing = [text for text in dict.fromkeys(texts) if text not in self.vectors]
        if missing:
            from engine.program.stock import stock_reader
            reader = stock_reader()
            for start in range(0, len(missing), 512):
                part = missing[start:start + 512]
                self.vectors.update(zip(part, reader.encode(part).astype(np.float16)))
                reader.cache.clear()
            self.added += len(missing)
            if self.added >= 20_000:
                self.save()
        return np.stack([self.vectors[text] for text in texts]).astype(np.float32) if texts else np.zeros((0, 1024), np.float32)

    def save(self) -> None:
        texts = sorted(self.vectors)
        self.folder.mkdir(parents=True, exist_ok=True)
        np.savez(self.folder / "vectors.npz", vectors=np.stack([self.vectors[t] for t in texts]) if texts else np.zeros((0, 1024), np.float16))
        (self.folder / "vectors.json").write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
        self.added = 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment")
    args = parser.parse_args(argv)
    folder = DATA / args.experiment
    store = Store(folder)
    prepared.WORD_ENCODER = store                  # the request's words read from the store (no request database here)
    rows, matrices = [], []
    headers: dict[bytes, int] = {}                 # each distinct child header's vector -> its place in headers.npz
    started = time.time()
    for corpus in CORPORA:
        for mode in (("clean",) if corpus in UNDECLARED else READINGS):
            for db in databases(corpus):
                tables = reading(db, mode)
                norm = normalize_tables([{"name": t["name"], "columns": t["columns"], "rows": t["rows"]} for t in tables])
                index = {table["name"]: at for at, table in enumerate(norm)}
                read = []

                def keep(vector) -> float:
                    read.append(np.asarray(vector, dtype=np.float16).tobytes())
                    return float("nan")

                pairs, matrix = key_pairs(norm, reference=keep)
                for (child, parent), vector in zip(pairs, read, strict=True):
                    a, b = tables[index[child.table]], tables[index[parent.table]]
                    k = key(a["name"], a["original"][child.position], b["name"], b["original"][parent.position])
                    rows.append({"corpus": corpus, "mode": mode, "db": db["db"], "key": list(k),
                                 "header": headers.setdefault(vector, len(headers))})
                matrices.append(matrix)
            print(f"{corpus} {mode}: {len(rows)} pairs, {len(store.vectors)} vectors, {time.time() - started:.0f} s", flush=True)
    store.save()
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / "features.npz", x=np.vstack(matrices))
    np.savez_compressed(folder / "headers.npz", vectors=np.stack([np.frombuffer(vector, dtype=np.float16) for vector in headers]))
    (folder / "features.json").write_text(json.dumps({"features": list(FEATURES), "rows": rows}), encoding="utf-8")
    print("done", len(rows), "pairs", file=sys.stderr)


if __name__ == "__main__":
    main()
