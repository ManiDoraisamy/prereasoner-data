"""Columns for the typed column head: the knowledgebase's user-defined types read on a column (its header and a sample
of its cells, the text serving writes: engine/kb_columns.py column_text), several types to a column, labelled by the
Wikidata classes of the items the column is drawn from. It replaced the knowledgebase-table head's columns at the
typed head's promotion (spider/results/RESULTS.md, DECISIONS.md, 2026-12-03).

Labels. A drawn column holds 4 to 12 names of items verified to be of one type T (an item bearing the name is T by its
own classes: P31 and three subclass steps, an occupation by P106; LABELS/bearers.jsonl). A type U is 1 on the column
when half or more of those items hold U, else 0: a column of politicians is politician, human, person and organism;
a column of humans of whom one in eight is a politician is not politician. A column of the knowledgebase's own words
of table T, or a real workbook column a judge named T, carries T and what T implies: 1 on every type nearly all of
T's items hold, 0 on every type almost none of them hold, nothing on the rest. A real column judged none is 0 on the
23 tables its judge was asked and carries nothing on the types added since: unknown is not no.

``implies[T][U]`` is the share of T's verified items that hold U (training names only). U lies under T (``under``)
when half or more of U's items are T and that share is larger than its converse: politician under human, city under
administrative territorial entity. A column's type is the fired type no other fired type lies under, the higher score
between unrelated ones (``most_specific``).

Held out: names split by their folded spelling (``split_of``, the seed of the frozen sets regress/sets/kb_types). A
training column holds training names only, a validation column calibration names only; no test name is in either.

  build EXP --labels LABELS --head HEAD   EXP/rows.jsonl.gz (training and validation columns with their targets),
                                          implies.json, order.json, columns.json (held-out confuser columns),
                                          eval_texts.json (every text the evaluation scores); the frozen sets
                                          (regress/sets/kb_types: the tests, SemTab's columns, the types, implies.json,
                                          columns.json), to commit before any fit

LABELS: the Wikidata draws and bearers of 2026-12-02 (archive group kb-types-20261202). HEAD: the promoted head's four
column files (archive group kb-tables). usage: python -m training.kb_tables.typed_columns build EXP --labels DIR --head DIR"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from training.kb_tables import TABLES

SPLIT_SEED, NOISE_SEED, SAMPLE_SEED = "kbdims-split-v1", "kbdims-noise-v1", "kbdims-sample-v1"
DEPTH = 3                  # subclass steps a class may lie under a type and still count as it
HALF = 0.5                 # the share of a column's items that makes a type its own
NEARLY_ALL, ALMOST_NONE = 0.95, 0.05
COLUMNS, VALIDATION_COLUMNS = 600, 100      # drawn columns a type, training and validation
PROMINENT_COLUMNS, PROMINENT_VALIDATION = 300, 50   # columns a type of its best-known items
PER_NAME = 15              # drawn columns a type per name of its pool at most
CONFUSER_COLUMNS, CONFUSER_VALIDATION, CONFUSER_TEST, TEST_CELLS = 300, 50, 10, 12
REAL_WEIGHT = 4.0          # a judged real-workbook column's labels weigh this many drawn ones (training/kb_tables/typed_head.py)
NEUTRAL = [f"Column {letter}" for letter in "ABCDEFGH"]
TABLE_TYPE = {"state": "U.S. state"}        # the knowledgebase's words type of a table whose type is named otherwise


def text(header: str, cells: list[str]) -> str:
    """A column as the head reads one: its header, then its cells, each clipped (engine/kb_columns.py column_text)."""
    return f"{header}: " + "; ".join(cell[:40] for cell in cells)


def fold(name: str) -> str:
    """A name's spelling for the split: case and every non-word character dropped."""
    return re.sub(r"\W+", "", name.casefold())


def split_of(name: str) -> str:
    """train (80%), calibration (10%) or test (10%), by the folded spelling."""
    bucket = int(hashlib.sha256(f"{SPLIT_SEED}:{fold(name)}".encode("utf-8")).hexdigest()[:8], 16) % 100
    return "train" if bucket < 80 else "calibration" if bucket < 90 else "test"


