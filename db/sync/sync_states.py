"""The first-level divisions the states table lacks, for the countries it covers: rows of public.admin,
knowledgebase."States" and knowledgebase."u_s_state", and each one's word.
This module is an offline sync tool; it is never imported by the serving request path.

Why. The staging table public.admin (175 rows of eight countries, written before the sync was in this repository) is
what the states table and its words are built from (build_world, build_words, build_u_s_state), and it lacks
divisions of the countries it covers: Queensland, Quebec, Hamburg, Saarland, England, Manipur, Delhi. A State column
written QLD or Quebec then had no word to be, and a list of customers by state could not be read by their country:
"number of customers from US" on an entry list of Australian addresses (2026-12-22).

The rows. For each country public.admin holds divisions of: the items its Wikidata entry lists as contained (P150) on
a statement that has not ended (no end time, P582) and is not deprecated, that are not dissolved (no P576), and that
are today of a class of administrative territorial entity (P31 on a statement read the same way, its class under
Q56061: France still lists Lorraine, a region on a statement that ended in 2015 and a cultural region since). Each row
is the item's label (sync_wikidata.name_of, never its id), its country as the table spells it, its population (P1082),
its capital (P36) and its level: the label of its class that most of the country's held divisions carry as their
level, else that most of them are of, else of its class of the highest id. Nothing is listed by hand: the countries are the table's own and the divisions Wikidata's.

A row the staging table already holds is left as it is, and so is a division whose name another row of the states
table already carries, which is reported: the reader reaches a state's country by its name (engine/program/
connected.py WORLDS). A new division is written where a full rebuild would write it from its staging row: public.admin
(the row), knowledgebase."States" (build_world), knowledgebase."u_s_state" (build_u_s_state: its country's and
continent's ids) and knowledgebase."words" (build_words: type state, the States row as props, keyed by its id), in
one transaction. The word vectors serving matches cells by are built from the words afterwards (training/kb_tables:
export, vectors, calibrate, promote), so a State column reads the new divisions from the release that ships those
vectors. A division's code (VIC, QLD) is registered as no word: two-letter codes are shared between countries (WA is
Washington and Western Australia, TN Tennessee and Tamil Nadu), a word two entities share names one of them whatever
the sheet, and the cell's choice in its column's context (engine/kb_columns.py ``matches``) names the right one.

Dry by default: reads Wikidata and the tables and prints what it would write. ``--apply`` writes; ``--out`` takes the
rows as JSON either way.

Run:
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python -m db.sync.sync_states                   # what it would write
  python -m db.sync.sync_states --apply
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from collections import Counter

try:
    from _conn import connect
    from _normalize import normalize_surface
    from sync_wikidata import V, labels_of, name_of, qid_of, wdqs
except ImportError:
    from ._conn import connect
    from ._normalize import normalize_surface
    from .sync_wikidata import V, labels_of, name_of, qid_of, wdqs

SOURCE = "Wikidata (live WDQS)"                 # as the held rows of knowledgebase."States" name their source
DIVISIONS = """SELECT ?c ?x (MAX(?pop) AS ?population) (SAMPLE(?cap) AS ?capital)
WHERE {{ VALUES ?c {{ {countries} }}
  ?c p:P150 ?held . ?held ps:P150 ?x ; wikibase:rank ?rank . FILTER(?rank != wikibase:DeprecatedRank)
  FILTER NOT EXISTS {{ ?held pq:P582 ?ended }}
  FILTER NOT EXISTS {{ ?x wdt:P576 ?gone }}
  OPTIONAL {{ ?x wdt:P1082 ?pop }}
  OPTIONAL {{ ?x wdt:P36 ?cap }}
}} GROUP BY ?c ?x"""
ADMINISTRATIVE = "Q56061"                        # administrative territorial entity
CLASSES = """SELECT ?x ?k WHERE {{ VALUES ?x {{ {items} }}
  ?x p:P31 ?of . ?of ps:P31 ?k ; wikibase:rank ?rank . FILTER(?rank != wikibase:DeprecatedRank)
  FILTER NOT EXISTS {{ ?of pq:P582 ?ended }}
  ?k wdt:P279* wd:""" + ADMINISTRATIVE + """
}}"""
BATCH = 150                                      # items one class read names


def _number(qid: str) -> int:
    return int(qid[1:])


def _values(qids) -> str:
    return " ".join("wd:" + qid for qid in qids)


def listed(countries: list[str]) -> list[dict]:
    """Each division Wikidata lists for ``countries`` (their ids) today, in the order of its id: {"qid", "country_qid",
    "population", "capital_qid"}. A division two of the countries list is the first one's by id."""
    rows = {}
    for b in wdqs(DIVISIONS.format(countries=_values(countries)), timeout=58, retries=4):
        qid, country = qid_of(V(b, "x")), qid_of(V(b, "c"))
        if not qid or not qid.startswith("Q") or not country:
            continue
        population = V(b, "population")
        row = {"qid": qid, "country_qid": country,
               "population": int(float(population)) if population not in (None, "") else None,
               "capital_qid": qid_of(V(b, "capital")) if V(b, "capital") else None}
        if qid not in rows or _number(country) < _number(rows[qid]["country_qid"]):
            rows[qid] = row
    return sorted(rows.values(), key=lambda row: _number(row["qid"]))


