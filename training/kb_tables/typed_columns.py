"""Columns for the typed column head: the knowledgebase's user-defined types read on a column (its header and a sample
of its cells, the text serving writes: engine/kb_columns.py typing_text), several types to a column, each label
supported by the items the column's cells name. It replaced the knowledgebase-table head's columns at the typed head's
promotion, and was rebuilt after its audit (spider/results/RESULTS.md, DECISIONS.md, 2026-12-03).

Types. The knowledgebase's types (LABELS/types.json), and one more: the knowledgebase's state table holds the
first-level divisions of several countries (Brandenburg, Réunion, Ontario, Madhya Pradesh), so its type is `state`
(TABLE_CLASS), apart from U.S. state, which is a class with no table of its own. `state` is sure of the table's own
rows and words alone: the class holds every first-level division there is (a municipality of Slovenia, a governorate
of Iraq), which the table does not, so an item of the class that is no row is possible, neither yes nor no.

An item's types (``Labels.item_types``). A type is SURE of an item whose class is the type's or a direct subclass of
it, or that is a row of the type's knowledgebase table (EXP/kb_qids.json). Two or three subclass steps away it is sure
too (a county of Ohio is an administrative territorial entity), unless the item is nearer to another type that neither
lies under it nor over it: then it is POSSIBLE, neither yes nor no (an Indian state is a federated state one step up
and a country three; a high school is a school, and a sports organization three steps up). An occupation (athlete,
musician, politician, writer) is sure of a human half or more of whose occupations are of it (within three steps) and
possible of one who holds it among more others: an actor who has also sung is no musician for sure (Patrick Swayze
holds twelve occupations, four of them a musician's). It is of no one by a table: the knowledgebase's three small
person tables hold the wrong people.

A column's labels (``column_targets``). Each known cell means its items of the column's type (all its items where it
was drawn of none). A type is 1 when half the known cells are sure of it, 0 when no more than one in ten has any item
it is possible of or is a word of its knowledgebase table (a column of such names can join it), and unsaid otherwise:
a mix of people of whom a quarter are athletes says nothing of athlete. A type one of the column's types lies under is
never 0.

Columns:
  drawn          4 to 12 names of one type's items (LABELS/draws.jsonl, EXP/draws.jsonl), a name in as many columns
                 as the type has names at most; some written as sheets write them (``styled``)
  prominent      the same of each type's best-known items (typed_real.py prominent), half written "name, place"
  knowledgebase  the knowledgebase's own words of a table (HEAD/kb_train_columns.jsonl), in many languages: the
                 table's type and what its items imply (``table_targets``); an occupation's word is kept only where an
                 item bearing it holds the occupation
  confuser       names of classes outside the types
  linked         real table columns labelled by the article each cell links to (typed_real.py)
  judged         real workbook columns a judge named a table for, or none (HEAD/train_judged.jsonl): the table's type
                 and what it implies; none is 0 on the 23 tables the judge was asked, except a table half the column's
                 cells are words of, which is unsaid

Headers. A drawn, prominent or knowledgebase column is headed as a real training column of its type is (REAL_HEADER of
them where the type has HEADERS_ENOUGH real headers, drawn by how often real columns bear each), as a blank header is
named ("Column A": NEUTRAL_HEADER), or not at all. Until 2026-12-03 a third of them were headed by their own label
("musician: ...").

Held out. Names split by their folded spelling (``split_of``): a training column holds training names, a validation
column calibration names, and no test name is in either. A real workbook or table is whole in one of three: the
test (bucket TEST of seven: the judged columns of regress/sets/kb_types's real gate, in no fit and no cut), the
validation the cuts are chosen on (bucket VALIDATION), or training. A real column both judged and linked keeps its
linked labels, with the judge's table where the links leave it unsaid, and is left out where the two disagree.

  build EXP --labels LABELS --head HEAD   EXP/rows.jsonl.gz, order.json, types.json, hierarchy.json (the types under
                                          each type, by the class graph: ``Labels.below``), implies.json,
                                          implies_sure.json, eval_texts.json (the frozen sets' texts), summary.json

LABELS: the Wikidata draws and bearers of 2026-12-02 (archive group kb-types-20261202). HEAD: the knowledgebase-table
head's column files (archive group kb-tables). The frozen sets (regress/sets/kb_types) are read, never written.
usage: python -m training.kb_tables.typed_columns build EXP --labels DIR --head DIR"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from training.kb_tables import TABLES

ROOT = Path(__file__).resolve().parents[2]
SETS = ROOT / "regress" / "sets" / "kb_types"
WORDS = ROOT / "engine" / "data" / "kb_words" / "words.json"
SPLIT_SEED, NOISE_SEED, SAMPLE_SEED = "kbdims-split-v1", "kbdims-noise-v1", "kbdims-sample-v1"
DEPTH = 3                  # subclass steps a class may lie under a type and still count as it
NEAR = 1                   # those within which a type is sure of an item whatever else it is
HALF, ONE_IN_TEN = 0.5, 0.1
NEARLY_ALL, ALMOST_NONE = 0.95, 0.05
COLUMNS, VALIDATION_COLUMNS = 600, 100      # drawn columns a type at most, training and validation
PROMINENT_COLUMNS, PROMINENT_VALIDATION = 300, 50   # columns a type of its best-known items at most
CONFUSER_COLUMNS, CONFUSER_VALIDATION = 300, 50
REAL_HEADER, NEUTRAL_HEADER = 0.6, 0.3      # a drawn column's header: a real column's of its type, a blank one's name; else none
HEADERS_ENOUGH = 20        # real headers a type must have for REAL_HEADER of its drawn columns to bear one; fewer, in proportion
MISSPELT_COLUMNS, MISSPELT_CELLS = 0.4, 0.5         # drawn columns with misspellings, and their cells misspelt (SemTab's
                                                    # Tough Tables misspell most cells of a column: "Japann; Unitedd States")
UPPER, LOWER, CAPITAL = 0.03, 0.03, 0.5     # drawn columns written in capitals, in small letters, each name's first letter raised
REAL_WEIGHT = 4.0          # a real column's labels weigh this many drawn ones (training/kb_tables/typed_head.py)
NEUTRAL = [f"Column {letter}" for letter in "ABCDEFGH"]
TABLE_CLASS = {"state": "Q10864048"}        # a table whose rows are no one type's: its own type, by the class of its rows
INTERNAL = "Q17442446"     # Wikimedia internal item: a page that lists or disambiguates others names no entity
TEST, VALIDATION = 0, 1    # a real workbook's bucket of seven
BUCKETS = 7
NUMBERED = re.compile(r" \[column [A-Z]+\]$")
ITEM_ID = re.compile(r"[Qq][0-9]+")
JOINERS = chr(0x200C) + chr(0x200D)    # the zero-width joiners some scripts write inside a word: kept
REPLACEMENT = chr(0xFFFD)              # a character lost before the name reached us
USES = 24                  # columns of one type a single name stands in at most


def text(header: str, cells: list[str]) -> str:
    """A column as the head reads one: its header, then its cells, each clipped (engine/kb_columns.py column_text)."""
    return f"{header[:80]}: " + "; ".join(cell[:40] for cell in cells)


def fold(name: str) -> str:
    """A name's spelling for the split: case and every non-word character dropped."""
    return re.sub(r"\W+", "", name.casefold())