def misspelt(name: str) -> str | None:
    """One seeded misspelling: a doubled, dropped or swapped letter, or the case changed (SemTab's kinds)."""
    rng = random.Random(f"{NOISE_SEED}:{name}")
    letters = [i for i, ch in enumerate(name) if ch.isalpha()]
    if len(name) < 4 or len(letters) < 3:
        return None
    kind, at = rng.randrange(4), rng.choice(letters[1:-1])
    out = (name[:at] + name[at] + name[at:] if kind == 0 else name[:at] + name[at + 1:] if kind == 1
           else name[:at] + name[at + 1] + name[at] + name[at + 2:] if kind == 2 and at + 1 < len(name)
           else name.upper() if rng.random() < 0.5 else name.lower())
    return out if out != name else None


class Labels:
    """The types each item bearing a name holds, from the items' own classes and occupations."""

    def __init__(self, folder: Path):
        held = json.loads((folder / "types.json").read_text(encoding="utf-8"))
        self.order: list[str] = [t["type"] for t in held["types"]]
        occupations = set(held["occupations"])
        self.class_type = {t["qid"]: t["type"] for t in held["types"] if t["qid"] not in occupations}
        self.occupation_type = {t["qid"]: t["type"] for t in held["types"] if t["qid"] in occupations}
        self.parents = json.loads((folder / "closure_classes.json").read_text(encoding="utf-8"))
        self.occupation_parents = json.loads((folder / "closure_occupations.json").read_text(encoding="utf-8"))
        self.bearers: dict[str, list] = {}
        with (folder / "bearers.jsonl").open(encoding="utf-8") as source:
            for row in map(json.loads, source):
                self.bearers[row["name"]] = row["bearers"]
        self._reach: dict[tuple[str, bool], frozenset[str]] = {}

    def _types(self, qid: str, occupation: bool) -> frozenset[str]:
        found = self._reach.get((qid, occupation))
        if found is None:
            parents, named = (self.occupation_parents, self.occupation_type) if occupation else (self.parents, self.class_type)
            reach, level = {qid}, {qid}
            for _step in range(DEPTH):
                level = {p for c in level for p in parents.get(c, ())}
                reach |= level
            found = self._reach[(qid, occupation)] = frozenset(named[q] for q in reach if q in named)
        return found

    def items(self, name: str) -> list[frozenset[str]]:
        """The types of each item bearing ``name``: its classes', and a human's occupations'."""
        out = []
        for classes, occupations in self.bearers.get(name, ()):
            types = set().union(*(self._types(c, False) for c in classes)) if classes else set()
            if "human" in types:
                types |= set().union(*(self._types(o, True) for o in occupations)) if occupations else set()
            out.append(frozenset(types))
        return out

    def held(self, name: str, of: str | None) -> frozenset[str] | None:
        """The types the items of type ``of`` bearing ``name`` hold together (any item's, where ``of`` is None); None
        when no such item bears it."""
        mine = [types for types in self.items(name) if of is None or of in types]
        return frozenset().union(*mine) if mine else None


def column_targets(names: list[str], of: str | None, labels: Labels) -> dict[str, int]:
    """Every type's label on a column of ``names`` drawn of ``of``: 1 when half or more of its items hold it."""
    held = [labels.held(name, of) for name in names]
    known = [types for types in held if types is not None]
    count = Counter(t for types in known for t in types)
    return {t: int(bool(known) and count[t] >= HALF * len(known)) for t in labels.order}


def implication(pools: dict[str, list[str]], labels: Labels) -> dict[str, dict[str, float]]:
    """implies[T][U]: the share of T's verified names whose items of type T hold U."""
    out = {}
    for t in labels.order:
        held = [labels.held(name, t) for name in pools.get(t, ())]
        count = Counter(u for types in held for u in types)
        out[t] = {u: round(count[u] / len(held), 4) if held else 0.0 for u in labels.order}
    return out


def under(implies: dict[str, dict[str, float]]) -> dict[str, list[str]]:
    """{T: the types lying under T}: U when half or more of U's items are T and more so than the converse."""
    return {t: sorted(u for u in implies if u != t and implies[u][t] >= HALF and implies[u][t] > implies[t][u])
            for t in implies}


