"""Real table columns for the typed column head (training/kb_tables/typed_columns.py), labelled by the Wikidata items
their cells name: WikiTableQuestions' training tables that no dev or test question reads (regress/eval_sets.py), which
write cells as tables do ("Puma[93]", "Liverpool (Walton)", famous names more than obscure ones), with their headers.

A column is read as serving reads one: three or more filled cells, no surrogate key, half its distinct cells TEXT
(engine/kb_columns.py key_role, names_entities). Each distinct cell (CELLS a column at most) is looked up by its English
label, and by the same text with its bracketed marks and trailing parentheses removed (a cell's notes, not its name);
the items bearing it give their classes, three subclass steps up (typed_columns.Labels' rule).

Labels. A cell means its best-known item, the one with the most sitelinks ("France" the country, not a ship; "Brennan"
the family name, not a hamlet), and is known when that item has MIN_LINKS sitelinks or more: an obscure item sharing
a word ("Goalkeeper", "2-6") is no reading of it. A column is labelled only when half its distinct cells are known and
half the known ones mean a type of ours, the most of them T*. A type is 1 when half the known cells mean it, 0 when no
more than ONE_IN_TEN of them have any item of it, and says nothing otherwise; an occupation (athlete, writer, musician,
politician) is 1 when half the known cells' best-known items hold it ("Dan Gurney" the racing driver) and says nothing
otherwise: another person of the same name may not hold it.

  lookup EXP   EXP/real_items.jsonl (each cell's items: classes, occupations, sitelinks), the class parents they need
  label EXP    EXP/real_columns.jsonl: each labelled column's text (engine/kb_columns.py column_text), its table, its
               targets; and the count of columns skipped and why

usage: python -m training.kb_tables.typed_real lookup|label EXP --labels LABELS"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import threading
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CELLS = 60                 # distinct cells of a column looked up at most
BATCH = 100                # names a label query asks about
THREADS = 3
HALF, ONE_IN_TEN = 0.5, 0.1
MIN_LINKS = 3              # sitelinks a cell's best-known item needs for the cell to count as known
DEPTH = 3
ITEMS = "real_items.jsonl"
PROMINENT, PROMINENT_LINKS = 1500, 20
SKIP_PROMINENT = {"Q5", "Q215627", "Q7239", "Q16521"}   # human, person, organism, taxon: millions of items, no ordering in time
NOTES = re.compile(r"\s*(\[[^\]]*\]|\([^)]*\))\s*$")      # a bracketed mark or a parenthesis that ends a cell


def bare(cell: str) -> str:
    """The cell without the bracketed marks and parentheses that end it, and the quotes around it: "Puma[93]" ->
    "Puma", '"... Baby One More Time"' -> "... Baby One More Time"."""
    text = cell
    while True:
        stripped = NOTES.sub("", text).strip()
        if len(stripped) > 2 and stripped[0] == stripped[-1] and unicodedata.category(stripped[0]) in ("Po", "Pi", "Pf") \
                and stripped[0] in "\"'":
            stripped = stripped[1:-1].strip()
        elif len(stripped) > 2 and unicodedata.category(stripped[0]) == "Pi" and unicodedata.category(stripped[-1]) == "Pf":
            stripped = stripped[1:-1].strip()
        if stripped == text:
            return text
        text = stripped


def columns() -> list[dict]:
    """Every column of WikiTableQuestions' training tables (no dev or test question reads them) serving would read."""
    from engine.kb_columns import key_role, names_entities
    from regress import eval_sets
    root = eval_sets._wtq_root()
    dev = {r["context"] for r in eval_sets._wtq_rows("random-split-1-dev.tsv")}
    test = {r["context"] for r in eval_sets._wtq_rows("pristine-unseen-tables.tsv")}
    out = []
    for context in sorted({r["context"] for r in eval_sets._wtq_rows("training.tsv")} - dev - test):
        with open(root / context, encoding="utf-8") as source:
            rows = list(csv.reader(source, escapechar="\\", doublequote=False))
        if len(rows) < 4:
            continue
        for at, header in enumerate(rows[0]):
            cells = [row[at].strip() for row in rows[1:] if at < len(row) and row[at].strip()]
            if len(cells) < 3 or key_role(cells) or not names_entities(cells):
                continue
            out.append({"table": context, "header": header or f"column {at + 1}", "cells": cells})
    return out