def split_of(name: str) -> str:
    """train (80%), calibration (10%) or test (10%), by the folded spelling."""
    bucket = int(hashlib.sha256(f"{SPLIT_SEED}:{fold(name)}".encode("utf-8")).hexdigest()[:8], 16) % 100
    return "train" if bucket < 80 else "calibration" if bucket < 90 else "test"


def bucket(group: str) -> int:
    """A real workbook's bucket of BUCKETS, by its set and name: TEST, VALIDATION, or training."""
    return int(hashlib.sha256(group.encode("utf-8")).hexdigest(), 16) % BUCKETS


def clean(name: str) -> str | None:
    """A name as one cell holds it: its format and control characters dropped (a left-to-right mark inside "Bianchina
    Berlina"), its spaces single; None for a name that writes the cell separator or a replacement character, is under
    two characters or over 80, holds no letter, or is an item's id written for its name ("q18771518")."""
    kept = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf") or ch in JOINERS)
    kept = " ".join(kept.split())
    if ";" in kept or REPLACEMENT in kept or not 2 <= len(kept) <= 80 or not any(ch.isalpha() for ch in kept) or ITEM_ID.fullmatch(kept):
        return None
    return kept


def misspelt(name: str) -> str | None:
    """One seeded misspelling: a letter doubled, dropped, or changed places with the letter after it."""
    rng = random.Random(f"{NOISE_SEED}:{name}")
    letters = [i for i, ch in enumerate(name) if ch.isalpha()]
    if len(name) < 4 or len(letters) < 3:
        return None
    kind, at = rng.randrange(3), rng.choice(letters[1:-1])
    if kind == 2 and not (at + 1 < len(name) and name[at + 1].isalpha()):
        kind = 0
    out = (name[:at] + name[at] + name[at:] if kind == 0 else name[:at] + name[at + 1:] if kind == 1
           else name[:at] + name[at + 1] + name[at] + name[at + 2:])
    return out if out != name else None


