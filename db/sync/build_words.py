"""Build knowledgebase."words" — the pgvector entity-resolution index.

Each row is a SURFACE form (a string someone might type) -> its CANONICAL world entity:
  (surface, canonical, type, props, norm, embedding vector(384), qid, canon_country, is_primary)
  - canonical rows:  surface == canonical == the entity label            (e.g. "United States")
  - altLabel rows:   surface = a Wikidata alias, canonical = the entity   (e.g. "Holland" -> "Netherlands")
`norm` = normalize_surface(surface) for deterministic exact match; `embedding` = bge-small(surface)
for the fuzzy <=> nearest-neighbour fallback (typos / novel forms).

Phases (all in one run):
  1. canonical labels from knowledgebase."Countries"/"States"/"Elements"/"Continents" (+ "Cities" with --cities)
  2. country altLabels from Wikidata (mapped to OUR canonical name by QID via public.country)
  3. KEY the rows: a city's word by the qid its "Cities" row carries, a state's and a country's from public.admin
     and public.country (enables the qid-keyed cell bridge + same-name disambiguation)
  4. city altLabels from Wikidata for cities with population >= 100k (--city-aliases; 'Bombay' -> Mumbai)

Every row carries an embedding. `--embed-missing` embeds, alone and without rebuilding anything, the rows that
were inserted without one: in 2026-10 that was 366,582 non-geo labels (taxa, schools, banks, universities,
hospitals and more), registered in bulk outside this repository, so a misspelled or shortened bank or
university name never resolved by nearest neighbour.

Requires: db/init.sql applied; sync_wikidata.py + build_world.py run first; torch+transformers
installed (bge-small-en-v1.5 downloads on first use); network for query.wikidata.org.

Run:
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python db/sync/build_words.py --cities --city-aliases  # full index (~200k city labels; minutes on CPU)
  python db/sync/build_words.py --cities                 # minimal seed (skip the alias crawl)
  python db/sync/build_words.py --embed-missing          # embed the rows inserted without an embedding
  python -m db.sync.build_words --refresh-cities [--apply]   # only bring the city words in line with "Cities"
  python -m db.sync.build_words --drop-copies [--apply]      # only remove the words that repeat another
"""
from __future__ import annotations
import argparse
import time

from psycopg2.extras import Json, execute_values

try:
    from _conn import connect
    from _embed import Embedder, pgvector_literal, normalize_surface
    from sync_wikidata import wdqs
except ImportError:
    from ._conn import connect
    from ._embed import Embedder, pgvector_literal, normalize_surface
    from .sync_wikidata import wdqs

SMALL = [("country", "Countries", "name"), ("state", "States", "name"),
         ("element", "Elements", "name"), ("continent", "Continents", "name")]
CITY = ("city", "Cities", "name")
MIN_POP = 100000                     # cities at/above this get altLabels (~7.4k cities)

# keying: a city's word takes the qid its "Cities" row carries. Matched to public.settlement by name, country and
# population (through 2026-12-03), a word of two settlements alike in all three took either one's qid: 207 cities'
# words carried a namesake's, and 199 settlements had no word. A state's word is matched on all a "States" row holds:
# by name and country alone, the union territory and the former state of Jammu and Kashmir shared one qid.
UPD_CITY = '''
UPDATE knowledgebase."words" w SET qid = w.props->>'qid',
       canon_country = w.props->>'country',
       is_primary = COALESCE((w.props->>'is_primary')::boolean, false)
WHERE w.type='city' AND w.props->>'qid' IS NOT NULL AND w.props->>'alias_of' IS NULL;
'''
UPD_STATE = '''
UPDATE knowledgebase."words" w SET qid = a.qid, canon_country = w.props->>'country', is_primary = true
FROM public.admin a
WHERE w.type='state' AND w.surface = a.name AND w.props->>'country' IS NOT DISTINCT FROM COALESCE(a.country, '')
  AND w.props->>'level' IS NOT DISTINCT FROM COALESCE(a.level, '')
  AND (w.props->>'population')::bigint IS NOT DISTINCT FROM a.population;
'''
UPD_COUNTRY = '''
UPDATE knowledgebase."words" w SET qid = c.qid, is_primary = true
FROM public.country c WHERE w.type='country' AND w.canonical = c.name;
'''