def bearers(names: list[str]) -> dict[str, list[list]]:
    """{name: [[its item's classes (P31), its occupations (P106), its sitelinks], ...]} by English label."""
    from db.sync.sync_wikidata import V, qid_of, wdqs
    values = " ".join(json.dumps(name, ensure_ascii=False) + "@en" for name in names)
    items: dict[str, list] = {}
    for b in wdqs(f"SELECT ?label ?item ?c ?o ?links WHERE {{ VALUES ?label {{ {values} }} ?item rdfs:label ?label . "
                  "OPTIONAL { ?item wikibase:sitelinks ?links } OPTIONAL { ?item wdt:P31 ?c } OPTIONAL { ?item wdt:P106 ?o } }",
                  timeout=90):
        held = items.setdefault(qid_of(V(b, "item")), [V(b, "label"), set(), set(), int(V(b, "links") or 0)])
        if V(b, "c"):
            held[1].add(qid_of(V(b, "c")))
        if V(b, "o"):
            held[2].add(qid_of(V(b, "o")))
    out: dict[str, list] = {name: [] for name in names}
    for label, classes, jobs, links in items.values():
        if label in out:
            out[label].append([sorted(classes), sorted(jobs), links])
    return out


def lookup(exp: Path, labels_dir: Path) -> None:
    exp.mkdir(parents=True, exist_ok=True)
    wanted = set()
    for column in columns():
        for cell in list(dict.fromkeys(column["cells"]))[:CELLS]:
            wanted |= {cell, bare(cell)}
    if (exp / "prominent.jsonl").exists():          # each type's best-known items are labelled by their items too
        for row in map(json.loads, (exp / "prominent.jsonl").open(encoding="utf-8")):
            wanted |= {name for name, _place in row["names"]}
    names = sorted(n for n in wanted if 2 <= len(n) <= 80)
    path = exp / ITEMS
    asked = {json.loads(line)["name"] for line in path.open(encoding="utf-8")} if path.exists() else set()
    left = [n for n in names if n not in asked]
    print(f"{len(names)} names, {len(left)} to look up", flush=True)
    lock = threading.Lock()
    with path.open("a", encoding="utf-8", newline="\n") as sink, ThreadPoolExecutor(THREADS) as pool:
        def ask(part):
            try:
                return part, bearers(part)
            except Exception as error:                                   # noqa: BLE001 - left for a rerun
                print(f"  {len(part)} names: {type(error).__name__}; left for a rerun", flush=True)
                return part, None
        done = 0
        for part, found in pool.map(ask, [left[at:at + BATCH] for at in range(0, len(left), BATCH)]):
            done += len(part)
            if found is None:
                continue
            with lock:
                for name in part:
                    sink.write(json.dumps({"name": name, "bearers": found[name]}, ensure_ascii=False) + "\n")
                sink.flush()
            if done % (BATCH * 50) == 0:
                print(f"  {done}/{len(left)}", flush=True)
    parents_path = exp / "closure_classes.json"
    if not parents_path.exists():
        parents_path.write_bytes((labels_dir / "closure_classes.json").read_bytes())
    held = json.loads(parents_path.read_text(encoding="utf-8"))
    classes = {c for line in path.open(encoding="utf-8") for item in json.loads(line)["bearers"] for c in item[0]}
    frontier = classes
    from db.sync.sync_wikidata import V, qid_of, wdqs
    for _step in range(DEPTH):
        missing = sorted(c for c in frontier if c not in held)
        for at in range(0, len(missing), 150):
            part = missing[at:at + 150]
            found: dict[str, set] = {c: set() for c in part}
            for b in wdqs(f"SELECT ?c ?p WHERE {{ VALUES ?c {{ {' '.join('wd:' + c for c in part)} }} ?c wdt:P279 ?p . }}", timeout=90):
                found[qid_of(V(b, "c"))].add(qid_of(V(b, "p")))
            held.update({c: sorted(p) for c, p in found.items()})
        print(f"  class parents, step {_step + 1}: {len(missing)} fetched", flush=True)
        frontier = {p for c in frontier for p in held.get(c, ())}
    parents_path.write_text(json.dumps(held), encoding="utf-8", newline="\n")
    jobs_path = exp / "closure_occupations.json"                 # the occupations' parents, as the classes'
    jobs = json.loads((jobs_path if jobs_path.exists() else labels_dir / "closure_occupations.json").read_text(encoding="utf-8"))
    frontier = {o for line in path.open(encoding="utf-8") for item in json.loads(line)["bearers"] for o in item[1]}
    for _step in range(DEPTH):
        missing = sorted(o for o in frontier if o not in jobs)
        for at in range(0, len(missing), 150):
            part = missing[at:at + 150]
            found = {o: set() for o in part}
            for b in wdqs(f"SELECT ?c ?p WHERE {{ VALUES ?c {{ {' '.join('wd:' + o for o in part)} }} ?c wdt:P279 ?p . }}", timeout=90):
                found[qid_of(V(b, "c"))].add(qid_of(V(b, "p")))
            jobs.update({o: sorted(p) for o, p in found.items()})
        print(f"  occupation parents, step {_step + 1}: {len(missing)} fetched", flush=True)
        frontier = {p for o in frontier for p in jobs.get(o, ())}
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8", newline="\n")