def typed(types: list[dict]) -> list[dict]:
    """The head's types, from the knowledgebase's: {"type", "qid", "table"}, the table a column of the type joins or
    None. A type whose words are another table's (U.S. state's are the state table's) is its class alone, and that
    table is a type of its own, by the class of its rows (TABLE_CLASS)."""
    out, more = [], []
    for held in types:
        words = held.get("words_type") or held["type"]
        if words != held["type"] and words in TABLES:
            out.append({"type": held["type"], "qid": held["qid"], "table": None})
            more.append({"type": words, "qid": TABLE_CLASS[words], "table": words})
        else:
            out.append({"type": held["type"], "qid": held["qid"], "table": held["type"] if held["type"] in TABLES else None})
    return out + more


class Labels:
    """The types of an item, from its own classes and occupations and the knowledgebase's rows."""

    def __init__(self, folder: Path, exp: Path | None = None, words: Path | None = None):
        held = json.loads((folder / "types.json").read_text(encoding="utf-8"))
        self.types = typed(held["types"])
        self.order: list[str] = [t["type"] for t in self.types]
        occupations = set(held["occupations"])
        self.class_type = {t["qid"]: t["type"] for t in self.types if t["qid"] not in occupations}
        self.occupation_type = {t["qid"]: t["type"] for t in self.types if t["qid"] in occupations}
        self.joins = {t["type"] for t in self.types if t["table"] and t["qid"] not in occupations}

        def read(name):
            path = exp / name if exp is not None and (exp / name).exists() else folder / name
            return json.loads(path.read_text(encoding="utf-8"))
        self.parents = read("closure_classes.json")
        self.occupation_parents = read("closure_occupations.json")
        self.bearers: dict[str, list] = {}
        for path in (folder / "bearers.jsonl", *([exp / "bearers.jsonl"] if exp is not None and (exp / "bearers.jsonl").exists() else [])):
            with path.open(encoding="utf-8") as source:
                for row in map(json.loads, source):
                    self.bearers[row["name"]] = row["bearers"]
        for name in list(self.bearers):                  # a name without its format characters bears what it did
            kept = clean(name)
            if kept is not None and kept != name:
                self.bearers.setdefault(kept, self.bearers[name])
        table_type = {t["table"]: t["type"] for t in self.types if t["type"] in self.joins}
        self.rows: dict[str, set[str]] = defaultdict(set)          # an item -> the join types whose table holds it
        if exp is not None and (exp / "kb_qids.json").exists():
            for table, qids in json.loads((exp / "kb_qids.json").read_text(encoding="utf-8")).items():
                if table in table_type:
                    for qid in qids:
                        self.rows[qid].add(table_type[table])
        self.words: dict[str, set[str]] = defaultdict(set)         # a folded surface -> the join types whose table holds it
        if words is not None and words.exists():
            kept = json.loads(words.read_text(encoding="utf-8"))
            for table, (start, end) in kept["tables"].items():
                if table in table_type:
                    for surface in kept["surfaces"][start:end]:
                        self.words[surface.casefold()].add(table_type[table])
        self._steps: dict[tuple[str, bool], dict[str, int]] = {}
        self._internal: dict[str, bool] = {}
        self._below: dict[str, list[str]] | None = None

    def steps(self, qid: str, occupation: bool) -> dict[str, int]:
        """{type: the subclass steps from this class (or occupation) up to it}, DEPTH at most."""
        found = self._steps.get((qid, occupation))
        if found is None:
            parents, named = (self.occupation_parents, self.occupation_type) if occupation else (self.parents, self.class_type)
            reach, level = {qid: 0}, {qid}
            for step in range(1, DEPTH + 1):
                level = {p for c in level for p in parents.get(c, ())}
                for p in level:
                    reach.setdefault(p, step)
            found = self._steps[(qid, occupation)] = {named[q]: d for q, d in reach.items() if q in named}
        return found

    def internal(self, classes) -> bool:
        """Whether an item of these classes is a page about pages (a list, a disambiguation), not an entity."""
        for c in classes:
            if c not in self._internal:
                reach, level = {c}, {c}
                for _step in range(DEPTH):
                    level = {p for x in level for p in self.parents.get(x, ())}
                    reach |= level
                self._internal[c] = INTERNAL in reach
            if self._internal[c]:
                return True
        return False

    def item_types(self, classes, occupations, qid: str | None = None) -> tuple[frozenset[str], frozenset[str]]:
        """(the types sure of an item, those possible of it): see the module's note."""
        near: dict[str, int] = {}
        for c in classes:
            for t, distance in self.steps(c, False).items():
                near[t] = min(near.get(t, DEPTH + 1), distance)
        below = self._below if self._below is not None else self.below()
        sure, possible = set(), set(near)
        for t, distance in near.items():
            if t in TABLE_CLASS:
                continue                                 # a table's own type: of its rows and words alone
            rival = distance > NEAR and any(other < distance and u not in TABLE_CLASS and u not in below[t] and t not in below[u]
                                            for u, other in near.items())
            if not rival:
                sure.add(t)
        if "human" in sure and occupations:
            held = Counter(t for o in occupations for t in self.steps(o, True))
            possible.update(held)
            sure.update(t for t, count in held.items() if count >= HALF * len(occupations))
        if qid is not None:
            sure.update(self.rows.get(qid, ()))
        return frozenset(sure), frozenset(possible | sure)

    def below(self) -> dict[str, list[str]]:
        """{T: the types lying under T}: U when U's class is T's subclass within DEPTH steps (city under urban
        settlement, U.S. state under state), and an occupation under human and what human lies under. The order a
        column's type is picked by (engine/type_order.py most_specific): until the audit it was read off the drawn
        names' shares, where it turned with the pools (2026-12-03)."""
        if self._below is None:
            qid = {t["type"]: t["qid"] for t in self.types}
            people = {"human", *self.steps(qid["human"], False)} if "human" in qid else set()
            out: dict[str, list[str]] = {t: [] for t in self.order}
            for t in self.order:
                for upper in (people if qid[t] in self.occupation_type else set(self.steps(qid[t], False))) - {t}:
                    out[upper].append(t)
            self._below = {t: sorted(lower) for t, lower in out.items()}
        return self._below

    def name_items(self, name: str) -> list[tuple[frozenset[str], frozenset[str]]]:
        """Each item bearing ``name``: its sure and its possible types. A name that is a word of a table whose rows are
        no one class (TABLE_CLASS: state) is of that table's type, whichever item bears it."""
        rows = self.spelled(name) & set(TABLE_CLASS)
        return [(sure | rows, possible | rows) for sure, possible in (self.item_types(item[0], item[1]) for item in self.bearers.get(name, ()))]

    def spelled(self, name: str) -> frozenset[str]:
        """The join types whose knowledgebase table holds ``name`` as a word: a column of such names may join it,
        whatever items bear them, so none of those types is a no on it."""
        return frozenset(self.words.get(name.casefold(), ()))