def _insert(cur, emb, rows, chunk=2000):
    """rows = [(surface, canonical, type, props_dict)] -> embed surfaces + bulk insert."""
    n = 0
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        vecs = emb.encode([r[0] for r in part])
        data = [(s, c, t, Json(p), normalize_surface(s), pgvector_literal(v))
                for (s, c, t, p), v in zip(part, vecs)]
        execute_values(cur, 'INSERT INTO knowledgebase."words" (surface,canonical,type,props,norm,embedding) VALUES %s',
                       data, template='(%s,%s,%s,%s,%s,%s::vector)')
        n += len(part)
        if len(rows) > chunk:
            print(f"      {n}/{len(rows)}")
    return n


def embed_missing(cn, emb, batch=2000):
    """Embed every row whose embedding is NULL, in id order, a committed batch at a time. Idempotent and
    resumable: a row that has an embedding is never read or rewritten, so a rerun continues where it stopped.
    Each update adds its row to the HNSW index in place, so serving keeps its index throughout. A row with no
    surface stays as it is. Returns the number of rows embedded."""
    cur = cn.cursor()
    done, last = 0, 0
    while True:
        cur.execute('SELECT id, surface FROM knowledgebase."words" WHERE embedding IS NULL AND id > %s '
                    "AND surface IS NOT NULL AND surface <> '' ORDER BY id LIMIT %s", (last, batch))
        rows = cur.fetchall()
        if not rows:
            return done
        vecs = emb.encode([surface for _id, surface in rows])
        execute_values(cur, 'UPDATE knowledgebase."words" w SET embedding = v.embedding::vector '
                            'FROM (VALUES %s) v(id, embedding) WHERE w.id = v.id AND w.embedding IS NULL',
                       [(row_id, pgvector_literal(vec)) for (row_id, _surface), vec in zip(rows, vecs)])
        cn.commit()
        done += len(rows)
        last = rows[-1][0]
        print(f"      embedded {done} rows (through id {last})", flush=True)


def canonical_rows(cur, type_, table, label_col):
    cur.execute(f'SELECT "{label_col}" AS w, row_to_json(t) AS p FROM knowledgebase."{table}" t WHERE "{label_col}" IS NOT NULL')
    return [(r[0], r[0], type_, r[1]) for r in cur.fetchall()]   # surface == canonical


def country_altlabel_rows(cur):
    """Wikidata English altLabels for our countries, mapped to OUR canonical name by QID (public.country.qid). A
    name is its own country's before it is another's alias: 'Denmark' is an alias of the Kingdom of Denmark and the
    name of Denmark, and stored as both it named two countries, which the question reader passes over as ambiguous
    (engine/entities.py ``_resolve``; so with 'Congo' and 'Bosnia', through 2026-12-03). Such an alias is left out."""
    cur.execute("SELECT qid, name FROM public.country WHERE qid IS NOT NULL AND name IS NOT NULL")
    qid2name = {(q if str(q).startswith("Q") else "Q" + str(q)): n for q, n in cur.fetchall()}
    own = {normalize_surface(n): n for n in qid2name.values()}
    qids, rows, seen = list(qid2name), [], set()
    for i in range(0, len(qids), 60):
        vals = " ".join("wd:" + q for q in qids[i:i + 60])
        q = (f'SELECT ?c ?alias WHERE {{ VALUES ?c {{ {vals} }} '
             f'?c skos:altLabel ?alias . FILTER(LANG(?alias)="en") }}')
        for b in wdqs(q, timeout=120, retries=4):
            qid = b["c"]["value"].rsplit("/", 1)[-1]
            nm = qid2name.get(qid)
            alias = b["alias"]["value"].strip()
            mine = own.get(normalize_surface(alias), nm) == nm        # no other country's own name
            if nm and alias and normalize_surface(alias) and mine and (alias.lower(), nm) not in seen:
                seen.add((alias.lower(), nm)); rows.append((alias, nm, "country", {"alias_of": nm}))
    return rows


