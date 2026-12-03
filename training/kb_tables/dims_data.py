"""The names the knowledgebase's user-defined types are fitted on, and their labels (training/kb_tables/dims.py).

A user-defined type is a knowledgebase table that is a row of knowledgebase."types" (a Wikidata class, its qid). For each
type, names come from two places: the table's own words (knowledgebase."words", a seeded draw) and Wikidata's items of
the type's class (their English labels, a draw). A confuser draw adds names of classes outside the types (medications,
occupations, offices, events, diseases, awards), which sheets hold beside them.

Labels follow the contract (spider/results/RESULTS.md, 2026-12-02 entry): every name is looked up on Wikidata by its
English label. A name some item bears is KNOWN: it is 1 on every type a bearer belongs to (its class within DEPTH
subclass steps of the type's; an occupation type by a human's occupation within DEPTH steps) and 0 on the others. A name no item bears is UNKNOWN: it is 1
on the type of the table or class it was drawn from and masked on the others, never a negative. Names whose base SQL
type is not TEXT (engine/kb_columns.py sql_type) are no user-defined type's names and are left out.

Everything is fetched once and kept: <out>/types.json, draws.jsonl, lookups.jsonl (resumable: a rerun asks only for the
names it lacks). Reads the knowledgebase (read-only) and Wikidata's query service.

usage: python -m training.kb_tables.dims_data OUT_DIR [--per-type 3000] [--batch 200]"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from db.sync.sync_wikidata import V, qid_of, wdqs
from engine.kb_columns import sql_type

OCCUPATION = "Q12737077"
CONFUSERS = {"medication": "Q12140", "occupation": OCCUPATION, "position": "Q4164871", "event": "Q1656682",
             "disease": "Q12136", "award": "Q618779"}
SEED = "kbdims-sample-v1"
QID = re.compile(r"^Q[0-9]+$")


def literal(text: str) -> str:
    """An English-tagged SPARQL string literal of ``text``."""
    return json.dumps(text, ensure_ascii=False) + "@en"


def types_of_kb() -> list[dict]:
    """The user-defined types, as the knowledgebase declares them: each row of knowledgebase."types" whose label or
    world_table is a table, its words those of its resolver_type where it names one (U.S. state's words are type
    'state'); and each type of knowledgebase."words" no row declares (element, continent), its class the P31 most of
    its words' QIDs hold on Wikidata."""
    from engine.pg import _pg
    connection = _pg()
    connection.set_session(readonly=True, autocommit=True)
    cursor = connection.cursor()
    cursor.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='knowledgebase'")
    tables = {row[0] for row in cursor.fetchall()}
    cursor.execute('SELECT type, count(*) FROM knowledgebase."words" GROUP BY type')
    word_counts = dict(cursor.fetchall())
    cursor.execute('SELECT label, qid, world_table, resolver_type FROM knowledgebase."types" WHERE qid IS NOT NULL ORDER BY label')
    out, covered = [], set()
    for label, qid, world_table, resolver in cursor.fetchall():
        table = label if label in tables else world_table if world_table in tables else None
        if table is None:
            continue
        cursor.execute(f'SELECT count(*) FROM knowledgebase."{table}"')
        words_type = resolver or label
        covered.add(words_type)
        out.append({"type": label, "qid": qid, "table": table, "rows": cursor.fetchone()[0],
                    "words_type": words_type, "words": word_counts.get(words_type, 0)})
    for words_type, count in sorted(word_counts.items()):
        if words_type in covered or words_type in {"type"} or words_type.replace("_", " ") in covered:
            continue
        cursor.execute('SELECT DISTINCT qid FROM knowledgebase."words" WHERE type = %s AND qid IS NOT NULL LIMIT 300', (words_type,))
        qids = [row[0] for row in cursor.fetchall()]
        held = Counter()                                # class -> the words (by QID, else by name) it holds
        if qids:
            for b in wdqs(f"SELECT ?i ?c WHERE {{ VALUES ?i {{ {' '.join('wd:' + q for q in qids)} }} ?i wdt:P31 ?c . }}"):
                held[qid_of(V(b, "c"))] += 1
            enough = 0.8 * len(qids)
        else:                                          # words without QIDs: the class most items bearing their names hold
            cursor.execute('SELECT DISTINCT canonical FROM knowledgebase."words" WHERE type = %s AND canonical IS NOT NULL LIMIT 120',
                           (words_type,))
            labels = [row[0] for row in cursor.fetchall()]
            if not labels:
                continue
            forms = sorted({form for label in labels for form in (label, label.lower())})
            pairs = {(V(b, "l").lower(), qid_of(V(b, "c"))) for b in wdqs(
                f"SELECT ?l ?c WHERE {{ VALUES ?l {{ {' '.join(literal(f) for f in forms)} }} ?i rdfs:label ?l ; wdt:P31 ?c . }}")}
            held.update(c for _label, c in pairs)
            enough = 0.5 * len(labels)
        if held and held.most_common(1)[0][1] >= enough:
            out.append({"type": words_type, "qid": held.most_common(1)[0][0], "table": None, "rows": count,
                        "words_type": words_type, "words": count})
    connection.close()
    return out