def classes(qids) -> dict[str, set[str]]:
    """Each item's classes of administrative territorial entity today (P31 on a statement that has not ended and is
    not deprecated, the class under ADMINISTRATIVE), by its id; an item of none has no entry."""
    qids, held = sorted(set(qids), key=_number), {}
    for at in range(0, len(qids), BATCH):
        for b in wdqs(CLASSES.format(items=_values(qids[at:at + BATCH])), timeout=58, retries=4):
            held.setdefault(qid_of(V(b, "x")), set()).add(qid_of(V(b, "k")))
    return held


def missing(held: list[dict], found: list[dict], kinds: dict[str, set[str]], names: dict[str, str | None],
            class_names: dict[str, str | None]) -> tuple[list[dict], list[dict]]:
    """(the rows to add, the divisions left out with why) of ``found`` (``listed``) beside ``held`` (public.admin's
    rows: {"qid", "name", "country_qid", "country", "level"}). ``kinds``: each item's classes (``classes``); ``names``:
    each new division's name; ``class_names``: each class's label. A division is added when the table does not hold
    it, it has a name, it is of a class of administrative entity today, and no held or earlier added row carries its
    name. Its level is the label of its class that most of its country's held divisions carry as their level (England
    is a constituent country of the United Kingdom, as Scotland is held), else that most of them are of, else of its
    class of the highest id."""
    held_ids = {row["qid"] for row in held}
    spelled = {row["country_qid"]: row["country"] for row in held if row["country_qid"] and row["country"]}
    shared, levels = {}, {}                       # country -> Counter of its held divisions' classes; of their levels
    for row in held:
        shared.setdefault(row["country_qid"], Counter()).update(kinds.get(row["qid"], ()))
        levels.setdefault(row["country_qid"], Counter()).update([row.get("level")] if row.get("level") else [])
    taken = {normalize_surface(row["name"] or "") for row in held}
    add, left = [], []
    for row in found:
        if row["qid"] in held_ids:
            continue
        name = (names.get(row["qid"]) or "").strip()
        counts, carried = shared.get(row["country_qid"], Counter()), levels.get(row["country_qid"], Counter())
        of = sorted(kinds.get(row["qid"], ()), key=lambda k: (-carried[class_names.get(k)], -counts[k], -_number(k)))
        why = ("no name" if not name or name == row["qid"] else
               "of no class of administrative entity today" if not of else
               "its name is another row's" if normalize_surface(name) in taken or not normalize_surface(name) else None)
        if why:
            left.append({"qid": row["qid"], "name": name or None, "country_qid": row["country_qid"], "why": why})
            continue
        taken.add(normalize_surface(name))
        add.append({"qid": row["qid"], "name": name, "country_qid": row["country_qid"],
                    "country": spelled.get(row["country_qid"]), "level": class_names.get(of[0]) or None,
                    "population": row["population"], "capital_qid": row["capital_qid"]})
    return add, left


def read(held: list[dict]) -> tuple[list[dict], list[dict]]:
    """``missing`` for ``held``, every Wikidata read made here."""
    countries = sorted({row["country_qid"] for row in held if row["country_qid"]}, key=_number)
    found = listed(countries) if countries else []
    kinds = classes([row["qid"] for row in held] + [row["qid"] for row in found])
    new = [row["qid"] for row in found if row["qid"] not in {h["qid"] for h in held}]
    wanted = sorted({k for qid in new for k in kinds.get(qid, ())}, key=_number)
    labels = labels_of(new + wanted)
    names = {qid: name_of(labels.get(qid, {})) for qid in new}
    class_names = {qid: name_of(labels.get(qid, {})) for qid in wanted}
    return missing(held, found, kinds, names, class_names)