def cell_items(cell: str, bearers: dict[str, list], labels) -> list[tuple[frozenset[str], int]]:
    """The items bearing the cell's text (else its bare form): each one's types of ours (a human's occupations among
    them) and its sitelinks."""
    out = []
    for classes, jobs, links in bearers.get(cell) or bearers.get(bare(cell)) or []:
        types = set().union(*(labels._types(c, False) for c in classes)) if classes else set()
        if "human" in types and jobs:
            types |= set().union(*(labels._types(o, True) for o in jobs))
        out.append((frozenset(types), links))
    return out


def column_labels(distinct: list[str], bearers: dict[str, list], labels) -> tuple[str, dict[str, int], int] | str:
    """(the column's type T*, its targets, how many of its cells are known), or why it is not labelled. A cell means its
    best-known item, the one with the most sitelinks, and is known when that item has MIN_LINKS or more."""
    occupations = set(labels.occupation_type.values())
    meant, every = {}, {}
    for cell in distinct:
        items = cell_items(cell, bearers, labels)
        if items:
            best = max(items, key=lambda item: item[1])
            if best[1] >= MIN_LINKS:
                meant[cell] = best[0]
                every[cell] = frozenset().union(*(types for types, _links in items))
    if len(meant) < max(3, HALF * len(distinct)):
        return "under half its cells known"
    share = Counter(t for types in meant.values() for t in types if t not in occupations)
    if not share:
        return "no type of ours"
    top = max(share, key=lambda t: (share[t], t))
    if share[top] < HALF * len(meant):
        return "no type half its known cells hold"
    some = Counter(t for types in every.values() for t in types)
    held = Counter(t for types in meant.values() for t in types)
    targets = {}
    for t in labels.order:
        if t in occupations:                       # 1 when half the known cells' best-known items hold it, else unsaid
            if held[t] >= HALF * len(meant):
                targets[t] = 1
        elif share[t] >= HALF * len(meant):
            targets[t] = 1
        elif some[t] <= ONE_IN_TEN * len(meant):
            targets[t] = 0
    return top, targets, len(meant)