def occupations(types: list[dict]) -> set[str]:
    """The types whose members are humans by occupation (P106), not instances (P31): athlete, politician, ..."""
    values = " ".join(f"wd:{t['qid']}" for t in types)
    rows = wdqs(f"SELECT DISTINCT ?t WHERE {{ VALUES ?t {{ {values} }} ?t (wdt:P31|wdt:P279)/wdt:P279* wd:{OCCUPATION} . }}")
    return {qid_of(V(b, "t")) for b in rows}


def draw_class(qid: str, occupation: bool, limit: int) -> list[str]:
    """English labels of up to ``limit`` items of the class (or, for an occupation, of humans holding it)."""
    member = (f"?item wdt:P31 wd:Q5 ; wdt:P106/wdt:P279* wd:{qid} ." if occupation
              else f"?item wdt:P31/wdt:P279* wd:{qid} .")
    rows = wdqs(f'SELECT DISTINCT ?label WHERE {{ {member} ?item rdfs:label ?label . FILTER(LANG(?label) = "en") }} LIMIT {limit}',
                timeout=90)
    return [V(b, "label") for b in rows]


def draw_words(label: str, limit: int) -> list[str]:
    """A seeded draw of the table's own words (their surfaces)."""
    from engine.pg import _pg
    connection = _pg()
    connection.set_session(readonly=True, autocommit=True)
    cursor = connection.cursor()
    cursor.execute('SELECT DISTINCT surface FROM knowledgebase."words" WHERE type = %s AND surface IS NOT NULL', (label,))
    surfaces = sorted(row[0] for row in cursor.fetchall())
    connection.close()
    return random.Random(f"{SEED}:words:{label}").sample(surfaces, min(limit, len(surfaces)))


def usable(name: str) -> bool:
    return 2 <= len(name) <= 80 and not QID.match(name) and sql_type(name) == "TEXT"


DEPTH = 3                     # subclass steps a class may lie under a type and still count as it