def write(cursor, rows: list[dict], today: str) -> dict[str, int]:
    """Write ``rows`` (``missing``) where a full rebuild writes a division from its staging row; each statement adds
    only what its table lacks. Returns the rows each table took."""
    from psycopg2.extras import Json, execute_values
    took = {}
    execute_values(cursor, "INSERT INTO public.admin (qid, name, country_qid, country, parent_qid, level, population, capital_qid) "
                   "VALUES %s ON CONFLICT (qid) DO NOTHING",
                   [(r["qid"], r["name"], r["country_qid"], r["country"], None, r["level"], r["population"], r["capital_qid"])
                    for r in rows])
    took["public.admin"] = cursor.rowcount
    cursor.execute('SELECT lower(name) FROM knowledgebase."States"')
    named = {name for (name,) in cursor.fetchall()}
    states = [r for r in rows if r["name"].lower() not in named]
    execute_values(cursor, 'INSERT INTO knowledgebase."States" (name, country, population, level, updated_at, source) VALUES %s',
                   [(r["name"], r["country"], r["population"], r["level"], today, SOURCE) for r in states])
    took['knowledgebase."States"'] = len(states)
    cursor.execute('SELECT qid, continent FROM knowledgebase."country" WHERE qid = ANY(%s)', ([r["country_qid"] for r in rows],))
    continent = dict(cursor.fetchall())
    execute_values(cursor, 'INSERT INTO knowledgebase."u_s_state" (qid, name, country, continent) VALUES %s ON CONFLICT (qid) DO NOTHING',
                   [(r["qid"], r["name"], r["country_qid"], continent.get(r["country_qid"])) for r in rows])
    took['knowledgebase."u_s_state"'] = cursor.rowcount
    cursor.execute("SELECT qid FROM knowledgebase.\"words\" WHERE type = 'state' AND qid = ANY(%s)", ([r["qid"] for r in rows],))
    worded = {qid for (qid,) in cursor.fetchall()}
    words = [r for r in rows if r["qid"] not in worded]
    execute_values(cursor, 'INSERT INTO knowledgebase."words" (surface, canonical, type, props, norm, qid, canon_country, is_primary) VALUES %s',
                   [(r["name"], r["name"], "state",
                     Json({"name": r["name"], "country": r["country"], "population": r["population"], "level": r["level"],
                           "updated_at": today, "source": SOURCE}),
                     normalize_surface(r["name"]), r["qid"], r["country"], True) for r in words])
    took['knowledgebase."words"'] = len(words)
    return took


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the rows and their words")
    parser.add_argument("--out", help="a JSON file that takes the rows to add and the divisions left out")
    args = parser.parse_args()
    connection = connect()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT qid, name, country_qid, country, level FROM public.admin ORDER BY qid")
        held = [dict(zip(("qid", "name", "country_qid", "country", "level"), row)) for row in cursor.fetchall()]
    finally:
        connection.close()                                     # no connection is held across the Wikidata reads
    if not held:
        print("public.admin holds no division: nothing to complete, nothing written")
        return 1
    add, left = read(held)
    by_country = Counter(row["country"] for row in add)
    print(f"public.admin: {len(held)} divisions of {len({row['country_qid'] for row in held})} countries; "
          f"{len(add)} to add ({', '.join(f'{country} {n}' for country, n in sorted(by_country.items(), key=lambda item: str(item[0])))}); "
          f"{len(left)} listed by Wikidata and left out", flush=True)
    for row in add:
        print("   add", row["qid"], "|", row["name"], "|", row["country"], "|", row["level"], "|", row["population"])
    for row in left:
        print("   left out", row["qid"], "|", row["name"], "|", row["country_qid"], "|", row["why"])
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as target:
            json.dump({"add": add, "left_out": left}, target, ensure_ascii=False, indent=1)
            target.write("\n")
    if not args.apply:
        print("dry run: nothing written (--apply writes)")
        return 0
    if not add:
        print("nothing to add: nothing written")
        return 0
    connection = connect()
    try:
        took = write(connection.cursor(), add, datetime.date.today().isoformat())
        connection.commit()
        print("rows written: " + ", ".join(f"{table} {n}" for table, n in took.items()), flush=True)
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    sys.exit(main())
