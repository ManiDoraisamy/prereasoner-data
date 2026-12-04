"""Build the friendly knowledgebase tables the SQL planner references, from the raw
public.* import (run sync_wikidata.py or import_dump.py first):

  knowledgebase."Cities"      <- public.settlement  (+ qid, + is_primary = most populous per name)
  knowledgebase."Countries"   <- public.country     (+ valid_from/valid_to for as-of filters)
  knowledgebase."Places"      <- canonical settlement per name + country names
  knowledgebase."Elements"    <- public.element
  knowledgebase."Continents"  <- public.continent
  knowledgebase."States"      <- public.admin
  knowledgebase."Country Aliases" <- curated alias list (legacy; knowledgebase."words" supersedes it)

The tables and their "... in the World" views are created by db/init.sql; this
script only (re)populates them. Consumed by the typed planner and composition path,
and read by build_words.py to
seed the words index.

Run:
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python db/sync/build_world.py
  python -m db.sync.build_world --only Cities Places     # only these tables, after a change to their staging rows
"""
from __future__ import annotations
import argparse
from datetime import date

try:
    from _conn import connect                     # run as a script from db/sync
except ImportError:
    from ._conn import connect                    # imported as a package module

SRC = "Wikidata synchronized snapshot"

# one row per settlement; is_primary = 1 where its population is the max for that (lowercased) name;
# qid carried through so world grounding can join Cities by the stable key.
POP_CITIES = '''
INSERT INTO knowledgebase."Cities" (name, country, population, is_primary, updated_at, source, qid)
SELECT s.name, COALESCE(s.country, ''), COALESCE(s.population, 0),
       CASE WHEN COALESCE(s.population, 0) = m.maxpop THEN 1 ELSE 0 END, %(stamp)s, %(src)s, s.qid
FROM public.settlement s
JOIN (SELECT lower(name) ln, max(COALESCE(population, 0)) maxpop
        FROM public.settlement GROUP BY lower(name)) m
  ON lower(s.name) = m.ln
WHERE s.name IS NOT NULL;
'''

POP_COUNTRIES = '''
INSERT INTO knowledgebase."Countries" (name, currency, currency_name, continent, valid_from, valid_to, updated_at, source)
SELECT name, COALESCE(currency_code, ''), lower(COALESCE(currency_name, '')), COALESCE(continent, '?'),
       '1900-01-01', NULL, %(stamp)s, %(src)s
FROM public.country WHERE name IS NOT NULL;
'''

# the canonical (most-populous) settlement per name, kind='city'; of two as populous, the lower qid
POP_PLACES_CITIES = '''
INSERT INTO knowledgebase."Places" (name, kind, lat, lng, hemisphere, population, updated_at, source)
SELECT DISTINCT ON (lower(s.name)) s.name, 'city', s.lat, s.lng,
       CASE WHEN COALESCE(s.lat, 0) >= 0 THEN 'northern' ELSE 'southern' END,
       COALESCE(s.population, 0), %(stamp)s, %(src)s
FROM public.settlement s WHERE s.name IS NOT NULL
ORDER BY lower(s.name), COALESCE(s.population, 0) DESC, s.qid;
'''
# + country names that aren't already a place (centroid unknown -> 0,0), kind='country'
POP_PLACES_COUNTRIES = '''
INSERT INTO knowledgebase."Places" (name, kind, lat, lng, hemisphere, population, updated_at, source)
SELECT c.name, 'country', 0, 0, 'northern', 0, %(stamp)s, %(src)s
FROM public.country c
WHERE c.name IS NOT NULL AND lower(c.name) NOT IN (SELECT lower(name) FROM knowledgebase."Places");
'''