def item_targets(names: list[tuple[set[str], set[str]]], order: list[str]) -> dict[str, int]:
    """A column's labels from its names' items, each name (the types of the item it means, those of any item bearing
    it): 1 on a type half the names mean, 0 on one no more than one name in ten has any item of, else unsaid. A column
    of Canadian provinces is federated state and not U.S. state; labelled by what federated state implies, it said
    nothing of U.S. state, and the head named provinces U.S. states (2026-12-03)."""
    out = {}
    for t in order:
        meant = sum(t in held for held, _any in names)
        some = sum(t in every for _held, every in names)
        if meant >= HALF * len(names):
            out[t] = 1
        elif some <= 0.1 * len(names):
            out[t] = 0
    return out


def table_targets(table: str | None, implies: dict, asked: set[str]) -> dict[str, int]:
    """The labels of a column known only by its table: 1 on the table's type and every type nearly all of its items
    hold, 0 on every type almost none of them hold, nothing on the rest. A column judged none (``table`` None) is 0 on
    the types its judge was ``asked`` and nothing on the others."""
    if table is None:
        return {t: 0 for t in sorted(asked)}
    out = {table: 1}
    for u, share in implies[table].items():
        if u != table and share >= NEARLY_ALL:
            out[u] = 1
        elif u != table and share <= ALMOST_NONE:
            out[u] = 0
    return out


def read_as_typed(header: str, cells: list[str]) -> str:
    """A training column written as its type is read (engine/kb_columns.py typing_text's rule, every cell kept in its
    order): each cell's head field when half its distinct cells write two or more parts."""
    from engine.kb_columns import CELL_SHARE, head_field
    distinct = set(cells)
    heads = {cell: head_field(cell) for cell in distinct}
    composite = sum(heads[cell] != cell for cell in distinct) >= CELL_SHARE * len(distinct) if distinct else False
    return text(header, [heads[cell] for cell in cells] if composite else cells)


def cells_of(column_text: str) -> tuple[str, list[str]]:
    """A written column's header and cells ("<header>: a; b; c")."""
    header, _mark, rest = column_text.partition(": ")
    return header, [cell for cell in rest.split("; ") if cell]


def drawn(pool: list[str], count: int, draw: random.Random, headers: list[str]) -> list[tuple[str, list[str]]]:
    made = []
    for n in range(count):
        width = min(len(pool), draw.randint(4, 12))
        if width < 3:
            break
        made.append((headers[n % len(headers)], draw.sample(pool, width)))
    return made


def noisy(names: list[str], draw: random.Random, held_out: set[str]) -> list[str]:
    """The column with about half its cells misspelt; a misspelling that spells a held-out name is not written."""
    out = []
    for name in names:
        wrong = misspelt(name) if draw.random() < 0.5 else None
        out.append(wrong if wrong and fold(wrong) not in held_out else name)
    return out