def column_targets(cells: list[list[tuple[frozenset[str], frozenset[str]]]], of: str | None, order: list[str],
                   spelled: list[frozenset[str]] | None = None) -> dict[str, int]:
    """Every type's label on a column whose known cells' items are ``cells`` (each item its sure and possible types),
    drawn of type ``of`` or of none. A cell means its items sure of ``of`` (those possible of it where none is sure;
    all its items where none is either, or the column was drawn of none), and is sure of a type they all are. A type is
    1 when half the cells are sure of it, 0 when no more than one in ten has any item it is possible of or is a word of
    its table (``spelled``, a cell's ``Labels.spelled``)."""
    sure, possible = Counter(), Counter()
    for at, items in enumerate(cells):
        meant = ([item for item in items if of in item[0]] or [item for item in items if of in item[1]] or items) if of else items
        sure.update(frozenset.intersection(*(found for found, _any in meant)))
        possible.update(frozenset().union(*(found for _sure, found in items)) | (spelled[at] if spelled else frozenset()))
    out = {}
    for t in order:
        if cells and sure[t] >= HALF * len(cells):
            out[t] = 1
        elif cells and possible[t] <= ONE_IN_TEN * len(cells):
            out[t] = 0
    return out


def implication(pools: dict[str, list[str]], labels: Labels) -> tuple[dict, dict]:
    """(sure, possible)[T][U]: the share of T's names whose items of type T are all sure of U, and the share with any
    such item possible of U."""
    sure, possible = {}, {}
    for t in labels.order:
        yes, maybe, count = Counter(), Counter(), 0
        for name in pools.get(t, ()):
            items = labels.name_items(name)
            meant = [item for item in items if t in item[0]] or [item for item in items if t in item[1]] or items
            if not meant:
                continue
            count += 1
            yes.update(frozenset.intersection(*(found for found, _any in meant)) | {t})
            maybe.update(frozenset().union(*(found for _sure, found in meant)) | {t})
        sure[t] = {u: round(yes[u] / count, 4) if count else 0.0 for u in labels.order}
        possible[t] = {u: round(maybe[u] / count, 4) if count else 0.0 for u in labels.order}
    return sure, possible


