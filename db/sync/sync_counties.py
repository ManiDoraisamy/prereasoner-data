"""US counties and their equivalents as rows of knowledgebase."administrative territorial entity".
This module is an offline sync tool; it is never imported by the serving request path.

Why. A column headed County fires the typed column head's administrative territorial entity, and that table, an
arbitrary sample of its class, held one of the 3,228 US counties. So the column was joined to the city table by the names counties share
with cities (147 of Texas' 254; 24 columns of the fresh dev workbooks), and what the join added was a same-named
city's: "County -> population" (2026-12-04). With the counties in the table the head names, the column's cells are
that table's own words, and the join is the county's.

The rows. Every Wikidata item of the class "county or county-equivalent" (Q13360155) or "county-equivalent" (Q1188782),
or of a class under one (a county of Texas, a parish of Louisiana, a borough of Alaska, an independent city, a
municipality of Puerto Rico), that holds a county's FIPS 6-4 code (P882; the code alone also marks 398 metropolitan
statistical areas) and is not dissolved: its label (NAME_LANGUAGES, never its id), its country (P17), the state it lies
in (its P131 that is a U.S. state, else another P131) and its inception. Only columns the table already has are
written, a row the table already holds is left as it is, and each new row's word is registered as every typed table's
rows are (sync_entity.register_words: its name, its key, its bge-small vector, its qid). Thirty counties are named
Washington County: a name two entities share is one word a county, read as serving reads any shared name. A full run
of sync_entity for the table's type drops the table and writes its own sample again: run this after one. The word
vectors serving matches cells by are built from the words afterwards (training/kb_tables: export, vectors, calibrate,
promote), so a County column joins this table from the release that ships those vectors.

Dry by default: reads Wikidata and the table and prints what it would write. ``--apply`` writes the rows in one
transaction, opened after the Wikidata read, then the words.

Run:
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python -m db.sync.sync_counties                 # what it would write
  python -m db.sync.sync_counties --apply
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter

try:
    from _conn import connect
    from sync_entity import LABEL_LANGUAGES, register_words
    from sync_wikidata import V, qid_of, wdqs
except ImportError:
    from ._conn import connect
    from .sync_entity import LABEL_LANGUAGES, register_words
    from .sync_wikidata import V, qid_of, wdqs

TABLE = "administrative territorial entity"
COUNTY_CLASSES = ("Q13360155", "Q1188782")      # county or county-equivalent; county-equivalent
COUNTY_CODE = "P882"                            # FIPS 6-4 (US counties)
US_STATE = "Q35657"
QUERY = f"""SELECT ?x (SAMPLE(?nm) AS ?name) (SAMPLE(?c) AS ?country) (SAMPLE(?st) AS ?state) (SAMPLE(?in) AS ?within)
       (MIN(?born) AS ?inception)
WHERE {{ ?x wdt:{COUNTY_CODE} ?code . FILTER NOT EXISTS {{ ?x wdt:P576 ?gone }}
  FILTER EXISTS {{ {' UNION '.join(f'{{ ?x wdt:P31/wdt:P279* wd:{qid} }}' for qid in COUNTY_CLASSES)} }}
  OPTIONAL {{ ?x rdfs:label ?nm . FILTER(lang(?nm) IN {LABEL_LANGUAGES}) }}
  OPTIONAL {{ ?x wdt:P17 ?c }}
  OPTIONAL {{ ?x wdt:P131 ?st . ?st wdt:P31 wd:{US_STATE} }}
  OPTIONAL {{ ?x wdt:P131 ?in }}
  OPTIONAL {{ ?x wdt:P571 ?born }}
}} GROUP BY ?x"""
# the table's columns a county's row fills, beside qid and name
COLUMNS = {"country": "country", "located_in_the_administrative_territorial_entity": "within", "inception": "inception"}


def counties() -> list[dict]:
    """Each county's row as Wikidata gives it, by qid; an item with no label in NAME_LANGUAGES is left out."""
    rows = []
    for b in wdqs(QUERY, timeout=58, retries=4):
        qid, name = qid_of(V(b, "x")), V(b, "name")
        if not qid or not name or name == qid:
            continue
        within = V(b, "state") or V(b, "within")
        rows.append({"qid": qid, "name": name.strip(), "country": qid_of(V(b, "country")) if V(b, "country") else None,
                     "within": qid_of(within) if within else None, "inception": V(b, "inception")})
    return sorted(rows, key=lambda row: int(row["qid"][1:]))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the rows and their words")
    args = parser.parse_args()
    rows = counties()                                          # every Wikidata read, before any connection is opened
    names = Counter(row["name"] for row in rows)
    print(f"{len(rows)} counties and equivalents from Wikidata, {len(names)} distinct names "
          f"(most shared: {', '.join(f'{name} x{n}' for name, n in names.most_common(3))}); "
          f"{sum(row['within'] is None for row in rows)} lie in no entity, {sum(row['country'] is None for row in rows)} name no country",
          flush=True)
    if not rows:
        print("nothing read: nothing written")
        return 1
    connection = connect()
    try:
        cur = connection.cursor()
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'knowledgebase' AND table_name = %s", (TABLE,))
        existing = {r[0] for r in cur.fetchall()}
        if not {"qid", "name"} <= existing:
            print(f'knowledgebase."{TABLE}" is not there with qid and name: nothing written')
            return 1
        cur.execute(f'SELECT qid FROM knowledgebase."{TABLE}"')            # nosec B608: a constant table name
        held = {r[0] for r in cur.fetchall()}
        new = [row for row in rows if row["qid"] not in held]
        columns = ["qid", "name", *(column for column in COLUMNS if column in existing)]
        print(f'knowledgebase."{TABLE}": {len(held)} rows, {len(rows) - len(new)} of the counties among them, {len(new)} to add '
              f"(columns {', '.join(columns)})", flush=True)
        if not args.apply:
            for row in new[:5]:
                print("   would add", row)
            print("dry run: nothing written (--apply writes)")
            return 0
        if new:
            from psycopg2.extras import execute_values
            execute_values(cur, f'INSERT INTO knowledgebase."{TABLE}" ({", ".join(chr(34) + c + chr(34) for c in columns)}) '   # nosec B608
                           "VALUES %s ON CONFLICT (qid) DO NOTHING",
                           [[row["qid"], row["name"], *(row[COLUMNS[column]] for column in columns[2:])] for row in new])
        cur.execute(f'SELECT count(*) FROM knowledgebase."{TABLE}"')      # nosec B608
        print(f"rows written: the table holds {cur.fetchone()[0]}", flush=True)
        connection.commit()                                    # the rows alone; a row with no word is registered below,
        connection.autocommit = True                           # so a run that stops here is finished by the next
        registered = register_words(connection.cursor(), TABLE)
        cur = connection.cursor()
        cur.execute('SELECT count(*), count(DISTINCT surface) FROM knowledgebase."words" WHERE type = %s', (TABLE,))
        words, surfaces = cur.fetchone()
        print(f"words registered: {registered}; the type holds {words} words, {surfaces} distinct surfaces")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    sys.exit(main())