def import_city_altlabels(cur, emb):
    """Wikidata altLabels for big cities, keyed by qid — 'Bombay' -> Mumbai's qid is DATA, not fuzzy match."""
    cur.execute("""SELECT qid, name, country, population FROM public.settlement s
                   WHERE population >= %s AND qid IS NOT NULL""", (MIN_POP,))
    meta = {r[0]: (r[1], r[2], r[3]) for r in cur.fetchall()}   # qid -> (name, country, population)
    # a city's alias is primary when the city is: the most populous of its name ("Cities")
    cur.execute('SELECT qid FROM knowledgebase."Cities" WHERE is_primary = 1')
    primary = {r[0] for r in cur.fetchall()}
    qids, rows, seen = list(meta), [], set()
    for i in range(0, len(qids), 50):
        vals = " ".join("wd:" + q for q in qids[i:i + 50])
        q = (f'SELECT ?c ?alias WHERE {{ VALUES ?c {{ {vals} }} '
             f'?c skos:altLabel ?alias . FILTER(LANG(?alias)="en") }}')
        try:
            res = wdqs(q, timeout=120, retries=3)
        except Exception as e:                                   # noqa: BLE001
            print(f"    WDQS batch {i} failed ({e}); continuing"); time.sleep(2); continue
        for b in res:
            qid = b["c"]["value"].rsplit("/", 1)[-1]
            alias = b["alias"]["value"].strip()
            nm, co, pop = meta.get(qid, (None, None, None))
            if nm and alias and normalize_surface(alias) and normalize_surface(alias) != normalize_surface(nm) \
               and (alias.lower(), qid) not in seen:
                seen.add((alias.lower(), qid))
                rows.append((alias, nm, co, qid, qid in primary,
                             Json({"country": co, "population": pop, "alias_of": nm})))
        if i % 1000 == 0:
            print(f"    altLabels: {i}/{len(qids)} cities scanned, {len(rows)} aliases")
    # embed + insert the alias surfaces
    for i in range(0, len(rows), 1000):
        part = rows[i:i + 1000]
        vecs = emb.encode([r[0] for r in part])
        data = [(s, cn, cc, qid, prim, "city", pr, normalize_surface(s), pgvector_literal(v))
                for (s, cn, cc, qid, prim, pr), v in zip(part, vecs)]
        execute_values(cur, 'INSERT INTO knowledgebase."words" '
                       '(surface,canonical,canon_country,qid,is_primary,type,props,norm,embedding) VALUES %s',
                       data, template='(%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)')
    return len(rows)


def _alias_props(props, name):
    return {"country": props.get("country"), "population": props.get("population"), "alias_of": name}


def city_changes(cities, stored):
    """What brings the stored city words in line with the "Cities" rows: (drop, rename, rekey, add).

    ``cities`` is {qid: (name, the row as JSON)}, ``stored`` the city words in id order as (id, surface, canonical,
    qid, canon_country, is_primary, props). Each city keeps one name word: its name as surface and canonical, the
    row as props, its qid, its country, primary when the row is. Its other words name it as canonical and repeat
    neither its name nor each other; a word of no city, a second name word and a copy go. ``drop`` is ids;
    ``rename`` (id, name, props) for a name word under another name (a city renamed in staging); ``rekey`` (id,
    canonical, country, primary, props) for a word whose surface stands; ``add`` (name, props) for a city without
    a name word."""
    drop, rename, rekey, add, by_city = [], [], [], [], {}
    for word in stored:
        by_city.setdefault(word[3], []).append(word)
    for qid, words in by_city.items():
        if qid not in cities:
            drop += [word[0] for word in words]
    for qid, (name, props) in cities.items():
        words = by_city.get(qid, [])
        country, primary = props.get("country"), bool(props.get("is_primary"))
        names = [word for word in words if word[6] is not None and "alias_of" not in word[6]]
        if not names:
            add.append((name, props))
        else:
            wid, surface, canonical, _qid, was_country, was_primary, was = names[0]
            drop += [word[0] for word in names[1:]]
            if surface != name:
                rename.append((wid, name, props))
            elif (canonical, was_country, was_primary, was.get("country"), was.get("population"), bool(was.get("is_primary"))) \
                    != (name, country, primary, country, props.get("population"), primary):
                rekey.append((wid, name, country, primary, props))
        held = {name}
        for word in words:
            if word in names:
                continue
            wid, surface, canonical, _qid, was_country, was_primary, was = word
            key = normalize_surface(surface)
            if surface in held or (key and key == normalize_surface(name)):
                drop.append(wid)
                continue
            held.add(surface)
            want = _alias_props(props, name)
            if (canonical, was_country, was_primary, was) != (name, country, primary, want):
                rekey.append((wid, name, country, primary, want))
    return drop, rename, rekey, add