def label(exp: Path, labels_dir: Path) -> None:
    from engine.kb_columns import column_text
    from training.kb_tables.typed_columns import Labels
    labels = Labels(labels_dir)
    labels.parents = json.loads((exp / "closure_classes.json").read_text(encoding="utf-8"))
    labels.occupation_parents = json.loads((exp / "closure_occupations.json").read_text(encoding="utf-8"))
    labels._reach.clear()
    bearers = {}
    with (exp / ITEMS).open(encoding="utf-8") as source:
        for row in map(json.loads, source):
            bearers[row["name"]] = row["bearers"]
    skipped = Counter()
    out = []
    for column in columns():
        distinct = list(dict.fromkeys(column["cells"]))[:CELLS]
        found = column_labels(distinct, bearers, labels)
        if isinstance(found, str):
            skipped[found] += 1
            continue
        top, targets, known = found
        out.append({"table": column["table"], "text": column_text(column["header"], column["cells"]), "type": top,
                    "targets": targets, "known": known, "cells": len(distinct)})
    with (exp / "real_columns.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row in out:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    if (exp / "prominent.jsonl").exists():          # each best-known item's types, by the items bearing its name
        with (exp / "prominent_types.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
            for row in map(json.loads, (exp / "prominent.jsonl").open(encoding="utf-8")):
                for name, _place in row["names"]:
                    items = cell_items(name, bearers, labels)
                    mine = [item for item in items if row["of"] in item[0]]
                    if not mine:
                        continue
                    meant = max(mine, key=lambda item: item[1])[0]
                    sink.write(json.dumps({"name": name, "of": row["of"], "meant": sorted(meant),
                                           "any": sorted(frozenset().union(*(t for t, _links in items)))}, ensure_ascii=False) + "\n")
    print(f"{len(out)} real columns labelled; skipped {dict(skipped)}")
    print("their types:", Counter(row["type"] for row in out).most_common(30))


def prominent(exp: Path, labels_dir: Path) -> None:
    """The best-known items of each type: up to PROMINENT of the items whose class is the type's or a direct subclass
    of it, with PROMINENT_LINKS sitelinks or more, the most first, each with its English label and the label of the
    place it lies in (P131), if any. A drawn name is an obscure item more often than not ("Walkden Farm" for a business);
    a table names the known ones ("Nike", "Toyota"). EXP/prominent.jsonl: {"of", "names": [[label, place or null]]};
    a type whose query the service cannot answer in time is left out (its best-known items come from the
    knowledgebase's words where it has a table)."""
    from db.sync.sync_wikidata import V, wdqs
    types = json.loads((labels_dir / "types.json").read_text(encoding="utf-8"))["types"]
    path = exp / "prominent.jsonl"
    done = {json.loads(line)["of"] for line in path.open(encoding="utf-8")} if path.exists() else set()
    with path.open("a", encoding="utf-8", newline="\n") as sink:
        for held in types:
            if held["type"] in done or held["qid"] in SKIP_PROMINENT:
                continue
            query = (f"SELECT ?item ?label ?links ?place WHERE {{ {{ ?item wdt:P31 wd:{held['qid']} }} UNION "
                     f"{{ ?c wdt:P279 wd:{held['qid']} . ?item wdt:P31 ?c }} ?item wikibase:sitelinks ?links . "
                     f"FILTER(?links >= {PROMINENT_LINKS}) ?item rdfs:label ?label FILTER(LANG(?label) = \"en\") "
                     "OPTIONAL { ?item wdt:P131 ?p . ?p rdfs:label ?place FILTER(LANG(?place) = \"en\") } } "
                     f"ORDER BY DESC(?links) LIMIT {PROMINENT * 2}")
            try:
                rows = wdqs(query, timeout=120, retries=2)
            except Exception as error:                                   # noqa: BLE001 - the type is left out
                print(f"  {held['type']}: {type(error).__name__}, left out", flush=True)
                continue
            names: dict[str, str | None] = {}
            for b in rows:
                label = V(b, "label")
                if label and label not in names and len(names) < PROMINENT:
                    names[label] = V(b, "place")
            sink.write(json.dumps({"of": held["type"], "names": [[n, p] for n, p in names.items()]}, ensure_ascii=False) + "\n")
            sink.flush()
            print(f"  {held['type']}: {len(names)} best-known items", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("lookup", "label", "prominent"))
    parser.add_argument("exp", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args(argv)
    {"lookup": lookup, "label": label, "prominent": prominent}[args.step](args.exp, args.labels)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