def table_targets(table: str | None, sure: dict, possible: dict, asked: set[str], below: dict | None = None) -> dict[str, int]:
    """The labels of a column known only by its table's type: 1 on it and on every type nearly all of its items are
    sure of, 0 on every type almost none of them are possible of, nothing on the rest, and nothing on a type that lies
    under it (``below``): a column of states may be one of U.S. states, however few states are. A column judged none
    (``table`` None) is 0 on the types its judge was ``asked`` and nothing on the others: unknown is not no."""
    if table is None:
        return {t: 0 for t in sorted(asked)}
    out = {table: 1}
    lower = set((below or {}).get(table, ()))
    for u in sure[table]:
        if u != table and sure[table][u] >= NEARLY_ALL:
            out[u] = 1
        elif u != table and u not in lower and possible[table][u] <= ALMOST_NONE:
            out[u] = 0
    return out


def read_as_typed(header: str, cells: list[str]) -> str:
    """A training column written as its type is read (engine/kb_columns.py typing_text's rule, the cells kept in
    their order): each cell's head field, once, when half its distinct cells write two or more parts."""
    from engine.kb_columns import CELL_SHARE, head_field
    distinct = set(cells)
    heads = {cell: head_field(cell) for cell in distinct}
    composite = sum(heads[cell] != cell for cell in distinct) >= CELL_SHARE * len(distinct) if distinct else False
    return text(header, list(dict.fromkeys(heads[cell] for cell in cells)) if composite else cells)


def cells_of(column_text: str) -> tuple[str, list[str]]:
    """A written column's header and cells ("<header>: a; b; c")."""
    header, _mark, rest = column_text.partition(": ")
    return header, [cell for cell in rest.split("; ") if cell]


def plainly_written(column_text: str) -> bool:
    """Whether a written column reads back as it was written: its header holds no ': ' and no cell a '; ' (the text
    shows twelve cells at most)."""
    _header, _mark, rest = column_text.partition(": ")
    return ": " not in rest and len(rest.split("; ")) <= 12


def styled(names: list[str], draw: random.Random, held_out: set[str]) -> list[str]:
    """A drawn column's names as a sheet may write them: all in capitals or in small letters (UPPER, LOWER of the
    columns), else each name's first letter raised where the item's label starts small (CAPITAL: "lithium" under a
    header is "Lithium"); then, on MISSPELT_COLUMNS of them, MISSPELT_CELLS of the cells misspelt. A form that spells
    a held-out name is not written."""
    style, wrong = draw.random(), draw.random() < MISSPELT_COLUMNS
    raised = draw.random() < CAPITAL
    out = []
    for name in names:
        written = name.upper() if style < UPPER else name.lower() if style < UPPER + LOWER \
            else name[0].upper() + name[1:] if raised and name[0].islower() else name
        if wrong and draw.random() < MISSPELT_CELLS:
            written = misspelt(written) or written
        out.append(written if fold(written) not in held_out and ";" not in written else name)
    return out


def drawn(pool: list[str], count: int, draw: random.Random) -> list[list[str]]:
    """``count`` columns of 4 to 12 of the pool's names (3 at least where it holds fewer)."""
    made = []
    for _n in range(count):
        width = min(len(pool), draw.randint(4, 12))
        if width < 3:
            break
        made.append(draw.sample(pool, width))
    return made


def header_of(real: list[str], draw: random.Random) -> str:
    """A drawn column's header: a real training column's of its type (REAL_HEADER of the columns where the type has
    HEADERS_ENOUGH of them, in proportion where it has fewer: two real headers do not head half a type's columns), a
    blank header's name (NEUTRAL_HEADER, and what a real one's share leaves), or none."""
    at = draw.random()
    if real and at < REAL_HEADER * min(1.0, len(real) / HEADERS_ENOUGH):
        return draw.choice(real)
    return draw.choice(NEUTRAL) if at < REAL_HEADER + NEUTRAL_HEADER else ""