def refresh_cities(cn, emb, apply=False, batch=2000):
    """Bring the city words in line with knowledgebase."Cities" (``city_changes``) without rebuilding the index:
    after settlements are renamed, added or removed in staging and "Cities" is rebuilt (build_world.py). Only the
    words that change are written, each batch its own transaction, so serving keeps its index throughout. Without
    ``apply`` nothing is written. Returns the four counts."""
    cur = cn.cursor()
    cur.execute('SELECT qid, name, row_to_json(t) FROM knowledgebase."Cities" t WHERE qid IS NOT NULL AND name IS NOT NULL')
    cities = {qid: (name, props) for qid, name, props in cur.fetchall()}
    cur.execute('SELECT id, surface, canonical, qid, canon_country, is_primary, props FROM knowledgebase."words" '
                "WHERE type = 'city' ORDER BY id")
    stored = cur.fetchall()
    cn.commit()
    drop, rename, rekey, add = city_changes(cities, stored)
    print(f"  city words: {len(stored)} stored for {len(cities)} cities; drop {len(drop)}, rename {len(rename)}, "
          f"rekey {len(rekey)}, add {len(add)}", flush=True)
    if not apply:
        print("  nothing written (--apply writes)", flush=True)
        return len(drop), len(rename), len(rekey), len(add)
    for at in range(0, len(drop), batch):
        cur.execute('DELETE FROM knowledgebase."words" WHERE id = ANY(%s)', (drop[at:at + batch],))
        cn.commit()
    for at in range(0, len(rekey), batch):
        execute_values(cur, 'UPDATE knowledgebase."words" w SET canonical = v.canonical, canon_country = v.country, '
                            'is_primary = v.is_primary, props = v.props::jsonb FROM (VALUES %s) '
                            'v(id, canonical, country, is_primary, props) WHERE w.id = v.id',
                       [(wid, name, country, primary, Json(props)) for wid, name, country, primary, props in rekey[at:at + batch]],
                       page_size=batch)
        cn.commit()
    for at in range(0, len(rename), batch):
        part = rename[at:at + batch]
        vecs = emb.encode([name for _wid, name, _props in part])
        execute_values(cur, 'UPDATE knowledgebase."words" w SET surface = v.name, canonical = v.name, norm = v.norm, '
                            'embedding = v.embedding::vector, canon_country = v.country, is_primary = v.is_primary, '
                            'props = v.props::jsonb FROM (VALUES %s) v(id, name, norm, embedding, country, is_primary, props) '
                            'WHERE w.id = v.id',
                       [(wid, name, normalize_surface(name), pgvector_literal(vec), props.get("country"),
                         bool(props.get("is_primary")), Json(props)) for (wid, name, props), vec in zip(part, vecs)],
                       page_size=batch)
        cn.commit()
        print(f"      renamed {at + len(part)}/{len(rename)}", flush=True)
    for at in range(0, len(add), batch):
        part = add[at:at + batch]
        vecs = emb.encode([name for name, _props in part])
        execute_values(cur, 'INSERT INTO knowledgebase."words" '
                            '(surface,canonical,type,props,norm,embedding,qid,canon_country,is_primary) VALUES %s',
                       [(name, name, "city", Json(props), normalize_surface(name), pgvector_literal(vec), props.get("qid"),
                         props.get("country"), bool(props.get("is_primary"))) for (name, props), vec in zip(part, vecs)],
                       template='(%s,%s,%s,%s,%s,%s::vector,%s,%s,%s)', page_size=batch)
        cn.commit()
    return len(drop), len(rename), len(rekey), len(add)


COPIES = '''
SELECT id, type FROM (SELECT id, type, row_number() OVER (PARTITION BY type, qid, surface ORDER BY (props IS NULL), id) rn
                        FROM knowledgebase."words" WHERE qid IS NOT NULL) t WHERE rn > 1 ORDER BY id
'''