# element names are stored lowercase in public.element -> initcap for display ("hydrogen" -> "Hydrogen");
# routing/joins are lower()-normalized so case never matters for matching.
POP_ELEMENTS = '''
INSERT INTO knowledgebase."Elements" (name, symbol, atomic_number, mass, updated_at, source)
SELECT initcap(name), symbol, atomic_number, mass, %(stamp)s, %(src)s
FROM public.element WHERE name IS NOT NULL;
'''
POP_CONTINENTS = '''
INSERT INTO knowledgebase."Continents" (name, updated_at, source)
SELECT name, %(stamp)s, %(src)s FROM public.continent WHERE name IS NOT NULL;
'''
POP_STATES = '''
INSERT INTO knowledgebase."States" (name, country, population, level, updated_at, source)
SELECT name, COALESCE(country, ''), population, COALESCE(level, ''), %(stamp)s, %(src)s
FROM public.admin WHERE name IS NOT NULL;
'''

# NORMALIZATION TABLE (legacy): alias/variant -> canonical country name. Deliberately NOT ISO2 codes —
# 2-letter codes (IN=India, IT=Italy, AT=Austria) collide with English words.
POP_ALIASES_SELF = '''
INSERT INTO knowledgebase."Country Aliases" (alias, name)
SELECT DISTINCT lower(name), name FROM knowledgebase."Countries" WHERE name IS NOT NULL;
'''
COUNTRY_ALIASES = [
    ("us", "United States"), ("u.s.", "United States"), ("u.s.a.", "United States"),
    ("usa", "United States"), ("america", "United States"),
    ("uk", "United Kingdom"), ("u.k.", "United Kingdom"), ("gb", "United Kingdom"),
    ("britain", "United Kingdom"), ("great britain", "United Kingdom"),
    ("uae", "United Arab Emirates"), ("u.a.e.", "United Arab Emirates"),
    ("holland", "Netherlands"),
]


def _fill_aliases(cur, p):
    cur.execute(POP_ALIASES_SELF)
    cur.execute('SELECT name FROM knowledgebase."Countries"')
    have = {r[0] for r in cur.fetchall()}
    cur.executemany('INSERT INTO knowledgebase."Country Aliases" (alias, name) VALUES (%s, %s)',
                    [(a, n) for a, n in COUNTRY_ALIASES if n in have])   # only aliases whose canonical PK exists


# What fills each world table, in build order: Places reads the countries, the aliases read "Countries".
FILL = {
    "Cities": lambda cur, p: cur.execute(POP_CITIES, p),
    "Countries": lambda cur, p: cur.execute(POP_COUNTRIES, p),
    "Places": lambda cur, p: (cur.execute(POP_PLACES_CITIES, p), cur.execute(POP_PLACES_COUNTRIES, p)),
    "Elements": lambda cur, p: cur.execute(POP_ELEMENTS, p),
    "Continents": lambda cur, p: cur.execute(POP_CONTINENTS, p),
    "States": lambda cur, p: cur.execute(POP_STATES, p),
    "Country Aliases": _fill_aliases,
}


def rebuild(cn, tables=None):
    """Replace the named world tables (all of them when none is named) from the staging tables, in one transaction:
    a served read sees each table as it was until the commit, never empty or half filled (the tables were truncated
    and committed empty before their rows were written, through 2026-12-03). Rows are deleted, not truncated, so no
    read waits on the rebuild. Returns {table: rows}."""
    tables = [t for t in FILL if tables is None or t in tables]
    cur = cn.cursor()
    p = {"stamp": date.today().isoformat(), "src": SRC}
    try:
        for t in tables:
            cur.execute(f'DELETE FROM knowledgebase."{t}"')                 # nosec B608: a name of FILL
            FILL[t](cur, p)
        counts = {}
        for t in tables:
            cur.execute(f'SELECT count(*) FROM knowledgebase."{t}"')        # nosec B608: a name of FILL
            counts[t] = cur.fetchone()[0]
        cn.commit()
    except Exception:
        cn.rollback()
        raise
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="+", choices=list(FILL), help="rebuild only these tables")
    a = ap.parse_args()
    cn = connect()
    try:
        for t, n in rebuild(cn, a.only).items():
            print(f'  knowledgebase."{t}": {n}')
    finally:
        cn.close()
    print('world schema populated (tables + "... in the World" views).')


if __name__ == "__main__":
    main()