def build(exp: Path, labels_dir: Path, head_dir: Path, sets: Path, real_path: Path | None = None,
          prominent_path: Path | None = None) -> None:
    from engine.kb_columns import typing_text
    exp.mkdir(parents=True, exist_ok=True)
    labels = Labels(labels_dir)
    order = labels.order
    old = {TABLE_TYPE.get(table, table) for table in TABLES}
    pools: dict[tuple[str, str], set[str]] = defaultdict(set)
    confusers: dict[tuple[str, str], set[str]] = defaultdict(set)
    with (labels_dir / "draws.jsonl").open(encoding="utf-8") as source:
        for draw in map(json.loads, source):
            for name in draw["names"]:
                if draw["source"] == "confuser":
                    confusers[(draw["of"], split_of(name))].add(name)
                elif labels.held(name, draw["of"]) is not None:         # an item bearing it is verified of the type
                    pools[(draw["of"], split_of(name))].add(name)
    tests = json.loads((labels_dir / "tests.json").read_text(encoding="utf-8"))
    semtab = json.loads((labels_dir / "semtab.json").read_text(encoding="utf-8"))
    held_out = ({fold(i["text"]) for i in tests["t1"]} | {fold(v) for c in tests["t2"] for v in c["values"]}
                | {fold(i["text"]) for i in tests["t4"]})
    train_pools = {t: sorted(pools[(t, "train")]) for t in order}
    implies = implication(train_pools, labels)
    below = under(implies)
    rows: list[dict] = []

    def add(split, source, kind, header, names, targets, real=False, written=None):
        if written is not None:                  # a column already written: read again as its type is read
            header, names = cells_of(written)
        rows.append({"text": read_as_typed(header, names), "split": split, "source": source, "of": kind,
                     "targets": targets, "real": real})

    for t in order:
        for split, count, key in (("train", COLUMNS, "train"), ("validation", VALIDATION_COLUMNS, "calibration")):
            pool = sorted(pools[(t, key)])
            draw = random.Random(f"{SAMPLE_SEED}:typed:{t}:{split}")
            for header, names in drawn(pool, min(count, PER_NAME * len(pool)), draw, ["", *NEUTRAL[:1], t, "", *NEUTRAL[1:2], t]):
                targets = column_targets(names, t, labels)
                add(split, "drawn", t, header, names, targets)
                add(split, "misspelt", t, header, noisy(names, draw, held_out), targets)
    for (kind, key), pool in sorted(confusers.items()):
        split, count = {"train": ("train", CONFUSER_COLUMNS), "calibration": ("validation", CONFUSER_VALIDATION)}.get(key, (None, 0))
        if split is None:
            continue
        draw = random.Random(f"{SAMPLE_SEED}:confuser:{kind}:{split}")
        for header, names in drawn(sorted(pool), count, draw, ["", *NEUTRAL[:1], "", *NEUTRAL[1:2]]):
            add(split, "confuser", kind, header, names, column_targets(names, None, labels))
    dropped = Counter()
    with (head_dir / "kb_train_columns.jsonl").open(encoding="utf-8") as source:
        for row in map(json.loads, source):
            header, cells = cells_of(row["text"])
            kept = [cell for cell in cells if split_of(cell) == "train"]
            if len(kept) < 3:
                dropped["knowledgebase columns under three training names"] += 1
                continue
            table = TABLE_TYPE.get(row["table"], row["table"])
            add("train", "knowledgebase", table, header, kept, table_targets(table, implies, set(order)))
    if prominent_path is not None:               # each type's best-known items (typed_real.py prominent), by their items
        typed = defaultdict(dict)                # type -> {name: (the types its item of that type holds, any item's)}
        with prominent_path.with_name("prominent_types.jsonl").open(encoding="utf-8") as source:
            for row in map(json.loads, source):
                typed[row["of"]][row["name"]] = (set(row["meant"]), set(row["any"]))
        with prominent_path.open(encoding="utf-8") as source:
            for row in map(json.loads, source):
                t = row["of"]
                places = {name: place for name, place in row["names"] if name in typed[t]}
                for split, count, key in (("train", PROMINENT_COLUMNS, "train"), ("validation", PROMINENT_VALIDATION, "calibration")):
                    pool = sorted(name for name in places if split_of(name) == key)
                    draw = random.Random(f"{SAMPLE_SEED}:prominent:{t}:{split}")
                    for header, names in drawn(pool, min(count, PER_NAME * len(pool)), draw, ["", *NEUTRAL[:1], t, "", *NEUTRAL[1:2], t]):
                        written = [f"{name}, {places[name]}" if places[name] and draw.random() < 0.5 else name for name in names]
                        targets = item_targets([typed[t][name] for name in names], order)
                        add(split, "prominent", t, header, written, targets)
                        add(split, "misspelt", t, header, noisy(written, draw, held_out), targets)
    if real_path is not None:                    # real table columns labelled by their cells' items (typed_real.py)
        with real_path.open(encoding="utf-8") as source:
            for row in map(json.loads, source):
                split = "validation" if int(hashlib.sha256(f"wtq:{row['table']}".encode()).hexdigest(), 16) % 7 == 0 else "train"
                add(split, "real-table", row["type"], None, None, row["targets"], real=True, written=row["text"])
    with (head_dir / "train_judged.jsonl").open(encoding="utf-8") as source:
        for row in map(json.loads, source):
            group = f"wb:{row['set']}:{row['book']}"
            split = "validation" if int(hashlib.sha256(group.encode()).hexdigest(), 16) % 7 == 0 else "train"
            table = None if row["label"] == "none" else TABLE_TYPE.get(row["label"], row["label"])
            add(split, "real", table or "none", None, None, table_targets(table, implies, old), real=True, written=row["text"])
    # a name clipped at 40 characters, or one that writes "; " itself, can spell a held-out name as written: not kept
    leaked = {id(row) for row in rows if not row["real"] and any(fold(cell) in held_out for cell in cells_of(row["text"])[1])}
    dropped["drawn columns that spell a test name as written"] = len(leaked)
    rows = [row for row in rows if id(row) not in leaked]
    confuser_columns = []
    for (kind, key), pool in sorted(confusers.items()):
        if key == "test":
            draw = random.Random(f"{SAMPLE_SEED}:confuser:{kind}:test")
            pool = sorted(pool)
            for _n in range(CONFUSER_TEST):
                names = draw.sample(pool, min(TEST_CELLS, len(pool)))
                confuser_columns.append({"of": kind, "values": names, "holds": sorted(t for t, v in column_targets(names, None, labels).items() if v)})
    multilingual = [json.loads(line) for line in (head_dir / "kb_heldout_multilingual.jsonl").open(encoding="utf-8") if line.strip()]
    evaluation = {"t2": [typing_text("", c["values"]) for c in tests["t2"]],
                  "t3": [typing_text(c["header"], c["values"]) for c in semtab],
                  "confusers": [typing_text("", c["values"]) for c in confuser_columns],
                  "real": [row["text"] for row in rows if row["source"] == "real" and row["split"] == "validation"],
                  "multilingual": [read_as_typed(*cells_of(row["text"])) for row in multilingual]}
    with gzip.open(exp / "rows.jsonl.gz", "wt", encoding="utf-8", newline="\n") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    for name, value in (("order.json", order), ("implies.json", implies), ("columns.json", {"confusers": confuser_columns}),
                        ("eval_texts.json", evaluation)):
        (exp / name).write_text(json.dumps(value, ensure_ascii=False, indent=1 if name == "implies.json" else None),
                                encoding="utf-8", newline="\n")
    for name, held in (("real_validation.jsonl", [{"text": row["text"], "label": row["of"]} for row in rows
                                                  if row["source"] == "real" and row["split"] == "validation"]),
                       ("multilingual.jsonl", multilingual)):
        with (exp / name).open("w", encoding="utf-8", newline="\n") as sink:
            for row in held:
                sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    sets.mkdir(parents=True, exist_ok=True)                         # the frozen sets, committed before any fit
    for name, source in (("tests.json", labels_dir), ("semtab.json", labels_dir), ("types.json", labels_dir),
                         ("implies.json", exp), ("columns.json", exp)):
        (sets / name).write_bytes((source / name).read_bytes().replace(b"\r\n", b"\n"))
    by = Counter((row["split"], row["source"]) for row in rows)
    print("rows:", dict(sorted(by.items())), "| dropped:", dict(dropped))
    print("verified training names per type, fewest first:", sorted((len(v), t) for t, v in train_pools.items())[:8])
    print("under:", {t: u for t, u in below.items() if u})
    real_overlap = sum(any(fold(cell) in held_out for cell in cells_of(row["text"])[1]) for row in rows if row["real"])
    print(f"real columns with a cell spelled as a test name: {real_overlap} of {sum(r['real'] for r in rows)} (left as they are)")
    print("evaluation texts:", {k: len(v) for k, v in evaluation.items()})


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("build",))
    parser.add_argument("exp", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("--sets", type=Path, default=Path(__file__).resolve().parents[2] / "regress" / "sets" / "kb_types")
    parser.add_argument("--real", type=Path, help="real table columns labelled by typed_real.py (real_columns.jsonl)")
    parser.add_argument("--prominent", type=Path, help="each type's best-known items (typed_real.py prominent)")
    args = parser.parse_args(argv)
    build(args.exp, args.labels, args.head, args.sets, args.real, args.prominent)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