def drop_copies(cn, apply=False, batch=5000):
    """Remove every word that repeats another of its type for the same item and surface; the keyed one (it has
    props), then the lowest id, stays. Nearly every hospital's word was registered twice (22,967 of 48,753), and
    serving's request-time fill (removed 2026-09-04) left copies of city and country names with no country,
    population or primary mark, which a cell could resolve to in place of the keyed word. Without ``apply`` nothing is
    written. Returns {type: words removed}."""
    cur = cn.cursor()
    cur.execute(COPIES)
    copies = cur.fetchall()
    cn.commit()
    by_type = {}
    for _wid, type_ in copies:
        by_type[type_] = by_type.get(type_, 0) + 1
    print(f"  copies: {len(copies)} {by_type}", flush=True)
    if not apply:
        print("  nothing written (--apply writes)", flush=True)
        return by_type
    ids = [wid for wid, _type in copies]
    for at in range(0, len(ids), batch):
        cur.execute('DELETE FROM knowledgebase."words" WHERE id = ANY(%s)', (ids[at:at + batch],))
        cn.commit()
    return by_type


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", action="store_true", help="also embed all city canonical labels (~200k full sync)")
    ap.add_argument("--city-aliases", action="store_true", help="also crawl Wikidata altLabels for pop>=100k cities")
    ap.add_argument("--embed-missing", action="store_true",
                    help="only embed the rows inserted without an embedding; rebuilds nothing")
    ap.add_argument("--refresh-cities", action="store_true",
                    help='only bring the city words in line with knowledgebase."Cities"; rebuilds nothing')
    ap.add_argument("--drop-copies", action="store_true", help="only remove the words that repeat another")
    ap.add_argument("--apply", action="store_true", help="with --refresh-cities or --drop-copies: write")
    a = ap.parse_args()

    if a.drop_copies:
        cn = connect()
        drop_copies(cn, apply=a.apply)
        cn.close()
        return
    emb = Embedder.get()
    if a.refresh_cities:
        cn = connect()
        refresh_cities(cn, emb, apply=a.apply)
        cn.close()
        return
    if a.embed_missing:
        cn = connect()
        print(f"  embedded rows inserted without one: {embed_missing(cn, emb)}")
        cn.close()
        return
    cn = connect(); cur = cn.cursor()
    # rebuild from scratch; drop the HNSW index during the bulk load (recreate after — much faster)
    cur.execute('TRUNCATE knowledgebase."words"')
    cur.execute('DROP INDEX IF EXISTS world.ix_words_hnsw'); cn.commit()

    for type_, table, col in SMALL:
        print(f"  canonical <- {table} ({type_})")
        print(f"    {type_}: {_insert(cur, emb, canonical_rows(cur, type_, table, col))} rows"); cn.commit()
    print("  altLabels <- Wikidata (countries, by QID)")
    alt = country_altlabel_rows(cur)
    print(f"    country aliases: {_insert(cur, emb, alt)} surface rows"); cn.commit()
    if a.cities:
        print("  canonical <- Cities (city)  [minutes on CPU]")
        print(f"    city: {_insert(cur, emb, canonical_rows(cur, *CITY))} rows"); cn.commit()

    print("  keying qid / canon_country / is_primary from public.*")
    for label, sql in (("city", UPD_CITY), ("state", UPD_STATE), ("country", UPD_COUNTRY)):
        cur.execute(sql); print(f"    keyed {label} rows: {cur.rowcount}"); cn.commit()

    if a.city_aliases:
        print(f"  importing city altLabels (pop>={MIN_POP}) from Wikidata...")
        n = import_city_altlabels(cur, emb); cn.commit()
        print(f"    city altLabel surfaces added: {n}")

    # HNSW cosine index (pgvector defaults m=16, ef_construction=64) + the exact-match btrees (init.sql set)
    print("  building HNSW index...")
    cur.execute('CREATE INDEX IF NOT EXISTS ix_words_hnsw ON knowledgebase."words" USING hnsw (embedding vector_cosine_ops)')
    cn.commit()
    cur.execute('SELECT type, count(*) FROM knowledgebase."words" GROUP BY type ORDER BY 2 DESC')
    print("  totals by type:", dict(cur.fetchall()))
    cur.execute("SELECT count(*) FROM knowledgebase.\"words\" WHERE type='city' AND qid IS NOT NULL")
    print("  city rows with qid:", cur.fetchone()[0])
    cn.close()


if __name__ == "__main__":
    main()