def build(exp: Path, labels_dir: Path, head_dir: Path) -> None:
    from engine.kb_columns import typing_text
    from engine.type_order import most_specific
    exp.mkdir(parents=True, exist_ok=True)
    labels = Labels(labels_dir, exp, WORDS)
    order = labels.order
    occupations = set(labels.occupation_type.values())
    asked = {t["type"] for t in labels.types if t["table"]}             # the tables the judges were asked about
    tests = json.loads((SETS / "tests.json").read_text(encoding="utf-8"))
    semtab = json.loads((SETS / "semtab.json").read_text(encoding="utf-8"))
    confuser_test = json.loads((SETS / "columns.json").read_text(encoding="utf-8"))["confusers"]
    held_out = ({fold(i["text"]) for i in tests["t1"]} | {fold(v) for c in tests["t2"] for v in c["values"]}
                | {fold(i["text"]) for i in tests["t4"]} | {fold(v) for c in confuser_test for v in c["values"]})
    dropped = Counter()

    # the names of each type, by the split of their spelling
    pools: dict[tuple[str, str], set[str]] = defaultdict(set)
    confusers: dict[tuple[str, str], set[str]] = defaultdict(set)
    words_of_type = {held["type"]: held.get("words_type") or held["type"]
                     for held in json.loads((labels_dir / "types.json").read_text(encoding="utf-8"))["types"]}
    type_of_table = {t["table"]: t["type"] for t in labels.types if t["table"]}
    for path in (labels_dir / "draws.jsonl", exp / "draws.jsonl"):
        if not path.exists():
            continue
        for draw in map(json.loads, path.open(encoding="utf-8")):
            words = draw["source"] == "words"            # a table's words are its type's (the state table's: state)
            kind = type_of_table.get(words_of_type.get(draw["of"], draw["of"]), draw["of"]) if words else draw["of"]
            for raw in draw["names"]:
                name = clean(raw)
                if name is None:
                    dropped["names not written as one cell"] += 1
                    continue
                if draw["source"] == "confuser":
                    confusers[(draw["of"], split_of(name))].add(name)
                elif kind in order and (any(kind in found for found, _any in labels.name_items(name))
                                        or words and kind in labels.joins):   # a word of a table is of it by the draw
                    pools[(kind, split_of(name))].add(name)
    for name in list(labels.bearers):                    # a table's own type holds every drawn name its class is sure of
        if clean(name) == name:
            for found, _any in labels.name_items(name):
                for kind in found & set(TABLE_CLASS):
                    pools[(kind, split_of(name))].add(name)
    train_pools = {t: sorted(pools[(t, "train")]) for t in order}
    sure, possible = implication(train_pools, labels)
    below = labels.below()
    above = defaultdict(set)
    for upper, lower in below.items():
        for u in lower:
            above[u].add(upper)
    rows: list[dict] = []
    uses: Counter = Counter()

    def add(split, source, kind, header, cells, targets, real=False, group=None, names=None, written=None):
        for t in {t for u, v in targets.items() if v == 1 for t in above[u] if targets.get(t) == 0}:
            del targets[t]                               # a type one of the column's types lies under is never a no
        if names is not None:                            # a name stands in USES columns of its type at most
            if any(uses[(kind, name)] >= USES for name in names):
                dropped[f"drawn columns of a name already in {USES} columns"] += 1
                return
            uses.update((kind, name) for name in names)
        row = {"text": written if written is not None else read_as_typed(header, cells), "split": split, "source": source,
               "of": kind, "targets": targets, "real": real}
        if group is not None:
            row["group"] = group                         # a real column's workbook
        if names is not None:
            row["names"] = names                         # a drawn column's names as they were drawn (typed_audit.py)
        rows.append(row)

    def named(targets):
        return most_specific({t: 1.0 for t, v in targets.items() if v == 1}, below)

    # real columns: the judged, and the linked
    judged = []
    for row in map(json.loads, (head_dir / "train_judged.jsonl").open(encoding="utf-8")):
        group = f"wb:{row['set']}:{row['book']}"
        table = None if row["label"] == "none" else type_of_table.get(row["label"], row["label"])
        judged.append({"group": group, "bucket": bucket(group), "table": table, "text": row["text"], "set": row["set"], "book": row["book"]})
    test_groups = {row["group"] for row in judged if row["bucket"] == TEST}
    linked_rows = []
    if (exp / "real_columns.jsonl").exists():
        for row in map(json.loads, (exp / "real_columns.jsonl").open(encoding="utf-8")):
            group = f"wb:wtq-train:{row['table']}"
            if bucket(group) == TEST:
                dropped["linked columns of a test table"] += 1
                continue
            linked_rows.append({**row, "group": group, "bucket": bucket(group)})
    by_place = defaultdict(list)                         # (table, header) -> its linked columns
    for row in linked_rows:
        by_place[(row["table"], row["header"][:80])].append(row)
    contested = set()
    kept_judged = []
    for row in judged:
        if row["bucket"] == TEST:
            continue
        header, cells = cells_of(row["text"])
        if len(cells) < 3:
            dropped["judged columns under three cells"] += 1
            continue
        if not plainly_written(row["text"]):
            dropped["judged columns whose text does not read back"] += 1
            continue
        twins = by_place.get((row["book"], NUMBERED.sub("", header))) if row["set"] == "wtq-train" else None
        if twins:                                        # judged and linked: the links' labels, with the judge's table
            agree = len(twins) == 1 and (twins[0]["targets"].get(row["table"]) != 0 if row["table"] is not None
                                         else not any(twins[0]["targets"].get(t) == 1 for t in asked))
            if not agree:
                contested.update(id(twin) for twin in twins)
                dropped["judged columns their links read otherwise (both left out)"] += 1
            else:
                if row["table"] is not None:             # "Opponent: Lebanon; India" links to teams and names countries
                    twins[0]["targets"][row["table"]] = 1
                dropped["judged columns kept by their linked labels"] += 1
            continue
        kept_judged.append((row, header, cells))
    for row in linked_rows:                              # a linked column's text is serving's own (typed_real.py label)
        if id(row) not in contested:
            add("validation" if row["bucket"] == VALIDATION else "train", "linked", named(row["targets"]) or "none", None, None,
                row["targets"], real=True, group=row["group"], written=row["text"])
    for row, header, cells in kept_judged:
        targets = table_targets(row["table"], sure, possible, asked, below)
        spelled = Counter(t for cell in set(cells) for t in labels.words.get(cell.casefold(), ()))
        for t in [t for t, v in targets.items() if v == 0 and spelled[t] >= HALF * len(set(cells))]:
            del targets[t]                               # no on a table half the column's cells are words of: unsaid
        add("validation" if row["bucket"] == VALIDATION else "train", "judged", row["table"] or "none", header, cells, targets,
            real=True, group=row["group"])

    # the headers real training columns of each type bear
    headers: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        if row["split"] == "train" and row["of"] != "none":
            header = NUMBERED.sub("", cells_of(row["text"])[0]).strip()
            if header and ": " not in header and clean(header) == header and not re.fullmatch(r"[Cc]olumn [A-Z0-9]+", header):
                headers[row["of"]].append(header)
    real_headers = {fold(h) for held in headers.values() for h in held}

    for t in order:
        for split, most, key in (("train", COLUMNS, "train"), ("validation", VALIDATION_COLUMNS, "calibration")):
            pool = sorted(pools[(t, key)])
            draw = random.Random(f"{SAMPLE_SEED}:typed:{t}:{split}")
            items = {name: labels.name_items(name) for name in pool}
            for names in drawn(pool, min(most, len(pool)), draw):
                known = [name for name in names if items[name]]
                targets = column_targets([items[name] for name in known], t, order, [labels.spelled(name) for name in known])
                targets[t] = 1                           # its own type by the draw
                add(split, "drawn", t, header_of(headers.get(t, []), draw), styled(names, draw, held_out), targets, names=names)
    for (kind, key), pool in sorted(confusers.items()):
        split, most = {"train": ("train", CONFUSER_COLUMNS), "calibration": ("validation", CONFUSER_VALIDATION)}.get(key, (None, 0))
        if split is None:
            continue
        draw = random.Random(f"{SAMPLE_SEED}:confuser:{kind}:{split}")
        for names in drawn(sorted(pool), min(most, len(pool)), draw):
            known = [name for name in names if labels.name_items(name)]
            targets = column_targets([labels.name_items(name) for name in known], None, order, [labels.spelled(name) for name in known])
            if targets:
                add(split, "confuser", kind, draw.choice(NEUTRAL) if draw.random() < 0.75 else "", styled(names, draw, held_out), targets, names=names)
    with (head_dir / "kb_train_columns.jsonl").open(encoding="utf-8") as source:
        for at, row in enumerate(map(json.loads, source)):
            table = type_of_table.get(row["table"])
            if table is None:
                dropped["knowledgebase columns of no table"] += 1
                continue
            header, cells = cells_of(row["text"])
            kept = [name for name in (clean(cell) for cell in cells) if name is not None and split_of(name) == "train"]
            if table in occupations:                     # an occupation's word: only where an item bearing it holds it
                kept = [name for name in kept if any(table in found for found, _any in labels.name_items(name))]
            kept = list(dict.fromkeys(kept))
            if len(kept) < 3:
                dropped["knowledgebase columns under three training names"] += 1
                continue
            draw = random.Random(f"{SAMPLE_SEED}:words:{at}")
            if fold(header) in {fold(row["table"]), fold(table)} or not header:
                header = header_of(headers.get(table, []), draw) or draw.choice(NEUTRAL)
            add("train", "knowledgebase", table, header, kept, table_targets(table, sure, possible, asked, below), names=kept)
    prominent_path = exp / "prominent.jsonl"
    if prominent_path.exists():                          # each type's best-known items (typed_real.py prominent, names)
        of_name = defaultdict(dict)                      # type -> {name: [(its sure types, its possible types)]}
        for row in map(json.loads, (exp / "prominent_types.jsonl").open(encoding="utf-8")):
            if clean(row["name"]) == row["name"]:
                of_name[row["of"]][row["name"]] = [(frozenset(row["sure"]), frozenset(row["possible"]))]
        for row in map(json.loads, prominent_path.open(encoding="utf-8")):
            t = row["of"]
            if t not in order:
                continue
            places = {name: clean(place or "") for name, place in row["names"] if name in of_name[t]}
            for split, most, key in (("train", PROMINENT_COLUMNS, "train"), ("validation", PROMINENT_VALIDATION, "calibration")):
                pool = sorted(name for name in places if split_of(name) == key)
                draw = random.Random(f"{SAMPLE_SEED}:prominent:{t}:{split}")
                for names in drawn(pool, min(most, len(pool)), draw):
                    targets = column_targets([of_name[t][name] for name in names], t, order)
                    placed = draw.random() < 0.5         # a column writes each name's place after it, or none does
                    written = [f"{shown}, {places[name]}" if placed and places[name] else shown
                               for name, shown in zip(names, styled(names, draw, held_out))]
                    add(split, "prominent", t, header_of(headers.get(t, []), draw), written, targets, names=names)

    leaked = {id(row) for row in rows if not row["real"] and any(fold(cell) in held_out for cell in cells_of(row["text"])[1])}
    dropped["drawn columns that spell a test name as written"] = len(leaked)
    def unread(row) -> bool:
        """Whether a drawn row's text does not read back as its names: 3 to 12 cells, one a name, each with a letter,
        none twice (two names clipped alike, or one written "helium" and "Helium")."""
        cells = cells_of(row["text"])[1]
        return (not 3 <= len(cells) == len(row["names"]) <= 12 or len(set(cells)) != len(cells)
                or any(not any(ch.isalpha() for ch in cell) for cell in cells))
    short = {id(row) for row in rows if not row["real"] and unread(row)}
    dropped["drawn columns that do not read back as their three to twelve names"] = len(short - leaked)
    rows = [row for row in rows if id(row) not in leaked and id(row) not in short and row["targets"]]
    multilingual = [json.loads(line) for line in (head_dir / "kb_heldout_multilingual.jsonl").open(encoding="utf-8") if line.strip()]
    test_rows = [row for row in judged if row["bucket"] == TEST]
    evaluation = {"t2": [typing_text("", c["values"]) for c in tests["t2"]],
                  "t3": [typing_text(c["header"], c["values"]) for c in semtab],
                  "confusers": [typing_text("", c["values"]) for c in confuser_test],
                  "real": [read_as_typed(*cells_of(row["text"])) for row in test_rows],
                  "multilingual": [read_as_typed(*cells_of(row["text"])) for row in multilingual]}
    tested = {written for group in evaluation.values() for written in group}
    dropped["columns written as a test column"] = sum(row["text"] in tested for row in rows)
    rows = [row for row in rows if row["text"] not in tested]
    seen, single = set(), []
    for row in rows:                                     # one row a text: a second column of the same text says nothing new
        if row["text"] not in seen:
            seen.add(row["text"])
            single.append(row)
    dropped["columns written as an earlier one"] = len(rows) - len(single)
    rows = single

    with gzip.open(exp / "rows.jsonl.gz", "wt", encoding="utf-8", newline="\n") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = {"rows": {f"{split} {source}": n for (split, source), n in sorted(Counter((r["split"], r["source"]) for r in rows).items())},
               "dropped": dict(dropped), "under": {t: u for t, u in below.items() if u},
               "training names per type": {t: len(v) for t, v in train_pools.items()},
               "real headers per type": {t: len(v) for t, v in sorted(headers.items())},
               "test workbooks": len(test_groups), "test columns": len(test_rows),
               "evaluation texts": {k: len(v) for k, v in evaluation.items()},
               "words sha256": hashlib.sha256(WORDS.read_bytes()).hexdigest() if WORDS.exists() else None}
    for name, value in (("order.json", order), ("types.json", {"types": labels.types, "occupations": sorted(labels.occupation_type)}),
                        ("implies.json", possible), ("implies_sure.json", sure), ("hierarchy.json", below), ("eval_texts.json", evaluation),
                        ("real_headers.json", sorted(real_headers)), ("summary.json", summary)):
        (exp / name).write_text(json.dumps(value, ensure_ascii=False, indent=1 if name in ("implies.json", "implies_sure.json", "summary.json") else None),
                                encoding="utf-8", newline="\n")
    with (exp / "real_validation.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row, written in zip(test_rows, evaluation["real"]):
            sink.write(json.dumps({"text": written, "label": row["table"] or "none"}, ensure_ascii=False) + "\n")
    with (exp / "multilingual.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row in multilingual:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("build",))
    parser.add_argument("exp", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    args = parser.parse_args(argv)
    build(args.exp, args.labels, args.head)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