class Closure:
    """Which of the types each class lies under within DEPTH subclass steps (P279), from each class's direct parents,
    asked once per class and kept on disk. The full closure (P279*) is not used: long chains through Wikidata's class
    graph made "2011 Jupiter incident" a film and "191 Peachtree Tower" a power station."""

    def __init__(self, path: Path, targets: set[str]):
        self.path, self.targets = path, targets
        self.parents: dict[str, list[str]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.lock = threading.Lock()

    def _fetch(self, classes: set[str]) -> None:
        missing = sorted(c for c in classes if c not in self.parents)
        for at in range(0, len(missing), 150):
            part = missing[at:at + 150]
            found: dict[str, set[str]] = {c: set() for c in part}
            for b in wdqs(f"SELECT ?c ?p WHERE {{ VALUES ?c {{ {' '.join('wd:' + c for c in part)} }} ?c wdt:P279 ?p . }}", timeout=90):
                found[qid_of(V(b, "c"))].add(qid_of(V(b, "p")))
            self.parents.update({c: sorted(p) for c, p in found.items()})
            if at % 3000 == 0:
                print(f"  parents {at}/{len(missing)}", flush=True)
        if missing:
            self.path.write_text(json.dumps(self.parents), encoding="utf-8")

    def of(self, classes: set[str]) -> dict[str, set[str]]:
        with self.lock:
            reach = {c: {c} for c in classes}
            frontier = set(classes)
            for _depth in range(DEPTH):
                self._fetch(frontier)
                frontier = {p for c in frontier for p in self.parents.get(c, ())}
                if not frontier:
                    break
            for c in classes:
                level = {c}
                for _depth in range(DEPTH):
                    level = {p for x in level for p in self.parents.get(x, ())}
                    reach[c] |= level
            return {c: reach[c] & self.targets for c in classes}


def bearers(names: list[str]) -> dict[str, tuple[str, set[str], set[str]]]:
    """{item: (the name it bears, its classes (P31), its occupations (P106))} for one batch of names."""
    values = " ".join(literal(name) for name in names)
    items: dict[str, tuple[str, set[str], set[str]]] = {}
    # Labels only: matching aliases too cost eight times as long a query (5.9 s against 0.7 s for 100 names) and drew the
    # service's rate limit; a name only an alias bears is then unknown, masked on every type but its own, never a negative.
    for b in wdqs(f"SELECT ?label ?item ?c ?o WHERE {{ VALUES ?label {{ {values} }} ?item rdfs:label ?label . "
                  "OPTIONAL { ?item wdt:P31 ?c } OPTIONAL { ?item wdt:P106 ?o } }", timeout=90):
        item = qid_of(V(b, "item"))
        held = items.setdefault(item, (V(b, "label"), set(), set()))
        if V(b, "c"):
            held[1].add(qid_of(V(b, "c")))
        if V(b, "o"):
            held[2].add(qid_of(V(b, "o")))
    return items


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--per-type", type=int, default=3000)
    parser.add_argument("--batch", type=int, default=100)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    types_path = args.out / "types.json"
    if types_path.exists():
        held = json.loads(types_path.read_text(encoding="utf-8"))
    else:
        types = types_of_kb()
        held = {"types": types, "occupations": sorted(occupations(types))}
        types_path.write_text(json.dumps(held, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    types, occupation_qids = held["types"], set(held["occupations"])
    print(f"{len(types)} types ({sum(t['rows'] > 0 for t in types)} with rows), occupations {sorted(occupation_qids)}", flush=True)

    draws_path = args.out / "draws.jsonl"
    done = {(d["source"], d["of"]) for d in map(json.loads, draws_path.open(encoding="utf-8"))} if draws_path.exists() else set()
    with draws_path.open("a", encoding="utf-8", newline="\n") as sink:
        words_of = {t["type"]: t["words_type"] for t in types}
        jobs = [("words", t["type"], None) for t in types if t["words"]] + \
               [("wikidata", t["type"], t["qid"]) for t in types] + [("confuser", name, qid) for name, qid in CONFUSERS.items()]
        for source, of, qid in jobs:
            if (source, of) in done:
                continue
            try:
                names = draw_words(words_of[of], args.per_type) if source == "words" else \
                    draw_class(qid, qid in occupation_qids, args.per_type)
            except Exception as error:                                   # noqa: BLE001 - a class the service cannot list
                print(f"  draw {source} {of}: failed ({type(error).__name__}); kept empty", flush=True)
                names = []
            sink.write(json.dumps({"source": source, "of": of, "names": names}, ensure_ascii=False) + "\n")
            sink.flush()
            print(f"  draw {source:8s} {of:36s} {len(names):5d}", flush=True)
            time.sleep(1)

    names = sorted({n for d in map(json.loads, draws_path.open(encoding="utf-8")) for n in d["names"] if n and usable(n)})
    # Stage 1: each name's bearers with their classes and occupations, raw (fast label queries, three at once).
    raw_path = args.out / "bearers.jsonl"
    asked = {json.loads(line)["name"] for line in raw_path.open(encoding="utf-8")} if raw_path.exists() else set()
    left = [n for n in names if n not in asked]
    print(f"{len(names)} usable names, {len(left)} to look up", flush=True)
    with raw_path.open("a", encoding="utf-8", newline="\n") as sink, ThreadPoolExecutor(3) as pool:
        batches = [left[at:at + args.batch] for at in range(0, len(left), args.batch)]

        def ask(part):
            try:
                return part, bearers(part)
            except Exception as error:                                   # noqa: BLE001 - left for a rerun
                print(f"  lookup of {len(part)} names: {type(error).__name__}; left for a rerun", flush=True)
                return part, None
        done_names = 0
        for part, items in pool.map(ask, batches):
            done_names += len(part)
            if items is None:
                continue
            by_name: dict[str, list] = {name: [] for name in part}
            for _item, (label, cs, os) in items.items():
                if label in by_name:
                    by_name[label].append([sorted(cs), sorted(os)])
            for name in part:
                sink.write(json.dumps({"name": name, "bearers": by_name[name]}, ensure_ascii=False) + "\n")
            sink.flush()
            if done_names % (args.batch * 50) == 0:
                print(f"  bearers {done_names}/{len(left)}", flush=True)
    # Stage 2: every distinct class's and occupation's place under the types, walked once.
    raw = [json.loads(line) for line in raw_path.open(encoding="utf-8")]
    classes = Closure(args.out / "closure_classes.json", {t["qid"] for t in types if t["qid"] not in occupation_qids})
    jobs = Closure(args.out / "closure_occupations.json", set(occupation_qids))
    of_class = classes.of({c for row in raw for cs, _os in row["bearers"] for c in cs})
    of_job = jobs.of({o for row in raw for cs, os in row["bearers"] if "Q5" in cs for o in os})
    # Stage 3: each name's labels.
    by_qid = {t["qid"]: t["type"] for t in types}
    with (args.out / "lookups.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row in raw:
            found: set[str] = set()
            for cs, os in row["bearers"]:
                for c in cs:
                    found |= of_class[c]
                if "Q5" in cs:
                    for o in os:
                        found |= of_job[o] & occupation_qids
            sink.write(json.dumps({"name": row["name"], "known": bool(row["bearers"]),
                                   "types": sorted(by_qid[q] for q in found if q in by_qid)}, ensure_ascii=False) + "\n")
    print(f"labelled {len(raw)} names", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
